"""Newsletter sign-ups: merging the owner's list with confirmed sign-ups, unsubscribes, personal unsubscribe
links and one-click headers, confirmation emails, and the KV REST client's requests."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from etf_research import mailer, subscribers as sb
from etf_research.app import Engine

from .test_mail import BRIEFING, REPORT, FakeSMTP, mail_cfg, smtp  # noqa: F401  (fixtures)


class FakeKV:
    def __init__(self, keys=None):
        self.keys = dict(keys or {})   # name -> metadata
        self.puts, self.deletes = [], []

    def list(self, prefix):
        return [{"name": k, "metadata": m, "expiration": 9_999_999_999} for k, m in self.keys.items() if k.startswith(prefix)]

    def put(self, key, metadata=None, value="1", expiration=None):
        self.keys[key] = metadata
        self.puts.append((key, metadata, expiration))

    def delete(self, key):
        self.keys.pop(key, None)
        self.deletes.append(key)


OWNER = [{"email": "owner-pick@example.com", "morning": True, "evening": False},
         {"email": "both@example.com", "morning": True, "evening": True}]


def test_recipients_merge_owner_list_and_signups_minus_unsubscribed():
    kv = FakeKV({"sub:fan@example.com": {"t": "tok-fan", "m": True, "e": False},
                 "sub:evening-only@example.com": {"t": "tok-ev", "m": False, "e": True},
                 "sub:gone@example.com": {"t": "tok-gone", "m": True, "e": True},
                 "unsub:gone@example.com": {"at": "x"},
                 "unsub:both@example.com": {"at": "x"}})
    s = sb.Subscribers(kv, "https://signup.example")
    morning = s.recipients("morning", OWNER)
    assert [r.email for r in morning] == ["fan@example.com", "owner-pick@example.com"], "unsubscribed people are skipped"
    fan = next(r for r in morning if r.email == "fan@example.com")
    assert fan.unsubscribe_url == "https://signup.example/unsubscribe?e=fan%40example.com&t=tok-fan"
    owner = next(r for r in morning if r.email == "owner-pick@example.com")
    assert owner.unsubscribe_url.startswith("https://signup.example/unsubscribe?e=owner-pick%40example.com&t=")
    assert kv.keys["sub:owner-pick@example.com"]["src"] == "owner", "people you added get an unsubscribe token too"
    assert [r.email for r in s.recipients("evening", OWNER)] == ["evening-only@example.com"]


def test_each_message_gets_its_own_unsubscribe_link_and_one_click_header():
    s = mailer.Sender("smtp.example", 587, "me@example.com", "pw", "Daily Picks")
    subject, text, body = mailer.evening_email(BRIEFING, "https://signup.example")
    msg = mailer.build_message(s, sb.Recipient("a@example.com", "https://signup.example/unsubscribe?e=a%40example.com&t=T1"),
                               subject, text, body)
    html_part = msg.get_body(("html",)).get_content()
    assert 'href="https://signup.example/unsubscribe?e=a%40example.com&amp;t=T1"' in html_part
    assert mailer.UNSUBSCRIBE not in html_part and mailer.UNSUBSCRIBE not in msg.get_body(("plain",)).get_content()
    assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert msg["List-Unsubscribe"].startswith("<https://signup.example/unsubscribe?")
    plain = mailer.build_message(s, "b@example.com", subject, text, body)
    assert plain["List-Unsubscribe-Post"] is None and "mailto:me@example.com?subject=unsubscribe" in plain.get_body(("html",)).get_content()


def test_newsletter_layout_has_masthead_glance_and_sharing():
    subject, text, body = mailer.morning_email(REPORT, BRIEFING | {"edition": "morning", "label": "Morning briefing"},
                                               "https://signup.example")
    assert subject == "Morning News (Wed, Dec 23)"
    for piece in ("Daily Picks", "Morning News", "Wednesday, December 23, 2026", "At a glance", "Today&#x27;s picks",
                  "Sign up for Daily Picks", 'href="https://signup.example"', "Not financial advice."):
        assert piece in body, piece
    assert body.index("At a glance") < body.index("What could go wrong") < body.index("Chips slid."), "glance, picks, news"
    assert "Tech falls" in body.split("What could go wrong")[0], "the day's main points are in the glance box"
    assert "https://signup.example" in text and "Unsubscribe:" in text
    _, _, no_signup = mailer.morning_email(REPORT, None, None)
    assert "Sign up for Daily Picks" not in no_signup


def test_confirmation_email_has_the_link_and_no_unsubscribe():
    subject, text, body = mailer.confirm_email("https://signup.example/confirm?e=x%40y.com&t=abc")
    assert subject == "Confirm your Daily Picks subscription"
    assert 'href="https://signup.example/confirm?e=x%40y.com&amp;t=abc"' in body and "confirm?e=x%40y.com&t=abc" in text
    assert mailer.UNSUBSCRIBE not in body and "sign-up page" in body


def test_engine_sends_to_signups_and_confirmations(smtp, mail_cfg, monkeypatch):  # noqa: F811
    kv = FakeKV({"sub:fan@example.com": {"t": "tok-fan", "m": True, "e": True},
                 "pending:new@example.com": {"t": "tok-new", "m": True, "e": True, "sent": False},
                 "pending:old@example.com": {"t": "tok-old", "m": True, "e": True, "sent": True}})
    monkeypatch.setattr(sb, "kv_from_env", lambda: kv)
    monkeypatch.setenv(sb.ENV_SIGNUP, "https://signup.example")
    import etf_research.briefing as br
    monkeypatch.setattr(br, "load_briefing", lambda cfg, edition, day=None: BRIEFING)
    e = Engine(mail_cfg)
    assert e.send_confirmations() == 1, "only sign-ups that haven't had their email yet"
    confirm = smtp.instances[-1].sent[0]
    assert confirm["To"] == "new@example.com" and "Confirm" in confirm["Subject"]
    assert "confirm?e=new%40example.com&t=tok-new" in confirm.get_body(("plain",)).get_content()
    assert kv.keys["pending:new@example.com"]["sent"] is True
    assert e.mail_edition("evening") == 1
    msg = smtp.instances[-1].sent[0]
    assert msg["To"] == "fan@example.com" and msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_without_cloudflare_settings_nothing_changes(smtp, mail_cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sb, "kv_from_env", lambda: None)
    mailer.upsert(mail_cfg.base_dir, "friend@example.com", morning=False, evening=True)
    import etf_research.briefing as br
    monkeypatch.setattr(br, "load_briefing", lambda cfg, edition, day=None: BRIEFING)
    e = Engine(mail_cfg)
    assert e.send_confirmations() == 0
    assert e.mail_edition("evening") == 1
    assert smtp.instances[-1].sent[0]["To"] == "friend@example.com"


class FakeCloudflare:
    def __init__(self):
        self.requests = []
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                svc.requests.append(("GET", self.path, self.headers.get("Authorization"), b""))
                first_page = "cursor=" not in self.path
                name = "sub:a@example.com" if first_page else "sub:b@example.com"
                self._reply({"success": True, "result": [{"name": name, "metadata": {"t": "x"}}],
                             "result_info": {"cursor": "c2" if first_page else ""}})

            def do_PUT(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                svc.requests.append(("PUT", self.path, self.headers.get("Content-Type"), body))
                self._reply({"success": True})

            def do_DELETE(self):
                svc.requests.append(("DELETE", self.path, None, b""))
                self._reply({"success": True})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def test_kv_client_requests(monkeypatch):
    cf = FakeCloudflare()
    monkeypatch.setattr(sb, "API", f"http://127.0.0.1:{cf.srv.server_address[1]}/client/v4")
    kv = sb.KV("tok", "acct", "ns")
    names = [k["name"] for k in kv.list("sub:")]
    assert names == ["sub:a@example.com", "sub:b@example.com"], "follows the cursor to the next page"
    assert cf.requests[0][1].startswith("/client/v4/accounts/acct/storage/kv/namespaces/ns/keys?prefix=sub%3A")
    assert cf.requests[0][2] == "Bearer tok"
    kv.put("sub:a@example.com", {"t": "abc"}, expiration=2_000_000_000)
    method, path, ctype, body = cf.requests[-1]
    assert path.startswith("/client/v4/accounts/acct/storage/kv/namespaces/ns/values/sub%3Aa%40example.com?expiration=")
    assert ctype.startswith("multipart/form-data") and b'name="metadata"' in body and b'{"t": "abc"}' in body
    kv.delete("sub:a@example.com")
    assert cf.requests[-1][0] == "DELETE"
    cf.srv.shutdown()
    cf.srv.server_close()


def test_settings_come_from_the_environment(monkeypatch, cfg):
    for k in (sb.ENV_TOKEN, sb.ENV_ACCOUNT, sb.ENV_NAMESPACE, sb.ENV_SIGNUP):
        monkeypatch.delenv(k, raising=False)
    assert sb.kv_from_env() is None and sb.signup_url(cfg) is None
    monkeypatch.setenv(sb.ENV_TOKEN, "t")
    monkeypatch.setenv(sb.ENV_ACCOUNT, "a")
    monkeypatch.setenv(sb.ENV_NAMESPACE, "n")
    monkeypatch.setenv(sb.ENV_SIGNUP, "https://signup.example/")
    assert sb.kv_from_env() == sb.KV("t", "a", "n")
    assert sb.signup_url(cfg) == "https://signup.example"
    monkeypatch.setenv(sb.ENV_SIGNUP, "http://insecure.example")
    assert sb.signup_url(cfg) is None, "only https sign-up links"
