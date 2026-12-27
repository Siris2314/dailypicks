"""The desktop app: a local web dashboard plus a scheduler that runs the research every morning.

Started at login by `etf-research autostart install`. Serves http://127.0.0.1:8765 only (no login, so it
must never listen on a network address), waits for Ollama to come up after boot, and runs once a day.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import date, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any

from .config import Config
from .history import load_history
from .holdings import MAX_CSV_BYTES, Holdings, clear_holdings, from_manual, load_holdings, parse_csv, save_holdings
from .llm import LLMError, make_llm, model_name
from .report import REPORT_NAME
from .runner import run_once

log = logging.getLogger(__name__)
RETRY_AFTER_FAILURE_S = 30 * 60


class Engine:
    """Owns the run lifecycle. The HTTP handler and the scheduler both talk to it."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.running = False
        self.progress: list[dict[str, str]] = []
        self.error: str | None = None
        self.ollama_ok: bool | None = None
        self.next_attempt = 0.0
        self.started_at: str | None = None
        self.task = "picks"
        self.export_lock = threading.Lock()
        self.mail_error: str | None = None
        self.next_evening = 0.0

    # ---------------------------------------------------------------- scheduling

    def due(self) -> bool:
        if self.running or time.time() < self.next_attempt:
            return False
        last = (load_history(self.cfg.base_dir).get("last_run") or {}).get("date")
        return last != date.today().isoformat() and datetime.now().hour >= self.cfg.app.run_after_hour

    def evening_due(self, now: datetime | None = None) -> bool:
        from .briefing import briefings_dir
        now = now or datetime.now()
        b = self.cfg.briefing
        if not b.evening or self.running or time.time() < self.next_evening or now.hour < b.evening_hour:
            return False
        return not (briefings_dir(self.cfg) / f"{now.date().isoformat()}-evening.json").exists()

    def scheduler(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                if self.due():
                    self.start(reason="morning run")
                elif self.evening_due():
                    self.start_briefing("evening", reason="end of day")
            except Exception:  # never let the scheduler thread die
                log.exception("scheduler error")
            stop.wait(60)

    def _claim(self, task: str) -> bool:
        """Only one job uses the model at a time."""
        with self.lock:
            if self.running:
                return False
            self.running, self.error, self.progress, self.task = True, None, [], task
            self.started_at = datetime.now().isoformat(timespec="seconds")
            return True

    def start(self, reason: str) -> bool:
        if not self._claim("picks"):
            return False
        log.info("starting run (%s)", reason)
        threading.Thread(target=self._run, daemon=True, name="picks-run").start()
        return True

    def start_briefing(self, edition: str, reason: str) -> bool:
        if not self._claim("briefing"):
            return False
        log.info("writing the %s briefing (%s)", edition, reason)
        threading.Thread(target=self._brief, args=(edition,), daemon=True, name="briefing").start()
        return True

    # ---------------------------------------------------------------- mailing list

    def mail_edition(self, edition: str, force: bool = False) -> int:
        """Email an edition to everyone on the list who wants it. Automatic sends happen once a day per
        edition; force (the dashboard's Send now) sends again. Returns how many emails went."""
        from .briefing import load_briefing
        from .mailer import (MailError, evening_email, load_list, morning_email, recipients_for, save_list, send,
                             sender_from, test_email)
        from .subscribers import KVError, Recipient, Subscribers, kv_from_env, signup_url

        s = sender_from(self.cfg)
        if s is None:
            if force:
                from .mailer import setup_problem
                raise MailError(setup_problem(self.cfg) or "Email isn't set up.")
            return 0
        today = date.today().isoformat()
        data = load_list(self.cfg.base_dir)
        signup = signup_url(self.cfg)
        if edition == "test":
            send(s, [s.username], *test_email(signup))
            return 1
        if not force and (data["sent"].get(edition) or {}).get("date") == today \
                and not data["sent"][edition].get("error"):
            return 0
        kv = kv_from_env()
        if kv is not None:   # your list plus confirmed sign-ups, minus anyone who unsubscribed
            try:
                to = Subscribers(kv, signup).recipients(edition, data["recipients"])
            except KVError as exc:
                log.warning("sign-up list unavailable, sending to your own list only: %s", exc)
                self._say(f"Couldn't read the sign-up list ({exc}); sending to your own list only.")
                to = [Recipient(e) for e in recipients_for(data, edition)]
        else:
            to = [Recipient(e) for e in recipients_for(data, edition)]
        if not to:
            return 0
        if edition == "morning":
            report = self.latest()
            if not report or not report.get("picks"):
                raise MailError("There are no picks to send yet.")
            if any(not p.get("why_public") for p in report["picks"]):   # a report from before why_public
                from .pipeline import public_text
                h = load_holdings(self.cfg.base_dir)
                held = h.tickers if h else []
                for p in report["picks"]:
                    p["why_public"] = p.get("why_public") or public_text(p.get("why_today", ""), held, p["ticker"]) \
                        or p["headline"]
            subject, text, body = morning_email(report, load_briefing(self.cfg, "morning", report["day"]), signup)
        else:
            b = load_briefing(self.cfg, "evening")
            if not b:
                raise MailError("There's no end-of-day wrap to send yet.")
            subject, text, body = evening_email(b, signup)
        record = {"date": today, "at": datetime.now().isoformat(timespec="seconds")}
        try:
            n = send(s, to, subject, text, body)
            record["count"] = n
        except MailError as exc:
            record["error"] = str(exc)
            raise
        finally:
            data = load_list(self.cfg.base_dir)     # the list may have changed while sending
            data["sent"][edition] = record
            save_list(self.cfg.base_dir, data)
        return n

    def send_confirmations(self) -> int:
        """Email a confirmation link to everyone who signed up on the page and hasn't had one yet."""
        from .mailer import confirm_email, send, sender_from
        from .subscribers import (Recipient, action_link, kv_from_env, mark_confirmation_sent, pending_confirmations,
                                  signup_url)

        s, kv, signup = sender_from(self.cfg), kv_from_env(), signup_url(self.cfg)
        if s is None or kv is None or not signup:
            return 0
        sent = 0
        for email, meta, expiration in pending_confirmations(kv):
            send(s, [Recipient(email)], *confirm_email(action_link(signup, "confirm", email, meta["t"]), signup))
            mark_confirmation_sent(kv, email, meta, expiration)
            sent += 1
        if sent:
            self._say(f"Sent {sent} sign-up confirmation email{'s' if sent != 1 else ''}.")
        return sent

    def _auto_mail(self, edition: str) -> None:
        try:
            n = self.mail_edition(edition)
            if n:
                what = "today's picks" if edition == "morning" else "the end-of-day wrap"
                self._say(f"Emailed {what} to {n} {'person' if n == 1 else 'people'}.")
        except Exception as exc:  # email trouble never fails the run
            self.mail_error = str(exc)
            log.error("mailing list: %s", exc)
            self._say(f"Couldn't email the mailing list: {exc}")

    def _write_briefing(self, llm, edition: str, **kw) -> dict[str, Any]:
        from .briefing import build_briefing, notification_text, save_briefing
        from .notify import notify

        data = build_briefing(self.cfg, llm, edition, progress=self._say, **kw)
        save_briefing(self.cfg, data)
        b = self.cfg.briefing
        if (b.notify_evening if edition == "evening" else b.notify_morning):
            title, body = notification_text(data)
            if notify(title, body, f"http://127.0.0.1:{self.cfg.app.port}/#news"):
                self._say("Sent a desktop notification.")
        return data

    def _brief(self, edition: str) -> None:
        llm = None
        try:
            llm = self.wait_for_ollama()
            self._write_briefing(llm, edition)
            if edition == "evening":
                self._auto_mail("evening")
            self._say(f"Done: the {'end-of-day wrap' if edition == 'evening' else 'morning briefing'} is ready.")
        except Exception as exc:
            self.error = f"The news briefing failed: {exc}"
            if edition == "evening":
                self.next_evening = time.time() + RETRY_AFTER_FAILURE_S
            log.error("briefing failed:\n%s", traceback.format_exc())
        finally:
            if llm is not None and self.cfg.ollama.unload_after_run:
                if llm.unload():
                    self._say("Freed the GPU memory.")
            self.running = False

    def _say(self, msg: str) -> None:
        log.info("%s", msg)
        self.progress.append({"time": datetime.now().strftime("%H:%M:%S"), "message": msg})

    def wait_for_ollama(self):
        """The model, ready to use. At boot Ollama may take a while to start; an online service doesn't."""
        deadline = time.time() + self.cfg.app.ollama_wait_minutes * 60
        llm = make_llm(self.cfg)
        if not getattr(llm, "local", True):
            llm.check()
            self.ollama_ok = True
            return llm
        announced = False
        while True:
            try:
                llm.check()
                self.ollama_ok = True
                return llm
            except LLMError as exc:
                self.ollama_ok = False
                if "not pulled" in str(exc) or time.time() > deadline:
                    raise
                if not announced:
                    self._say("Waiting for Ollama to start...")
                    announced = True
                time.sleep(10)

    def _run(self) -> None:
        llm = None
        try:
            llm = self.wait_for_ollama()
            result, md, js = run_once(self.cfg, llm, progress=self._say)
            # the morning briefing reuses the headlines just read; after the evening hour the end-of-day
            # wrap covers the same news, so it's skipped
            if self.cfg.briefing.morning and result.headlines and datetime.now().hour < self.cfg.briefing.evening_hour:
                try:
                    self._write_briefing(llm, "morning", headlines=result.headlines)
                except Exception as exc:
                    log.error("morning briefing failed:\n%s", traceback.format_exc())
                    self._say(f"The morning briefing failed ({exc}); the picks are fine.")
            self._auto_mail("morning")
            self._say(f"Done: today's pick{'s are' if len(result.picks) > 1 else ' is'} "
                      f"{' and '.join(p.ticker for p in result.picks)}.")
        except LLMError as exc:
            self.error = str(exc)
            self.next_attempt = time.time() + RETRY_AFTER_FAILURE_S
            log.error("run failed: %s", exc)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self.next_attempt = time.time() + RETRY_AFTER_FAILURE_S
            log.error("run failed:\n%s", traceback.format_exc())
        finally:
            if llm is not None and self.cfg.ollama.unload_after_run:
                if llm.unload():
                    self._say("Freed the GPU memory.")
            self.running = False

    # ---------------------------------------------------------------- holdings

    def import_holdings(self, positions: list, source: str) -> dict[str, Any]:
        """Save holdings, return the overlap numbers right away, and have the overlap agent explain them
        in the background (it needs the model, which takes a little longer)."""
        from .portfolio import overlap_report, save_overlap

        h = Holdings(positions=positions, source=source)
        report, notes = overlap_report(self.cfg, h)
        save_holdings(self.cfg.base_dir, h)
        data = save_overlap(self.cfg.base_dir, report, notes, h)
        self.start_review()
        return data

    def start_review(self) -> bool:
        if not self._claim("review"):
            return False
        threading.Thread(target=self._review, daemon=True, name="holdings-review").start()
        return True

    def _review(self) -> None:
        from .portfolio import full_check

        llm = None
        try:
            h = load_holdings(self.cfg.base_dir)
            if h is None:
                return
            self._say("Overlap analyst is reviewing your holdings...")
            llm = self.wait_for_ollama()
            full_check(self.cfg, llm, h)
            self._say("Done: holdings reviewed.")
        except Exception as exc:
            self.error = f"Holdings review failed: {exc}"
            log.error("holdings review failed:\n%s", traceback.format_exc())
        finally:
            if llm is not None and self.cfg.ollama.unload_after_run:
                llm.unload()
            self.running = False

    # ---------------------------------------------------------------- plan (core + satellite)

    def plan(self) -> dict[str, Any]:
        from .allocation import PlanSettings, ROLE_NAMES, compare, load_settings, targets
        from .portfolio import load_overlap

        p = self.cfg.plan
        s = load_settings(self.cfg.base_dir, PlanSettings(p.risk, p.satellite_pct))
        out: dict[str, Any] = {"risk": s.risk, "satellite_pct": s.satellite_pct, "targets": targets(s),
                               "core": p.core, "names": ROLE_NAMES, "compare": None}
        ov = load_overlap(self.cfg.base_dir) if load_holdings(self.cfg.base_dir) else None
        if ov and ov.get("holdings"):
            out["compare"] = compare(ov["holdings"], s)
        return out

    # ---------------------------------------------------------------- data for the UI

    @property
    def reports_dir(self) -> Path:
        return self.cfg.path(self.cfg.output.reports_dir)

    def report_files(self) -> list[Path]:
        d = self.reports_dir
        if not d.exists():
            return []
        return sorted((p for p in d.glob("*.json") if REPORT_NAME.match(p.name)), reverse=True)

    def latest(self) -> dict[str, Any] | None:
        for p in self.report_files():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            data["report_json"] = p.name
            data["report_md"] = p.with_suffix(".md").name
            return data
        return None

    def history(self) -> list[dict[str, Any]]:
        out = []
        for p in self.report_files()[:90]:
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if "picks" not in d:  # a report from an older version of the app
                continue
            out.append({
                "generated": d.get("generated"), "as_of": d.get("as_of"),
                "mood": (d.get("brief") or {}).get("mood"),
                "picks": [{"ticker": x["ticker"], "headline": x["headline"]} for x in d["picks"]],
                "report_md": p.with_suffix(".md").name, "report_json": p.name,
            })
        return out

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running, "progress": self.progress[-30:], "error": self.error,
            "started_at": self.started_at, "ollama_ok": self.ollama_ok, "model": model_name(self.cfg),
            "last_run": load_history(self.cfg.base_dir).get("last_run"),
            "run_after_hour": self.cfg.app.run_after_hour, "task": self.task,
            "evening_hour": self.cfg.briefing.evening_hour,
        }


# -------------------------------------------------------------------- HTTP

def make_handler(engine: Engine, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}
    index_html = resources.files("etf_research").joinpath("web/index.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        server_version = "DailyPicks/1"

        def log_message(self, fmt, *args):  # route to logging instead of stderr
            log.debug("http: " + fmt, *args)

        # ---- helpers
        def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200):
            self._send(code, json.dumps(data, default=str).encode(), "application/json")

        def _local_only(self) -> bool:
            # blocks DNS-rebinding: a hostile site's domain pointed at 127.0.0.1 sends its own Host header
            if self.headers.get("Host") not in allowed_hosts:
                self._json({"error": "forbidden host"}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def _write_allowed(self) -> bool:
            # blocks other websites from posting here: they can't set a custom header without a CORS
            # preflight, which this server never approves, and their Origin wouldn't match
            origin = self.headers.get("Origin")
            if self.headers.get("X-ETF-App") != "1" or (origin and origin not in allowed_origins):
                self._json({"error": "forbidden"}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def _read_body(self) -> bytes | None:
            """Read the whole request body, so even a refusal can be answered cleanly (Windows resets the
            connection if a server replies while unread request data is still waiting). None if too large."""
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            limit = MAX_CSV_BYTES + 10_000 if self.path.startswith("/api/holdings") else 100_000
            if n < 0 or n > limit:
                return None
            return self.rfile.read(n)

        # ---- routes
        def do_GET(self):
            if not self._local_only():
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                return self._send(200, index_html, "text/html; charset=utf-8")
            if path == "/api/status":
                return self._json(engine.status())
            if path == "/api/latest":
                return self._json(engine.latest())
            if path == "/api/history":
                return self._json(engine.history())
            if path == "/api/plan":
                return self._json(engine.plan())
            if path == "/api/mail":
                from .mailer import load_list, setup_problem
                data = load_list(engine.cfg.base_dir)
                return self._json({"problem": setup_problem(engine.cfg), "sender": engine.cfg.mail.username,
                                   "recipients": data["recipients"], "sent": data["sent"]})
            if path == "/api/briefings":
                from .briefing import load_briefing
                return self._json({e: load_briefing(engine.cfg, e) for e in ("morning", "evening")})
            if path == "/api/holdings":
                from .portfolio import load_overlap
                return self._json(load_overlap(engine.cfg.base_dir) if load_holdings(engine.cfg.base_dir) else None)
            if path.startswith("/reports/"):
                name = path.rsplit("/", 1)[-1]
                f = engine.reports_dir / name
                if not REPORT_NAME.match(name) or not f.is_file():
                    return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                ctype = "text/markdown; charset=utf-8" if name.endswith(".md") else "application/json"
                return self._send(200, f.read_bytes(), ctype,
                                  {"Content-Disposition": f'attachment; filename="{name}"'})
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self):
            raw = self._read_body()
            if raw is None:
                self.close_connection = True
                return self._json({"error": "request too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            if not (self._local_only() and self._write_allowed()):
                return
            path = self.path.split("?", 1)[0]
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, json.JSONDecodeError):
                return self._json({"error": "invalid JSON"}, HTTPStatus.BAD_REQUEST)
            if path in ("/api/holdings/csv", "/api/holdings/manual"):
                try:
                    if path.endswith("csv"):
                        positions = parse_csv(str(body.get("csv", "")))
                        if not positions:
                            raise ValueError("No holdings found. The file needs a Symbol (or Ticker) column and a "
                                             "Shares or Value column.")
                        source = str(body.get("filename") or "CSV import")[:80]
                    else:
                        positions = from_manual(list(body.get("positions") or []))
                        if not positions:
                            raise ValueError("Add at least one holding.")
                        source = "entered by hand"
                    return self._json(engine.import_holdings(positions, source))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            if path == "/api/plan":
                from .allocation import PlanSettings, save_settings
                try:
                    save_settings(engine.cfg.base_dir, PlanSettings(str(body.get("risk", "")),
                                                                    float(body.get("satellite_pct", -1))))
                except (ValueError, TypeError) as exc:
                    return self._json({"error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
                return self._json(engine.plan())
            if path == "/api/holdings/clear":
                clear_holdings(engine.cfg.base_dir)
                (engine.cfg.base_dir / "overlap.json").unlink(missing_ok=True)
                return self._json({"cleared": True})
            if path in ("/api/mail/add", "/api/mail/remove", "/api/mail/send"):
                from . import mailer
                try:
                    if path.endswith("add"):
                        mailer.upsert(engine.cfg.base_dir, body.get("email", ""), bool(body.get("morning", True)),
                                      bool(body.get("evening", True)))
                    elif path.endswith("remove"):
                        mailer.remove(engine.cfg.base_dir, body.get("email", ""))
                    else:
                        edition = body.get("edition")
                        if edition not in ("morning", "evening", "test"):
                            raise ValueError("edition must be morning, evening or test")
                        return self._json({"sent": engine.mail_edition(edition, force=True)})
                except (ValueError, mailer.MailError) as exc:
                    return self._json({"error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
                data = mailer.load_list(engine.cfg.base_dir)
                return self._json({"recipients": data["recipients"], "sent": data["sent"]})
            if path == "/api/export":
                from .pdf import PdfError, clean_sections, find_browser, print_path, render_pdf
                try:
                    sections = clean_sections(body.get("sections"))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                browser = find_browser(engine.cfg.app.pdf_browser)
                if browser is None:   # the page falls back to the browser's own print dialog
                    return self._json({"error": "No Chrome, Edge, Chromium or Brave browser found to make the PDF.",
                                       "fallback": print_path(sections) + "&dialog=1"}, HTTPStatus.NOT_IMPLEMENTED)
                if not engine.export_lock.acquire(blocking=False):
                    return self._json({"error": "A PDF is already being made."}, HTTPStatus.CONFLICT)
                try:
                    pdf = render_pdf(f"http://127.0.0.1:{port}{print_path(sections)}", browser)
                except PdfError as exc:
                    log.warning("PDF export failed: %s", exc)
                    return self._json({"error": str(exc), "fallback": print_path(sections) + "&dialog=1"},
                                      HTTPStatus.NOT_IMPLEMENTED)
                finally:
                    engine.export_lock.release()
                day = ((engine.latest() or {}).get("day") or date.today().isoformat())[:10]
                return self._send(200, pdf, "application/pdf",
                                  {"Content-Disposition": f'attachment; filename="daily-picks-{day}.pdf"'})
            if path == "/api/briefing":
                edition = body.get("edition")
                if edition not in ("morning", "evening"):
                    return self._json({"error": "edition must be morning or evening"}, HTTPStatus.BAD_REQUEST)
                started = engine.start_briefing(edition, reason="requested from the app")
                return self._json({"started": started, "running": True})
            if path == "/api/run":
                started = engine.start(reason="requested from the app")
                return self._json({"started": started, "running": True})
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def _already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "api/status", timeout=3) as resp:
            return resp.status == 200 and b"running" in resp.read()
    except Exception:
        return False


def serve(cfg: Config, open_browser: bool | None = None, run_on_start: bool = True) -> int:
    cfg.validate()
    host, port = cfg.app.host, cfg.app.port
    url = f"http://{'127.0.0.1' if host in ('127.0.0.1', 'localhost') else host}:{port}/"
    open_browser = cfg.app.open_browser if open_browser is None else open_browser
    engine = Engine(cfg)
    try:
        server = ThreadingHTTPServer((host, port), make_handler(engine, port))
    except OSError:
        if _already_running(url):
            log.info("app already running at %s", url)
            if open_browser:
                webbrowser.open(url)
            return 0
        log.error("port %s is in use by another program; set [app] port in config.toml", port)
        return 1
    server.daemon_threads = True
    stop = threading.Event()
    if run_on_start:
        threading.Thread(target=engine.scheduler, args=(stop,), daemon=True, name="scheduler").start()
    log.info("ETF Research app running at %s", url)
    print(f"ETF Research is running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
    return 0
