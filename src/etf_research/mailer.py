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


UNSUBSCRIBE = "%%UNSUBSCRIBE%%"   # replaced in each message with that person's own unsubscribe link


def _recipient(r) -> tuple[str, str | None]:
    return (r, None) if isinstance(r, str) else (r.email, r.unsubscribe_url)


def build_message(s: Sender, to, subject: str, text: str, body_html: str) -> EmailMessage:
    """One person's message. `to` is an address or a subscribers.Recipient with their unsubscribe link."""
    addr, unsub = _recipient(to)
    mailto = f"mailto:{s.username}?subject=unsubscribe"
    msg = EmailMessage()
    msg["From"] = formataddr((s.from_name, s.username))
    msg["To"] = addr
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=s.username.rsplit("@", 1)[-1])
    if unsub:   # RFC 8058: mail apps show their own one-click "Unsubscribe" button
        msg["List-Unsubscribe"] = f"<{unsub}>, <{mailto}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    else:
        msg["List-Unsubscribe"] = f"<{mailto}>"
    msg.set_content(text.replace(UNSUBSCRIBE, unsub or mailto))
    msg.add_alternative(body_html.replace(UNSUBSCRIBE, html.escape(unsub or mailto, quote=True)), subtype="html")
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


def send(s: Sender, to: list, subject: str, text: str, body_html: str, timeout: float = 30) -> int:
    """One message per recipient (addresses or subscribers.Recipient) over TLS (port 465) or STARTTLS (any other
    port). Returns how many went."""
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

FONT = "-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"
INK, BODY, MUTED, LINE, BRAND, SOFT = "#0f1729", "#3d4657", "#6b7487", "#e4e7ed", "#2f55e4", "#f4f6fd"
UP, DOWN = "#0b7a45", "#c3302a"
LINKS_PER_POINT = 2
TAGLINE = "Two ETF ideas a day, and the news behind them."
EDITION_LABEL = {"morning": "Morning News", "evening": "Evening News"}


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


def _long_day(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%A, %B %d, %Y").replace(" 0", " ")


def _label(text: str, color: str = MUTED) -> str:
    return (f'<div style="font-size:11.5px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;'
            f'color:{color};margin-bottom:12px">{_e(text)}</div>')


def _card(inner: str, label: str = "", pad: str = "24px 26px 22px", bg: str = "#ffffff") -> str:
    return (f'<tr><td style="background:{bg};border:1px solid {LINE};border-radius:14px;padding:{pad}">'
            f'{_label(label) if label else ""}{inner}</td></tr><tr><td style="height:16px;line-height:16px">&nbsp;</td></tr>')


def _h(text: str, size: float = 17, top: int = 22) -> str:
    return f'<div style="font-size:{size}px;line-height:1.35;font-weight:700;color:{INK};margin:{top}px 0 4px">{_e(text)}</div>'


def _p(text: str, size: float = 15.5, color: str = BODY) -> str:
    return f'<div style="font-size:{size}px;line-height:1.6;color:{color}">{_e(text)}</div>'


def _article(s: dict) -> str:
    """One tappable box per article: the source, then its headline."""
    u = _url(s.get("link", ""))
    inner = (f'<span style="display:block;font-size:11px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;'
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


def _wrap(title: str, preheader: str, edition: str, day_iso: str, inner: str, signup: str | None,
          note: str | None = None) -> str:
    """The frame every email shares: masthead, the content, then sharing, unsubscribe and the disclaimer."""
    label = EDITION_LABEL.get(edition, "Daily Picks")
    share = ""
    if signup:
        share = _card(
            f'<div style="font-size:17px;font-weight:700;color:{INK};margin-bottom:6px">Know someone who\'d like this?</div>'
            f'<div style="font-size:14.5px;line-height:1.6;color:{BODY};margin-bottom:16px">Forward this email, or send '
            f'them the sign-up page. It\'s free, and every email has a one-click unsubscribe.</div>'
            f'<a href="{_e(signup)}" target="_blank" style="display:inline-block;background:{BRAND};color:#ffffff;'
            f'font-size:15px;font-weight:700;text-decoration:none;padding:11px 20px;border-radius:9px">Sign up for Daily Picks</a>',
            bg=SOFT)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light"><title>{_e(title)}</title></head>
<body style="margin:0;padding:0;background:#eef0f4;font-family:{FONT};color:{INK};-webkit-text-size-adjust:100%">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{_e(preheader)}&#8199;&#847;&#8199;&#847;&#8199;&#847;</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eef0f4"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%">
<tr><td style="padding:0 4px 14px;border-bottom:2px solid {INK}">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
  <td style="vertical-align:bottom"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:8px;background:{BRAND};color:#fff;font-size:15px;font-weight:800;margin-right:10px;vertical-align:middle">D</span><span style="font-size:22px;font-weight:800;letter-spacing:-.02em;color:{INK};vertical-align:middle">Daily Picks</span></td>
  <td align="right" style="vertical-align:bottom;white-space:nowrap"><div style="font-size:11.5px;font-weight:800;letter-spacing:.09em;text-transform:uppercase;color:{BRAND}">{_e(label)}</div>
  <div style="font-size:13px;color:{MUTED};margin-top:2px">{_e(_long_day(day_iso))}</div></td></tr></table></td></tr>
<tr><td style="padding:10px 4px 20px;font-size:13px;color:{MUTED}">{_e(TAGLINE)}</td></tr>
{inner}{share}
<tr><td style="padding:12px 6px 6px;font-size:12px;line-height:1.65;color:{MUTED}">
<b style="color:{BODY}">Not financial advice.</b> {_e(DISCLAIMER.removeprefix("Not financial advice. "))}<br><br>
{_e(note) if note else f'You&#39;re receiving Daily Picks because you signed up or were added by its owner. <a href="{UNSUBSCRIBE}" style="color:{MUTED};text-decoration:underline">Unsubscribe</a>'}{f' &middot; <a href="{_e(signup)}" style="color:{MUTED};text-decoration:underline">Sign up</a>' if signup else ""}</td></tr>
</table></td></tr></table></body></html>"""


def _text_footer(signup: str | None) -> list[str]:
    out = ["", "-" * 60]
    if signup:
        out += ["Know someone who'd like this? Forward this email, or send them the sign-up page:", signup, ""]
    out += [DISCLAIMER, "", f"Unsubscribe: {UNSUBSCRIBE}"]
    return out


def _move_line(m: dict | None) -> tuple[str, str]:
    """('S&P 500 +0.79% · Nasdaq +0.53% · 10-yr 5.03% · VIX 14.8' as HTML, and as text)."""
    if not m or not m.get("items"):
        return "", ""
    want = {"SPY": "S&P 500", "QQQ": "Nasdaq", "^TNX": "10-yr", "^VIX": "VIX"}
    h, t = [], []
    for i in m["items"]:
        if i["ticker"] not in want:
            continue
        if i["kind"] == "price":
            v = _pct(i["change_pct"] / 100, 2)
            h.append(f'{want[i["ticker"]]} <b style="color:{_color(i["change_pct"])}">{_e(v)}</b>')
        else:
            v = f'{i["last"]:.2f}%' if i["kind"] == "yield" else f'{i["last"]:.1f}'
            h.append(f'{want[i["ticker"]]} <b style="color:{INK}">{_e(v)}</b>')
        t.append(f'{want[i["ticker"]]} {v}')
    return " &nbsp;&middot;&nbsp; ".join(h), " · ".join(t)


def _glance(rows: list[tuple[str, str]], text_rows: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """The 'At a glance' box: a few labelled lines at the top."""
    cells = "".join(
        f'<tr><td style="padding:7px 0;border-top:1px solid #e3e7f5;width:118px;vertical-align:top;font-size:12px;'
        f'font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:{MUTED}">{_e(k)}</td>'
        f'<td style="padding:7px 0;border-top:1px solid #e3e7f5;font-size:14.5px;line-height:1.55;color:{BODY}">{v}</td></tr>'
        for k, v in rows if v)
    h = _card(f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{cells}</table>', "At a glance",
              pad="20px 24px 14px", bg=SOFT)
    t = ["AT A GLANCE"] + [f"{k}: {v}" for k, v in text_rows if v] + [""]
    return h, t


def _top_points(b: dict | None, n: int = 3) -> list[str]:
    """The first point of each news section, most important sections first, as short lines."""
    if not b:
        return []
    out = []
    for s in b.get("sections", []):
        if s.get("points"):
            out.append(s["points"][0]["title"])
    return out[:n]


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
    html_ = (f'<div style="font-size:13px;color:{MUTED};margin:22px 0 8px">How markets moved, {_e(_day(m["session"]))} close</div>'
             f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">{rows}</table>')
    text = ["How markets moved: " + ", ".join(f'{i["label"]} {i["change_pct"]:+.2f}%' for i in m["items"] if i["kind"] == "price"), ""]
    return html_, text


def briefing_parts(b: dict, label: str | None = None) -> tuple[str, list[str]]:
    """The news briefing (see briefing.py) as one card, and as plain text."""
    by_n = {s["n"]: s for s in b.get("sources", [])}

    def cited(ns):
        return [by_n[n] for n in ns if n in by_n]

    h = [_h(b["headline"], 21, 0), '<div style="height:8px"></div>', _p(b["summary"]),
         _articles(cited(b.get("summary_cites", [])), 3)]
    t = [(label or b["label"]).upper(), "", b["headline"], "", b["summary"]] + _text_links(cited(b.get("summary_cites", [])), 3) + [""]
    m = b.get("moves")
    if m and m.get("items"):
        mh, mt = _moves(m)
        h.append(mh)
        t += mt
    for s in b.get("sections", []):
        h.append(f'<div style="font-size:11.5px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:{BRAND};'
                 f'margin:30px 0 0;padding-bottom:8px;border-bottom:1px solid {LINE}">{_e(s["name"])}</div>')
        t += [s["name"].upper(), ""]
        for p in s["points"]:
            h += [_h(p["title"], 16.5, 16), _p(p["text"]), _articles(cited(p["cites"]))]
            t += [p["title"], p["text"]] + _text_links(cited(p["cites"])) + [""]
    for title, key in (("What it means for ETF investors", "for_investors"),
                       ("What to watch today" if b.get("edition") == "morning" else "What to watch tomorrow", "watch_next")):
        if b.get(key):
            h.append(f'<div style="margin-top:26px;padding:16px 18px;border-radius:12px;background:{SOFT};'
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
    stat = lambda k, v, c=INK: (f'<td style="padding:8px 10px;background:#f8f9fb;border:1px solid #eef0f4;font-size:11px;'   # noqa: E731
                                f'font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:{MUTED}">{k}<br>'
                                f'<span style="font-size:15px;letter-spacing:0;text-transform:none;color:{c}">{v}</span></td>')
    stats = ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin-top:14px"><tr>'
             + stat("1 month", _pct(m.get("ret_1m")), _color(m.get("ret_1m")))
             + stat("1 year", _pct(m.get("ret_12m")), _color(m.get("ret_12m")))
             + stat("Yearly fee", "n/a" if fee is None else f"{fee:.2f}%") + "</tr></table>")
    h = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
         f'<td style="vertical-align:top"><span style="display:inline-block;font-size:11px;font-weight:800;letter-spacing:.09em;'
         f'color:{MUTED};margin-right:6px">PICK {n}</span><span style="display:inline-block;font-size:11px;font-weight:800;letter-spacing:.09em;'
         f'color:{UP};background:#e3f5ea;border-radius:5px;padding:3px 8px">BUY</span><br>'
         f'<span style="font-size:32px;font-weight:800;letter-spacing:-.02em;line-height:1.25;color:{INK}">{_e(p["ticker"])}</span><br>'
         f'<span style="font-size:13px;color:{MUTED}">{_e(p.get("name", ""))}</span></td>'
         f'<td align="right" style="vertical-align:top;white-space:nowrap"><span style="font-size:20px;font-weight:700;color:{INK}">{_e(price)}</span><br>'
         + (f'<span style="font-size:13px;font-weight:600;color:{_color(week)}">{_pct(week)} this week</span>' if week is not None else "")
         + '</td></tr></table>'
         + _h(p["headline"], 17.5, 14)
         + (_p(why) if why and why != p["headline"] else "")
         + stats
         + f'<div style="font-size:14px;line-height:1.6;color:{BODY};margin-top:12px"><b style="color:{INK}">What it holds:</b> {_e(p.get("what_it_is", ""))}</div>'
         + f'<div style="font-size:14px;line-height:1.6;color:{BODY};margin-top:6px"><b style="color:{DOWN}">What could go wrong:</b> {_e(p.get("risk", ""))}</div>'
         + _articles(srcs)
         + ("" if last else f'<div style="height:1px;background:{LINE};margin:24px 0"></div>'))
    t = [f'PICK {n}: BUY {p["ticker"]} ({p.get("name", "")}) {price}', p["headline"]]
    t += [why] if why and why != p["headline"] else []
    t += [f'1 month {_pct(m.get("ret_1m"))} · 1 year {_pct(m.get("ret_12m"))} · fee {"n/a" if fee is None else f"{fee:.2f}%"}',
          f'What it holds: {p.get("what_it_is", "")}', f'What could go wrong: {p.get("risk", "")}']
    return h, t + _text_links(srcs) + [""]


def morning_email(report: dict, briefing: dict | None, signup: str | None = None) -> tuple[str, str, str]:
    """(subject, text, html): at a glance, today's picks, then the morning news."""
    day = _day(report["day"])
    subject = f"Morning News ({day})"
    picks = report["picks"]
    tickers = " and ".join(p["ticker"] for p in picks)
    hmap = {h["id"]: h for h in report.get("headlines", [])}
    mh, mt = _move_line((briefing or {}).get("moves"))
    points = _top_points(briefing) or [((report.get("brief") or {}).get("summary") or "")[:160]]
    picks_h = " &nbsp;&middot;&nbsp; ".join(f'<b style="color:{UP}">BUY</b> <b style="color:{INK}">{_e(p["ticker"])}</b>' for p in picks)
    gh, gt = _glance([("Today's picks", picks_h), ("Markets", mh),
                      ("What matters", "<br>".join(f"&bull; {_e(x)}" for x in points if x))],
                     [("Today's picks", " · ".join(f"BUY {p['ticker']}" for p in picks)), ("Markets", mt),
                      ("What matters", "; ".join(x for x in points if x))])
    picks_html, text = [], [f"DAILY PICKS · MORNING NEWS · {_long_day(report['day'])}", TAGLINE, ""] + gt + ["TODAY'S PICKS", ""]
    for n, p in enumerate(picks, 1):
        h, t = _pick(p, hmap, n, last=n == len(picks))
        picks_html.append(h)
        text += t
    rows = [gh, _card("".join(picks_html), "Today's picks")]
    if briefing:
        h, t = briefing_parts(briefing, "The morning news")
        rows.append(h)
        text += t
    text += _text_footer(signup)
    pre = f"Today's picks: buy {tickers}. " + ((briefing or {}).get("headline") or "")
    return subject, "\n".join(text), _wrap(subject, pre[:150], "morning", report["day"], "".join(rows), signup)


def evening_email(briefing: dict, signup: str | None = None) -> tuple[str, str, str]:
    day_iso = briefing["generated"][:10]
    subject = f"Evening News ({_day(day_iso)})"
    mh, mt = _move_line(briefing.get("moves"))
    points = _top_points(briefing)
    gh, gt = _glance([("Markets today", mh), ("What happened", "<br>".join(f"&bull; {_e(x)}" for x in points))],
                     [("Markets today", mt), ("What happened", "; ".join(points))])
    h, t = briefing_parts(briefing, "The day's news")
    text = [f"DAILY PICKS · EVENING NEWS · {_long_day(day_iso)}", TAGLINE, ""] + gt + t + _text_footer(signup)
    return subject, "\n".join(text), _wrap(subject, briefing["headline"][:150], "evening", day_iso, gh + h, signup)


def confirm_email(link: str, signup: str | None = None) -> tuple[str, str, str]:
    """Sent after someone signs up on the page: they're only added once they confirm."""
    subject = "Confirm your Daily Picks subscription"
    body = (_h("One click to confirm", 21, 0) + '<div style="height:8px"></div>'
            + _p("Someone, hopefully you, asked to get Daily Picks: two ETF ideas each morning and a wrap of the "
                 "day's market news each evening. Confirm and the next edition comes to this address.")
            + f'<div style="margin:20px 0 8px"><a href="{_e(link)}" target="_blank" style="display:inline-block;background:{BRAND};'
              f'color:#ffffff;font-size:15px;font-weight:700;text-decoration:none;padding:12px 22px;border-radius:9px">'
              f'Confirm my subscription</a></div>'
            + _p("Didn't ask for this? Ignore this email and nothing happens.", 13.5, MUTED))
    text = ["Confirm your Daily Picks subscription", "",
            "Someone, hopefully you, asked to get Daily Picks. Confirm here:", link, "",
            "Didn't ask for this? Ignore this email and nothing happens.", "", DISCLAIMER]
    return subject, "\n".join(text), _wrap(subject, "Confirm your subscription to Daily Picks", "", date.today().isoformat(),
                                          _card(body), None,
                                          note="You're receiving this because this address was entered on the Daily Picks sign-up page.")


def test_email(signup: str | None = None) -> tuple[str, str, str]:
    subject = "Daily Picks test email"
    body = "If you can read this, Daily Picks can send the morning and end-of-day emails."
    return (subject, body + "\n" + "\n".join(_text_footer(signup)),
            _wrap(subject, body, "", date.today().isoformat(), _card(_p(body)), signup))
