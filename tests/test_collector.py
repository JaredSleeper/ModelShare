from __future__ import annotations

import gzip
import json
from collections import defaultdict
from datetime import date
from pathlib import Path

import httpx
import pytest

from modelshare import app as app_module
from modelshare import collector, compute, db

FIXTURE = Path(__file__).parent / "fixtures" / "bundle.json"


def test_compute_build_returns_payload_and_daily_contract():
    bundle = json.loads(FIXTURE.read_text())
    payload, daily_rows = compute.build(bundle, [])

    assert {"dates", "labs", "models"} <= payload.keys()
    assert daily_rows
    row_fields = {
        "date",
        "permaslug",
        "variant",
        "author",
        "prompt",
        "completion",
        "cached",
        "reasoning",
        "requests",
        "est_usd",
        "spend_usd",
    }
    assert all(row_fields <= row.keys() for row in daily_rows)


def test_daily_spend_is_calibrated_to_official_month_shares():
    bundle = json.loads(FIXTURE.read_text())
    rows = compute.daily_rows(bundle)
    start, end = compute._window(bundle["spend"]["month"])
    official, _ = compute._official(bundle["spend"]["month"])
    spend: dict[str, float] = {}
    for r in rows:
        if start <= r["date"] <= end:
            spend[r["permaslug"]] = spend.get(r["permaslug"], 0.0) + r["spend_usd"]
    total = sum(spend.values())
    covered = sum(official.get(s, 0.0) for s in spend)
    for slug, usd in spend.items():
        assert usd / total == pytest.approx(official.get(slug, 0.0) / covered, rel=1e-6, abs=1e-9)


@pytest.mark.asyncio
async def test_collection_persists_and_serves_cached_payload(monkeypatch):
    monkeypatch.setenv("BUNDLE_FILE", str(FIXTURE))
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://postgres:postgres@localhost:5436/modelshare_test"
    )
    pool = await db.open_pool()
    async with pool.acquire() as connection:
        await connection.execute(
            "TRUNCATE snapshots, daily, runs, day_rank_shares RESTART IDENTITY"
        )

    def stub_build(bundle, stored_daily, anchors=None):
        daily_rows = [
            {
                "date": "2026-10-20",
                "permaslug": "anthropic/claude-test",
                "variant": "",
                "author": "anthropic",
                "prompt": 120,
                "completion": 40,
                "cached": 5,
                "reasoning": 2,
                "requests": 3,
                "est_usd": 0.25,
                "spend_usd": 0.2,
            }
        ]
        return {"count": len(stored_daily) + 1}, daily_rows

    monkeypatch.setattr(collector, "_build", stub_build)
    await collector.run()
    await collector.run()

    async with pool.acquire() as connection:
        assert await connection.fetchval("SELECT count(*) FROM snapshots") == 2
        assert await connection.fetchval("SELECT count(*) FROM daily") == 1
        assert await connection.fetchval("SELECT count(*) FROM runs WHERE ok") == 2

    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "GET", "/api/data", headers={"Accept-Encoding": "gzip"}
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-encoding"] == "gzip"
            compressed = b"".join([chunk async for chunk in response.aiter_raw()])
            assert json.loads(gzip.decompress(compressed)) == {"count": 2}
            etag = response.headers["etag"]

        not_modified = await client.get(
            "/api/data",
            headers={"If-None-Match": etag, "Accept-Encoding": "gzip"},
        )
        assert not_modified.status_code == 304
        assert not_modified.headers["etag"] == etag

    async with pool.acquire() as connection:
        await connection.execute(
            "TRUNCATE snapshots, daily, runs, day_rank_shares RESTART IDENTITY"
        )
    await db.close_pool()


def test_prices_ignore_batch_variant_sharing_the_slug():
    paid = {"id": "x/m", "canonical_slug": "x/m-1", "pricing": {"prompt": "0.000002"}}
    batch = {"id": "x/m:batch", "canonical_slug": "x/m-1", "pricing": {"prompt": "0.000001"}}
    for models in ([paid, batch], [batch, paid]):
        assert compute._prices({"models": models})["x/m-1"] == {"prompt": "0.000002"}


def test_catalog_names_ignore_batch_variant_sharing_the_permaslug():
    base = {"permaslug": "x/m-1", "name": "X: M", "short_name": "M"}
    batch = {"permaslug": "x/m-1", "name": "X: M (batch)", "short_name": "M (batch)"}
    models = [{"id": "x/m", "name": "X: M"}, {"id": "x/m:batch", "name": "X: M (batch)"}]
    for catalog in ([base, batch], [batch, base]):
        cat = compute._catalog({"models": models, "catalog": catalog})
        assert compute._model_name("x/m-1", cat) == "M"
        cat = compute._catalog({"models": [], "catalog": catalog})
        assert compute._model_name("x/m-1", cat) == "M"


def test_build_reprices_stored_rows_and_keeps_day_shares():
    bundle = json.loads(FIXTURE.read_text())
    priced = set(compute._prices(bundle))
    eligible = [
        r for r in compute.daily_rows(bundle) if r["permaslug"] in priced and r["est_usd"] > 0
    ]
    day = max({r["date"] for r in eligible}, key=lambda d: sum(r["date"] == d for r in eligible))
    rows = [dict(r, date="2000-01-01", spend_usd=10.0) for r in eligible if r["date"] == day]
    assert len(rows) >= 2
    rows[0]["est_usd"] /= 2
    _, out = compute.build(bundle, rows)
    stale = [r for r in out if r["date"] == "2000-01-01"]
    assert len(stale) == len(rows)
    for r in stale:
        assert r["est_usd"] == pytest.approx(
            compute.list_cost(r, compute._prices(bundle)[r["permaslug"]])
        )
    assert len({round(r["spend_usd"], 9) for r in stale}) == 1
    assert stale[0]["spend_usd"] > 10.0
    _, again = compute.build(bundle, stale)
    assert not [r for r in again if r["date"] == "2000-01-01"]


def test_list_cost_leaves_out_byok_tokens():
    price = {"prompt": "0.000002", "completion": "0.00001", "input_cache_read": "0.0000002"}
    row = {"prompt": 1000, "cached": 400, "completion": 100}
    full = compute.list_cost(row, price)
    assert full == pytest.approx(600 * 2e-6 + 400 * 2e-7 + 100 * 1e-5)
    half = compute.list_cost(dict(row, byok_prompt=500, byok_completion=50), price)
    assert half == pytest.approx(full / 2)


def test_list_cost_skips_models_priced_per_second_of_audio():
    assert compute.list_cost({"prompt": 1000, "completion": 0}, {"prompt": "1.2"}) == 0.0
    pro = {"prompt": "0.00003", "completion": "0.00018"}
    assert compute.list_cost({"prompt": 1000, "completion": 10}, pro) == pytest.approx(0.0318)


def test_audio_model_does_not_inflate_other_models_spend():
    day = "2026-12-01 00:00:00"
    bundle = {
        "fetched_at": "2026-12-03T06:00:00+00:00",
        "models": [
            {"id": "openai/o", "pricing": {"prompt": "0.000001", "completion": "0"}},
            {"id": "fish/voice", "pricing": {"prompt": "1.2", "completion": "0"}},
        ],
        "activity": {
            "openai/o": [{"date": day, "total_prompt_tokens": 1_000_000}],
            "fish/voice": [{"date": day, "total_prompt_tokens": 1_000_000}],
        },
        "spend": {
            "month": [
                {"date": day, "model_permaslug": "openai/o", "rankingMetricValue": 0.9},
                {"date": day, "model_permaslug": "fish/voice", "rankingMetricValue": 0.1},
            ]
        },
    }
    spend = {r["permaslug"]: r["spend_usd"] for r in compute.daily_rows(bundle)}
    assert spend["openai/o"] == pytest.approx(0.9)
    assert spend["fish/voice"] == pytest.approx(0.1)


def _bundle_with_day(fetched_at, dates):
    rows = [
        {"date": d, "model_permaslug": s, "variant": "standard", "rankingMetricValue": v}
        for d, s, v in dates
    ]
    return {"fetched_at": fetched_at, "spend": {"day": rows}}


def test_day_anchor_needs_one_whole_utc_day():
    hourly = [("2026-11-29 23:00:00", "a/x", 0.25), ("2026-11-29 05:00:00", "b/y", 0.75)]
    got = compute.day_anchor(_bundle_with_day("2026-11-30T01:20:00+00:00", hourly))
    assert got == ("2026-11-29", {"a/x": 0.25, "b/y": 0.75})
    daily = [("2026-10-19 00:00:00", "a/x", 0.5), ("2026-10-19 00:00:00", "a/x", 0.5)]
    got = compute.day_anchor(_bundle_with_day("2026-10-20T16:13:00+00:00", daily))
    assert got == ("2026-10-19", {"a/x": 1.0})
    rolling = [("2026-11-29 16:00:00", "a/x", 0.5), ("2026-11-30 15:00:00", "b/y", 0.5)]
    assert compute.day_anchor(_bundle_with_day("2026-11-30T16:50:00+00:00", rolling)) is None
    lagging = [("2026-11-29 22:00:00", "a/x", 1.0)]
    assert compute.day_anchor(_bundle_with_day("2026-11-30T00:20:00+00:00", lagging)) is None
    past_midnight = [("2026-11-29 21:00:00", "a/x", 0.5), ("2026-11-30 00:00:00", "b/y", 0.5)]
    assert compute.day_anchor(_bundle_with_day("2026-11-30T02:13:00+00:00", past_midnight)) is None
    one_hour = [("2026-11-30 00:00:00", "a/x", 1.0)]
    assert compute.day_anchor(_bundle_with_day("2026-11-30T02:13:00+00:00", one_hour)) is None


def test_anchor_days_splits_day_total_by_reported_shares():
    rows = [
        {"date": "d", "permaslug": "a/x", "prompt": 3, "completion": 0, "spend_usd": 6.0},
        {"date": "d", "permaslug": "a/x", "prompt": 1, "completion": 0, "spend_usd": 1.0},
        {"date": "d", "permaslug": "b/y", "prompt": 1, "completion": 0, "spend_usd": 3.0},
        {"date": "e", "permaslug": "b/y", "prompt": 1, "completion": 0, "spend_usd": 5.0},
    ]
    assert compute.anchor_days(rows, {"d": {"a/x": 0.25, "b/y": 0.75}}) == ["d"]
    assert [r["spend_usd"] for r in rows] == pytest.approx([1.875, 0.625, 7.5, 5.0])


def test_build_anchors_stored_days_and_returns_them_for_saving():
    bundle = json.loads(FIXTURE.read_text())
    rows = [r for r in compute.daily_rows(bundle) if r["date"] == "2026-10-05"]
    slugs = sorted({r["permaslug"] for r in rows})[:2]
    total = sum(r["spend_usd"] for r in rows)
    payload, out = compute.build(bundle, [], {"2026-10-05": {slugs[0]: 3, slugs[1]: 1}})
    assert "2026-10-05" in payload["anchored_days"]
    assert "2026-10-19" in payload["anchored_days"]
    day = [r for r in out if r["date"] == "2026-10-05"]
    assert sum(r["spend_usd"] for r in day) == pytest.approx(total)
    by = defaultdict(float)
    for r in day:
        by[r["permaslug"]] += r["spend_usd"]
    assert by[slugs[0]] == pytest.approx(0.75 * total)
    assert by[slugs[1]] == pytest.approx(0.25 * total)


def test_next_run_after_uses_utc_schedule(monkeypatch):
    from datetime import UTC, datetime

    monkeypatch.setenv("COLLECT_TIMES_UTC", "00:50,12:50")
    t = collector.next_run_after(datetime(2026, 11, 30, 0, 10, tzinfo=UTC))
    assert t == datetime(2026, 11, 30, 0, 50, tzinfo=UTC)
    t = collector.next_run_after(datetime(2026, 11, 30, 12, 50, tzinfo=UTC))
    assert t == datetime(2026, 12, 1, 0, 50, tzinfo=UTC)
    assert collector._interval_seconds() == 12 * 3600


@pytest.mark.asyncio
async def test_backfill_byok_fills_old_rows_from_snapshots_then_model_fractions(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://postgres:postgres@localhost:5436/modelshare_test"
    )
    pool = await db.open_pool()
    async with pool.acquire() as connection:
        await connection.execute(
            "TRUNCATE snapshots, daily, runs, day_rank_shares RESTART IDENTITY"
        )
        rows = [
            ("2026-10-01", 1000, 100, 0, 0),
            ("2026-10-10", 2000, 200, 0, 0),
            ("2026-10-20", 3000, 300, 0, 0),
        ]
        await connection.executemany(
            """
            INSERT INTO daily (date, permaslug, variant, author, prompt, completion, cached,
                               reasoning, byok_prompt, byok_completion, requests, est_usd,
                               spend_usd)
            VALUES ($1, 'anthropic/x', 'standard', 'anthropic', $2, $3, 0, 0, $4, $5, 1, 1, 1)
            """,
            [(date.fromisoformat(d), p, c, bp, bc) for d, p, c, bp, bc in rows],
        )
        activity = {
            "anthropic/x": [
                {
                    "date": "2026-10-10 00:00:00",
                    "variant": "standard",
                    "total_byok_prompt_tokens": 500,
                    "total_byok_completion_tokens": 20,
                }
            ]
        }
        await connection.execute(
            "INSERT INTO snapshots (seconds, n_models, errors, bundle) VALUES (1, 1, '[]', $1)",
            json.dumps({"activity": activity}),
        )
        await connection.execute("UPDATE daily SET byok_prompt = 900 WHERE date = '2026-10-20'")
        await collector._backfill_byok(connection)
        got = {
            r["date"].isoformat(): (r["byok_prompt"], r["byok_completion"])
            for r in await connection.fetch("SELECT * FROM daily")
        }
    await db.close_pool()
    assert got["2026-10-10"] == (500, 20)
    assert got["2026-10-20"] == (900, 0)
    assert got["2026-10-01"] == (250, 10)


async def test_rescale_inflated_days_brings_spend_back_to_list_price(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://postgres:postgres@localhost:5436/modelshare_test"
    )
    pool = await db.open_pool()
    async with pool.acquire() as connection:
        await connection.execute(
            "TRUNCATE snapshots, daily, runs, day_rank_shares RESTART IDENTITY"
        )
        rows = [
            ("2026-10-01", "anthropic/a", 10.0, 13.0),
            ("2026-11-10", "anthropic/a", 10.0, 11.0),
            ("2026-11-10", "openai/o", 10.0, 10.0),
            ("2026-11-27", "anthropic/a", 10.0, 30.0),
            ("2026-11-27", "openai/o", 10.0, 20.0),
            ("2026-12-14", "fish/voice", 0.1, 0.1),
        ]
        await connection.executemany(
            """
            INSERT INTO daily (date, permaslug, variant, author, prompt, completion, cached,
                               reasoning, byok_prompt, byok_completion, requests, est_usd,
                               spend_usd)
            VALUES ($1, $2, 'standard', 'x', 1, 1, 0, 0, 0, 0, 1, $3, $4)
            """,
            [(date.fromisoformat(d), s, e, v) for d, s, e, v in rows],
        )
        bundle = {"models": [{"id": "fish/voice", "pricing": {"prompt": "1.2"}}]}
        await collector._rescale_inflated_days(connection, bundle)
        await collector._rescale_inflated_days(connection, bundle)
        got = {
            (r["date"].isoformat(), r["permaslug"]): r["spend_usd"]
            for r in await connection.fetch("SELECT * FROM daily")
        }
        await connection.execute("UPDATE daily SET est_usd = 0 WHERE permaslug = 'fish/voice'")
        await connection.execute("UPDATE daily SET spend_usd = 40 WHERE date = '2026-11-27'")
        await collector._rescale_inflated_days(connection, bundle)
        untouched = await connection.fetchval(
            "SELECT sum(spend_usd) FROM daily WHERE date = '2026-11-27'"
        )
    await db.close_pool()
    assert untouched == 80.0
    assert got[("2026-10-01", "anthropic/a")] == 13.0
    assert got[("2026-11-10", "anthropic/a")] == 11.0
    assert got[("2026-11-27", "anthropic/a")] == pytest.approx(12.0)
    assert got[("2026-11-27", "openai/o")] == pytest.approx(8.0)
