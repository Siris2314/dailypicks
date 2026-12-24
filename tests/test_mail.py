"""Mailing list: the list, encrypted sending (with a fake server), what the emails contain and leave out,
once-a-day automatic sends, and the password rule."""
from __future__ import annotations

import json

import pytest

from etf_research import mailer
from etf_research.app import Engine
from etf_research.config import load_config
from etf_research.pipeline import public_text

from .test_app import call, server  # noqa: F401  (fixture)


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    esmtp_features = {"auth": " LOGIN PLAIN XOAUTH2"}

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.tls, self.login_as, self.sent = host, port, context is not None, None, []
        self.mechs = []
        FakeSMTP.instances.append(self)

    def ehlo_or_helo_if_needed(self):
        pass

    def auth_plain(self, challenge=None):
        return "x"

    def auth(self, mech, fn, initial_response_ok=True):
        self.mechs.append(mech)
        self.login(self.user, self.password)

    def starttls(self, context=None):
        self.tls = context is not None

    def login(self, user, password):
        assert self.tls, "never log in before the connection is encrypted"
        self.login_as = (user, password)

    def send_message(self, msg):
        self.sent.append(msg)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


@pytest.fixture
def mail_cfg(cfg):
    cfg.mail.enabled, cfg.mail.username, cfg.mail.password = True, "me@example.com", "app-password"
    return cfg


REPORT = {
    "day": "2026-12-23", "brief": {"summary": "Inflation is sticky."},
    "headlines": [{"id": "N1", "title": "Prices stay high", "source": "Wire", "link": "https://example.com/1"}],
    "picks": [{"ticker": "SCHD", "name": "Schwab U.S. Dividend Equity ETF", "price": 34.19,
               "headline": "Dividend payers hold up when rates stay high",
               "why_today": "Rates are high. You own IVV and VGT heavily.", "why_public": "Rates are high.",
               "what_it_is": "About 100 dividend payers.", "risk": "It can lag in a rally.",
               "numbers": {"ret_1m": 0.008, "ret_12m": 0.285, "expense_pct": 0.06}, "headline_ids": ["N1"],
               "fit": {"label": "owned", "label_text": "Add to a fund you own", "reason": "You already own it (8%)."}}],
}

BRIEFING = {
    "edition": "evening", "label": "End of day", "generated": "2026-12-23T17:05:00-05:00",
    "headline": "Stocks <dip> on chip rules", "summary": "Tech fell.", "summary_cites": [1],
    "sections": [{"key": "markets", "name": "Markets", "points": [{"title": "Tech falls", "text": "Chips slid.", "cites": [1]}]}],
    "for_investors": [{"text": "Chip funds may stay volatile.", "cites": [1]}], "watch_next": [],
    "sources": [{"n": 1, "source": "Wire", "title": "Chips slide", "link": "https://example.com/c"}],
    "moves": {"session": "2026-12-23", "items": [{"ticker": "SPY", "label": "S&P 500", "kind": "price", "change_pct": -0.38}],
              "sectors": []},
}


def test_list_add_update_remove(cfg):
    mailer.upsert(cfg.base_dir, "Friend@Example.com", morning=True, evening=False)
    mailer.upsert(cfg.base_dir, "friend@example.com", morning=True, evening=True)
    data = mailer.load_list(cfg.base_dir)
    assert [(r["email"], r["morning"], r["evening"]) for r in data["recipients"]] == [("friend@example.com", True, True)]
    assert mailer.recipients_for(data, "evening") == ["friend@example.com"]
    mailer.remove(cfg.base_dir, "FRIEND@example.com")
    assert mailer.load_list(cfg.base_dir)["recipients"] == []


@pytest.mark.parametrize("bad", ["not-an-email", "a@b", "x@example.com\nBcc: everyone@example.com", "a" * 250 + "@x.com"])
def test_rejects_bad_addresses(cfg, bad):
    with pytest.raises(ValueError):
        mailer.upsert(cfg.base_dir, bad)


def test_one_encrypted_message_per_person(smtp, mail_cfg):
    s = mailer.sender_from(mail_cfg)
    n = mailer.send(s, ["a@example.com", "b@example.com"], "Subject", "text", "<p>html</p>")
    server = smtp.instances[0]
    assert n == 2 and server.tls and server.login_as == ("me@example.com", "app-password")
    assert server.mechs == ["PLAIN"], "one login method only, so a wrong password reads as a refusal"
    assert [m["To"] for m in server.sent] == ["a@example.com", "b@example.com"], "nobody sees the other addresses"
    assert server.sent[0]["List-Unsubscribe"] == "<mailto:me@example.com?subject=unsubscribe>"


def test_morning_email_leaves_out_your_portfolio():
    subject, text, body = mailer.morning_email(REPORT, BRIEFING | {"edition": "morning", "label": "Morning briefing"})
    assert subject == "Morning News (Wed, Dec 23)"
    assert body.index("SCHD") < body.index("Chips slid."), "the recommendation comes before the news"
    for out in (text, body):
        assert "Rates are high." in out and "IVV" not in out and "VGT" not in out
        assert "Add to a fund you own" not in out and "You already own it" not in out and "BUY MORE" not in out
        assert "Chips slid." in out, "the morning briefing comes along"
    assert 'href="https://example.com/1"' in body, "sources are links"


def test_evening_email_escapes_text():
    subject, text, body = mailer.evening_email(BRIEFING)
    assert subject == "Evening News (Wed, Dec 23)"
    assert 'href="https://example.com/c"' in body and "Chips slide" in body, "articles show their headline as the link"
    assert "Stocks &lt;dip&gt; on chip rules" in body and "<dip>" not in body
    assert "S&P 500 -0.38%" in text and "https://example.com/c" in text


def test_public_text_drops_sentences_about_your_holdings():
    t = "Rates are staying high. SCHD fits this. You own IVV and VGT heavily; this adds stability. Its fee is low."
    assert public_text(t, ["IVV", "VGT", "SCHD"], "SCHD") == "Rates are staying high. SCHD fits this. Its fee is low."
    assert public_text("It adds to your existing exposure.", [], "X") == ""


def test_automatic_sends_happen_once_a_day(smtp, mail_cfg, monkeypatch):
    mailer.upsert(mail_cfg.base_dir, "friend@example.com", morning=False, evening=True)
    e = Engine(mail_cfg)
    import etf_research.briefing as br
    monkeypatch.setattr(br, "load_briefing", lambda cfg, edition, day=None: BRIEFING)
    assert e.mail_edition("evening") == 1
    assert e.mail_edition("evening") == 0, "already sent today"
    assert e.mail_edition("evening", force=True) == 1, "Send now sends again"
    assert e.mail_edition("morning") == 0, "nobody wants the morning email"
    sent = mailer.load_list(mail_cfg.base_dir)["sent"]["evening"]
    assert sent["count"] == 1 and "error" not in sent


def test_nothing_is_sent_until_set_up(smtp, cfg):
    mailer.upsert(cfg.base_dir, "friend@example.com")
    assert Engine(cfg).mail_edition("morning") == 0 and not smtp.instances
    with pytest.raises(mailer.MailError, match="enabled = true"):
        Engine(cfg).mail_edition("test", force=True)


def test_password_never_in_the_shared_config(tmp_path):
    (tmp_path / "config.toml").write_text('[mail]\nenabled = true\npassword = "secret"\n')
    with pytest.raises(ValueError, match="config.local.toml"):
        load_config(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text('[mail]\nenabled = true\nusername = "me@example.com"\n')
    (tmp_path / "config.local.toml").write_text('[mail]\npassword = "secret"\n')
    assert load_config(tmp_path / "config.toml").mail.password == "secret"


def test_password_from_the_environment(cfg, monkeypatch):
    cfg.mail.enabled, cfg.mail.username = True, "me@example.com"
    assert mailer.sender_from(cfg) is None
    monkeypatch.setenv(mailer.PASSWORD_ENV, "from-env")
    assert mailer.sender_from(cfg).password == "from-env"


def test_mail_endpoints(server):  # noqa: F811
    engine, url = server
    code, _ = call(url + "/api/mail/add", {"email": "friend@example.com"})
    assert code == 403, "needs the app's header"
    code, body = call(url + "/api/mail/add", {"email": "friend@example.com", "evening": False}, {"X-ETF-App": "1"})
    assert code == 200 and json.loads(body)["recipients"][0]["evening"] is False
    code, body = call(url + "/api/mail")
    d = json.loads(body)
    assert d["problem"] and "enabled = true" in d["problem"] and len(d["recipients"]) == 1
    code, body = call(url + "/api/mail/send", {"edition": "test"}, {"X-ETF-App": "1"})
    assert code == 422
    code, body = call(url + "/api/mail/add", {"email": "nope"}, {"X-ETF-App": "1"})
    assert code == 422


def test_a_cut_connection_gets_a_plain_explanation(monkeypatch, mail_cfg):
    class Cut(FakeSMTP):
        def login(self, user, password):
            raise mailer.smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
    monkeypatch.setattr(mailer.smtplib, "SMTP", Cut)
    with pytest.raises(mailer.MailError, match="Check the app password"):
        mailer.send(mailer.sender_from(mail_cfg), ["a@example.com"], "s", "t", "<p>h</p>")
