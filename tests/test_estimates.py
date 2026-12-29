from __future__ import annotations

import json
from datetime import date

import pytest

from modelshare import archive, compute, estimates


def _page(payload: dict) -> str:
    line = "1a:" + json.dumps(["$", "$L1d", None, payload]) + "\n"
    return f"<script>self.__next_f.push([1,{json.dumps(line)}])</script>"


def _tok(model, prompt, completion=0, variant="standard"):
    return {
        "date": "2025-11-16 00:00:00",
        "model_permaslug": model,
        "variant": variant,
        "total_prompt_tokens": prompt,
        "total_completion_tokens": completion,
        "total_native_tokens_cached": 0,
    }


def test_lab_chart_moves_sunday_weeks_to_monday_and_drops_partial_week():
    chart = [
        {"x": "2025-11-02", "ys": {"anthropic": 10, "meta-llama": 3, "others": 1}},
        {"x": "2025-11-09", "ys": {"anthropic": 99, "google": 1}},
    ]
    models = [{"x": "2025-11-03", "ys": {"openai/gpt-5": 5}}]
    html = _page({"a": {"data": chart}, "b": {"data": models}})
    assert estimates.lab_chart(html, date(2025, 11, 12)) == {
        "2025-11-03": {"anthropic": 10, "meta": 3, "other": 1}
    }


def test_leaderboard_skips_dollar_and_sampled_tables():
    full = [_tok(f"x/m{i}", 1) for i in range(3)]
    sampled = [{**_tok("x/a", 1), "sample_rate": 0.0025} for _ in range(5)]
    dollars = [{**_tok("x/b", 1), "volume": 1.0} for _ in range(5)]
    html = _page({"rankingData": full, "s": {"rankingData": sampled}, "d": {"x": dollars}})
    assert estimates.leaderboard(html) == full


def test_priced_rates_counts_free_variants_and_skips_mostly_unpriced_labs():
    book = estimates.PriceBook(
        {"20251101000000": [{"id": "anthropic/claude", "pricing": {"prompt": "0.00001"}}]}
    )
    rows = [
        _tok("anthropic/claude", 300),
        _tok("anthropic/claude", 100, variant="free"),
        _tok("google/unknown", 100),
    ]
    rates = estimates.priced_rates(rows, book, date(2025, 11, 17))
    assert rates == {"anthropic": 300 * 0.00001 / 400}


def test_build_blends_rates_between_anchors():
    reported = [
        {
            "week": "2025-08-04",
            "permaslug": "anthropic/c",
            "spend_usd": 10.0,
            "prompt": 10,
            "completion": 0,
        }
    ]
    site = {
        "weeks": ["2025-08-18"],
        "source": ["live"],
        "labs": {"anthropic": {"spend": [30], "tokens": [10]}},
    }
    charts = {"2025-08-04": {"anthropic": 10}, "2025-08-11": {"anthropic": 100}}
    rows = estimates.build(reported, charts, {}, estimates.PriceBook({}), site, "2025-08-11")
    assert rows == [
        {
            "week": "2025-08-11",
            "lab": "anthropic",
            "tokens": 100,
            "spend_usd": 200.0,
            "basis": "interpolated price",
        }
    ]


def test_monthly_spreads_weeks_and_switches_to_live_days():
    archived = [{"week": "2024-12-30", "permaslug": "openai/gpt-4o", "spend_usd": 70.0}]
    est = [
        {"week": w, "lab": "anthropic", "spend_usd": 140.0}
        for w in ("2025-01-06", "2025-01-13", "2025-01-20", "2025-01-27")
    ]
    live = [
        {"date": f"2025-02-{d:02}", "author": "google", "permaslug": "google/g", "spend_usd": 5.0}
        for d in range(3, 29)
    ] + [{"date": "2025-03-01", "author": "openai", "permaslug": "openai/o", "spend_usd": 1.0}]
    out = compute.monthly(archived, est, live)
    assert [m["month"] for m in out] == ["2025-01", "2025-02"]
    jan, feb = out
    assert jan["basis"] == "reported+estimated"
    assert jan["labs"]["openai"] == 50.0 and round(jan["labs"]["anthropic"]) == 520
    assert feb == {"month": "2025-02", "basis": "estimated+site", "days": 28, "labs": feb["labs"]}
    assert round(feb["labs"]["anthropic"]) == 40 and feb["labs"]["google"] == 130.0


def test_monthly_to_date_adds_the_current_partial_month():
    est = [{"week": "2025-01-27", "lab": "openai", "spend_usd": 70.0}]
    live = [
        {"date": f"2025-02-{d:02d}", "author": "google", "permaslug": "google/g", "spend_usd": 1.0}
        for d in range(1, 11)
    ]
    assert compute.monthly([], est, live) == []
    (feb,) = compute.monthly([], est, live, to_date=True)
    assert feb["month"] == "2025-02" and feb["days"] == 10 and feb["basis"] == "site"
    assert feb["labs"] == {"google": 10.0}
    gap = [r for r in live if r["date"] != "2025-02-05"]
    assert compute.monthly([], est, gap, to_date=True) == []


def test_trailing_total_sums_seven_days_across_bases():
    archived = [{"week": "2025-01-06", "permaslug": "openai/gpt-4o", "spend_usd": 70.0}]
    est = [{"week": "2025-01-13", "lab": "anthropic", "spend_usd": 140.0}]
    live = [
        {"date": "2025-01-20", "author": "google", "permaslug": "google/g", "spend_usd": 50.0},
        {"date": "2025-01-20", "author": "openai", "permaslug": "openai/o", "spend_usd": 5.0},
    ]
    out = compute.trailing_total(archived, est, live)
    assert out["dates"] == [f"2025-01-{d}" for d in range(12, 21)]
    assert out["spend"][0] == 70.0 and out["basis"][0] == "reported"
    assert out["spend"][1] == 80.0 and out["basis"][1] == "reported+estimated"
    assert out["spend"][-1] == round(6 * 20 + 55, 2) and out["basis"][-1] == "estimated+site"


def test_trailing_total_restarts_after_a_gap():
    archived = [
        {"week": w, "permaslug": "openai/gpt-4o", "spend_usd": 7.0}
        for w in ("2025-01-06", "2025-01-20")
    ]
    live = [{"date": "2025-01-26", "permaslug": "openai/o", "spend_usd": 0.0}]
    out = compute.trailing_total(archived, [], live)
    assert out["dates"] == [f"2025-01-{d}" for d in range(12, 27)]
    assert out["spend"][0] == 7.0 and out["spend"][-1] == 6.0
    assert out["spend"][1:-1] == [None] * 13 and out["basis"][1] == ""


def test_estimate_file_covers_gap_until_live_data():
    rows = archive.load(archive.ESTIMATE_FILE)
    weeks = sorted({r["week"] for r in rows})
    assert "2025-08-18" in weeks and "2026-09-14" in weeks
    assert not {r["week"] for r in archive.load()} & set(weeks)


def test_calibration_is_reported_over_list_price_by_lab():
    book = estimates.PriceBook(
        {"20250701000000": [{"id": "anthropic/c", "pricing": {"prompt": "0.00001"}}]}
    )
    row = {
        "date": "2025-07-01",
        "model_permaslug": "anthropic/c",
        "variant": "standard",
        "volume": 250_000.0,
        "total_prompt_tokens": 50_000_000_000,
        "total_completion_tokens": 0,
    }
    html = _page({"rankingData": [row]})
    k = estimates.calibration({"20250701000000": html}, book)
    assert k == pytest.approx({"": 0.5, "anthropic": 0.5})


def test_price_book_ignores_free_variant_for_paid_slug():
    free = {"id": "x/m:free", "canonical_slug": "x/m-2025", "pricing": {"prompt": "0"}}
    paid = {"id": "x/m", "canonical_slug": "x/m-2025", "pricing": {"prompt": "0.000001"}}
    book = estimates.PriceBook({"20251101000000": [free, paid]})
    assert book.get("x/m-2025", date(2025, 11, 1)) == {"prompt": "0.000001"}


def test_price_book_ignores_batch_variant_for_paid_slug():
    paid = {"id": "x/m", "canonical_slug": "x/m-2025", "pricing": {"prompt": "0.000002"}}
    batch = {"id": "x/m:batch", "canonical_slug": "x/m-2025", "pricing": {"prompt": "0.000001"}}
    book = estimates.PriceBook({"20251101000000": [batch, paid]})
    assert book.get("x/m-2025", date(2025, 11, 1)) == {"prompt": "0.000002"}
    assert book.get("x/m:batch", date(2025, 11, 1)) == {"prompt": "0.000001"}


def test_model_rows_price_model_tokens_at_lab_rate():
    labs = [
        {"week": "2026-01-05", "lab": "anthropic", "tokens": 100, "spend_usd": 200.0},
        {"week": "2026-01-05", "lab": "other", "tokens": 10, "spend_usd": 1.0},
    ]
    wm = {
        "weeks": ["2026-01-05", "2026-01-12"],
        "series": {
            "anthropic/a": [10, 5],
            "anthropic/a:batch": [5, 0],
            "x-ai/f:free": [7, 0],
            "minimax/m": [20, 0],
            "Others": [99, 99],
        },
        "labs": {"anthropic/a": "anthropic", "minimax/m": "minimax"},
    }
    assert estimates.model_rows(labs, wm) == [
        {"week": "2026-01-05", "permaslug": "anthropic/a", "tokens": 15, "spend_usd": 30.0},
        {"week": "2026-01-05", "permaslug": "minimax/m", "tokens": 20, "spend_usd": 2.0},
    ]


def test_model_monthly_joins_bases_and_nulls_uncovered_months():
    archived = [
        {"week": w, "permaslug": "openai/o", "spend_usd": 70_000.0}
        for w in ("2024-12-30", "2025-01-06", "2025-01-13", "2025-01-20", "2025-01-27")
    ]
    est = [{"week": "2025-02-24", "permaslug": "anthropic/a", "spend_usd": 7.0}] + [
        {"week": w, "permaslug": "anthropic/a", "spend_usd": 70.0}
        for w in ("2025-03-03", "2025-03-10", "2025-03-17", "2025-03-24")
    ]
    live = [
        {"date": f"2025-03-{d:02}", "permaslug": "google/g", "spend_usd": 1.0}
        for d in range(31, 32)
    ] + [
        {"date": f"2025-04-{d:02}", "permaslug": "google/g", "spend_usd": 2.0} for d in range(1, 31)
    ]
    out = compute.model_monthly(archived, est, live, {}, top=1)
    assert out["months"] == ["2025-01", "2025-02", "2025-03", "2025-04"]
    assert out["basis"] == ["reported", None, "estimated+site", "site"]
    by = {m["id"]: m["spend"] for m in out["models"]}
    assert by["openai/o"][:2] == [310_000, None]
    assert by["anthropic/a"] == [None, None, 282, None]
    assert by["google/g"] == [None, None, 1, 60]


def test_model_monthly_fills_one_missing_reported_week():
    archived = [
        {"week": w, "permaslug": "openai/o", "spend_usd": 70_000.0}
        for w in ("2024-12-30", "2025-01-06", "2025-01-20", "2025-01-27")
    ]
    out = compute.model_monthly(archived, [], [], {})
    assert out["basis"] == ["reported+interpolated"]
    assert out["models"][0]["spend"] == [310_000]


def _june(lab, usd, tokens=10):
    return [
        {"week": w, "lab": lab, "tokens": tokens, "spend_usd": usd, "basis": "priced tokens"}
        for w in ("2026-06-01", "2026-06-08", "2026-06-15", "2026-06-22")
    ]


def test_anchor_matches_closed_shares_and_keeps_their_total():
    shares = {"labs": ["anthropic", "x-ai"], "months": {"2026-06": [75, 25]}}
    out = estimates.anchor(_june("anthropic", 100.0) + _june("x-ai", 100.0), [], [], shares)
    assert {(r["lab"], r["spend_usd"]) for r in out} == {("anthropic", 150.0), ("x-ai", 50.0)}


def test_anchor_adds_a_missing_lab_without_tokens():
    shares = {"labs": ["anthropic", "x-ai"], "months": {"2026-06": [75, 25]}}
    rows = _june("anthropic", 100.0) + _june("other", 5.0, tokens=30)
    out = estimates.anchor(rows, [], [], shares)
    assert {(r["lab"], r["spend_usd"], r["tokens"]) for r in out} == {
        ("anthropic", 100.0, 10),
        ("other", 5.0, 30),
        ("x-ai", 33.33, 0),
    }
    assert len(out) == 12


def test_anchor_skips_months_with_few_estimated_days():
    shares = {"labs": ["anthropic", "x-ai"], "months": {"2026-06": [75, 25]}}
    rows = _june("anthropic", 100.0)[:1] + _june("x-ai", 100.0)[:1]
    assert estimates.anchor(rows, [], [], shares) == rows


def test_anchor_leaves_weeks_alone_when_site_days_start_midweek():
    shares = {"labs": ["anthropic", "x-ai"], "months": {}}
    rows = _june("anthropic", 70.0)[-1:]
    site = [{"date": "2026-06-25", "lab": "anthropic", "spend_usd": 1.0}]
    assert estimates.anchor(rows, [], site, shares) == rows


def test_anchor_counts_two_estimated_weeks_as_fourteen_days():
    shares = {"labs": ["anthropic", "x-ai"], "months": {"2026-06": [75, 25]}}
    rows = _june("anthropic", 100.0)[:2] + _june("x-ai", 100.0)[:2]
    out = estimates.anchor(rows, [], [], shares)
    assert {(r["lab"], r["spend_usd"]) for r in out} == {("anthropic", 150.0), ("x-ai", 50.0)}
