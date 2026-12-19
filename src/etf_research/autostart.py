"""Start the app automatically when you log in to your computer.

Windows: a small script in your Startup folder (runs with no console window)
Linux:   an XDG autostart entry (~/.config/autostart), used by GNOME, KDE, Xfce, Cinnamon, ...
macOS:   a LaunchAgent (~/Library/LaunchAgents)
"""
from __future__ import annotations

import os
import platform
import sys
from pathlib import Path
from xml.sax.saxutils import escape

APP_NAME = "Daily Picks"
LAUNCH_AGENT_ID = "com.dailypicks.app"


def _python(windowless: bool) -> Path:
    exe = Path(sys.executable)
    if windowless and os.name == "nt":
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            return pyw
    return exe


def entry_path(system: str | None = None, legacy: bool = False) -> Path:
    """Where the login entry lives. legacy=True gives the path used before the app was renamed."""
    system = system or platform.system()
    home = Path.home()
    if system == "Windows":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        name = "ETF Research" if legacy else APP_NAME
        return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"{name}.vbs"
    if system == "Darwin":
        return home / "Library" / "LaunchAgents" / f"{'com.etfresearch.app' if legacy else LAUNCH_AGENT_ID}.plist"
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    return config_home / "autostart" / ("etf-research.desktop" if legacy else "dailypicks.desktop")


def entry_content(config_file: Path, system: str | None = None, python: Path | None = None) -> str:
    system = system or platform.system()
    config_file = Path(config_file).resolve()
    workdir = config_file.parent
    py = python or _python(windowless=True)
    args = [str(py), "-m", "etf_research", "--config", str(config_file), "app"]
    if system == "Windows":
        # paths may contain spaces; inside a VBScript string a literal quote is written ""
        vbs_cmd = " ".join(f'""{a}""' if i in (0, 4) else a for i, a in enumerate(args))
        return (
            "' Starts the Daily Picks app at login. Remove with: dailypicks autostart remove\r\n"
            'Set sh = CreateObject("WScript.Shell")\r\n'
            f'sh.CurrentDirectory = "{workdir}"\r\n'
            f'sh.Run "{vbs_cmd}", 0, False\r\n'
        )
    if system == "Darwin":
        prog = "\n".join(f"    <string>{escape(a)}</string>" for a in args)
        log = escape(str(workdir / "logs" / "launchd.log"))
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LAUNCH_AGENT_ID}</string>
  <key>ProgramArguments</key>
  <array>
{prog}
  </array>
  <key>WorkingDirectory</key><string>{escape(str(workdir))}</string>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
"""
    def q(a: str) -> str:  # desktop-entry quoting
        return '"' + a.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`") + '"'
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=Two ETF picks every morning\n"
        f"Exec={' '.join(q(a) for a in args)}\n"
        f"Path={workdir}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
        "X-GNOME-Autostart-Delay=30\n"
    )


def install(config_file: Path) -> Path:
    if not Path(config_file).exists():
        raise FileNotFoundError(f"config file not found: {config_file}")
    path = entry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    (Path(config_file).resolve().parent / "logs").mkdir(exist_ok=True)
    path.write_text(entry_content(config_file), encoding="utf-8", newline="")
    entry_path(legacy=True).unlink(missing_ok=True)  # replace the entry from before the rename
    return path


def remove() -> Path | None:
    removed = None
    for path in (entry_path(legacy=True), entry_path()):
        if path.exists():
            path.unlink()
            removed = path
    return removed


def status() -> tuple[bool, Path]:
    path, old = entry_path(), entry_path(legacy=True)
    if not path.exists() and old.exists():
        return True, old
    return path.exists(), path
