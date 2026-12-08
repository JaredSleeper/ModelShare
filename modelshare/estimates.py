"""Estimated weekly spend by lab for weeks with no reported dollars.

OpenRouter's rankings page stopped carrying dollar spend after mid-Aug 2025, and
this site's own daily data starts in Sep 2026. For those weeks (and the odd
archive week with no copy) spend is estimated as lab tokens x lab $/token:
- Lab tokens: OpenRouter's weekly token chart by maker, from archived copies of
  the rankings page and from the live feed (last 53 weeks).
- Lab $/token: reported spend / tokens in archived weeks; list-priced tokens of
  every model in the page's 7-day leaderboard (Aug 2025 to May 2026), scaled by
  each lab's reported / list-price ratio from mid-2025 copies that carry both;
  and this site's own estimates once full weeks are saved. Weeks between those anchors
  get a straight-line blend of the two nearest.
- Each estimated month is then rescaled so Anthropic, OpenAI, Google and xAI split it
  as in OpenRouter's published closed-model spend shares (closed_shares.json).
The result is committed as archive_estimates.json.gz.

    python -m modelshare.estimates PAGES_DIR PRICES_DIR LIVE_PAYLOAD_JSON
    python -m modelshare.estimates anchor LIVE_PAYLOAD_JSON   # re-anchor only
"""

from __future__ import annotations

import gzip
import json
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from modelshare import archive, compute

FIRST_WEEK = "2024-09-30"
MIN_PRICED = 0.5
MIN_CALIBRATION_USD = 100_000
SHARES_FILE = Path(__file__).with_name("closed_shares.json")
MIN_ANCHOR_DAYS = 14


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _taken(ts: str) -> date:
    return date(int(ts[:4]), int(ts[4:6]), int(ts[6:8]))


def _charts(obj):
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict) and "ys" in obj[0] and "x" in obj[0]:
            yield obj
            return
        for x in obj:
            yield from _charts(x)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _charts(v)


def _token_tables(obj):
    if isinstance(obj, list):
        first = obj[0] if obj and isinstance(obj[0], dict) else {}
        if "total_prompt_tokens" in first and "date" in first:
            yield obj
            return
        for x in obj:
            yield from _token_tables(x)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _token_tables(v)


def lab_chart(html: str, taken: date) -> dict[str, dict[str, int]]:
    """{monday: {lab: tokens}} from the page's weekly tokens-by-maker chart."""
    out: dict[str, dict[str, int]] = {}
    for obj in archive.rsc_objects(html):
        for chart in _charts(obj):
            keys = chart[-1]["ys"]
            if any("/" in k for k in keys) or not {"anthropic", "openai", "google"} & set(keys):
                continue
            for p in chart:
                # Maker chart weeks are labelled by the Sunday before the Monday.
                start = _monday(date.fromisoformat(p["x"][:10]) + timedelta(days=1))
                if taken < start + timedelta(days=7):
                    continue
                labs: dict[str, int] = defaultdict(int)
                for k, v in p["ys"].items():
                    lab = "other" if k.lower() == "others" else compute.lab_of(k.lower())
                    labs[lab] += int(v or 0)
                out[start.isoformat()] = dict(labs)
    return out


def leaderboard(html: str) -> list[dict]:
    """Full 7-day token leaderboard (no dollars), largest table on the page."""
    best: list[dict] = []
    for obj in archive.rsc_objects(html):
        for t in _token_tables(obj):
            if any(r.get("volume") is not None or r.get("sample_rate") is not None for r in t):
                continue
            if len(t) > len(best):
                best = t
    return best


class PriceBook:
    """OpenRouter list prices from archived copies of /api/v1/models."""

    def __init__(self, catalogs: dict[str, list[dict]]):
        self.by_slug: dict[str, list[tuple[date, dict]]] = defaultdict(list)
        for ts in sorted(catalogs):
            base = {m.get("canonical_slug") for m in catalogs[ts] if ":" not in m.get("id", "")}
            for m in catalogs[ts]:
                # Variants (":free", ":batch") share the base model's canonical slug.
                keys = {m.get("id")}
                variant = ":" in m.get("id", "")
                if not m.get("id", "").endswith(":free") and (
                    not variant or m.get("canonical_slug") not in base
                ):
                    keys.add(m.get("canonical_slug"))
                for k in keys - {None}:
                    self.by_slug[k].append((_taken(ts), m.get("pricing") or {}))

    def get(self, slug: str, when: date) -> dict | None:
        hits = self.by_slug.get(slug)
        if not hits:
            return None
        return min(hits, key=lambda h: abs((h[0] - when).days))[1]


def priced_rates(rows: list[dict], prices: PriceBook, when: date) -> dict[str, float]:
    """$/token by lab from one leaderboard, for labs whose tokens are mostly priced."""
    cost: dict[str, float] = defaultdict(float)
    priced: dict[str, int] = defaultdict(int)
    total: dict[str, int] = defaultdict(int)
    for r in rows:
        name = r.get("model_permaslug") or r.get("model") or ""
        slug, variant = archive._split(name, r.get("variant"))
        lab = compute.lab_of(compute.author_of(slug))
        t = int(r.get("total_prompt_tokens") or 0) + int(r.get("total_completion_tokens") or 0)
        total[lab] += t
        p = {"prompt": 0, "completion": 0} if variant == "free" else prices.get(slug, when)
        if p is None:
            continue
        priced[lab] += t
        cost[lab] += compute.list_cost(
            {
                "prompt": int(r.get("total_prompt_tokens") or 0),
                "completion": int(r.get("total_completion_tokens") or 0),
                "cached": int(r.get("total_native_tokens_cached") or 0),
            },
            p,
        )
    return {
        lab: cost[lab] / priced[lab]
        for lab in total
        if priced[lab] and priced[lab] >= MIN_PRICED * total[lab]
    }


def calibration(pages: dict[str, str], prices: PriceBook) -> dict[str, float]:
    """Reported spend / list-priced tokens by lab, from copies whose 7-day table
    has both (mid-2025). List prices overstate what OpenRouter reports, most of
    all for Anthropic, so priced estimates are scaled by this. Key "" is all labs."""
    rep: dict[str, float] = defaultdict(float)
    lst: dict[str, float] = defaultdict(float)
    for ts, html in pages.items():
        tables = [
            arr
            for obj in archive.rsc_objects(html)
            for path, arr in archive._arrays(obj)
            if path.endswith(".rankingData")
            and not any(r.get("sample_rate") is not None for r in arr)
        ]
        if not tables:
            continue
        for r in max(tables, key=len):
            name = r.get("model_permaslug") or r.get("model") or ""
            slug, variant = archive._split(name, r.get("variant"))
            p = (
                {"prompt": 0, "completion": 0}
                if variant == "free"
                else prices.get(slug, _taken(ts))
            )
            if p is None:
                continue
            row = {
                "prompt": int(r.get("total_prompt_tokens") or 0),
                "completion": int(r.get("total_completion_tokens") or 0),
                "cached": int(r.get("total_native_tokens_cached") or 0),
            }
            for lab in ("", compute.lab_of(compute.author_of(slug))):
                rep[lab] += float(r.get("volume") or 0)
                lst[lab] += compute.list_cost(row, p)
    out = {"": rep[""] / lst[""]} if lst[""] else {"": 1.0}
    for lab in rep:
        k = rep[lab] / lst[lab] if lst[lab] else 0
        if lab and rep[lab] >= MIN_CALIBRATION_USD and 0.2 <= k <= 5:
            out[lab] = k
    return out


def _blend(anchors: list[tuple[date, float]], when: date) -> float:
    before = [a for a in anchors if a[0] <= when]
    after = [a for a in anchors if a[0] >= when]
    if not before:
        return after[0][1]
    if not after:
        return before[-1][1]
    (d0, r0), (d1, r1) = before[-1], after[0]
    if d0 == d1:
        return r0
    f = (when - d0).days / (d1 - d0).days
    return r0 + f * (r1 - r0)


def build(
    reported: list[dict],
    charts: dict[str, dict[str, int]],
    boards: dict[str, list[dict]],
    prices: PriceBook,
    site: dict,
    last_week: str,
    scale: dict[str, float] | None = None,
) -> list[dict]:
    """Rows {week, lab, tokens, spend_usd, basis} for weeks without reported spend,
    from FIRST_WEEK up to and including `last_week`."""
    anchors: dict[str, dict[str, float]] = defaultdict(dict)
    rep_usd: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    rep_tok: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in reported:
        lab = compute.lab_of(compute.author_of(r["permaslug"]))
        rep_usd[r["week"]][lab] += float(r["spend_usd"] or 0)
        rep_tok[r["week"]][lab] += int(r["prompt"]) + int(r["completion"])
    # Rates use the chart's token counts where there is one, so they match the
    # tokens they are applied to (row-level counts can include cached input).
    for wk in rep_usd:
        for lab, t in (charts.get(wk) or rep_tok[wk]).items():
            if t and lab in rep_usd[wk]:
                anchors[lab][wk] = rep_usd[wk][lab] / t

    priced_weeks = set()
    for ts, rows in boards.items():
        taken = _taken(ts)
        wk = _monday(taken - timedelta(days=4)).isoformat()
        for lab, rate in priced_rates(rows, prices, taken).items():
            anchors[lab][wk] = rate * (scale or {}).get(lab, (scale or {}).get("", 1.0))
        priced_weeks.add(wk)

    for i, wk in enumerate(site.get("weeks") or []):
        if (site.get("source") or [None] * (i + 1))[i] != "live":
            continue
        for lab, s in site["labs"].items():
            t, usd = (charts.get(wk) or {}).get(lab, s["tokens"][i]), s["spend"][i]
            if t and usd is not None:
                anchors[lab][wk] = usd / t

    series = {
        lab: sorted((date.fromisoformat(w), r) for w, r in a.items()) for lab, a in anchors.items()
    }
    everyone = sorted((d, r) for a in series.values() for d, r in a)
    out = []
    for wk in sorted(charts):
        if wk < FIRST_WEEK or wk > last_week or wk in rep_usd:
            continue
        when = date.fromisoformat(wk)
        basis = "priced tokens" if wk in priced_weeks else "interpolated price"
        for lab, t in sorted(charts[wk].items()):
            if not t:
                continue
            rate = _blend(series.get(lab) or everyone, when)
            usd = round(t * rate, 2)
            out.append({"week": wk, "lab": lab, "tokens": t, "spend_usd": usd, "basis": basis})
    return out


def model_rows(lab_rows: list[dict], weekly_models: dict) -> list[dict]:
    """Rows {week, permaslug, tokens, spend_usd} for estimated weeks: each model's tokens
    from OpenRouter's weekly model chart times its lab's estimated $/token that week.
    Free variants are left out, as are models outside the chart's top list."""
    rate = {(r["week"], r["lab"]): r["spend_usd"] / r["tokens"] for r in lab_rows if r["tokens"]}
    labs = weekly_models.get("labs") or {}
    tokens: dict[tuple[str, str], int] = defaultdict(int)
    for i, wk in enumerate(weekly_models.get("weeks") or []):
        for key, series in (weekly_models.get("series") or {}).items():
            if key == "Others" or key.endswith(":free") or not series[i]:
                continue
            tokens[(wk[:10], key.split(":")[0])] += int(series[i])
    out = []
    for (wk, slug), t in sorted(tokens.items()):
        lab = labs.get(slug) or compute.lab_of(compute.author_of(slug))
        r = rate.get((wk, lab), rate.get((wk, "other")))
        if r is not None:
            out.append({"week": wk, "permaslug": slug, "tokens": t, "spend_usd": round(t * r, 2)})
    return out


def site_days(live: dict) -> list[dict]:
    """The live payload's daily spend by lab as rows {date, lab, spend_usd}."""
    return [
        {"date": d, "lab": lab["id"], "spend_usd": v}
        for lab in live.get("labs") or []
        for d, v in zip(live.get("dates") or [], lab["spend"], strict=True)
        if v is not None
    ]


def anchor(
    rows: list[dict], reported: list[dict], site: list[dict], shares: dict, rounds: int = 40
) -> list[dict]:
    """Rescale estimated weeks so each month's spend split between the labs in
    OpenRouter's closed-model share chart matches that chart. Months with fewer than
    MIN_ANCHOR_DAYS estimated days are left alone. Each month keeps the total of the
    labs that have estimated rows; a lab with none that month (its tokens sit in
    "other") gets new rows, and "other" gives up as much of that spend as it has,
    with tokens at its own rate."""
    labs, target = shares["labs"], shares["months"]
    first_site = min((r["date"] for r in site), default="9999")
    fixed: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in reported:
        start = date.fromisoformat(r["week"])
        lab = compute.lab_of(compute.author_of(r["permaslug"]))
        for k in range(7):
            d = (start + timedelta(days=k)).isoformat()
            fixed[d[:7]][lab] += float(r["spend_usd"] or 0) / 7
    for r in site:
        fixed[r["date"][:7]][r["lab"]] += float(r["spend_usd"] or 0)

    def months_of(week: str) -> dict[str, float]:
        start = date.fromisoformat(week)
        out: dict[str, float] = defaultdict(float)
        for k in range(7):
            d = (start + timedelta(days=k)).isoformat()
            if d < first_site:
                out[d[:7]] += 1 / 7
        return out

    rows = [dict(r) for r in rows]
    days: dict[str, float] = defaultdict(float)
    for r in rows:
        if r["lab"] == labs[0]:
            for m, f in months_of(r["week"]).items():
                days[m] += round(7 * f)
    anchored = {m for m in target if days[m] >= MIN_ANCHOR_DAYS}

    def est() -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for r in rows:
            for m, f in months_of(r["week"]).items():
                out[m][r["lab"]] += r["spend_usd"] * f
        return out

    before = est()
    added: set[tuple[str, str]] = set()
    total: dict[str, float] = {}
    for m in anchored:
        weeks = {r["week"] for r in rows if m in months_of(r["week"])}
        missing = [lab for lab in labs if not before[m][lab] and target[m][labs.index(lab)]]
        for wk in sorted(weeks):
            for lab in missing:
                rows.append({"week": wk, "lab": lab, "tokens": 0, "spend_usd": 1.0, "basis": ""})
                added.add((wk, lab))
        kept = sum(before[m][lab] + fixed[m][lab] for lab in labs if lab not in missing)
        gone = sum(target[m][labs.index(lab)] for lab in missing) / sum(target[m])
        total[m] = kept / (1 - gone)

    for _ in range(rounds):
        now = est()
        factor = {
            (m, lab): max(total[m] * target[m][i] / sum(target[m]) - fixed[m][lab], 0.0)
            / now[m][lab]
            for m in anchored
            for i, lab in enumerate(labs)
            if now[m][lab]
        }
        for r in rows:
            if r["lab"] in labs:
                share = months_of(r["week"])
                r["spend_usd"] *= (
                    1
                    - sum(share.values())
                    + sum(f * factor.get((m, r["lab"]), 1.0) for m, f in share.items())
                )

    other = {r["week"]: r for r in rows if r["lab"] == "other"}
    for r in rows:
        if (r["week"], r["lab"]) in added:
            o = other.get(r["week"])
            r["basis"] = o["basis"] if o else "interpolated price"
            if o and o["spend_usd"]:
                usd = min(r["spend_usd"], o["spend_usd"])
                r["tokens"] = round(o["tokens"] * usd / o["spend_usd"])
                o["tokens"] -= r["tokens"]
                o["spend_usd"] -= usd
    for r in rows:
        r["spend_usd"] = round(r["spend_usd"], 2)
    return sorted((r for r in rows if r["tokens"]), key=lambda r: (r["week"], r["lab"]))


def main_anchor(live_payload: str) -> None:
    """Re-anchor the committed estimates to the closed-model share chart."""
    live = json.loads(Path(live_payload).read_text())
    shares = json.loads(SHARES_FILE.read_text())
    rows = anchor(archive.load(archive.ESTIMATE_FILE), archive.load(), site_days(live), shares)
    body = json.dumps(rows, separators=(",", ":")).encode()
    archive.ESTIMATE_FILE.write_bytes(gzip.compress(body, mtime=0))
    print(f"{len(rows)} rows")


def main_models(live_payload: str) -> None:
    """Write per-model estimates for the estimated weeks the live model chart covers."""
    live = json.loads(Path(live_payload).read_text())
    wm = live["weekly_models"]
    # The newest chart week is still in progress.
    wm = {**wm, "weeks": wm["weeks"][:-1]}
    rows = model_rows(archive.load(archive.ESTIMATE_FILE), wm)
    body = json.dumps(rows, separators=(",", ":")).encode()
    archive.MODEL_ESTIMATE_FILE.write_bytes(gzip.compress(body, mtime=0))
    weeks = sorted({r["week"] for r in rows})
    print(f"{len(rows)} model rows, {len(weeks)} weeks", weeks[:1], weeks[-1:])


def main(pages_dir: str, prices_dir: str, live_payload: str) -> None:
    charts: dict[str, dict[str, int]] = {}
    boards: dict[str, list[dict]] = {}
    overlap: dict[str, str] = {}
    for f in sorted(Path(pages_dir).glob("*.txt")):
        if not f.stem.isdigit() or f.stem < "20250601":
            continue
        html = f.read_text()
        if f.stem < "20250818":
            overlap[f.stem] = html
            continue
        charts.update(lab_chart(html, _taken(f.stem)))
        board = leaderboard(html)
        if len(board) >= 100:
            boards[f.stem] = board
    live = json.loads(Path(live_payload).read_text())
    wl = live["weekly_labs"]
    # The live feed is the full maker list; it wins over archived copies.
    for i, wk in enumerate(wl["weeks"][:-1]):
        charts[wk[:10]] = {lab: s[i] for lab, s in wl["series"].items() if s[i]}
    catalogs = {f.stem: json.loads(f.read_text())["data"] for f in Path(prices_dir).glob("*.json")}
    site = live["history"]
    first_live = min(
        (w for w, s in zip(site["weeks"], site["source"], strict=True) if s == "live"),
        default="9999",
    )
    last_week = (date.fromisoformat(first_live) - timedelta(days=7)).isoformat()
    prices = PriceBook(catalogs)
    scale = calibration(overlap, prices)
    print("reported / list price:", {k or "all": round(v, 2) for k, v in scale.items()})
    rows = build(archive.load(), charts, boards, prices, site, last_week, scale)
    rows = anchor(rows, archive.load(), site_days(live), json.loads(SHARES_FILE.read_text()))
    body = json.dumps(rows, separators=(",", ":")).encode()
    archive.ESTIMATE_FILE.write_bytes(gzip.compress(body, mtime=0))
    weeks = sorted({r["week"] for r in rows})
    print(
        f"{len(boards)} leaderboards, {len(rows)} rows, {len(weeks)} weeks", weeks[:1], weeks[-1:]
    )


if __name__ == "__main__":
    if sys.argv[1] == "models":
        main_models(sys.argv[2])
    elif sys.argv[1] == "anchor":
        main_anchor(sys.argv[2])
    else:
        main(*sys.argv[1:4])
