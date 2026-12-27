"""Step 2 of the site: pull event facts out of sources with Claude, for a person to check.

The model only reads. It copies each value as written in the source, with a
verbatim quote and where it found it. Code then checks that the quote really
occurs in the source and that the value appears in the quote, parses the
number, converts a few units, and hands everything to the fact sheet with
status "needs review". Nothing reaches the engine until a person accepts it.

The API key is read by the caller (from Streamlit secrets or the environment)
and passed in; this module never stores it.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date
from io import BytesIO
from pathlib import Path

DEFAULT_MODEL = "claude-haiku-5-5"
MODELS = ["claude-haiku-5-5", "claude-sonnet-5-6"]
# USD per million tokens (input, output), base tier, as listed on the Claude
# Platform model overview on 2026-12-24. Cache reads cost 0.1x input and
# 5-minute cache writes 1.25x; kept here for the usage arithmetic.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-6": (2.0, 10.0), "claude-opus-5-6": (4.0, 20.0)}
MAX_SOURCE_CHARS = 120_000   # about 30k tokens; longer sources are cut and flagged
MAX_PDF_PAGES = 60
CHARS_PER_TOKEN = 4.0        # rough estimate for the cost shown before a call
PROMPT_VERSION = 1

# Unit conversions code is allowed to make (source unit -> template unit).
CONVERSIONS = {
    ("lb", "kg"): 0.45359237, ("lbs", "kg"): 0.45359237, ("t", "kg"): 1000.0, ("tonne", "kg"): 1000.0,
    ("mwh", "kwh"): 1000.0, ("gwh", "kwh"): 1_000_000.0, ("wh", "kwh"): 0.001,
    ("kv", "v"): 1000.0, ("mah", "ah"): 0.001, ("ft", "m"): 0.3048, ("km", "m"): 1000.0,
}


class ExtractError(Exception):
    pass


# ----------------------------------------------------------------- sources
@dataclass
class Source:
    name: str
    kind: str            # url, pdf or text
    text: str
    n_pages: int = 0
    truncated: bool = False

    @property
    def sha(self):
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def est_tokens(self):
        return int(len(self.text) / CHARS_PER_TOKEN)


def clean_text(text):
    text = unicodedata.normalize("NFKC", text).replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _finish(name, kind, text, n_pages=0):
    text = clean_text(text)
    truncated = len(text) > MAX_SOURCE_CHARS
    if truncated:
        text = text[:MAX_SOURCE_CHARS]
    if len(text) < 200:
        raise ExtractError(f"{name}: too little text to read ({len(text)} characters). "
                           "A scanned PDF has no text layer; a page may need sign-in.")
    return Source(name=name, kind=kind, text=text, n_pages=n_pages, truncated=truncated)


def source_from_text(text, name="pasted text"):
    return _finish(name, "text", text)


def source_from_pdf(data, name):
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages[:MAX_PDF_PAGES], start=1):
        pages.append(f"[page {i}]\n" + (page.extract_text() or ""))
    src = _finish(name, "pdf", "\n\n".join(pages), n_pages=len(reader.pages))
    if len(reader.pages) > MAX_PDF_PAGES:
        src.truncated = True
    return src


def source_from_url(url, timeout=30.0):
    try:
        import httpx2 as httpx   # the Claude SDK ships httpx2
    except ImportError:
        import httpx
    from bs4 import BeautifulSoup
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
               "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.8"}
    try:
        r = httpx.get(url, headers=headers, follow_redirects=True, timeout=timeout)
        if r.status_code in (429, 503):          # busy: wait once and ask again, nothing else changed
            import time
            time.sleep(3.0)
            r = httpx.get(url, headers=headers, follow_redirects=True, timeout=timeout)
        r.raise_for_status()
    except httpx.HTTPStatusError as err:
        raise ExtractError(f"{url}: could not fetch (HTTP {err.response.status_code})") from err
    except httpx.HTTPError as err:
        raise ExtractError(f"{url}: could not fetch ({err.__class__.__name__}: {err})") from err
    ctype = r.headers.get("content-type", "").lower()
    if "pdf" in ctype or url.lower().endswith(".pdf"):
        return source_from_pdf(r.content, url)
    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form"]):
        tag.decompose()
    body = soup.find("main") or soup.find("article") or soup.body or soup
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    text = body.get_text("\n", strip=True)
    return _finish(url, "url", (title + "\n\n" + text) if title else text)


FETCH_TOOL = {"type": "web_fetch_20250910", "name": "web_fetch", "max_uses": 1, "max_content_tokens": 60000}


def source_from_url_via_model(url, client, model=DEFAULT_MODEL):
    """Fetch a page through Claude's web fetch tool when a direct request is refused.

    The fetched text comes back in the tool result block, so the quote checks
    still run on the real document. Costs the page's tokens once more than a
    direct fetch; the tool itself is free.
    """
    try:
        response = client.messages.create(
            model=model, max_tokens=1500, tools=[FETCH_TOOL],
            system="You are a fetching assistant. Use the web_fetch tool on the URL the user gives, exactly once, "
                   "then reply with the single word: done. Do not summarise the document.",
            messages=[{"role": "user", "content": f"Fetch this document: {url}"}])
    except Exception as err:
        raise ExtractError(f"{url}: fetch through the model failed ({err.__class__.__name__}: {err})") from err
    kinds = [getattr(b, "type", "") for b in response.content]
    for block in response.content:
        if getattr(block, "type", "") != "web_fetch_tool_result":
            continue
        result = getattr(block, "content", None)
        if getattr(result, "type", "") != "web_fetch_result":
            code = getattr(result, "error_code", None) or "unknown error"
            raise ExtractError(f"{url}: the model could not fetch it ({code})")
        doc = result.content
        src = doc.source
        if getattr(src, "type", "") == "base64":
            import base64
            return source_from_pdf(base64.b64decode(src.data), url)
        text = getattr(src, "data", "") or ""
        title = getattr(doc, "title", "") or ""
        return _finish(url, "url", (title + "\n\n" + text) if title else text)
    text = " ".join(getattr(b, "text", "") for b in response.content if getattr(b, "type", "") == "text")[:200]
    raise ExtractError(f"{url}: the model did not fetch it (stop_reason {getattr(response, 'stop_reason', '?')}, "
                       f"blocks {kinds}; it said: {text!r})")


def fetch_cost_estimate(model):
    price_in, _ = PRICES.get(model, PRICES[DEFAULT_MODEL])
    return 60000 * price_in / 1e6


# ----------------------------------------------------------------- schema and prompt
def fact_schema(fact_keys):
    """JSON schema the model must follow. fact_keys: the keys of the case's fact sheet."""
    proposal = {
        "type": "object",
        "properties": {
            "key": {"type": "string", "enum": list(fact_keys)},
            "value": {"type": "string", "description": "The value exactly as written in the source, digits and all"},
            "unit": {"type": "string", "description": "The unit as written in the source, or 'none'"},
            "quote": {"type": "string", "description": "Verbatim passage of at most 40 words that contains the value"},
            "location": {"type": "string", "description": "Page number, section or heading where the quote is"},
            "note": {"type": "string", "description": "Anything a reviewer must know: ambiguity, a date, a conflicting value"},
        },
        "required": ["key", "value", "unit", "quote", "location", "note"],
        "additionalProperties": False,
    }
    finding = {
        "type": "object",
        "properties": {
            "label": {"type": "string"}, "value": {"type": "string"}, "unit": {"type": "string"},
            "quote": {"type": "string"}, "location": {"type": "string"},
        },
        "required": ["label", "value", "unit", "quote", "location"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "source_summary": {"type": "string", "description": "Two sentences: what the document is and which event it covers"},
            "proposals": {"type": "array", "items": proposal},
            "other_findings": {"type": "array", "items": finding,
                               "description": "Other quantitative facts about the event: dates, durations, areas, counts, measurements"},
        },
        "required": ["source_summary", "proposals", "other_findings"],
        "additionalProperties": False,
    }


SYSTEM_PROMPT = """You read documents about a fire event and copy out facts for an engineer to check. You never calculate, convert, round or infer a value. Rules:
1. For each fact in the list, report every passage in the document that states it. Copy the value exactly as written, with the unit as written. If the document does not state a fact, leave it out; never guess.
2. The quote must be a verbatim passage from the document containing the value, at most 40 words. Do not paraphrase.
3. Give the location: a page number ("[page N]" markers appear in PDFs), section heading or table name.
4. Under other_findings, list other quantitative facts about the event: dates and times, fire duration, area or number of units affected, measured concentrations, quantities removed. Same rules on quoting.
5. If two passages disagree, report both and say so in the note.
6. Facts about a different event or site do not belong in proposals; mention them in the summary."""


def facts_prompt(facts):
    lines = [f"- {f['key']}: {f.get('label', f['key'])} (template unit: {f.get('unit', '')})" for f in facts]
    return "Facts to look for:\n" + "\n".join(lines)


# ----------------------------------------------------------------- checks done by code
def _norm(text):
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[^0-9a-z%.,]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def quote_in_source(quote, source_text):
    q, s = _norm(quote), _norm(source_text)
    if not q:
        return False
    if q in s:
        return True
    # allow a quote spanning a line or table break: check its halves
    words = q.split()
    if len(words) >= 8:
        half = len(words) // 2
        return " ".join(words[:half]) in s and " ".join(words[half:]) in s
    return False


def parse_number(value):
    text = str(value).strip().replace(",", "").replace("\u2212", "-")
    m = re.search(r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?", text)
    if not m:
        return None
    number = float(m.group())
    return int(number) if number.is_integer() and "." not in m.group() and "e" not in m.group().lower() else number


def convert(value, unit_from, unit_to):
    """Return (converted value, note) or (None, reason) when code may not convert."""
    a, b = (unit_from or "").strip().lower(), (unit_to or "").strip().lower()
    if a == b or b in ("", "type", "none"):
        return value, ""
    key = (a, b)
    if key in CONVERSIONS:
        return value * CONVERSIONS[key], f"converted from {unit_from}"
    return None, f"unit {unit_from!r} differs from template unit {unit_to!r}; convert by hand"


@dataclass
class Proposal:
    key: str
    label: str
    value_text: str
    unit: str
    quote: str
    location: str
    note: str
    source_name: str
    value: object = None            # number or string ready for the fact sheet
    template_unit: str = ""
    checks: list = field(default_factory=list)
    ok: bool = False

    def as_fact(self):
        return {"key": self.key, "label": self.label, "value": self.value, "unit": self.template_unit,
                "basis": "reported", "source": f"{self.source_name}, {self.location}: \"{self.quote}\"",
                "status": "needs review"}


def check_proposal(raw, facts_by_key, source):
    fact = facts_by_key[raw["key"]]
    p = Proposal(key=raw["key"], label=fact.get("label", raw["key"]), value_text=raw["value"], unit=raw["unit"],
                 quote=raw["quote"], location=raw["location"], note=raw.get("note", ""),
                 source_name=source.name, template_unit=fact.get("unit", ""))
    if quote_in_source(p.quote, source.text):
        p.checks.append("quote found in source")
        found = True
    else:
        p.checks.append("QUOTE NOT FOUND in source")
        found = False
    numeric = not (isinstance(fact.get("value"), str) or fact.get("unit") == "type")
    if numeric:
        number = parse_number(p.value_text)
        if number is None:
            p.checks.append("NO NUMBER in value")
            return p
        digits = re.sub(r"[^0-9.]", "", p.value_text)
        if digits and digits.rstrip(".") not in re.sub(r"[^0-9.]", "", p.quote):
            p.checks.append("VALUE NOT IN QUOTE")
            found = False
        converted, note = convert(number, p.unit, p.template_unit)
        if converted is None:
            p.checks.append(note.upper().split(";")[0])
            p.value = number
            p.ok = False
            return p
        if note:
            p.checks.append(note)
        p.value = converted
    else:
        p.value = p.value_text.strip()
    p.ok = found
    return p


# ----------------------------------------------------------------- the call
@dataclass
class Extraction:
    source_name: str
    model: str
    summary: str
    proposals: list
    other_findings: list
    usage: dict
    cost_usd: float
    cached: bool = False
    truncated: bool = False

    def to_dict(self):
        d = asdict(self)
        return d


def cost_of(usage, model):
    price_in, price_out = PRICES.get(model, PRICES[DEFAULT_MODEL])
    plain = usage.get("input_tokens", 0)
    write = usage.get("cache_creation_input_tokens", 0) or 0
    read = usage.get("cache_read_input_tokens", 0) or 0
    out = usage.get("output_tokens", 0)
    return (plain * price_in + write * 1.25 * price_in + read * 0.1 * price_in + out * price_out) / 1e6


def estimate_cost(source, model, max_output_tokens=2500):
    price_in, price_out = PRICES.get(model, PRICES[DEFAULT_MODEL])
    return (source.est_tokens + 600) * price_in / 1e6 + max_output_tokens * price_out / 1e6


def make_client(api_key):
    import anthropic
    if not api_key:
        raise ExtractError("No API key. Put ANTHROPIC_API_KEY in Streamlit secrets or the environment.")
    return anthropic.Anthropic(api_key=api_key)


def _cache_path(cache_dir, source, model, facts):
    if cache_dir is None:
        return None
    key = hashlib.sha256(f"{source.sha}|{model}|{PROMPT_VERSION}|{sorted(f['key'] for f in facts)}".encode()).hexdigest()
    return Path(cache_dir) / f"{key}.json"


def extract(source, facts, client, model=DEFAULT_MODEL, cache_dir=None, max_tokens=2500):
    """One model call for one source. Returns an Extraction; raises ExtractError."""
    facts_by_key = {f["key"]: f for f in facts}
    path = _cache_path(cache_dir, source, model, facts)
    if path is not None and path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        data["cached"] = True
        data["proposals"] = [Proposal(**p) for p in data["proposals"]]
        return Extraction(**data)

    user = (facts_prompt(facts) + "\n\nDocument follows. Its name is " + json.dumps(source.name)
            + (" (cut after the first part)" if source.truncated else "") + ".\n\n<document>\n" + source.text + "\n</document>")
    try:
        response = client.messages.create(
            model=model, max_tokens=max_tokens,
            system=[{"type": "text", "text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": fact_schema(list(facts_by_key))}},
        )
    except Exception as err:  # the SDK's own error classes all end here
        raise ExtractError(f"{source.name}: the model call failed ({err.__class__.__name__}: {err})") from err
    text = "".join(getattr(block, "text", "") for block in response.content)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as err:
        raise ExtractError(f"{source.name}: the model returned no valid JSON ({err})") from err
    usage = response.usage.model_dump() if hasattr(response.usage, "model_dump") else dict(response.usage)
    usage = {k: v for k, v in usage.items() if isinstance(v, int)}
    proposals = [check_proposal(raw, facts_by_key, source) for raw in payload.get("proposals", [])
                 if raw.get("key") in facts_by_key]
    result = Extraction(source_name=source.name, model=model, summary=payload.get("source_summary", ""),
                        proposals=proposals, other_findings=payload.get("other_findings", []),
                        usage=usage, cost_usd=cost_of(usage, model), truncated=source.truncated)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result.to_dict(), indent=1), encoding="utf-8")
    return result


def apply_proposals(case, proposals):
    """Return a copy of the case with the accepted proposals written into the fact sheet."""
    import copy
    new = copy.deepcopy(case)
    by_key = {f["key"]: f for f in new["facts"]}
    for p in proposals:
        if p.key in by_key and p.value is not None:
            by_key[p.key].update(p.as_fact())
    return new


# ----------------------------------------------------------------- spending
class SpendLedger:
    """Daily spend in USD, kept in a small JSON file so a cap survives page reloads."""

    def __init__(self, path, daily_cap_usd):
        self.path = Path(path)
        self.cap = float(daily_cap_usd)

    def _load(self):
        if self.path.exists():
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        return {}

    def today(self):
        return float(self._load().get(date.today().isoformat(), 0.0))

    def can_spend(self, est_usd):
        return self.today() + est_usd <= self.cap

    def add(self, usd):
        data = self._load()
        key = date.today().isoformat()
        data = {key: data.get(key, 0.0) + usd}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data), encoding="utf-8")
