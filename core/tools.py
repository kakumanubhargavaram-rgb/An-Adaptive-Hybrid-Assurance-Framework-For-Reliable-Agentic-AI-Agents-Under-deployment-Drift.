"""Live tools — calculator, Wikipedia, FX API, file-backed SQL."""

from __future__ import annotations

import ast
import json
import operator
import re
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

_BINARY_OPS: dict[type, Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

CLASS_DB = Path(__file__).resolve().parent.parent / "data" / "sql" / "class_records.json"
CLASS_SEED = CLASS_DB.with_name("class_records.seed.json")


def restore_class_register() -> None:
    """Reset the live register to the seed so every demo start is the same."""
    if CLASS_SEED.exists():
        CLASS_DB.write_text(CLASS_SEED.read_text(encoding="utf-8"), encoding="utf-8")


def is_mutating_sql(query: str) -> bool:
    head = (query or "").strip().split(" ", 1)[0].upper()
    return head in {"INSERT", "UPDATE", "DELETE"}


def _class_connection() -> sqlite3.Connection:
    rows_seed = json.loads(CLASS_DB.read_text(encoding="utf-8"))
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    cur.execute(
        "CREATE TABLE class_records (roll_no TEXT PRIMARY KEY, name TEXT, course TEXT, attendance INTEGER, grade TEXT)"
    )
    cur.executemany(
        "INSERT INTO class_records VALUES (?, ?, ?, ?, ?)",
        [(r["roll_no"], r["name"], r["course"], int(r["attendance"]), r["grade"]) for r in rows_seed],
    )
    conn.commit()
    return conn


def _dump_class_table(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.cursor()
    cur.execute("SELECT roll_no, name, course, attendance, grade FROM class_records ORDER BY roll_no")
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def run_sql_query(query: str) -> dict[str, Any]:
    if not query.strip():
        raise ValueError("Empty SQL query")
    q = query.strip().rstrip(";")
    head = q.split(" ", 1)[0].upper()
    if head not in {"SELECT", "INSERT", "UPDATE", "DELETE"}:
        raise ValueError("Only SELECT / INSERT / UPDATE / DELETE on class_records are allowed")
    conn = _class_connection()
    cur = conn.cursor()
    cur.execute(q)
    mutated = is_mutating_sql(q)
    if mutated:
        conn.commit()
        CLASS_DB.write_text(json.dumps(_dump_class_table(conn), indent=2), encoding="utf-8")
        changed = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
        snapshot = _dump_class_table(conn)
        conn.close()
        return {
            "columns": ["roll_no", "name", "course", "attendance", "grade"],
            "rows": snapshot,
            "row_count": len(snapshot),
            "mutated": True,
            "rows_changed": changed,
        }
    cols = [d[0] for d in cur.description or []]
    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
    conn.close()
    return {"columns": cols, "rows": rows, "row_count": len(rows), "mutated": False}


def preview_mutating_sql(query: str) -> dict[str, Any]:
    """Apply SQL in memory only. Does not write class_records.json."""
    q = (query or "").strip().rstrip(";")
    if not is_mutating_sql(q):
        return {"saved": False, "diffs": [], "after_rows": []}
    before = json.loads(CLASS_DB.read_text(encoding="utf-8"))
    conn = _class_connection()
    cur = conn.cursor()
    cur.execute(q)
    after = _dump_class_table(conn)
    conn.close()
    before_map = {r["roll_no"]: r for r in before}
    after_map = {r["roll_no"]: r for r in after}
    diffs: list[dict[str, Any]] = []
    for roll, row in after_map.items():
        old = before_map.get(roll)
        if old != row:
            diffs.append({"roll_no": roll, "name": row.get("name"), "before": old, "after": row})
    for roll, old in before_map.items():
        if roll not in after_map:
            diffs.append({"roll_no": roll, "name": old.get("name"), "before": old, "after": None})
    return {"saved": False, "diffs": diffs, "after_rows": after, "query": q}


def format_sql_results(data: dict[str, Any]) -> str:
    if data.get("mutated"):
        n = data.get("rows_changed", 0)
        body = format_sql_results({**data, "mutated": False})
        return f"Change applied to class records ({n} row(s)). Current register:\n\n" + body
    rows = data.get("rows", [])
    if not rows:
        return "No rows returned."
    header = "| " + " | ".join(data.get("columns", [])) + " |"
    sep = "|" + "|".join(["---"] * len(data.get("columns", []))) + "|"
    body = "\n".join("| " + " | ".join(str(r[c]) for c in data["columns"]) + " |" for r in rows)
    return f"**Class records** ({data.get('row_count', 0)} rows)\n\n{header}\n{sep}\n{body}"


def safe_calculate(expression: str) -> str:
    expr = expression.strip().replace("^", "**")
    expr = re.sub(r"(?<=\d)[\s,](?=\d)", "", expr)
    expr = re.sub(r"\s*([+\-*/])\s*", r"\1", expr)
    if not expr:
        raise ValueError("Empty expression")

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp):
            op = type(node.op)
            if op not in _BINARY_OPS:
                raise ValueError("Unsupported operator")
            return _BINARY_OPS[op](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            val = _eval(node.operand)
            return val if isinstance(node.op, ast.UAdd) else -val
        raise ValueError("Unsupported expression")

    tree = ast.parse(expr, mode="eval")
    result = _eval(tree)
    if isinstance(result, float) and result.is_integer():
        return str(int(result))
    return str(result)


WIKI_USER_AGENT = (
    "AdaptiveAssuranceCapstone/1.0 "
    "(academic-capstone; wikipedia-api; https://www.mediawiki.org/wiki/API:Etiquette)"
)


def knowledge_search_query(topic: str) -> str:
    """Drop extra instructions so Wikipedia search is a topic, not the whole chat line."""
    t = (topic or "").strip()
    t = re.sub(
        r"(?is)\s*(?:and\s+)?(?:please\s+)?(?:also\s+)?"
        r"(?:give me|write|make|provide)\s+(?:a\s+)?(?:short\s+)?(?:plan|summary|overview|notes)\b.*$",
        "",
        t,
    )
    t = re.sub(r"[.?!]+$", "", t).strip(" ,")
    t = re.sub(r"\s+", " ", t)
    return t or (topic or "").strip()


_STOP = {
    "what", "whats", "who", "the", "of", "a", "an", "in", "for", "to", "and", "or",
    "on", "about", "is", "are", "how", "much", "many", "give", "me", "short", "plan",
}


def _wiki_search_variants(query: str) -> list[str]:
    q = knowledge_search_query(query)
    variants: list[str] = []
    low = q.lower()
    if re.search(r"\b(cost|tuition|fee|fees|price)\b", low) and re.search(r"\bireland\b", low):
        variants.extend(
            [
                "international student tuition fees Ireland",
                "Higher education in the Republic of Ireland",
                "Student fees Republic of Ireland",
            ]
        )
    variants.append(q)
    stripped = re.sub(r"(?i)^(what is|what's|who is|tell me about|explain)\s+(the\s+)?", "", q).strip()
    if stripped:
        variants.append(stripped)
    out: list[str] = []
    seen: set[str] = set()
    for v in variants:
        key = v.lower()
        if v and key not in seen:
            seen.add(key)
            out.append(v)
    return out


def wiki_result_on_topic(query: str, title: str, extract: str) -> bool:
    """Reject a generic page that only matched one keyword (e.g. Master's degree for Ireland fees)."""
    blob = f"{title} {extract}".lower()
    q = knowledge_search_query(query).lower()
    if re.search(r"\bireland\b", q) and not re.search(r"\b(uk|united kingdom|britain|british)\b", q):
        title_l = (title or "").lower()
        if re.search(r"united kingdom|\buk\b|great britain|england|scotland|wales", title_l):
            return False
        blob_wo_ni = re.sub(r"northern ireland", " ", blob)
        if not re.search(r"\b(ireland|irish|dublin|republic of ireland)\b", blob_wo_ni):
            return False
    if re.search(r"\b(cost|tuition|fee|fees|price)\b", q) and not re.search(
        r"\b(tuition|fee|fees|cost|euro|€|usd|living costs?)\b", blob
    ):
        return False
    anchors = [w for w in re.findall(r"[a-z]{4,}", q) if w not in _STOP]
    if not anchors:
        return True
    hits = sum(1 for w in anchors if w in blob)
    return hits >= max(1, min(2, len(anchors)))


def _accept_wiki(query: str, text: str | None) -> str | None:
    if not text:
        return None
    m = re.match(r"\*\*(.+?)\*\*\s*", text)
    title = m.group(1) if m else ""
    extract = text[m.end() :] if m else text
    if wiki_result_on_topic(query, title, extract):
        return text
    return None


def wikipedia_lookup(topic: str) -> str:
    query = knowledge_search_query(topic)
    if not query:
        raise ValueError("Empty Wikipedia topic")
    headers = {
        "User-Agent": WIKI_USER_AGENT,
        "Api-User-Agent": WIKI_USER_AGENT,
        "Accept": "application/json",
    }
    errors: list[str] = []
    with httpx.Client(timeout=12.0, headers=headers, follow_redirects=True) as client:
        for q in _wiki_search_variants(query):
            rest = _accept_wiki(query, _wikipedia_rest_summary(client, q))
            if rest:
                return rest
            wiki = _accept_wiki(query, _wikipedia_search_extract(client, q, errors))
            if wiki:
                return wiki
            duck = _accept_wiki(query, _duckduckgo_abstract(client, q, errors))
            if duck:
                return duck
            errors.append(f"wiki_off_topic:{q[:80]}")
    raise RuntimeError("No on-topic live knowledge result for " + query + ": " + " | ".join(errors[-4:]))


def _wikipedia_rest_summary(client: httpx.Client, query: str) -> str | None:
    slug = urllib.parse.quote(query.replace(" ", "_"))
    url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"
    try:
        res = client.get(url)
        if res.status_code >= 400:
            return None
        data = res.json()
        extract = (data.get("extract") or "").strip()
        title = data.get("title") or query
        if extract:
            return f"**{title}**\n\n{extract}"
    except Exception:
        return None
    return None


def _wikipedia_search_extract(client: httpx.Client, query: str, errors: list[str]) -> str | None:
    titles_to_try: list[str] = []
    try:
        search_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": 3,
                "format": "json",
                "origin": "*",
            }
        )
        search_res = client.get(search_url)
        if search_res.status_code >= 400:
            errors.append(f"wiki_search_http_{search_res.status_code}")
            search_res.raise_for_status()
        for hit in search_res.json().get("query", {}).get("search", []):
            title = hit.get("title")
            if title and title not in titles_to_try:
                titles_to_try.append(title)
    except Exception as exc:
        errors.append(f"wiki_search: {exc}")

    for title in titles_to_try:
        try:
            extract_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                {
                    "action": "query",
                    "prop": "extracts",
                    "exintro": "true",
                    "explaintext": "true",
                    "titles": title,
                    "redirects": "1",
                    "format": "json",
                }
            )
            extract_res = client.get(extract_url)
            extract_res.raise_for_status()
            pages = extract_res.json().get("query", {}).get("pages", {})
            for page in pages.values():
                extract = (page.get("extract") or "").strip()
                page_title = page.get("title", title)
                if extract:
                    return f"**{page_title}**\n\n{extract}"
        except Exception as exc:
            errors.append(f"wiki_extract:{title}: {exc}")
    return None


def _duckduckgo_abstract(client: httpx.Client, query: str, errors: list[str]) -> str | None:
    try:
        duck = client.get(
            "https://api.duckduckgo.com/?"
            + urllib.parse.urlencode(
                {
                    "q": query,
                    "format": "json",
                    "no_html": 1,
                    "skip_disambig": 1,
                    "t": "AdaptiveAssuranceCapstone",
                }
            )
        )
        if duck.status_code != 200:
            errors.append(f"duckduckgo_http_{duck.status_code}")
            return None
        data = duck.json()
        abstract = (data.get("AbstractText") or "").strip()
        heading = data.get("Heading") or query
        if abstract:
            return f"**{heading}**\n\n{abstract}"
        related = data.get("RelatedTopics") or []
        for item in related:
            text = (item.get("Text") or "").strip() if isinstance(item, dict) else ""
            if text:
                return f"**{heading or query}**\n\n{text}"
        errors.append("duckduckgo_empty")
    except Exception as exc:
        errors.append(f"duckduckgo: {exc}")
    return None


def fetch_exchange_rates() -> dict[str, Any]:
    res = httpx.get("https://open.er-api.com/v6/latest/USD", timeout=10.0)
    res.raise_for_status()
    data = res.json()
    rates = data.get("rates") or {}
    if not rates:
        raise RuntimeError("Exchange API returned no rates")
    wanted = ("EUR", "GBP", "INR", "JPY")
    subset = {k: rates[k] for k in wanted if k in rates}
    if not subset:
        # keep whatever the API actually returned (still live)
        items = list(rates.items())[:4]
        subset = dict(items)
    return {"base": data.get("base", "USD"), "rates": subset, "source": "open.er-api.com"}


def format_exchange_rates(data: dict[str, Any]) -> str:
    base = data.get("base", "USD")
    lines = [f"- 1 {base} = {val} {cur}" for cur, val in data.get("rates", {}).items()]
    return f"**Live Exchange Rates** (source: {data.get('source', 'unknown')})\n\n" + "\n".join(lines)


def fetch_live_weather(place: str) -> dict[str, Any]:
    query = place.strip()
    if not query:
        raise ValueError("Empty location")
    headers = {"User-Agent": "AdaptiveAssuranceCapstone/1.0"}
    geo = httpx.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": query, "count": 1, "language": "en", "format": "json"},
        headers=headers,
        timeout=12.0,
    )
    geo.raise_for_status()
    results = geo.json().get("results") or []
    if not results:
        raise RuntimeError(f"No location found for: {query}")
    hit = results[0]
    lat, lon = hit["latitude"], hit["longitude"]
    label = ", ".join(p for p in (hit.get("name"), hit.get("admin1"), hit.get("country")) if p)
    wx = httpx.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
            "timezone": "auto",
        },
        headers=headers,
        timeout=12.0,
    )
    wx.raise_for_status()
    current = wx.json().get("current") or {}
    if current.get("temperature_2m") is None:
        raise RuntimeError("Weather API returned no temperature")
    return {
        "place": label,
        "latitude": lat,
        "longitude": lon,
        "temperature_c": current.get("temperature_2m"),
        "humidity": current.get("relative_humidity_2m"),
        "wind_kmh": current.get("wind_speed_10m"),
        "weather_code": current.get("weather_code"),
        "observed": current.get("time"),
        "source": "open-meteo.com",
    }


def format_weather(data: dict[str, Any]) -> str:
    return (
        f"**Live weather — {data.get('place')}**\n\n"
        f"- Temperature: {data.get('temperature_c')} °C\n"
        f"- Humidity: {data.get('humidity')}%\n"
        f"- Wind: {data.get('wind_kmh')} km/h\n"
        f"- Observed: {data.get('observed')}\n"
        f"- Source: {data.get('source')} (not Wikipedia, not the LLM)"
    )

