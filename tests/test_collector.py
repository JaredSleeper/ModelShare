from __future__ import annotations

import gzip
import json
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
        await connection.execute("TRUNCATE snapshots, daily, runs RESTART IDENTITY")

    def stub_build(bundle, stored_daily):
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
        await connection.execute("TRUNCATE snapshots, daily, runs RESTART IDENTITY")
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
