"""Turn a fetched bundle plus stored daily rows into the dashboard payload.

Spend method: each model's daily list-price cost (uncached input, cached input
and output tokens at OpenRouter's catalog prices, leaving out bring-your-own-key
tokens, which OpenRouter's spend rankings don't count) is scaled so the model's
30-day total matches OpenRouter's reported 30-day spend share. Days with a saved
OpenRouter one-day ranking are then split between models by those shares.
Shares are OpenRouter's; absolute dollars are list-price estimates.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from functools import cache

from modelshare import archive

LABS = {
    "anthropic": ("Anthropic", "#d97757"),
    "openai": ("OpenAI", "#10a37f"),
    "google": ("Google", "#4285f4"),
    "x-ai": ("xAI", "#2b2b2b"),
    "deepseek": ("DeepSeek", "#1f3a93"),
    "qwen": ("Alibaba Qwen", "#7c4dff"),
    "moonshotai": ("Moonshot", "#00a3c4"),
    "z-ai": ("Z.ai", "#e0457b"),
    "minimax": ("MiniMax", "#f2a33a"),
    "meta": ("Meta", "#8e6c8a"),
    "mistralai": ("Mistral", "#fa520f"),
    "xiaomi": ("Xiaomi", "#c9a227"),
    "tencent": ("Tencent", "#5f9ea0"),
    "nvidia": ("Nvidia", "#76b900"),
}
LAB_ALIASES = {
    "meta-llama": "meta",
    "alibaba": "qwen",
    "deepseek-ai": "deepseek",
    "text-embedding-3-large": "openai",
    "text-embedding-3-small": "openai",
}
OTHER = ("other", "Other", "#b8bcc4")
OTHER_PALETTE = ["#8d99ae", "#a5a58d", "#b5838d", "#6d6875", "#9a8c98", "#84a59d"]


def author_of(permaslug: str) -> str:
    if not permaslug:
        return ""
    head = permaslug.split("/", 1)[0].lower() if "/" in permaslug else permaslug.lower()
    return head


def lab_of(author: str) -> str:
    a = LAB_ALIASES.get(author, author)
    return a if a in LABS else "other"


def _f(x) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def _d(s: str) -> str:
    return (s or "")[:10]


def _prices(bundle: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    # Variants such as ":batch" share the base model's canonical slug and price.
    for m in sorted(bundle.get("models") or [], key=lambda m: ":" in m["id"]):
        if m["id"].endswith(":free"):
            continue
        out.setdefault(m.get("canonical_slug") or m["id"], m.get("pricing") or {})
    for c in bundle.get("catalog") or []:
        if c.get("pricing") and c.get("permaslug") and c["permaslug"] not in out:
            out[c["permaslug"]] = c["pricing"]
    return out


# Realtime voice and transcription models are listed at a price per second or minute
# of audio; no per-token price comes near $1,000 per million.
MAX_TOKEN_PRICE = 1e-3


def list_cost(row: dict, price: dict) -> float:
    """List-price cost of the tokens OpenRouter bills; bring-your-own-key tokens are
    left out, with cached input assumed to split in proportion. Models not priced per
    token cost nothing here and get their spend from their official share alone."""
    pp, cp = _f(price.get("prompt")), _f(price.get("completion"))
    if max(pp, cp) > MAX_TOKEN_PRICE:
        return 0.0
    cr = _f(price.get("input_cache_read")) if price.get("input_cache_read") else pp
    prompt = int(row.get("prompt") or 0)
    cached = min(int(row.get("cached") or 0), prompt)
    completion = int(row.get("completion") or 0)
    byok_p = min(int(row.get("byok_prompt") or 0), prompt)
    byok_c = min(int(row.get("byok_completion") or 0), completion)
    paid = (prompt - byok_p) / prompt if prompt else 0.0
    return ((prompt - cached) * pp + cached * cr) * paid + (completion - byok_c) * cp


def day_anchor(bundle: dict) -> tuple[str, dict[str, float]] | None:
    """OpenRouter's spend share by model for one whole UTC day, if the bundle's
    one-day ranking covers exactly one.

    The ranking is either a single daily bucket (every row dated the same
    midnight, at least a day before the fetch) or the last 24 hourly buckets,
    where each row is dated by the model's latest active hour, so the newest
    row date is the window's last hour. Only a window ending at 23:00 is a day.
    """
    rows = [r for r in bundle["spend"].get("day") or [] if r.get("date")]
    fetched = bundle.get("fetched_at")
    if not rows or not fetched:
        return None
    stamps = {r["date"][:19].replace("T", " ") for r in rows}
    last = max(stamps)
    fetched_at = datetime.fromisoformat(fetched)
    end = datetime.fromisoformat(last).replace(tzinfo=fetched_at.tzinfo or UTC)
    daily_bucket = len(stamps) == 1 and end.hour == 0 and fetched_at - end >= timedelta(days=1)
    if not daily_bucket and not (end.hour == 23 and end < fetched_at):
        return None
    share, _ = _official(rows)
    return end.date().isoformat(), dict(share)


def anchor_days(rows: list[dict], anchors: dict[str, dict[str, float]]) -> list[str]:
    """Split each anchored day's estimated total between models by OpenRouter's
    reported shares for that day. Returns the days changed."""
    by_day: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[r["date"]].append(r)
    done = []
    for day, share in anchors.items():
        day_rows = by_day.get(day)
        covered = sum(v for v in share.values() if v > 0)
        if not day_rows or covered <= 0:
            continue
        total = sum(r["spend_usd"] or 0.0 for r in day_rows)
        tok: dict[str, int] = defaultdict(int)
        for r in day_rows:
            tok[r["permaslug"]] += int(r["prompt"]) + int(r["completion"]) or 1
        for r in day_rows:
            s = r["permaslug"]
            t = int(r["prompt"]) + int(r["completion"]) or 1
            r["spend_usd"] = total * share.get(s, 0.0) / covered * t / tok[s]
        done.append(day)
    return sorted(done)


def _official(rows: list[dict]) -> tuple[dict[str, float], dict[str, int]]:
    share: dict[str, float] = defaultdict(float)
    tokens: dict[str, int] = defaultdict(int)
    for r in rows or []:
        s = r.get("model_permaslug")
        if not s:
            continue
        share[s] += _f(r.get("rankingMetricValue"))
        tokens[s] += int(r.get("total_prompt_tokens") or 0) + int(
            r.get("total_completion_tokens") or 0
        )
    return share, tokens


def _window(rows: list[dict]) -> tuple[str, str]:
    ds = sorted({_d(r.get("date")) for r in rows or [] if r.get("date")})
    return (ds[0], ds[-1]) if ds else ("", "")


def daily_rows(bundle: dict) -> list[dict]:
    """Calibrated per-model daily rows for the complete days in the activity window."""
    prices = _prices(bundle)
    today = _d(bundle.get("fetched_at"))
    m_share, _ = _official(bundle["spend"]["month"])
    m_start, m_end = _window(bundle["spend"]["month"])

    rows: list[dict] = []
    for slug, act in (bundle.get("activity") or {}).items():
        if not act:
            continue
        price = prices.get(slug) or {}
        author = author_of(slug)
        for a in act:
            d = _d(a.get("date"))
            if not d or d >= today:
                continue
            r = {
                "date": d,
                "permaslug": slug,
                "variant": a.get("variant") or "standard",
                "author": author,
                "prompt": int(a.get("total_prompt_tokens") or 0),
                "completion": int(a.get("total_completion_tokens") or 0),
                "cached": int(a.get("total_native_tokens_cached") or 0),
                "reasoning": int(a.get("total_native_tokens_reasoning") or 0),
                "byok_prompt": int(a.get("total_byok_prompt_tokens") or 0),
                "byok_completion": int(a.get("total_byok_completion_tokens") or 0),
                "requests": int(a.get("count") or 0),
            }
            r["est_usd"] = list_cost(r, price)
            r["spend_usd"] = r["est_usd"]
            rows.append(r)

    in_win = [r for r in rows if m_start <= r["date"] <= m_end]
    total_est = sum(r["est_usd"] for r in in_win)
    by_model_est: dict[str, float] = defaultdict(float)
    by_model_tok: dict[str, int] = defaultdict(int)
    for r in in_win:
        by_model_est[r["permaslug"]] += r["est_usd"]
        by_model_tok[r["permaslug"]] += r["prompt"] + r["completion"]
    if total_est <= 0:
        return rows

    for r in rows:
        s = r["permaslug"]
        target = m_share.get(s, 0.0) * total_est
        if by_model_est[s] > 0:
            r["spend_usd"] = r["est_usd"] * target / by_model_est[s]
        elif by_model_tok[s] > 0:
            r["spend_usd"] = target * (r["prompt"] + r["completion"]) / by_model_tok[s]
        else:
            r["spend_usd"] = 0.0
    return rows


def _iso(d) -> str:
    return d.isoformat() if isinstance(d, (date, datetime)) else _d(str(d))


def build(
    bundle: dict, stored_daily: list[dict], anchors: dict[str, dict[str, float]] | None = None
) -> tuple[dict, list[dict]]:
    fresh = daily_rows(bundle)
    merged: dict[tuple, dict] = {}
    for row in stored_daily or []:
        r = dict(row, date=_iso(row["date"]))
        merged[(r["date"], r["permaslug"], r["variant"])] = r
    # Re-price stored rows with current list prices; scaling each day by its change
    # in total keeps that day's official shares.
    prices = _prices(bundle)
    old_day: dict[str, float] = defaultdict(float)
    new_day: dict[str, float] = defaultdict(float)
    repriced = {}
    for k, r in merged.items():
        price = prices.get(r["permaslug"])
        old = r.get("est_usd") or 0.0
        repriced[k] = list_cost(r, price) if price else old
        old_day[r["date"]] += old
        new_day[r["date"]] += repriced[k]
    changed = []
    for k, new in repriced.items():
        r = merged[k]
        f = new_day[r["date"]] / old_day[r["date"]] if old_day[r["date"]] > 0 else 1.0
        if abs(f - 1) > 1e-9 or abs(new - (r.get("est_usd") or 0.0)) > 1e-9 * max(new, 1.0):
            r["est_usd"] = new
            r["spend_usd"] = (r.get("spend_usd") or 0.0) * f
            changed.append(r)
    for r in fresh:
        merged[(r["date"], r["permaslug"], r["variant"])] = r
    fresh_keys = {(r["date"], r["permaslug"], r["variant"]) for r in fresh}
    rows = list(merged.values())
    anchors = dict(anchors or {})
    if a := day_anchor(bundle):
        anchors[a[0]] = a[1]
    before = {k: r["spend_usd"] for k, r in merged.items()}
    anchored = anchor_days(rows, anchors)
    out = {(r["date"], r["permaslug"], r["variant"]): r for r in fresh}
    for r in changed:
        out.setdefault((r["date"], r["permaslug"], r["variant"]), r)
    for k, r in merged.items():
        if k not in fresh_keys and abs(r["spend_usd"] - before[k]) > 1e-9 * max(before[k], 1.0):
            out.setdefault(k, r)
    data = payload(bundle, rows)
    data["anchored_days"] = anchored
    return data, list(out.values())


def _catalog(bundle: dict) -> dict[str, dict]:
    # Variants such as "(batch)" share the base model's permaslug; keep the base entry.
    variants = {m.get("name") for m in bundle.get("models") or [] if ":" in m["id"]}

    def is_variant(c: dict) -> bool:
        name = c.get("name") or ""
        return name in variants or name.endswith(("(batch)", "(free)"))

    out: dict[str, dict] = {}
    for c in sorted(bundle.get("catalog") or [], key=is_variant):
        if c.get("permaslug"):
            out.setdefault(c["permaslug"], c)
    return out


def _model_name(slug: str, cat: dict) -> str:
    c = cat.get(slug)
    if c and (c.get("short_name") or c.get("name")):
        return c.get("short_name") or c["name"]
    return slug.split("/", 1)[-1]


def payload(bundle: dict, rows: list[dict]) -> dict:
    cat = _catalog(bundle)
    prices = _prices(bundle)
    dates = sorted({r["date"] for r in rows})
    di = {d: i for i, d in enumerate(dates)}
    n = len(dates)

    lab_spend = defaultdict(lambda: [0.0] * n)
    lab_tok = defaultdict(lambda: [0] * n)
    model_spend = defaultdict(lambda: [0.0] * n)
    model_tok = defaultdict(lambda: [0] * n)
    for r in rows:
        i = di[r["date"]]
        lab = lab_of(r["author"] or author_of(r["permaslug"]))
        t = int(r["prompt"]) + int(r["completion"])
        lab_spend[lab][i] += r["spend_usd"] or 0.0
        lab_tok[lab][i] += t
        model_spend[r["permaslug"]][i] += r["spend_usd"] or 0.0
        model_tok[r["permaslug"]][i] += t

    off = {v: _official(bundle["spend"][v]) for v in ("day", "week", "month")}
    windows = {v: _window(bundle["spend"][v]) for v in ("day", "week", "month")}

    def lab_totals(share: dict[str, float]) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for s, v in share.items():
            out[lab_of(author_of(s))] += v
        return out

    lab_off = {v: lab_totals(off[v][0]) for v in off}
    lab_off_tok = {}
    for v in off:
        t: dict[str, float] = defaultdict(float)
        for s, x in off[v][1].items():
            t[lab_of(author_of(s))] += x
        tot = sum(t.values()) or 1
        lab_off_tok[v] = {k: x / tot for k, x in t.items()}

    def last(arr, k):
        return sum(arr[-k:]) if n else 0

    def prev(arr, k):
        return sum(arr[-2 * k : -k]) if n >= 2 * k else None

    tot_spend = [sum(lab_spend[lab][i] for lab in lab_spend) for i in range(n)]
    tot_s7, tot_p7 = last(tot_spend, 7), prev(tot_spend, 7)

    lab_ids = sorted(lab_spend, key=lambda k: -lab_off["month"].get(k, 0))
    lab_ids = [k for k in lab_ids if k != "other"] + (["other"] if "other" in lab_spend else [])
    for k in lab_off["month"]:
        if k not in lab_ids:
            lab_ids.append(k)

    models = []
    for s in set(model_spend) | set(off["month"][0]):
        sp = model_spend.get(s) or [0.0] * n
        tk = model_tok.get(s) or [0] * n
        c = cat.get(s) or {}
        p = prices.get(s) or {}
        tok30 = off["month"][1].get(s, 0)
        models.append(
            {
                "id": s,
                "name": _model_name(s, cat),
                "lab": lab_of(author_of(s)),
                "author": author_of(s),
                "created": _d(c.get("created_at")),
                "share_day": off["day"][0].get(s, 0.0),
                "share_week": off["week"][0].get(s, 0.0),
                "share_month": off["month"][0].get(s, 0.0),
                "tokens_month": tok30,
                "price_in": _f(p.get("prompt")) * 1e6,
                "price_out": _f(p.get("completion")) * 1e6,
                "spend": [round(x, 2) for x in sp],
                "tokens": tk,
            }
        )
    models.sort(key=lambda m: -m["share_month"])
    keep = [m for i, m in enumerate(models) if i < 300 or m["tokens_month"] > 0 and i < 400]

    labs = []
    pal = iter(OTHER_PALETTE)
    for k in lab_ids:
        name, color = LABS.get(k, OTHER[1:]) if k != "other" else OTHER[1:]
        sp, tk = lab_spend.get(k, [0.0] * n), lab_tok.get(k, [0] * n)
        s7, p7 = last(sp, 7), prev(sp, 7)
        top = next((m for m in models if m["lab"] == k), None)
        labs.append(
            {
                "id": k,
                "name": name,
                "color": color or next(pal, "#999"),
                "share_day": lab_off["day"].get(k, 0.0),
                "share_week": lab_off["week"].get(k, 0.0),
                "share_month": lab_off["month"].get(k, 0.0),
                "token_share_month": lab_off_tok["month"].get(k, 0.0),
                "token_share_week": lab_off_tok["week"].get(k, 0.0),
                "share_7d": s7 / tot_s7 if tot_s7 else 0,
                "share_prev_7d": (p7 / tot_p7) if (p7 is not None and tot_p7) else None,
                "spend_30d": sum(sp[-30:]),
                "tokens_30d": sum(tk[-30:]),
                "top_model": top["id"] if top else None,
                "n_models": sum(1 for m in models if m["lab"] == k and m["share_month"] > 0),
                "spend": [round(x, 2) for x in sp],
                "tokens": tk,
            }
        )

    feeds = bundle.get("feeds") or {}
    return {
        "fetched_at": bundle.get("fetched_at"),
        "windows": windows,
        "dates": dates,
        "labs": labs,
        "models": keep,
        "weekly_labs": _weekly(feeds.get("author-market-share"), by_lab=True),
        "weekly_models": _weekly(feeds.get("model-rankings-chart"), by_lab=False, cat=cat),
        "open_closed": feeds.get("open-closed") or [],
        "tasks": _tasks(feeds.get("task-spend")),
        "apps": _apps(feeds.get("apps")),
        "history": history(_archive_rows(), rows, cat),
        "model_monthly": model_monthly(_archive_rows(), _model_estimate_rows(), rows, cat),
        "trailing_total": trailing_total(_archive_rows(), _estimate_rows(), rows),
        "lab_monthly": monthly(_archive_rows(), _estimate_rows(), rows, 12, to_date=True),
        "lab_meta": {k: {"name": v[0], "color": v[1]} for k, v in LABS.items()}
        | {"other": {"name": OTHER[1], "color": OTHER[2]}},
    }


def _weekly(feed, by_lab: bool, cat: dict | None = None) -> dict:
    data = (feed or {}).get("data") if isinstance(feed, dict) else feed
    data = data or []
    weeks = [w["x"] for w in data]
    series: dict[str, list[int]] = {}
    for i, w in enumerate(data):
        for k, v in w["ys"].items():
            if by_lab:
                key = "other" if k.lower() == "others" else lab_of(k.lower())
            else:
                key = "Others" if k == "Others" else k
            series.setdefault(key, [0] * len(data))
            series[key][i] += int(v or 0)
    out = {"weeks": weeks, "series": series}
    if not by_lab and cat is not None:
        out["names"] = {
            k: _model_name(k.split(":")[0], cat) + (" (free)" if k.endswith(":free") else "")
            for k in series
            if k != "Others"
        }
        out["labs"] = {k: lab_of(author_of(k)) for k in series if k != "Others"}
    return out


def _tasks(feed) -> dict:
    out = {}
    for metric in ("spend", "tokens"):
        f = (feed or {}).get(metric) or {}
        tasks = []
        for t in f.get("tasks") or []:
            shares: dict[str, float] = defaultdict(float)
            for m in t.get("models") or []:
                shares[lab_of(author_of(m["model"]))] += _f(m.get("share"))
            shares["other"] += max(0.0, 1 - sum(shares.values()))
            tasks.append(
                {
                    "tag": t["tag"],
                    "group": t.get("macroCategory"),
                    "share_of_total": _f(t.get("spendShareOfTotal") or t.get("shareOfTotal")),
                    "labs": dict(shares),
                    "top": [
                        {"model": m["model"], "share": m["share"], "delta_pp": m.get("deltaPp")}
                        for m in (t.get("models") or [])[:5]
                    ],
                }
            )
        out[metric] = {
            "window_days": f.get("windowDays"),
            "groups": f.get("macroCategories") or [],
            "tasks": tasks,
        }
    return out


def _apps(feed) -> list[dict]:
    rows = (feed or {}).get("month") or []
    out = []
    for r in rows[:25]:
        a = r.get("app") or {}
        out.append(
            {
                "title": a.get("title"),
                "url": a.get("origin_url") or a.get("main_url"),
                "categories": a.get("categories") or [],
                "tokens": int(r.get("total_tokens") or 0),
                "requests": int(r.get("total_requests") or 0),
            }
        )
    return out


@cache
def _archive_rows() -> tuple[dict, ...]:
    return tuple(archive.load())


def _monday(d: str) -> str:
    x = date.fromisoformat(d)
    return (x - timedelta(days=x.weekday())).isoformat()


def history(
    archived, live: list[dict], cat: dict, min_model_share: float = 0.01, min_week_usd: float = 1000
) -> dict:
    """Weekly spend and tokens by lab since 2023: archived OpenRouter numbers, then
    complete weeks of this site's own daily rows. Weeks with neither are null."""
    weeks: dict[str, dict] = {}
    for r in archived:
        w = weeks.setdefault(r["week"], {"source": r["source"], "rows": []})
        w["rows"].append(r)
    live_weeks: dict[str, list[dict]] = defaultdict(list)
    live_days: dict[str, set] = defaultdict(set)
    for r in live:
        wk = _monday(r["date"])
        live_weeks[wk].append(r)
        live_days[wk].add(r["date"])
    for wk, rows in live_weeks.items():
        if len(live_days[wk]) == 7 and wk not in weeks:
            weeks[wk] = {"source": "live", "rows": rows}
    # The first weeks of 2023 have a few dollars of spend; shares there are noise.
    for wk in sorted(weeks):
        if sum(float(r["spend_usd"] or 0) for r in weeks[wk]["rows"]) >= min_week_usd:
            break
        del weeks[wk]
    if not weeks:
        return {"weeks": [], "source": [], "labs": {}, "models": []}

    first, last = date.fromisoformat(min(weeks)), date.fromisoformat(max(weeks))
    grid = []
    while first <= last:
        grid.append(first.isoformat())
        first += timedelta(days=7)
    n = len(grid)
    gi = {w: i for i, w in enumerate(grid)}

    lab_spend: dict[str, list] = defaultdict(lambda: [None] * n)
    lab_tok: dict[str, list] = defaultdict(lambda: [None] * n)
    model_spend: dict[str, list] = defaultdict(lambda: [None] * n)
    totals = [0.0] * n
    for wk, w in weeks.items():
        i = gi[wk]
        for r in w["rows"]:
            lab = lab_of(author_of(r["permaslug"]))
            usd = float(r["spend_usd"] or 0)
            t = int(r["prompt"]) + int(r["completion"])
            lab_spend[lab][i] = (lab_spend[lab][i] or 0) + usd
            lab_tok[lab][i] = (lab_tok[lab][i] or 0) + t
            model_spend[r["permaslug"]][i] = (model_spend[r["permaslug"]][i] or 0) + usd
            totals[i] += usd

    for arrs in (lab_spend, lab_tok):
        for arr in arrs.values():
            for i, wk in enumerate(grid):
                if wk in weeks and arr[i] is None:
                    arr[i] = 0

    models = []
    for slug, arr in model_spend.items():
        peak = max(((v or 0) / totals[i] for i, v in enumerate(arr) if totals[i]), default=0)
        if peak < min_model_share:
            continue
        models.append(
            {
                "id": slug,
                "name": _model_name(slug, cat),
                "lab": lab_of(author_of(slug)),
                "spend": [
                    None if wk not in weeks else round(v or 0)
                    for wk, v in zip(grid, arr, strict=True)
                ],
            }
        )
    models.sort(key=lambda m: -sum(v or 0 for v in m["spend"]))

    def rnd(arr):
        return [None if v is None else round(v) for v in arr]

    return {
        "weeks": grid,
        "source": [weeks[w]["source"] if w in weeks else None for w in grid],
        "labs": {lab: {"spend": rnd(lab_spend[lab]), "tokens": lab_tok[lab]} for lab in lab_spend},
        "models": models,
    }


SPEND_BASIS = ("reported", "estimated", "site")


@cache
def _estimate_rows() -> tuple[dict, ...]:
    return tuple(archive.load(archive.ESTIMATE_FILE))


def _daily_lab_spend(archived, estimated, live: list[dict]):
    """Spend by lab for each day, with its basis. Weekly archived and estimated totals are
    spread evenly over their 7 days; the site's own daily rows replace them from the first
    live day on."""
    daily: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    basis: dict[str, str] = {}

    def spread(week: str, lab: str, usd: float, kind: str) -> None:
        start = date.fromisoformat(week)
        for k in range(7):
            d = (start + timedelta(days=k)).isoformat()
            daily[d][lab] += usd / 7
            basis[d] = kind

    for r in archived:
        spread(r["week"], lab_of(author_of(r["permaslug"])), float(r["spend_usd"] or 0), "reported")
    for r in estimated:
        spread(r["week"], r["lab"], float(r["spend_usd"] or 0), "estimated")
    live_days = sorted({r["date"] for r in live})
    if not live_days:
        return daily, basis, live_days
    for d in [d for d in daily if d >= live_days[0]]:
        del daily[d], basis[d]
    for r in live:
        daily[r["date"]][lab_of(r.get("author") or author_of(r["permaslug"]))] += float(
            r["spend_usd"] or 0
        )
        basis[r["date"]] = "site"
    return daily, basis, live_days


def monthly(
    archived, estimated, live: list[dict], months: int = 24, to_date: bool = False
) -> list[dict]:
    """Spend by lab for each of the last `months` complete calendar months (see
    `_daily_lab_spend`), then, with `to_date`, the current month through the last
    live day."""
    daily, basis, live_days = _daily_lab_spend(archived, estimated, live)
    if not live_days:
        return []

    def row(month: date, span: list[str]) -> dict:
        labs: dict[str, float] = defaultdict(float)
        for s in span:
            for lab, v in daily[s].items():
                labs[lab] += v
        kinds = {basis[s] for s in span}
        return {
            "month": month.isoformat()[:7],
            "basis": "+".join(b for b in SPEND_BASIS if b in kinds),
            "days": len(span),
            "labs": dict(labs),
        }

    end = date.fromisoformat(live_days[-1]) + timedelta(days=1)
    month = date(end.year, end.month, 1)
    out = []
    span = [(month + timedelta(days=j)).isoformat() for j in range(end.day - 1)]
    if to_date and span and all(s in basis for s in span):
        out.append(row(month, span))
    for _ in range(months):
        last = month - timedelta(days=1)
        month = date(last.year, last.month, 1)
        span = [(month + timedelta(days=j)).isoformat() for j in range(last.day)]
        if any(s not in basis for s in span):
            break
        out.append(row(month, span))
    return out[::-1]


def trailing_total(archived, estimated, live: list[dict], days: int = 7) -> dict:
    """All labs' spend over the trailing `days` for each day through the last live day.
    Days whose window isn't fully covered are null, so gaps stay visible. Basis lists
    every kind of day in the window."""
    daily, basis, live_days = _daily_lab_spend(archived, estimated, live)
    out: dict[str, list] = {"dates": [], "spend": [], "basis": []}
    if not live_days:
        return out
    end = date.fromisoformat(live_days[-1])
    d = date.fromisoformat(min(basis))
    window: list[str] = []
    while d <= end:
        s = d.isoformat()
        window = [*window, s][-days:] if s in basis else []
        if len(window) == days:
            kinds = {basis[w] for w in window}
            out["dates"].append(s)
            out["spend"].append(round(sum(sum(daily[w].values()) for w in window), 2))
            out["basis"].append("+".join(b for b in SPEND_BASIS if b in kinds))
        elif out["dates"]:
            out["dates"].append(s)
            out["spend"].append(None)
            out["basis"].append("")
        d += timedelta(days=1)
    return out


MODEL_BASIS = ("reported", "interpolated", "estimated", "site")


@cache
def _model_estimate_rows() -> tuple[dict, ...]:
    path = archive.MODEL_ESTIMATE_FILE
    return tuple(archive.load(path)) if path.exists() else ()


def model_monthly(
    archived, estimated, live: list[dict], cat: dict, top: int = 5, min_month_usd: float = 10_000
) -> dict:
    """Spend by model for each complete calendar month: reported weekly spend, then
    estimated weeks (model tokens × lab $/token), then the site's own daily rows.
    Months not fully covered are null. Keeps models that were in some month's top `top`."""
    daily: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    basis: dict[str, str] = {}

    def spread(week: str, slug: str, usd: float, kind: str) -> None:
        start = date.fromisoformat(week)
        for k in range(7):
            d = (start + timedelta(days=k)).isoformat()
            daily[d][slug] += usd / 7
            basis[d] = kind

    reported: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in archived:
        reported[r["week"]][r["permaslug"]] += float(r["spend_usd"] or 0)
    # A single week missing between two archived weeks gets their average.
    filled: dict[str, dict[str, float]] = {}
    for wk in list(reported):
        nxt = (date.fromisoformat(wk) + timedelta(days=7)).isoformat()
        after = (date.fromisoformat(wk) + timedelta(days=14)).isoformat()
        if nxt not in reported and after in reported:
            filled[nxt] = {
                slug: (reported[wk].get(slug, 0) + reported[after].get(slug, 0)) / 2
                for slug in reported[wk].keys() | reported[after].keys()
            }
    for kind, weeks in (("reported", reported), ("interpolated", filled)):
        for wk, by in weeks.items():
            for slug, usd in by.items():
                spread(wk, slug, usd, kind)
    for r in estimated:
        spread(r["week"], r["permaslug"], float(r["spend_usd"] or 0), "estimated")
    live_days = sorted({r["date"] for r in live})
    if live_days:
        for d in [d for d in daily if d >= live_days[0]]:
            del daily[d], basis[d]
        for r in live:
            daily[r["date"]][r["permaslug"]] += float(r["spend_usd"] or 0)
            basis[r["date"]] = "site"
    if not basis:
        return {"months": [], "basis": [], "models": []}

    first, end = date.fromisoformat(min(basis)), date.fromisoformat(max(basis)) + timedelta(days=1)
    month = date(first.year, first.month, 1)
    months: list[str] = []
    kinds: list[str | None] = []
    spend: dict[str, dict[int, float]] = defaultdict(dict)
    while True:
        nxt = date(month.year + month.month // 12, month.month % 12 + 1, 1)
        if nxt > end:
            break
        span = [(month + timedelta(days=j)).isoformat() for j in range((nxt - month).days)]
        tot: dict[str, float] = defaultdict(float)
        if all(s in basis for s in span):
            for s in span:
                for slug, v in daily[s].items():
                    tot[slug] += v
        if months or sum(tot.values()) >= min_month_usd:
            i = len(months)
            months.append(month.isoformat()[:7])
            got = {basis[s] for s in span} if tot else set()
            kinds.append("+".join(b for b in MODEL_BASIS if b in got) or None)
            for slug, v in tot.items():
                spend[slug][i] = v
        month = nxt

    keep: set[str] = set()
    for i in range(len(months)):
        ranked = sorted((s for s in spend if spend[s].get(i)), key=lambda s: -spend[s][i])
        keep.update(ranked[:top])
    models = [
        {
            "id": slug,
            "name": _model_name(slug, cat),
            "lab": lab_of(author_of(slug)),
            "spend": [
                round(spend[slug][i]) if i in spend[slug] else None for i in range(len(months))
            ],
        }
        for slug in keep
    ]
    models.sort(key=lambda m: -max(v or 0 for v in m["spend"]))
    return {"months": months, "basis": kinds, "models": models}
