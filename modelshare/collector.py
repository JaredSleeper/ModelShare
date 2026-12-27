from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

from modelshare import db

log = logging.getLogger(__name__)
_COLLECT_LOCK_ID = 731904121


class PayloadCache:
    def __init__(self, payload: dict[str, Any]):
        self.json_bytes = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        self.gzip_bytes = gzip.compress(self.json_bytes, mtime=0)
        self.etag = hashlib.sha1(self.json_bytes).hexdigest()
        self.payload = payload


_cache: PayloadCache | None = None
_next_run_at: datetime | None = None


def get_cache() -> PayloadCache | None:
    return _cache


def get_next_run_at() -> datetime | None:
    return _next_run_at


def _set_cache(payload: dict[str, Any]) -> None:
    global _cache
    _cache = PayloadCache(payload)


def _build(
    bundle: dict, stored_daily: list[dict], anchors: dict | None = None
) -> tuple[dict, list[dict]]:
    from modelshare.compute import build

    return build(bundle, stored_daily, anchors)


async def _fetch_bundle() -> dict:
    bundle_file = os.environ.get("BUNDLE_FILE")
    if bundle_file:
        return json.loads(Path(bundle_file).read_text())

    from modelshare.sources import fetch_bundle

    return await fetch_bundle()


async def _load_daily(connection: asyncpg.Connection) -> list[dict]:
    rows = await connection.fetch(
        """
        SELECT date::text AS date, permaslug, variant, author, prompt, completion,
               cached, reasoning, byok_prompt, byok_completion, requests, est_usd, spend_usd
        FROM daily
        ORDER BY date, author, permaslug, variant
        """
    )
    return [dict(row) for row in rows]


async def _load_anchors(connection: asyncpg.Connection) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for row in await connection.fetch(
        "SELECT date::text AS date, permaslug, share FROM day_rank_shares"
    ):
        out.setdefault(row["date"], {})[row["permaslug"]] = row["share"]
    return out


async def _save_anchor(connection: asyncpg.Connection, bundle: dict) -> None:
    from modelshare.compute import day_anchor

    anchor = day_anchor(bundle)
    if not anchor:
        return
    day, shares = anchor
    fetched_at = datetime.fromisoformat(bundle["fetched_at"])
    await connection.execute("DELETE FROM day_rank_shares WHERE date = $1", date.fromisoformat(day))
    await connection.executemany(
        "INSERT INTO day_rank_shares (date, permaslug, share, fetched_at) VALUES ($1, $2, $3, $4)",
        [(date.fromisoformat(day), slug, v, fetched_at) for slug, v in shares.items()],
    )


async def _backfill_anchors(connection: asyncpg.Connection) -> None:
    rows = await connection.fetch(
        """
        SELECT bundle->>'fetched_at' AS fetched_at, bundle->'spend'->'day' AS day
        FROM snapshots ORDER BY id
        """
    )
    for row in rows:
        day = json.loads(row["day"]) if isinstance(row["day"], str) else row["day"]
        if row["fetched_at"] and day:
            await _save_anchor(connection, {"fetched_at": row["fetched_at"], "spend": {"day": day}})


async def _backfill_byok(connection: asyncpg.Connection) -> None:
    """Fill in BYOK token counts on rows saved before they were stored, so the next
    build re-prices those days without BYOK: from retained snapshots where they
    cover the day, otherwise from the model's BYOK fraction over its first
    recorded week."""
    cutoff = await connection.fetchval(
        "SELECT min(date) FROM daily WHERE byok_prompt > 0 OR byok_completion > 0"
    )
    if cutoff is None:
        return
    rows = await connection.fetch(
        """
        SELECT date, permaslug, variant, author, prompt, completion FROM daily
        WHERE date < $1 AND byok_prompt = 0 AND byok_completion = 0
        """,
        cutoff,
    )
    if not rows:
        return
    known: dict[tuple, tuple[int, int]] = {}
    for snap in await connection.fetch("SELECT bundle->'activity' AS a FROM snapshots ORDER BY id"):
        activity = json.loads(snap["a"]) if isinstance(snap["a"], str) else snap["a"]
        for slug, acts in (activity or {}).items():
            for a in acts or []:
                bp = int(a.get("total_byok_prompt_tokens") or 0)
                bc = int(a.get("total_byok_completion_tokens") or 0)
                if a.get("date") and (bp or bc):
                    known[(a["date"][:10], slug, a.get("variant") or "standard")] = (bp, bc)

    filled = {}
    for r in rows:
        k = (r["date"].isoformat(), r["permaslug"], r["variant"])
        if k in known:
            filled[k] = known[k]
    first = min([date.fromisoformat(k[0]) for k in filled] + [cutoff])
    sample = await connection.fetch(
        """
        SELECT date, permaslug, variant, author, prompt, completion, byok_prompt, byok_completion
        FROM daily WHERE date >= $1 AND date < $2
        """,
        first,
        first + timedelta(days=7),
    )
    tot: dict[tuple, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for r in sample:
        bp, bc = filled.get(
            (r["date"].isoformat(), r["permaslug"], r["variant"]),
            (r["byok_prompt"], r["byok_completion"]),
        )
        for key in ((r["permaslug"], r["variant"]), r["author"]):
            t = tot[key]
            t[0] += r["prompt"]
            t[1] += bp
            t[2] += r["completion"]
            t[3] += bc
    for r in rows:
        k = (r["date"].isoformat(), r["permaslug"], r["variant"])
        if k in filled:
            continue
        t = tot.get((r["permaslug"], r["variant"])) or tot.get(r["author"])
        if not t:
            continue
        bp = round(r["prompt"] * t[1] / t[0]) if t[0] else 0
        bc = round(r["completion"] * t[3] / t[2]) if t[2] else 0
        if bp or bc:
            filled[k] = (bp, bc)
    await connection.executemany(
        """
        UPDATE daily SET byok_prompt = $4, byok_completion = $5, updated_at = now()
        WHERE date = $1 AND permaslug = $2 AND variant = $3
        """,
        [(date.fromisoformat(k[0]), k[1], k[2], bp, bc) for k, (bp, bc) in filled.items()],
    )


# A stored day's spend normally lands within about 10% of its list-price total.
_INFLATED_DAY = 1.15


async def _rescale_inflated_days(connection: asyncpg.Connection, bundle: dict) -> None:
    """Bring back to their list-price total the days saved while audio models priced
    per second were counted as per-token cost, which inflated the total split between
    models; the day's split between models is kept. Only days in a 31-day window that
    held such cost are touched, and once the build re-prices those rows to zero this
    finds nothing."""
    from modelshare.compute import MAX_TOKEN_PRICE, _f, _prices

    slugs = [
        s
        for s, p in _prices(bundle).items()
        if max(_f(p.get("prompt")), _f(p.get("completion"))) > MAX_TOKEN_PRICE
    ]
    first = await connection.fetchval(
        "SELECT min(date) FROM daily WHERE permaslug = ANY($1::text[]) AND est_usd > 0", slugs
    )
    if first is None:
        return
    await connection.execute(
        """
        WITH d AS (
            SELECT date, sum(spend_usd) AS s, sum(est_usd) AS e FROM daily
            WHERE date >= $2 GROUP BY date
        )
        UPDATE daily SET spend_usd = daily.spend_usd * d.e / d.s, updated_at = now()
        FROM d WHERE daily.date = d.date AND d.e > 0 AND d.s > $1 * d.e
        """,
        _INFLATED_DAY,
        first - timedelta(days=31),
    )


async def _upsert_daily(connection: asyncpg.Connection, rows: list[dict]) -> None:
    if not rows:
        return
    values = [
        (
            date.fromisoformat(str(row["date"])),
            row["permaslug"],
            row["variant"],
            row["author"],
            row["prompt"],
            row["completion"],
            row["cached"],
            row["reasoning"],
            row.get("byok_prompt") or 0,
            row.get("byok_completion") or 0,
            row["requests"],
            row["est_usd"],
            row["spend_usd"],
        )
        for row in rows
    ]
    await connection.executemany(
        """
        INSERT INTO daily (
            date, permaslug, variant, author, prompt, completion, cached, reasoning,
            byok_prompt, byok_completion, requests, est_usd, spend_usd
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
        ON CONFLICT (date, permaslug, variant) DO UPDATE SET
            author = EXCLUDED.author,
            prompt = EXCLUDED.prompt,
            completion = EXCLUDED.completion,
            cached = EXCLUDED.cached,
            reasoning = EXCLUDED.reasoning,
            byok_prompt = EXCLUDED.byok_prompt,
            byok_completion = EXCLUDED.byok_completion,
            requests = EXCLUDED.requests,
            est_usd = EXCLUDED.est_usd,
            spend_usd = EXCLUDED.spend_usd,
            updated_at = now()
        """,
        values,
    )


async def run() -> dict[str, Any]:
    started_monotonic = time.monotonic()
    started_at = datetime.now(UTC)
    pool = db.get_pool()
    async with pool.acquire() as connection:
        locked = await connection.fetchval("SELECT pg_try_advisory_lock($1)", _COLLECT_LOCK_ID)
        if not locked:
            return {"ok": False, "skipped": True, "error": "Another collector holds the lock"}

        run_id: int | None = None
        n_models: int | None = None
        n_rows = 0
        build_ms: float | None = None
        try:
            run_id = await connection.fetchval(
                "INSERT INTO runs (started_at) VALUES ($1) RETURNING id", started_at
            )
            bundle = await _fetch_bundle()
            n_models = len(bundle.get("activity") or bundle.get("models") or [])
            errors = bundle.get("errors") or []
            await connection.execute(
                """
                INSERT INTO snapshots (seconds, n_models, errors, bundle)
                VALUES ($1, $2, $3::jsonb, $4::jsonb)
                """,
                bundle.get("seconds"),
                n_models,
                json.dumps(errors),
                json.dumps(bundle),
            )
            await connection.execute(
                """
                DELETE FROM snapshots
                WHERE id NOT IN (
                    SELECT id FROM snapshots ORDER BY id DESC LIMIT 60
                )
                """
            )

            await _save_anchor(connection, bundle)
            anchors = await _load_anchors(connection)
            previous_daily = await _load_daily(connection)
            build_started = time.perf_counter()
            _, daily_rows = _build(bundle, previous_daily, anchors)
            build_ms = (time.perf_counter() - build_started) * 1000
            await _upsert_daily(connection, daily_rows)

            all_daily = await _load_daily(connection)
            build_started = time.perf_counter()
            payload, _ = _build(bundle, all_daily, anchors)
            build_ms += (time.perf_counter() - build_started) * 1000
            _set_cache(payload)
            n_rows = len(daily_rows)
            await connection.execute(
                """
                UPDATE runs SET finished_at = now(), ok = true, seconds = $2,
                    n_models = $3, n_rows = $4, build_ms = $5
                WHERE id = $1
                """,
                run_id,
                time.monotonic() - started_monotonic,
                n_models,
                n_rows,
                build_ms,
            )
            return {
                "ok": True,
                "n_models": n_models,
                "n_rows": n_rows,
                "build_ms": build_ms,
            }
        except Exception as exc:
            log.exception("ModelShare collection failed")
            if run_id is not None:
                await connection.execute(
                    """
                    UPDATE runs SET finished_at = now(), ok = false, seconds = $2,
                        n_models = $3, n_rows = $4, build_ms = $5, error = $6
                    WHERE id = $1
                    """,
                    run_id,
                    time.monotonic() - started_monotonic,
                    n_models,
                    n_rows,
                    build_ms,
                    str(exc)[:4000],
                )
            return {"ok": False, "error": str(exc)}
        finally:
            await connection.execute("SELECT pg_advisory_unlock($1)", _COLLECT_LOCK_ID)


async def restore_cache() -> None:
    pool = db.get_pool()
    async with pool.acquire() as connection:
        row = await connection.fetchrow(
            "SELECT bundle FROM snapshots ORDER BY fetched_at DESC, id DESC LIMIT 1"
        )
        if row is None:
            return
        bundle = row["bundle"]
        if isinstance(bundle, str):
            bundle = json.loads(bundle)
        await _backfill_anchors(connection)
        await _backfill_byok(connection)
        await _rescale_inflated_days(connection, bundle)
        anchors = await _load_anchors(connection)
        daily_rows = await _load_daily(connection)
        payload, changed = _build(bundle, daily_rows, anchors)
        await _upsert_daily(connection, changed)
    _set_cache(payload)


# OpenRouter's one-day ranking ends at its newest complete hour, which lags by one
# to two hours; the 00:50-02:20 runs catch it ending at 23:00, so covering exactly
# the previous UTC day.
DEFAULT_TIMES = "00:50,01:20,01:50,02:20,06:20,12:20,18:20"


def _times() -> list[tuple[int, int]]:
    out = []
    for t in os.environ.get("COLLECT_TIMES_UTC", DEFAULT_TIMES).split(","):
        try:
            h, m = (int(x) for x in t.strip().split(":"))
        except ValueError:
            continue
        if 0 <= h < 24 and 0 <= m < 60:
            out.append((h, m))
    return sorted(out) or [(0, 20), (6, 20), (12, 20), (18, 20)]


def next_run_after(now: datetime) -> datetime:
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for offset in (0, 1):
        for h, m in _times():
            t = day + timedelta(days=offset, hours=h, minutes=m)
            if t > now:
                return t
    raise AssertionError("unreachable")


def _interval_seconds() -> float:
    times = _times()
    gaps = [
        (b[0] * 60 + b[1] - a[0] * 60 - a[1]) % 1440 or 1440
        for a, b in zip(times, times[1:] + times[:1], strict=True)
    ]
    return max(gaps) * 60.0


async def _snapshot_is_stale() -> bool:
    async with db.get_pool().acquire() as connection:
        fetched_at = await connection.fetchval(
            "SELECT fetched_at FROM snapshots ORDER BY fetched_at DESC, id DESC LIMIT 1"
        )
    if fetched_at is None:
        return True
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=UTC)
    return datetime.now(UTC) - fetched_at >= timedelta(seconds=_interval_seconds())


async def loop() -> None:
    global _next_run_at
    try:
        if await _snapshot_is_stale():
            await run()
    except Exception:
        log.exception("Collector startup run failed")
    while True:
        _next_run_at = next_run_after(datetime.now(UTC))
        await asyncio.sleep(max(1.0, (_next_run_at - datetime.now(UTC)).total_seconds()))
        try:
            await run()
        except Exception:
            log.exception("Collector loop iteration failed")
