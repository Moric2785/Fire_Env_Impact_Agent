"""Find source documents for a fire event with Claude's web search tool.

The model searches and proposes documents (official reports, regulator data,
manufacturer specifications, papers, news, court filings). Code also keeps
every page the searches returned, so nothing the model left out is lost. The
person picks which documents to read; reading and fact extraction are in
extract.py. This module stores no API key.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .extract import DEFAULT_MODEL, PRICES, cost_of

SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search"}
COST_PER_SEARCH_USD = 0.01          # $10 per 1,000 searches, Claude API, checked 2026-12-24
SOURCE_TYPES = ["official report", "regulator data", "manufacturer specification", "academic paper",
                "court or legal filing", "news", "other"]

SYSTEM_PROMPT = """You find source documents about one fire event for an environmental impact study. Search the web, then list the documents found. Prefer, in this order: investigation reports by safety boards or fire departments; regulator records (emission event reports, air and water sampling, site clean-up pages); the facility owner's or manufacturer's statements and product specifications; peer-reviewed papers; court filings; news reports with specific figures. Skip forums, social media and pages without a date or author. Prefer pages whose text is in the page itself (news releases, reports, PDFs) over interactive dashboards, story maps and map viewers, which cannot be read afterwards; when an agency runs such a dashboard, list its news releases and PDF reports instead.
Search several times with different wording: the event name and date; the facility owner and location; "investigation report"; "emission" or "air monitoring"; the equipment or product names you learn along the way.
End your reply with one JSON array in a ```json code block, nothing after it. Each element: {"url": ..., "title": ..., "publisher": ..., "date": "YYYY-MM-DD or year or unknown", "type": one of %s, "why": one sentence on what the document gives (which facts, which numbers), "priority": 1 to 3 (1 = read first)}. Only list pages you actually saw in the search results.""" % SOURCE_TYPES


@dataclass
class Candidate:
    url: str
    title: str
    publisher: str = ""
    date: str = ""
    type: str = "other"
    why: str = ""
    priority: int = 3
    picked_by_model: bool = True
    page_age: str = ""


@dataclass
class SearchOutcome:
    query: str
    candidates: list
    queries_run: list
    summary: str
    usage: dict
    n_searches: int
    cost_usd: float
    model: str
    raw_text: str = field(default="", repr=False)


def _json_block(text):
    m = re.findall(r"```json\s*(\[.*?\])\s*```", text, flags=re.S)
    if m:
        return json.loads(m[-1])
    m = re.search(r"\[\s*\{.*\}\s*\]", text, flags=re.S)
    return json.loads(m.group()) if m else []


def _blocks(content):
    for block in content:
        yield getattr(block, "type", None), block


def find_sources(event_name, client, model=DEFAULT_MODEL, max_searches=8, allowed_domains=None, extra_hint="",
                 max_tokens=4000):
    """One model call with web search. Returns a SearchOutcome; raises RuntimeError on API failure."""
    tool = dict(SEARCH_TOOL, max_uses=int(max_searches))
    if allowed_domains:
        tool["allowed_domains"] = list(allowed_domains)
    user = f"Fire event: {event_name}.\n"
    if extra_hint:
        user += f"What the study needs: {extra_hint}\n"
    user += "Find the source documents."
    try:
        response = client.messages.create(
            model=model, max_tokens=max_tokens, system=[{"type": "text", "text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": user}], tools=[tool])
    except Exception as err:
        raise RuntimeError(f"Web search call failed ({err.__class__.__name__}: {err})") from err

    queries, seen, text = [], {}, []
    for kind, block in _blocks(response.content):
        if kind == "server_tool_use":
            queries.append((getattr(block, "input", {}) or {}).get("query", ""))
        elif kind == "web_search_tool_result":
            content = getattr(block, "content", None) or []
            if isinstance(content, list):
                for r in content:
                    if getattr(r, "type", "") == "web_search_result":
                        seen.setdefault(r.url, {"title": getattr(r, "title", ""), "page_age": getattr(r, "page_age", "") or ""})
        elif kind == "text":
            text.append(getattr(block, "text", ""))
    full = "\n".join(text)
    try:
        picks = _json_block(full)
    except json.JSONDecodeError:
        picks = []
    candidates, listed = [], set()
    for p in picks:
        url = str(p.get("url", "")).strip()
        if not url or url in listed:
            continue
        listed.add(url)
        try:
            prio = int(p.get("priority", 3))
        except (TypeError, ValueError):
            prio = 3
        candidates.append(Candidate(url=url, title=str(p.get("title", "") or seen.get(url, {}).get("title", "")),
                                    publisher=str(p.get("publisher", "")), date=str(p.get("date", "")),
                                    type=p.get("type") if p.get("type") in SOURCE_TYPES else "other",
                                    why=str(p.get("why", "")), priority=min(max(prio, 1), 3),
                                    page_age=seen.get(url, {}).get("page_age", "")))
    for url, info in seen.items():
        if url not in listed:
            candidates.append(Candidate(url=url, title=info["title"], picked_by_model=False, page_age=info["page_age"],
                                        why="Seen in a search result but not selected by the model"))
    candidates.sort(key=lambda c: (not c.picked_by_model, c.priority, c.url))

    usage = response.usage.model_dump() if hasattr(response.usage, "model_dump") else dict(response.usage)
    stu = usage.get("server_tool_use") or {}
    n_searches = int(stu.get("web_search_requests", 0) if isinstance(stu, dict) else getattr(stu, "web_search_requests", 0) or 0)
    flat = {k: v for k, v in usage.items() if isinstance(v, int)}
    cost = cost_of(flat, model) + n_searches * COST_PER_SEARCH_USD
    summary = re.split(r"```json", full)[0].strip()
    return SearchOutcome(query=event_name, candidates=candidates, queries_run=queries, summary=summary, usage=flat,
                         n_searches=n_searches, cost_usd=cost, model=model, raw_text=full)


def estimate_search_cost(model, max_searches):
    """Rough upper bound shown before a run: searches plus about 30k tokens of results and reply."""
    price_in, price_out = PRICES.get(model, PRICES[DEFAULT_MODEL])
    return max_searches * COST_PER_SEARCH_USD + (30000 * price_in + 3000 * price_out) / 1e6
