"""Web search module with a stub client that answers like the Messages API with the web_search tool."""
import json
from types import SimpleNamespace

from fire_impact import search as sx


class StubClient:
    def __init__(self):
        self.calls = []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.calls.append(kw)
        picks = [{"url": "https://www.csb.gov/arkema", "title": "CSB Arkema report", "publisher": "CSB", "date": "2018-05-24",
                  "type": "official report", "why": "Inventory of 350,000 lb and trailer count", "priority": 1},
                 {"url": "https://example.org/news", "title": "News", "publisher": "Paper", "date": "2017", "type": "news", "why": "", "priority": "3"}]
        content = [
            SimpleNamespace(type="server_tool_use", input={"query": "Arkema Crosby fire investigation report"}),
            SimpleNamespace(type="web_search_tool_result", content=[
                SimpleNamespace(type="web_search_result", url="https://www.csb.gov/arkema", title="CSB Arkema report", page_age="2018"),
                SimpleNamespace(type="web_search_result", url="https://www.tceq.texas.gov/event", title="TCEQ event 266756", page_age=None)]),
            SimpleNamespace(type="text", text="I searched twice.\n\n```json\n" + json.dumps(picks) + "\n```"),
        ]
        usage = SimpleNamespace(model_dump=lambda: {"input_tokens": 5000, "output_tokens": 400, "server_tool_use": {"web_search_requests": 2}})
        return SimpleNamespace(content=content, usage=usage)


def test_find_sources_merges_model_picks_and_seen_pages():
    client = StubClient()
    out = sx.find_sources("Arkema Crosby fire 2017", client, model="claude-haiku-5-5", max_searches=5, allowed_domains=["csb.gov"])
    kw = client.calls[0]
    assert kw["tools"][0]["type"].startswith("web_search") and kw["tools"][0]["max_uses"] == 5
    assert kw["tools"][0]["allowed_domains"] == ["csb.gov"]
    assert out.queries_run == ["Arkema Crosby fire investigation report"]
    urls = [c.url for c in out.candidates]
    assert urls[0] == "https://www.csb.gov/arkema" and out.candidates[0].priority == 1 and out.candidates[0].type == "official report"
    assert "https://www.tceq.texas.gov/event" in urls
    tceq = next(c for c in out.candidates if "tceq" in c.url)
    assert not tceq.picked_by_model and tceq.title == "TCEQ event 266756"
    assert out.n_searches == 2
    assert out.cost_usd == (5000 * 0.10 + 400 * 0.50) / 1e6 + 0.02
    assert out.summary == "I searched twice."


def test_estimate():
    assert sx.estimate_search_cost("claude-haiku-5-5", 8) > 0.08
