"""Mailing list: today's picks with the morning briefing, and the end-of-day wrap, by email.

Sent from your own email account over encrypted SMTP, one message per person so nobody sees the other
addresses. The list lives in mailing_list.json on this computer (git ignores it). Emails never include your
holdings, plan, forecast or how the picks fit your portfolio, and pick explanations use the version with
anything about your holdings removed.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from datetime import date, datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

LIST_FILE = "mailing_list.json"
MAX_RECIPIENTS = 50
PASSWORD_ENV = "DAILYPICKS_SMTP_PASSWORD"
_EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
EDITIONS = ("morning", "evening")
DISCLAIMER = ("Not financial advice. Picks are made automatically by an AI model from free news feeds and market "
              "data that can be late or wrong. News-driven ideas are short-term bets; most investors do best with "
              "low-cost broad funds held for years.")


class MailError(RuntimeError):
    pass


# ---------------------------------------------------------------- the list

def valid_email(addr: str) -> str:
    a = str(addr or "").strip()
    if len(a) > 254 or not _EMAIL.match(a):
        raise ValueError(f"'{a[:60]}' isn't a valid email address.")
    return a.lower()


def load_list(base_dir: Path) -> dict[str, Any]:
    p = Path(base_dir) / LIST_FILE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    data.setdefault("recipients", [])
    data.setdefault("sent", {})          # edition -> {date, count, at, error?}
    return data


def save_list(base_dir: Path, data: dict[str, Any]) -> None:
    (Path(base_dir) / LIST_FILE).write_text(json.dumps(data, indent=2), encoding="utf-8")


def upsert(base_dir: Path, email: str, morning: bool = True, evening: bool = True) -> dict[str, Any]:
    email = valid_email(email)
    data = load_list(base_dir)
    for r in data["recipients"]:
        if r["email"] == email:
            r.update(morning=bool(morning), evening=bool(evening))
            break
    else:
        if len(data["recipients"]) >= MAX_RECIPIENTS:
            raise ValueError(f"The list is limited to {MAX_RECIPIENTS} people.")
        data["recipients"].append({"email": email, "morning": bool(morning), "evening": bool(evening),
                                   "added": date.today().isoformat()})
    save_list(base_dir, data)
    return data


def remove(base_dir: Path, email: str) -> dict[str, Any]:
    email = str(email or "").strip().lower()
    data = load_list(base_dir)
    data["recipients"] = [r for r in data["recipients"] if r["email"] != email]
    save_list(base_dir, data)
    return data


def recipients_for(data: dict[str, Any], edition: str) -> list[str]:
    return [r["email"] for r in data["recipients"] if r.get(edition)]


# ---------------------------------------------------------------- sending

@dataclass
class Sender:
    host: str
    port: int
    username: str
    password: str
    from_name: str


def sender_from(cfg) -> Sender | None:
    """None unless sending is switched on and fully set up."""
    m = cfg.mail
    password = os.environ.get(PASSWORD_ENV) or m.password
    if not (m.enabled and m.smtp_host and m.username and password):
        return None
    return Sender(m.smtp_host, int(m.smtp_port), m.username, password, m.from_name or "Daily Picks")


def setup_problem(cfg) -> str | None:
    m = cfg.mail
    if not m.enabled:
        return "Sending is off. Set enabled = true under [mail] in config.local.toml."
    if not m.smtp_host or not m.username:
        return "Set smtp_host and username (your email address) under [mail] in config.local.toml."
    if not (os.environ.get(PASSWORD_ENV) or m.password):
        return (f"Add your email app password: password = \"...\" under [mail] in config.local.toml, or the "
                f"{PASSWORD_ENV} environment variable.")
    return None


def build_message(s: Sender, to: str, subject: str, text: str, body_html: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((s.from_name, s.username))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=s.username.rsplit("@", 1)[-1])
    msg["List-Unsubscribe"] = f"<mailto:{s.username}?subject=unsubscribe>"
    msg.set_content(text)
    msg.add_alternative(body_html, subtype="html")
    return msg


def _login(server: smtplib.SMTP, user: str, password: str) -> None:
    """Log in with one method. smtplib's login() tries a second method after a refusal, and servers such as
    Gmail close the connection after a failed login, which turns "wrong password" into a confusing
    "connection unexpectedly closed"."""
    server.ehlo_or_helo_if_needed()
    offered = str(server.esmtp_features.get("auth", "")).upper().split()
    mech = next((m for m in ("PLAIN", "LOGIN") if m in offered), None)
    if mech is None:
        server.login(user, password)
        return
    server.user, server.password = user, password
    server.auth(mech, getattr(server, f"auth_{mech.lower()}"), initial_response_ok=mech == "PLAIN")


def send(s: Sender, to: list[str], subject: str, text: str, body_html: str, timeout: float = 30) -> int:
    """One message per recipient over TLS (port 465) or STARTTLS (any other port). Returns how many went."""
    if not to:
        return 0
    ctx = ssl.create_default_context()   # verifies the server's certificate with the system's trust store
    try:
        if s.port == 465:
            server = smtplib.SMTP_SSL(s.host, s.port, timeout=timeout, context=ctx)
        else:
            server = smtplib.SMTP(s.host, s.port, timeout=timeout)
            server.starttls(context=ctx)      # never send the password or mail unencrypted
        with server:
            _login(server, s.username, s.password)
            for addr in to:
                server.send_message(build_message(s, addr, subject, text, body_html))
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError("The email server refused the login. For Gmail and most providers, use an app "
                        "password rather than your normal password.") from exc
    except smtplib.SMTPServerDisconnected as exc:
        raise MailError("The email server closed the connection. Check the app password; if it's right and this "
                        "keeps happening, security software that scans outgoing email may be cutting it.") from exc
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        raise MailError(f"Couldn't send email: {type(exc).__name__}: {exc}") from exc
    return len(to)


# ---------------------------------------------------------------- the emails

def _e(v: Any) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def _url(u: str) -> str | None:
    return u if isinstance(u, str) and u.startswith(("https://", "http://")) else None


def _pct(v: float | None, digits: int = 1) -> str:
    return "n/a" if v is None else f"{v * 100:+.{digits}f}%"


def _color(v: float | None) -> str:
    return "#5b6475" if v is None else ("#0e8a4f" if v >= 0 else "#c8322b")


def _wrap(title: str, preheader: str, inner: str) -> str:
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{_e(title)}</title></head>
<body style="margin:0;padding:0;background:#f5f6f8;font-family:Segoe UI,Helvetica,Arial,sans-serif;color:#0f1729">
<span style="display:none;max-height:0;overflow:hidden">{_e(preheader)}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f5f6f8"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%">
<tr><td style="padding:0 4px 14px;font-size:14px;font-weight:700"><span style="display:inline-block;width:22px;height:22px;line-height:22px;text-align:center;border-radius:6px;background:#3b5bff;color:#fff;font-size:12px;margin-right:8px">D</span>Daily Picks</td></tr>
{inner}
<tr><td style="padding:18px 4px;font-size:11.5px;line-height:1.5;color:#7a8396">{_e(DISCLAIMER)}<br><br>
You're getting this because you're on someone's Daily Picks mailing list. Reply with "unsubscribe" to be taken off it.</td></tr>
</table></td></tr></table></body></html>"""


def _card(inner: str) -> str:
    return (f'<tr><td style="background:#ffffff;border:1px solid #e6e8ee;border-radius:14px;padding:22px 24px">'
            f'{inner}</td></tr><tr><td style="height:14px"></td></tr>')


def _links(items: list[dict]) -> str:
    out = []
    for s in items:
        u = _url(s.get("link", ""))
        label = _e(s.get("source", ""))
        out.append(f'<a href="{_e(u)}" style="color:#3b5bff;text-decoration:none;font-size:12px;font-weight:600">{label}</a>'
                   if u else f'<span style="color:#7a8396;font-size:12px;font-weight:600">{label}</span>')
    return (' <span style="color:#b8bfcc">·</span> '.join(out)) if out else ""


def briefing_parts(b: dict) -> tuple[str, list[str]]:
    """HTML rows and text lines for a news briefing (see briefing.py)."""
    by_n = {s["n"]: s for s in b.get("sources", [])}

    def cited(ns):
        return [by_n[n] for n in ns if n in by_n]

    h = [f'<div style="font-size:11.5px;font-weight:700;letter-spacing:.06em;color:#7a8396;text-transform:uppercase">'
         f'{_e(b["label"])}</div><div style="font-size:20px;font-weight:700;line-height:1.3;margin:6px 0 8px">'
         f'{_e(b["headline"])}</div><div style="font-size:14.5px;line-height:1.55;color:#4a5468">{_e(b["summary"])}</div>'
         f'<div style="margin-top:6px">{_links(cited(b.get("summary_cites", [])))}</div>']
    t = [b["label"].upper(), b["headline"], "", b["summary"], ""]
    m = b.get("moves")
    if m and m.get("items"):
        cells = []
        for i in m["items"]:
            if i["kind"] == "yield":
                v, c = f'{i["last"]:.2f}%', "#0f1729"
            elif i["kind"] == "level":
                v, c = f'{i["last"]:.1f}', "#0f1729"
            else:
                v, c = _pct(i["change_pct"] / 100, 2), _color(i["change_pct"])
            cells.append(f'<td style="padding:6px 8px;border:1px solid #eef0f4;font-size:12px;color:#7a8396">{_e(i["label"])}'
                         f'<br><b style="font-size:14px;color:{c}">{_e(v)}</b></td>')
        rows = "".join(f"<tr>{''.join(cells[k:k + 4])}</tr>" for k in range(0, len(cells), 4))
        h.append(f'<div style="margin:16px 0 4px;font-size:12px;color:#7a8396">How markets moved ({_e(m["session"])} close)</div>'
                 f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">{rows}</table>')
        t.append("How markets moved: " + ", ".join(
            f'{i["label"]} {i["change_pct"]:+.2f}%' for i in m["items"] if i["kind"] == "price"))
        t.append("")
    for s in b.get("sections", []):
        h.append(f'<div style="margin:18px 0 6px;font-size:11.5px;font-weight:700;letter-spacing:.06em;color:#7a8396;'
                 f'text-transform:uppercase;border-bottom:1px solid #eef0f4;padding-bottom:4px">{_e(s["name"])}</div>')
        t.append(s["name"].upper())
        for p in s["points"]:
            h.append(f'<div style="font-size:14px;line-height:1.55;color:#4a5468;margin:8px 0"><b style="color:#0f1729">'
                     f'{_e(p["title"])}.</b> {_e(p["text"])} {_links(cited(p["cites"]))}</div>')
            t.append(f'- {p["title"]}. {p["text"]}')
        t.append("")
    for title, key in (("What it means for ETF investors", "for_investors"),
                       ("Watch today" if b.get("edition") == "morning" else "Watch tomorrow", "watch_next")):
        if b.get(key):
            h.append(f'<div style="margin:18px 0 6px;font-size:13px;font-weight:700">{_e(title)}</div>')
            h += [f'<div style="font-size:14px;line-height:1.55;color:#4a5468;margin:6px 0">• {_e(x["text"])} '
                  f'{_links(cited(x["cites"]))}</div>' for x in b[key]]
            t += [title.upper()] + [f'- {x["text"]}' for x in b[key]] + [""]
    t.append("Sources:")
    t += [f'{s["n"]}. {s["source"]}: {s["title"]} {s.get("link") or ""}'.rstrip() for s in b.get("sources", [])]
    return _card("".join(h)), t


def _pick_card(p: dict, hmap: dict[str, dict], n: int) -> tuple[str, list[str]]:
    m = p.get("numbers") or {}
    why = p.get("why_public") or p.get("headline") or ""
    price = f'${p["price"]:,.2f}' if p.get("price") else ""
    srcs = [hmap[i] for i in p.get("headline_ids", []) if i in hmap]
    fee = m.get("expense_pct")
    stats = (f'1 month <b style="color:{_color(m.get("ret_1m"))}">{_pct(m.get("ret_1m"))}</b> &nbsp;·&nbsp; '
             f'1 year <b style="color:{_color(m.get("ret_12m"))}">{_pct(m.get("ret_12m"))}</b> &nbsp;·&nbsp; '
             f'fee <b>{"n/a" if fee is None else f"{fee:.2f}%"}</b>')
    h = (f'<div style="font-size:11.5px;font-weight:700;letter-spacing:.06em;color:#7a8396">PICK {n:02d} '
         f'<span style="color:#0e8a4f;background:#e5f6ed;border-radius:5px;padding:2px 7px;margin-left:6px">BUY</span></div>'
         f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:6px"><tr>'
         f'<td style="font-size:30px;font-weight:800;letter-spacing:-.02em">{_e(p["ticker"])}</td>'
         f'<td align="right" style="font-size:18px;font-weight:700">{_e(price)}</td></tr></table>'
         f'<div style="font-size:13px;color:#7a8396;margin-bottom:10px">{_e(p.get("name", ""))}</div>'
         f'<div style="font-size:16px;font-weight:650;line-height:1.4;margin-bottom:8px">{_e(p["headline"])}</div>'
         f'<div style="font-size:14px;line-height:1.55;color:#4a5468">{_e(why)}</div>'
         f'<div style="font-size:13px;color:#4a5468;margin:12px 0">{stats}</div>'
         f'<div style="font-size:13.5px;line-height:1.5;color:#4a5468;margin:6px 0"><b style="color:#0f1729">What it is:</b> {_e(p.get("what_it_is", ""))}</div>'
         f'<div style="font-size:13.5px;line-height:1.5;color:#4a5468;margin:6px 0"><b style="color:#c8322b">What could go wrong:</b> {_e(p.get("risk", ""))}</div>'
         + (f'<div style="margin-top:8px;font-size:13px;color:#4a5468">Based on: {_links(srcs)}</div>' if srcs else ""))
    t = [f'PICK {n}: BUY {p["ticker"]} ({p.get("name", "")}) {price}', p["headline"], why,
         f'1 month {_pct(m.get("ret_1m"))} · 1 year {_pct(m.get("ret_12m"))} · fee {"n/a" if fee is None else f"{fee:.2f}%"}',
         f'What it is: {p.get("what_it_is", "")}', f'What could go wrong: {p.get("risk", "")}']
    t += [f'Source: {s["source"]}: {s["title"]} {s.get("link") or ""}'.rstrip() for s in srcs]
    return _card(h), t + [""]


def morning_email(report: dict, briefing: dict | None) -> tuple[str, str, str]:
    """(subject, text, html) for today's picks plus the morning briefing."""
    day = datetime.fromisoformat(report["day"]).strftime("%a %b %d")
    tickers = " and ".join(p["ticker"] for p in report["picks"])
    subject = f"Daily Picks · {day}: {tickers}"
    hmap = {h["id"]: h for h in report.get("headlines", [])}
    brief = report.get("brief") or {}
    rows = [_card(f'<div style="font-size:24px;font-weight:750;letter-spacing:-.02em">Today\'s picks: {_e(tickers)}</div>'
                  f'<div style="font-size:14.5px;line-height:1.55;color:#4a5468;margin-top:8px">{_e(brief.get("summary", ""))}</div>')]
    text = [f"TODAY'S PICKS: {tickers}", brief.get("summary", ""), ""]
    for n, p in enumerate(report["picks"], 1):
        h, t = _pick_card(p, hmap, n)
        rows.append(h)
        text += t
    if briefing:
        h, t = briefing_parts(briefing)
        rows.append(h)
        text += [""] + t
    text += ["", DISCLAIMER]
    return subject, "\n".join(text), _wrap(subject, brief.get("summary", "")[:140], "".join(rows))


def evening_email(briefing: dict) -> tuple[str, str, str]:
    day = datetime.fromisoformat(briefing["generated"]).strftime("%a %b %d")
    subject = f"Daily Picks · End of day, {day}: {briefing['headline']}"[:160]
    h, t = briefing_parts(briefing)
    return subject, "\n".join(t + ["", DISCLAIMER]), _wrap(subject, briefing["summary"][:140], h)


def test_email() -> tuple[str, str, str]:
    subject = "Daily Picks · test email"
    body = "If you can read this, Daily Picks can send the morning and end-of-day emails."
    return subject, body + "\n\n" + DISCLAIMER, _wrap(subject, body, _card(f'<div style="font-size:15px">{_e(body)}</div>'))
