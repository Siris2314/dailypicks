"""Online AI providers (OpenAI-compatible API), tested against a fake service; percentages-only holdings;
the key rule; and the headless job command."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import BaseModel

from etf_research import llm as llm_mod
from etf_research.config import LLMConfig, load_config
from etf_research.llm import LLMError, OnlineLLM, make_llm


class Ping(BaseModel):
    ticker: str
    ok: bool


class FakeService:
    """Answers /models and /chat/completions from a script of replies: (status, body dict)."""

    def __init__(self):
        self.replies: list[tuple[int, dict]] = []
        self.requests: list[dict] = []
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                svc.requests.append({"path": self.path, "auth": self.headers.get("Authorization")})
                self._reply(200, {"data": [{"id": "models/test-model"}, {"id": "other"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                svc.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                code, reply = svc.replies.pop(0)
                self._reply(code, reply)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1/"

    def answer(self, content: str, finish: str = "stop"):
        self.replies.append((200, {"choices": [{"message": {"content": content}, "finish_reason": finish}],
                                   "usage": {"prompt_tokens": 50, "completion_tokens": 7}}))


@pytest.fixture
def svc(monkeypatch):
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)   # no real waiting for rate limits
    s = FakeService()
    yield s
    s.srv.shutdown()
    s.srv.server_close()


def client(svc, **kw):
    return OnlineLLM(LLMConfig(provider="openai", base_url=svc.url, model="test-model", api_key="k-123",
                               requests_per_minute=10_000, **kw))


def test_structured_answer_with_schema_and_enums(svc):
    svc.answer('{"ticker": "SPY", "ok": true}')
    c = client(svc)
    out = c.structured(agent="t", system="s", user="u", schema=Ping, allowed_tickers=["SPY", "QQQ"])
    assert out == Ping(ticker="SPY", ok=True)
    req = svc.requests[-1]
    assert req["path"] == "/v1/chat/completions" and req["auth"] == "Bearer k-123"
    fmt = req["body"]["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["schema"]["properties"]["ticker"]["enum"] == ["QQQ", "SPY"]
    assert c.calls[-1].prompt_tokens == 50 and c.calls[-1].output_tokens == 7


def test_invalid_or_invented_values_are_asked_again(svc):
    svc.answer('{"ticker": "MADEUP", "ok": true}')
    svc.answer('```json\n{"ticker": "QQQ", "ok": false}\n```')
    out = client(svc).structured(agent="t", system="s", user="u", schema=Ping, allowed_tickers=["SPY", "QQQ"])
    assert out.ticker == "QQQ", "a code fence around the JSON is fine"
    assert "values not in the provided data" in svc.requests[-1]["body"]["messages"][-1]["content"]


def test_falls_back_to_plain_json_when_the_schema_is_rejected(svc):
    svc.replies.append((400, {"error": {"message": "Invalid JSON schema: unsupported keyword"}}))
    svc.answer('{"ticker": "SPY", "ok": true}')
    out = client(svc).structured(agent="t", system="s", user="u", schema=Ping)
    assert out.ok and svc.requests[-1]["body"]["response_format"] == {"type": "json_object"}
    assert "JSON schema:" in svc.requests[-1]["body"]["messages"][0]["content"]


def test_runaway_output_starts_over(svc):
    svc.answer('{"ticker": "SP', finish="length")
    svc.answer('{"ticker": "SPY", "ok": true}')
    client(svc).structured(agent="t", system="s", user="u", schema=Ping)
    assert "keep every text field" in svc.requests[-1]["body"]["messages"][-1]["content"]


def test_rate_limits_are_waited_out(svc):
    svc.replies.append((429, {"error": "slow down"}))
    svc.answer('{"ticker": "SPY", "ok": true}')
    assert client(svc).structured(agent="t", system="s", user="u", schema=Ping).ok


def test_a_bad_key_says_so(svc):
    svc.replies.append((401, {"error": "bad key"}))
    with pytest.raises(LLMError, match="refused the API key"):
        client(svc).structured(agent="t", system="s", user="u", schema=Ping)


def test_check_finds_the_model_and_needs_a_key(svc, monkeypatch):
    assert client(svc).check() == "test-model"
    monkeypatch.delenv(llm_mod.API_KEY_ENV, raising=False)
    with pytest.raises(LLMError, match="no API key"):
        OnlineLLM(LLMConfig(provider="openai", base_url=svc.url, api_key="")).check()
    with pytest.raises(LLMError, match="isn't offered"):
        OnlineLLM(LLMConfig(provider="openai", base_url=svc.url, model="nope", api_key="k")).check()


def test_key_from_the_environment(monkeypatch, cfg):
    monkeypatch.setenv(llm_mod.API_KEY_ENV, "from-env")
    cfg.llm.provider = "openai"
    m = make_llm(cfg)
    assert isinstance(m, OnlineLLM) and m.key == "from-env" and m.local is False
    cfg.llm.provider = "ollama"
    assert getattr(make_llm(cfg), "local", True) is True


def test_api_key_never_in_the_shared_config(tmp_path):
    (tmp_path / "config.toml").write_text('[llm]\nprovider = "openai"\napi_key = "secret"\n')
    with pytest.raises(ValueError, match="config.local.toml"):
        load_config(tmp_path / "config.toml")


def test_online_ai_sees_percentages_not_dollars():
    from etf_research.agents.overlap import OverlapAnalyst
    from etf_research.holdings import Holdings, Position
    from etf_research.overlap import Finding, OverlapReport
    from etf_research.portfolio import holdings_table
    from etf_research.schemas import OverlapReview

    h = Holdings([Position("IVV", value=7838.0), Position("VGT", value=3070.0), Position("SPAXX", value=92.0, cash=True)])
    table = holdings_table(h, 11000.0, amounts=False)
    assert "$" not in table and "71.3%" in table

    seen = {}

    class Fake:
        def structured(self, *, agent, system, user, schema, allowed_tickers=None, enums=None):
            seen["user"] = user
            return OverlapReview(summary="ok", advice=[])

    report = OverlapReport(total=11000.0, invested=10908.0, cash=92.0, weights={"IVV": 0.72, "VGT": 0.28}, pairs=[],
                           stocks=[], sectors=[], coverage=1.0, findings=[Finding(
                               "high", "duplicate", "IVV and VGT overlap",
                               "Owning both ($10,908, 99% of your invested money) adds paperwork.", ["IVV", "VGT"])])
    OverlapAnalyst(Fake()).run(report, table, amounts=False)
    assert "$" not in seen["user"] and "99% of your invested money" in seen["user"]


def test_job_command_exit_codes(cfg, monkeypatch, tmp_path):
    from etf_research import cli
    from etf_research.app import Engine

    (tmp_path / "config.toml").write_text("")
    ran = []

    def fake_run(self):
        ran.append(("morning", self.cfg.briefing.notify_morning))
        self._say("Done: today's picks are SPY and TLT.")

    def failing_brief(self, edition):
        self.error = "The news briefing failed: no headlines"

    monkeypatch.setattr(Engine, "_run", fake_run)
    monkeypatch.setattr(Engine, "_brief", failing_brief)
    assert cli.main(["--config", str(tmp_path / "config.toml"), "job", "morning"]) == 0
    assert ran == [("morning", False)], "no desktop notifications on a server"
    assert cli.main(["--config", str(tmp_path / "config.toml"), "job", "evening"]) == 1
    seen = []
    monkeypatch.setattr(Engine, "_run", lambda self: seen.append(self.cfg.mail.enabled))
    assert cli.main(["--config", str(tmp_path / "config.toml"), "job", "morning", "--no-email"]) == 0
    assert seen == [False], "a test run sends no emails"


def test_github_actions_templates_load(tmp_path):
    import pathlib
    import shutil

    here = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "github-actions"
    shutil.copy(here / "config.toml", tmp_path / "config.toml")
    cfg = load_config(tmp_path / "config.toml")
    assert cfg.llm.provider == "openai" and cfg.mail.enabled and not cfg.mail.password and not cfg.llm.api_key
    assert cfg.data.universe_file == "app/universe.toml"
    wf = (here / "dailypicks.yml").read_text(encoding="utf-8")
    for cron in ("45 13 * * *", "45 12 * * *", "10 21 * * *", "10 20 * * *"):
        assert wf.count(cron) == 2, f"schedule {cron} and its time-slot check must use the same string"
    assert "secrets.DAILYPICKS_LLM_API_KEY" in wf and "job \"$EDITION\"" in wf
    assert "automatic" in wf and "ref: main" in wf, "timer runs and current history"
    assert wf.count("vars.DAILYPICKS_SITE_PROJECT != ''") == 2, "nothing is published until the site is set up"
    assert "app/" in (here / "gitignore").read_text(encoding="utf-8")
