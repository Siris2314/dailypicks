"""The local web app (HTTP layer, security checks) and the autostart entries."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from etf_research import autostart
from etf_research.app import Engine, make_handler
from etf_research.history import save_history
from etf_research.pipeline import run_picks
from etf_research.report import write_reports

from .conftest import make_headlines
from .test_pipeline import TODAY, FakeLLM


@pytest.fixture
def server(cfg):
    engine = Engine(cfg)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = srv.server_address[1]
    srv.RequestHandlerClass = make_handler(engine, port)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield engine, f"http://127.0.0.1:{port}"
    srv.shutdown()
    srv.server_close()


def call(url, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    h = {"Content-Type": "application/json", **(headers or {})}
    for attempt in (1, 2):   # Windows (and antivirus) sometimes drop the first connection to a new local port
        req = urllib.request.Request(url, data=data, headers=h, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except (ConnectionResetError, TimeoutError, urllib.error.URLError):
            if attempt == 2:
                raise


def test_serves_dashboard_and_status(server):
    _, url = server
    code, body = call(url + "/")
    assert code == 200 and b"Daily Picks" in body
    code, body = call(url + "/api/status")
    st = json.loads(body)
    assert code == 200 and st["running"] is False and st["last_run"] is None


def test_rejects_foreign_host_header(server):
    _, url = server
    code, _ = call(url + "/api/status", headers={"Host": "evil.example:8765"})
    assert code == 403


def test_run_needs_app_header_and_local_origin(server):
    engine, url = server
    started = []
    engine.start = lambda reason: started.append(reason) or True
    good = {"X-ETF-App": "1"}
    assert call(url + "/api/run", {})[0] == 403
    assert call(url + "/api/run", {}, {**good, "Origin": "https://evil.example"})[0] == 403
    assert started == []
    code, body = call(url + "/api/run", {}, good)
    assert code == 200 and json.loads(body)["started"] and started == ["requested from the app"]


def test_latest_history_and_report_download(server, cfg, bundle):
    engine, url = server
    assert json.loads(call(url + "/api/latest")[1]) is None
    r = run_picks(cfg, FakeLLM(), data=bundle, headlines=make_headlines(), today=TODAY)
    md, js = write_reports(r, engine.reports_dir)
    latest = json.loads(call(url + "/api/latest")[1])
    assert latest["report_json"] == js.name and latest["picks"][0]["ticker"] == "GLD"
    hist = json.loads(call(url + "/api/history")[1])
    assert hist[0]["report_md"] == md.name and hist[0]["picks"][0]["ticker"] == "GLD"
    code, body = call(url + "/reports/" + md.name)
    assert code == 200 and b"Not financial advice" in body
    assert call(url + "/reports/..%2Fpicks_history.json")[0] == 404
    assert call(url + "/reports/picks_history.json")[0] == 404


def test_due_once_per_day(cfg):
    from datetime import date

    engine = Engine(cfg)
    cfg.app.run_after_hour = 0
    assert engine.due()
    save_history(cfg.base_dir, {"picks": [], "last_run": {"date": date.today().isoformat()}})
    assert not engine.due()


@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
def test_autostart_entries(system, tmp_path):
    cfg_file = tmp_path / "my folder" / "config.toml"
    text = autostart.entry_content(cfg_file, system=system, python=tmp_path / "py" / "pythonw.exe")
    path = str(cfg_file.resolve())
    if system == "Linux":  # desktop entries escape backslashes (Windows paths when the test runs on Windows)
        path = path.replace("\\", "\\\\")
    assert "etf_research" in text and "app" in text and path in text
    if system == "Windows":
        assert ', 0, False' in text  # hidden window
        assert f'""{cfg_file.resolve()}""' in text  # path with a space is quoted
    if system == "Linux":
        assert text.startswith("[Desktop Entry]") and "Exec=\"" in text
    if system == "Darwin":
        assert "<key>RunAtLoad</key><true/>" in text


def test_autostart_install_and_remove(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(autostart.platform, "system", lambda: "Linux")
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("")
    path = autostart.install(cfg_file)
    assert path.exists() and autostart.status()[0]
    assert autostart.remove() == path and not autostart.status()[0]


def test_autostart_replaces_the_pre_rename_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(autostart.platform, "system", lambda: "Linux")
    old = autostart.entry_path(legacy=True)
    old.parent.mkdir(parents=True)
    old.write_text("[Desktop Entry]\n")
    assert autostart.status() == (True, old)
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("")
    new = autostart.install(cfg_file)
    assert new.name == "dailypicks.desktop" and new.exists() and not old.exists()


class _FakeLLM:
    def __init__(self):
        self.unloaded = 0

    def unload(self):
        self.unloaded += 1
        return True


@pytest.mark.parametrize("fails", [False, True])
def test_run_frees_gpu_memory_afterwards(cfg, monkeypatch, fails):
    import etf_research.app as app_mod

    llm = _FakeLLM()
    engine = Engine(cfg)
    monkeypatch.setattr(engine, "wait_for_ollama", lambda: llm)

    def fake_run_once(cfg_, llm_, progress):
        if fails:
            raise RuntimeError("boom")
        return type("R", (), {"picks": [type("P", (), {"ticker": "SPY"})()], "headlines": []})(), None, None

    monkeypatch.setattr(app_mod, "run_once", fake_run_once)
    engine.running = True
    engine._run()
    assert llm.unloaded == 1 and engine.running is False
    assert any(p["message"] == "Freed the GPU memory." for p in engine.progress)
    cfg.ollama.unload_after_run = False
    engine._run()
    assert llm.unloaded == 1, "the setting turns it off"


def test_unload_asks_ollama_to_drop_the_model():
    from etf_research.config import OllamaConfig
    from etf_research.llm import OllamaLLM

    llm = OllamaLLM(OllamaConfig(model="qwen3:8b"))
    calls = []
    llm.client = type("C", (), {"generate": lambda self, **kw: calls.append(kw)})()
    assert llm.unload() and calls == [{"model": "qwen3:8b", "prompt": "", "keep_alive": 0}]
    llm.client = type("C", (), {"generate": lambda self, **kw: (_ for _ in ()).throw(ConnectionError())})()
    assert llm.unload() is False


def test_plan_endpoint(server):
    engine, url = server
    d = json.loads(call(url + "/api/plan")[1])
    assert d["risk"] == "medium" and d["satellite_pct"] == 15 and d["compare"] is None
    assert d["targets"] == {"us": 47.6, "intl": 20.4, "bonds": 17.0, "satellite": 15.0}
    good = {"X-ETF-App": "1"}
    assert call(url + "/api/plan", {"risk": "high", "satellite_pct": 10})[0] == 403
    code, body = call(url + "/api/plan", {"risk": "high", "satellite_pct": 10}, good)
    assert code == 200 and json.loads(body)["targets"]["bonds"] == 4.5
    assert json.loads(call(url + "/api/plan")[1])["risk"] == "high", "the choice is saved"
    assert call(url + "/api/plan", {"risk": "high", "satellite_pct": 80}, good)[0] == 422
