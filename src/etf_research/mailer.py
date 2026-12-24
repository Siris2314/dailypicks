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
# Table layout with inline styles: what email apps (Gmail, Outlook, Apple Mail) render reliably.

FONT = "-apple-system,Segoe UI,Helvetica,Arial,sans-serif"
INK, BODY, MUTED, LINE, BRAND = "#0f1729", "#3d4657", "#6b7487", "#e4e7ed", "#2f55e4"
UP, DOWN = "#0b7a45", "#c3302a"
LINKS_PER_POINT = 2


def _e(v: Any) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def _url(u: str) -> str | None:
    return u if isinstance(u, str) and u.startswith(("https://", "http://")) else None


def _pct(v: float | None, digits: int = 1) -> str:
    return "n/a" if v is None else f"{v * 100:+.{digits}f}%"


def _color(v: float | None) -> str:
    return MUTED if v is None else (UP if v >= 0 else DOWN)


def _day(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%a, %b %d").replace(" 0", " ")


def _wrap(title: str, preheader: str, greeting: str, date_text: str, inner: str) -> str:
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>{_e(title)}</title></head>
<body style="margin:0;padding:0;background:#f1f3f6;font-family:{FONT};color:{INK};-webkit-text-size-adjust:100%">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{_e(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f1f3f6"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%">
<tr><td style="padding:0 6px 18px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
<td style="font-size:15px;font-weight:700;color:{INK}"><span style="display:inline-block;width:24px;height:24px;line-height:24px;text-align:center;border-radius:7px;background:{BRAND};color:#fff;font-size:13px;margin-right:8px;vertical-align:middle">D</span><span style="vertical-align:middle">Daily Picks</span></td>
<td align="right" style="font-size:13px;color:{MUTED}">{_e(date_text)}</td></tr></table></td></tr>
<tr><td style="padding:0 6px 16px;font-size:24px;line-height:1.3;font-weight:700;letter-spacing:-.01em">{_e(greeting)}</td></tr>
{inner}
<tr><td style="padding:22px 6px 8px;font-size:12px;line-height:1.6;color:{MUTED}">{_e(DISCLAIMER)}<br><br>
You're getting this because you're on someone's Daily Picks mailing list. Reply with "unsubscribe" to be taken off it.</td></tr>
</table></td></tr></table></body></html>"""


def _card(inner: str, label: str = "") -> str:
    lab = (f'<div style="font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:{MUTED};'
           f'margin-bottom:12px">{_e(label)}</div>') if label else ""
    return (f'<tr><td style="background:#ffffff;border:1px solid {LINE};border-radius:16px;padding:24px 24px 22px">'
            f'{lab}{inner}</td></tr><tr><td style="height:16px;line-height:16px">&nbsp;</td></tr>')


def _article(s: dict) -> str:
    """One tappable box per article: the source, then its headline."""
    u = _url(s.get("link", ""))
    inner = (f'<span style="display:block;font-size:11.5px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;'
             f'color:{MUTED};margin-bottom:2px">{_e(s.get("source", ""))}</span>'
             f'<span style="font-size:14px;line-height:1.4;color:{BRAND if u else BODY};font-weight:600">'
             f'{_e(s.get("title", ""))}{" &rsaquo;" if u else ""}</span>')
    box = f"display:block;padding:10px 14px;margin-top:8px;border:1px solid {LINE};border-radius:10px;background:#f8f9fb;text-decoration:none"
    return f'<a href="{_e(u)}" target="_blank" style="{box}">{inner}</a>' if u else f'<div style="{box}">{inner}</div>'


def _articles(items: list[dict], limit: int = LINKS_PER_POINT) -> str:
    """Clickable articles first; one without a link only when nothing else backs the point."""
    linked = [s for s in items if _url(s.get("link", ""))]
    return "".join(_article(s) for s in (linked or items)[:limit])


def _text_links(items: list[dict], limit: int = LINKS_PER_POINT) -> list[str]:
    items = [s for s in items if _url(s.get("link", ""))] or items
    return [f'  {s["source"]}: {s["title"]}' + (f'\n  {s["link"]}' if _url(s.get("link", "")) else "") for s in items[:limit]]


def _h(text: str, size: int = 17, top: int = 22) -> str:
    return f'<div style="font-size:{size}px;line-height:1.35;font-weight:700;color:{INK};margin:{top}px 0 4px">{_e(text)}</div>'


def _p(text: str, size: int = 15.5, color: str = BODY) -> str:
    return f'<div style="font-size:{size}px;line-height:1.6;color:{color}">{_e(text)}</div>'


def _moves(m: dict) -> tuple[str, list[str]]:
    cells = []
    for i in m["items"]:
        if i["kind"] == "yield":
            v, c = f'{i["last"]:.2f}%', INK
        elif i["kind"] == "level":
            v, c = f'{i["last"]:.1f}', INK
        else:
            v, c = _pct(i["change_pct"] / 100, 2), _color(i["change_pct"])
        cells.append(f'<td width="33%" style="padding:9px 10px;border:1px solid #eef0f4;font-size:12.5px;color:{MUTED}">'
                     f'{_e(i["label"])}<br><span style="font-size:15px;font-weight:700;color:{c}">{_e(v)}</span></td>')
    rows = "".join(f"<tr>{''.join(cells[k:k + 3])}</tr>" for k in range(0, len(cells), 3))
    html_ = (f'<div style="font-size:13px;color:{MUTED};margin:20px 0 8px">How markets moved, {_e(_day(m["session"]))} close</div>'
             f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">{rows}</table>')
    text = ["How markets moved: " + ", ".join(f'{i["label"]} {i["change_pct"]:+.2f}%' for i in m["items"] if i["kind"] == "price"), ""]
    return html_, text


def briefing_parts(b: dict, label: str | None = None) -> tuple[str, list[str]]:
    """The news briefing (see briefing.py) as one card, and as plain text."""
    by_n = {s["n"]: s for s in b.get("sources", [])}

    def cited(ns):
        return [by_n[n] for n in ns if n in by_n]

    h = [_h(b["headline"], 20, 0), '<div style="height:8px"></div>', _p(b["summary"]),
         _articles(cited(b.get("summary_cites", [])), 3)]
    t = [(label or b["label"]).upper(), "", b["headline"], "", b["summary"]] + _text_links(cited(b.get("summary_cites", [])), 3) + [""]
    m = b.get("moves")
    if m and m.get("items"):
        mh, mt = _moves(m)
        h.append(mh)
        t += mt
    for s in b.get("sections", []):
        h.append(f'<div style="font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:{MUTED};'
                 f'margin:28px 0 0;padding-bottom:8px;border-bottom:1px solid {LINE}">{_e(s["name"])}</div>')
        t += [s["name"].upper(), ""]
        for p in s["points"]:
            h += [_h(p["title"], 16.5, 16), _p(p["text"]), _articles(cited(p["cites"]))]
            t += [p["title"], p["text"]] + _text_links(cited(p["cites"])) + [""]
    for title, key in (("What it means for ETF investors", "for_investors"),
                       ("Watch today" if b.get("edition") == "morning" else "Watch tomorrow", "watch_next")):
        if b.get(key):
            h.append(f'<div style="margin-top:26px;padding:16px 18px;border-radius:12px;background:#f4f6fd;'
                     f'border-left:4px solid {BRAND}"><div style="font-size:15px;font-weight:700;color:{INK};margin-bottom:6px">{_e(title)}</div>'
                     + "".join(f'<div style="font-size:15px;line-height:1.6;color:{BODY};margin-top:6px">&bull; {_e(x["text"])}</div>'
                               for x in b[key]) + "</div>")
            t += [title.upper()] + [f'- {x["text"]}' for x in b[key]] + [""]
    return _card("".join(h), label or b["label"]), t


def _pick(p: dict, hmap: dict[str, dict], n: int, last: bool) -> tuple[str, list[str]]:
    m = p.get("numbers") or {}
    why = p.get("why_public") or ""
    price = f'${p["price"]:,.2f}' if p.get("price") else ""
    week = m.get("ret_1w")
    srcs = [hmap[i] for i in p.get("headline_ids", []) if i in hmap]
    fee = m.get("expense_pct")
    stats = (f'1 month <b style="color:{_color(m.get("ret_1m"))}">{_pct(m.get("ret_1m"))}</b> &nbsp;&middot;&nbsp; '
             f'1 year <b style="color:{_color(m.get("ret_12m"))}">{_pct(m.get("ret_12m"))}</b> &nbsp;&middot;&nbsp; '
             f'yearly fee <b style="color:{INK}">{"n/a" if fee is None else f"{fee:.2f}%"}</b>')
    h = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
         f'<td style="vertical-align:top"><span style="display:inline-block;font-size:11.5px;font-weight:800;letter-spacing:.08em;'
         f'color:{UP};background:#e3f5ea;border-radius:6px;padding:3px 8px;margin-bottom:6px">BUY</span><br>'
         f'<span style="font-size:30px;font-weight:800;letter-spacing:-.02em;color:{INK}">{_e(p["ticker"])}</span><br>'
         f'<span style="font-size:13px;color:{MUTED}">{_e(p.get("name", ""))}</span></td>'
         f'<td align="right" style="vertical-align:top;white-space:nowrap"><span style="font-size:19px;font-weight:700;color:{INK}">{_e(price)}</span><br>'
         + (f'<span style="font-size:13px;font-weight:600;color:{_color(week)}">{_pct(week)} this week</span>' if week is not None else "")
         + '</td></tr></table>'
         + _h(p["headline"], 17, 14)
         + (_p(why) if why and why != p["headline"] else "")
         + f'<div style="font-size:14px;line-height:1.6;color:{BODY};margin-top:10px"><b style="color:{DOWN}">What could go wrong:</b> {_e(p.get("risk", ""))}</div>'
         + f'<div style="font-size:13.5px;color:{BODY};margin-top:10px">{stats}</div>'
         + _articles(srcs)
         + ("" if last else f'<div style="height:1px;background:{LINE};margin:22px 0"></div>'))
    t = [f'{n}. BUY {p["ticker"]} ({p.get("name", "")}) {price}', p["headline"]]
    t += [why] if why and why != p["headline"] else []
    t += [f'What could go wrong: {p.get("risk", "")}',
          f'1 month {_pct(m.get("ret_1m"))} · 1 year {_pct(m.get("ret_12m"))} · fee {"n/a" if fee is None else f"{fee:.2f}%"}']
    return h, t + _text_links(srcs) + [""]


def morning_email(report: dict, briefing: dict | None) -> tuple[str, str, str]:
    """(subject, text, html): today's two picks first, then the morning news."""
    day = _day(report["day"])
    subject = f"Morning News ({day})"
    tickers = " and ".join(p["ticker"] for p in report["picks"])
    hmap = {h["id"]: h for h in report.get("headlines", [])}
    picks_html, text = [], [f"TODAY'S PICKS: BUY {tickers}", ""]
    for n, p in enumerate(report["picks"], 1):
        h, t = _pick(p, hmap, n, last=n == len(report["picks"]))
        picks_html.append(h)
        text += t
    rows = [_card("".join(picks_html), f"Today's picks: buy {tickers}")]
    if briefing:
        h, t = briefing_parts(briefing, "The morning news")
        rows.append(h)
        text += t
    else:
        brief = (report.get("brief") or {}).get("summary")
        if brief:
            rows.append(_card(_p(brief), "The market this morning"))
            text += ["THE MARKET THIS MORNING", brief, ""]
    text += [DISCLAIMER]
    pre = f"Today's picks: buy {tickers}. " + ((briefing or {}).get("headline") or "")
    return subject, "\n".join(text), _wrap(subject, pre[:150], "Good morning. Here are today's two picks.", day, "".join(rows))


def evening_email(briefing: dict) -> tuple[str, str, str]:
    day = _day(briefing["generated"][:10])
    subject = f"Evening News ({day})"
    h, t = briefing_parts(briefing, "The day's news")
    return (subject, "\n".join(t + [DISCLAIMER]),
            _wrap(subject, briefing["headline"][:150], "Good evening. Here's how today went.", day, h))


def test_email() -> tuple[str, str, str]:
    subject = "Daily Picks test email"
    body = "If you can read this, Daily Picks can send the morning and end-of-day emails."
    return subject, body + "\n\n" + DISCLAIMER, _wrap(subject, body, "It works.", _day(date.today().isoformat()), _card(_p(body)))
