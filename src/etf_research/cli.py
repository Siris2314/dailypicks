"""Command line: `dailypicks setup | app | run | brief | plan | holdings | news | scan | check | autostart` (also `etf-research`)."""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import Config, load_config


def _apply_overrides(cfg: Config, args: argparse.Namespace) -> Config:
    if getattr(args, "model", None):
        if cfg.llm.provider == "openai":
            cfg.llm.model = args.model
        else:
            cfg.ollama.model = args.model
    if getattr(args, "host", None):
        cfg.ollama.host = args.host
    if getattr(args, "num_ctx", None):
        cfg.ollama.num_ctx = args.num_ctx
    if getattr(args, "think", False):
        cfg.ollama.think = True
    if getattr(args, "picks", None):
        cfg.picks.per_day = args.picks
    if getattr(args, "port", None):
        cfg.app.port = args.port
    cfg.validate()
    return cfg


def _say(msg: str) -> None:
    if sys.stderr is not None:
        print(msg, file=sys.stderr, flush=True)


def _setup_logging(cfg: Config, verbose: bool, to_file: bool) -> None:
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:  # None when started windowless (pythonw) at login
        handlers.append(logging.StreamHandler())
    if to_file:
        logs = cfg.path("logs")
        logs.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(logs / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO if (verbose or to_file) else logging.WARNING, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("yfinance").setLevel(logging.WARNING)


# ---------------------------------------------------------------- commands

def cmd_app(cfg: Config, args) -> int:
    from .app import serve
    return serve(cfg, open_browser=False if args.no_browser else None, run_on_start=not args.no_auto_run)


def cmd_run(cfg: Config, args) -> int:
    from .llm import LLMError, make_llm
    from .runner import run_once

    llm = make_llm(cfg)
    try:
        llm.check()
        result, md, js = run_once(cfg, llm, refresh=args.refresh, progress=_say)
    except (LLMError, ValueError) as exc:
        _say(f"Run failed: {exc}")
        return 1
    finally:
        if cfg.ollama.unload_after_run:
            llm.unload()
    if result.brief:
        print(f"\n{result.brief.summary}")
    for p in result.picks:
        print(f"\nBUY {p.ticker}: {p.headline}\n  {p.why_today}\n  Risk: {p.risk}")
    s = result.track_summary
    if s.get("count"):
        print(f"\nPast picks: {s['count']}, average {s['avg_ret'] * 100:+.1f}% vs S&P 500 {s['avg_spy'] * 100:+.1f}%")
    print(f"\nReport: {md}\nNot financial advice; read the report's caveats.")
    return 0


def cmd_setup(cfg: Config, args) -> int:
    import subprocess

    from . import hardware
    from .config import LOCAL_CONFIG

    hw = hardware.detect()
    vram = args.vram if args.vram is not None else hw.vram_gb
    if hw.gpu:
        print(f"GPU: {hw.gpu}, {hw.vram_gb:g} GB available to models")
    else:
        print("No NVIDIA GPU or Apple silicon found." + ("" if args.vram else
              " If you have one, run again with --vram <GB>."))
    tier = hardware.recommend(vram)
    model = args.model or tier.model
    print(f"Model: {model}{'' if args.model else ' (recommended)'}. {'' if args.model else tier.note}")

    installed = hardware.installed_models(cfg.ollama.host)
    if installed is None:
        print(f"Ollama isn't answering at {cfg.ollama.host}. Install it from https://ollama.com/download and start it.")
    elif model not in installed and f"{model}:latest" not in installed:
        if args.pull:
            print(f"Downloading {model} (this can take a while)...")
            if subprocess.run(["ollama", "pull", model]).returncode != 0:
                print("The download failed; run `ollama pull " + model + "` yourself.")
                return 1
        else:
            print(f"Not installed yet. Download it with:  ollama pull {model}   (or rerun with --pull)")
    else:
        print("Already installed.")

    settings = {"model": model, "num_ctx": tier.num_ctx}
    if args.dry_run:
        print(f"Would write to {LOCAL_CONFIG}: {settings}")
        return 0
    hardware.write_local_config(cfg.base_dir / LOCAL_CONFIG, settings)
    print(f"Saved to {cfg.base_dir / LOCAL_CONFIG}. Next: `dailypicks check`, then `dailypicks app`.")
    return 0


def cmd_holdings(cfg: Config, args) -> int:
    from .holdings import Holdings, clear_holdings, load_holdings, parse_csv, save_holdings
    from .portfolio import full_check

    if args.action == "clear":
        clear_holdings(cfg.base_dir)
        (cfg.base_dir / "overlap.json").unlink(missing_ok=True)
        print("Removed your holdings from this computer.")
        return 0
    if args.action == "import":
        if not args.file:
            _say("Give the CSV file: dailypicks holdings import path/to/file.csv")
            return 2
        text = Path(args.file).read_text(encoding="utf-8-sig", errors="replace")
        positions = parse_csv(text)
        if not positions:
            _say("No holdings found. The file needs a Symbol (or Ticker) column and a Shares or Value column.")
            return 1
        h = Holdings(positions=positions, source=Path(args.file).name)
        save_holdings(cfg.base_dir, h)
        print(f"Imported {len(positions)} holdings (account numbers and transactions were ignored).")
    h = load_holdings(cfg.base_dir)
    if h is None:
        print("No holdings yet. Import a CSV: dailypicks holdings import path/to/file.csv")
        return 1
    llm = None
    if not args.no_ai:
        from .llm import LLMError, make_llm
        llm = make_llm(cfg)
        try:
            llm.check()
        except LLMError as exc:
            _say(f"Skipping the overlap analyst: {exc}")
            llm = None
    try:
        d = full_check(cfg, llm, h)
    finally:
        if llm is not None and cfg.ollama.unload_after_run:
            llm.unload()
    r = d["report"]
    print(f"\nTotal ${r['total']:,.0f} (${r['cash']:,.0f} cash) in {len(d['holdings'])} holdings")
    if d["review"]:
        print(f"\n{d['review']['summary']}")
        for a in d["review"]["advice"]:
            print(f"  [{a['action']}] {', '.join(a['tickers'])}: {a['advice']}")
    print()
    for f in r["findings"] or [{"severity": "ok", "title": "No meaningful overlap found", "detail": ""}]:
        print(f"[{f['severity']}] {f['title']}\n    {f['detail']}")
    for n in d["notes"]:
        print(f"note: {n}")
    return 0


def cmd_plan(cfg: Config, args) -> int:
    from .allocation import PlanSettings, ROLE_NAMES, compare, load_settings, save_settings, targets
    from .portfolio import load_overlap

    s = load_settings(cfg.base_dir, PlanSettings(cfg.plan.risk, cfg.plan.satellite_pct))
    if args.risk or args.satellite is not None:
        s = PlanSettings(args.risk or s.risk, s.satellite_pct if args.satellite is None else args.satellite)
        try:
            save_settings(cfg.base_dir, s)
        except ValueError as exc:
            _say(str(exc))
            return 2
    t = targets(s)
    print(f"Risk: {s.risk}   Satellite cap: {s.satellite_pct:g}%\n")
    core = cfg.plan.core
    for role in ("us", "intl", "bonds", "satellite"):
        fund = f" ({core[role]})" if role in core else " (daily picks)"
        print(f"  {ROLE_NAMES[role] + fund:<34} {t[role]:5.1f}%")
    ov = load_overlap(cfg.base_dir)
    if ov and ov.get("holdings"):
        c = compare(ov["holdings"], s)
        print(f"\nYour ${c['total']:,.0f} now:")
        for r in c["rows"]:
            if r["role"] == "cash" and not r["now_value"]:
                continue
            print(f"  {r['name']:<24} now {r['now_pct']:5.1f}%  target {r['target_pct']:5.1f}%  {r['status']:<9} "
                  f"{', '.join(r['funds'])}")
        if c["satellite_over_cap"]:
            print(f"\n! Satellite funds are {c['satellite_pct_now']:.0f}% of your money, above the {s.satellite_pct:g}% cap.")
    return 0


def cmd_news(cfg: Config, args) -> int:
    from .data.news import fetch_news

    headlines, errors = fetch_news(cfg.news.feeds, cfg.news.max_age_hours, cfg.news.max_headlines,
                                   cfg.news.max_per_source)
    for h in headlines:
        print(h.line()[:200])
    print(f"\n{len(headlines)} headlines from {len({h.source for h in headlines})} sources.")
    if errors:
        print(f"Feeds that failed: {', '.join(errors)}")
    return 0 if headlines else 1


def cmd_brief(cfg: Config, args) -> int:
    from .briefing import BriefingError, build_briefing, notification_text, render_markdown, save_briefing
    from .llm import LLMError, make_llm
    from .notify import notify

    edition = args.edition or ("evening" if datetime.now().hour >= cfg.briefing.evening_hour else "morning")
    llm = make_llm(cfg)
    try:
        llm.check()
        data = build_briefing(cfg, llm, edition, progress=_say)
    except (LLMError, BriefingError) as exc:
        _say(str(exc))
        return 1
    finally:
        if cfg.ollama.unload_after_run:
            llm.unload()
    path = save_briefing(cfg, data)
    print("\n" + render_markdown(data))
    for n in data["notes"]:
        _say(n)
    _say(f"Saved {path.with_suffix('.md')}")
    if args.notify:
        notify(*notification_text(data), f"http://127.0.0.1:{cfg.app.port}/#news")
    return 0


def cmd_export(cfg: Config, args) -> int:
    from .pdf import DEFAULT_SECTIONS, PdfError, export_standalone

    sections = [s for s in DEFAULT_SECTIONS if not (s == "news" and args.no_news) and not (s == "market" and args.no_market)]
    if args.with_portfolio:
        sections.append("portfolio")
    out = Path(args.output or f"daily-picks-{datetime.now():%Y-%m-%d}.pdf")
    try:
        out.write_bytes(export_standalone(cfg, sections))
    except PdfError as exc:
        _say(str(exc))
        return 1
    _say(f"Saved {out.resolve()}")
    return 0


def cmd_site(cfg: Config, args) -> int:
    from .site import build_site

    files = build_site(cfg, Path(args.out), portfolio=not args.no_portfolio)
    _say(f"Wrote a read-only dashboard to {Path(args.out).resolve()} ({len(files)} files). It shows your "
         "holdings and dollar amounts unless built with --no-portfolio: host it behind a login.")
    return 0


def cmd_job(cfg: Config, args) -> int:
    """One scheduled run without the dashboard (for GitHub Actions or a server): the morning picks with the
    morning briefing, or the end-of-day wrap, then the emails. Exits 1 if the run or an email failed."""
    from .app import Engine

    cfg.briefing.notify_morning = cfg.briefing.notify_evening = False   # no desktop to notify
    if args.no_email:
        cfg.mail.enabled = False
        print("Emails are off for this run.", flush=True)
    e = Engine(cfg)
    say = e._say

    def loud(msg: str) -> None:
        say(msg)
        print(msg, flush=True)

    e._say = loud
    e.running = True
    try:   # anyone who signed up on the page since the last run gets their confirmation email first
        n = e.send_confirmations()
        if args.edition == "confirm":
            print(f"Sent {n} confirmation email{'s' if n != 1 else ''}.", flush=True)
            return 0
    except Exception as exc:
        print(f"Couldn't send sign-up confirmations: {exc}", flush=True)
        if args.edition == "confirm":
            return 1
    if args.edition == "morning":
        e._run()
    else:
        e._brief("evening")
    if e.error or e.mail_error:
        print(f"FAILED: {e.error or e.mail_error}", flush=True)
        return 1
    return 0


def cmd_mail(cfg: Config, args) -> int:
    from . import mailer
    from .app import Engine

    base = cfg.base_dir
    try:
        if args.action == "add":
            if not args.email:
                raise ValueError("Give an email address.")
            mailer.upsert(base, args.email, args.only != "evening", args.only != "morning")
        elif args.action == "remove":
            mailer.remove(base, args.email or "")
        elif args.action in ("test", "send"):
            edition = "test" if args.action == "test" else (args.email or "")
            if edition not in ("test", "morning", "evening"):
                raise ValueError("Use: dailypicks mail send morning|evening")
            n = Engine(cfg).mail_edition(edition, force=True)
            _say(f"Sent {n} email{'s' if n != 1 else ''}.")
            return 0
    except (ValueError, mailer.MailError) as exc:
        _say(str(exc))
        return 1
    data = mailer.load_list(base)
    problem = mailer.setup_problem(cfg)
    print(f"Sending from: {cfg.mail.username or 'not set'}" + (f"  ({problem})" if problem else ""))
    for r in data["recipients"]:
        what = " + ".join(k for k in ("morning", "evening") if r.get(k)) or "nothing"
        print(f"  {r['email']:40} {what}")
    if not data["recipients"]:
        print("  (nobody yet: dailypicks mail add someone@example.com)")
    return 0


def cmd_scan(cfg: Config, args) -> int:
    from .agents.base import PICK_COLUMNS, TABLE_LEGEND, metrics_table
    from .pipeline import load_data

    data = load_data(cfg, refresh=args.refresh, progress=_say)
    print(f"\nMarket data as of {data.as_of}\n")
    for s in data.macro.signals:
        print(f"  - {s}")
    print(f"\nTop {args.top} by the numbers:\n{TABLE_LEGEND}\n")
    print(metrics_table(data.scored.head(args.top), columns=PICK_COLUMNS))
    return 0


def cmd_check(cfg: Config, args) -> int:
    from pydantic import BaseModel

    from .llm import LLMError, make_llm

    llm = make_llm(cfg)
    try:
        name = llm.check()
        _say(f"Ollama is reachable at {cfg.ollama.host} and {name} is installed." if getattr(llm, "local", True)
             else f"The online AI service at {cfg.llm.base_url} accepted the key and offers {name}.")

        class Ping(BaseModel):
            ticker: str
            ok: bool

        _say("Asking the model for a small structured answer...")
        out = llm.structured(agent="check", system="You are a test.", user='Return ticker "SPY" and ok=true.',
                             schema=Ping, allowed_tickers=["SPY", "QQQ"])
        c = llm.calls[-1]
        _say(f"OK: {out.model_dump()} in {c.seconds}s ({c.output_tokens or 0} output tokens). "
             "Ready: start the app with `dailypicks app`.")
        return 0
    except LLMError as exc:
        _say(f"Problem: {exc}")
        return 1
    finally:
        if cfg.ollama.unload_after_run:
            llm.unload()


def cmd_autostart(cfg: Config, args) -> int:
    from . import autostart

    if args.action == "install":
        cfg_file = Path(args.config).resolve() if args.config else cfg.base_dir / "config.toml"
        try:
            path = autostart.install(cfg_file)
        except FileNotFoundError as exc:
            _say(f"{exc}. Run this from the project folder, or pass --config.")
            return 1
        print(f"Installed: {path}\nThe app will start each time you log in and pick ETFs every morning.\n"
              "Remove it any time with: dailypicks autostart remove")
    elif args.action == "remove":
        from .notify import remove_registration
        remove_registration()
        path = autostart.remove()
        print(f"Removed {path}" if path else "Autostart wasn't installed.")
    else:
        on, path = autostart.status()
        print(f"Autostart is {'ON' if on else 'off'} ({path})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dailypicks", description="Daily Picks: two news-driven ETF picks a day, "
                                                                "made by AI agents on your own computer.")
    p.add_argument("--config", help="path to config.toml (default: ./config.toml)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    llm_opts = argparse.ArgumentParser(add_help=False)
    llm_opts.add_argument("--model", help="Ollama model, e.g. qwen3:8b or qwen3.5:9b")
    llm_opts.add_argument("--host", help="Ollama URL (default http://localhost:11434)")
    llm_opts.add_argument("--num-ctx", type=int, help="context window tokens")
    llm_opts.add_argument("--think", action="store_true", help="let the model reason first (much slower)")

    su = sub.add_parser("setup", help="detect your GPU, pick a model that fits it, save it for this computer")
    su.add_argument("--vram", type=float, help="GPU memory in GB, if it isn't detected")
    su.add_argument("--model", help="use this Ollama model instead of the recommendation")
    su.add_argument("--pull", action="store_true", help="download the model if it isn't installed")
    su.add_argument("--dry-run", action="store_true", help="show what would be saved without saving")

    a = sub.add_parser("app", parents=[llm_opts], help="start the dashboard and the daily morning run")
    a.add_argument("--no-browser", action="store_true", help="don't open the dashboard in a browser")
    a.add_argument("--no-auto-run", action="store_true", help="only serve the dashboard; no scheduled runs")
    a.add_argument("--port", type=int)

    r = sub.add_parser("run", parents=[llm_opts], help="pick today's ETFs now, from the command line")
    r.add_argument("--picks", type=int, choices=[1, 2, 3], help="how many ETFs to pick")
    r.add_argument("--refresh", action="store_true", help="ignore cached market data")

    ho = sub.add_parser("holdings", help="import your holdings and check them for overlap")
    ho.add_argument("action", choices=["import", "check", "clear"])
    ho.add_argument("file", nargs="?", help="CSV file to import (Vanguard download or any broker)")
    ho.add_argument("--no-ai", action="store_true", help="numbers only, skip the overlap analyst")

    pl = sub.add_parser("plan", help="your core/satellite targets, and how your holdings compare")
    pl.add_argument("--risk", choices=["low", "medium", "high"])
    pl.add_argument("--satellite", type=float, help="cap for the satellite slice, 0-30 (%%)")

    sub.add_parser("news", help="show the headlines the agents would read (no AI)")

    st = sub.add_parser("site", help="write a read-only copy of the dashboard as files, for hosting")
    st.add_argument("out", help="folder to write it to")
    st.add_argument("--no-portfolio", action="store_true", help="leave out holdings, plan comparison and forecast")

    jb = sub.add_parser("job", help="one scheduled run without the dashboard: picks or wrap, then emails")
    jb.add_argument("edition", choices=["morning", "evening", "confirm"],
                    help="confirm: only send confirmation emails to new sign-ups")
    jb.add_argument("--no-email", action="store_true", help="make the picks or wrap but send no emails (a test run)")

    ml = sub.add_parser("mail", help="the mailing list for the morning picks and the end-of-day wrap")
    ml.add_argument("action", choices=["list", "add", "remove", "test", "send"])
    ml.add_argument("email", nargs="?", help="address to add or remove; for send: morning or evening")
    ml.add_argument("--only", choices=["morning", "evening"], help="with add: just one of the two emails")

    ex = sub.add_parser("export", help="save today's report as a PDF to share")
    ex.add_argument("-o", "--output", help="file name (default: daily-picks-DATE.pdf)")
    ex.add_argument("--with-portfolio", action="store_true",
                    help="include your plan, holdings and forecast (shows your dollar amounts)")
    ex.add_argument("--no-news", action="store_true", help="leave out the news briefing")
    ex.add_argument("--no-market", action="store_true", help="leave out market themes and the track record")

    br = sub.add_parser("brief", parents=[llm_opts], help="write the news briefing now (morning or end of day)")
    br.add_argument("edition", nargs="?", choices=["morning", "evening"],
                    help="default: evening after [briefing] evening_hour, otherwise morning")
    br.add_argument("--notify", action="store_true", help="also show a desktop notification")

    s = sub.add_parser("scan", help="market data and quant scores only (no AI)")
    s.add_argument("--refresh", action="store_true")
    s.add_argument("--top", type=int, default=20)

    sub.add_parser("check", parents=[llm_opts], help="verify Ollama and the model work")

    au = sub.add_parser("autostart", help="start the app automatically when you log in")
    au.add_argument("action", choices=["install", "remove", "status"])
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = _apply_overrides(load_config(args.config), args)
    except (ValueError, FileNotFoundError) as exc:
        _say(f"Config error: {exc}")
        return 2
    _setup_logging(cfg, args.verbose, to_file=args.command == "app")
    commands = {"plan": cmd_plan, "holdings": cmd_holdings, "setup": cmd_setup, "app": cmd_app, "run": cmd_run, "news": cmd_news, "brief": cmd_brief, "export": cmd_export, "mail": cmd_mail, "job": cmd_job, "site": cmd_site, "scan": cmd_scan, "check": cmd_check,
                "autostart": cmd_autostart}
    return commands[args.command](cfg, args)
