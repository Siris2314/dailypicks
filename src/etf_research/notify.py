"""Desktop notifications with what each operating system already has (no extra packages).

Windows: a toast through the built-in Windows PowerShell, registered under the name "Daily Picks"; clicking it
opens the dashboard. macOS: osascript. Linux: notify-send. The text is passed as environment variables or
arguments, never pasted into a script, so a headline can't inject commands.
"""
from __future__ import annotations

import base64
import logging
import os
import platform
import subprocess

log = logging.getLogger(__name__)

APP_ID = "DailyPicks"
APP_KEY = r"HKCU:\Software\Classes\AppUserModelId\DailyPicks"

WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$key = '%KEY%'
if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
Set-ItemProperty -Path $key -Name DisplayName -Value 'Daily Picks'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
function Esc([string]$s) { [System.Security.SecurityElement]::Escape($s) }
$launch = ''
$actions = ''
if ($env:DP_URL) {
  $launch = " activationType='protocol' launch='" + (Esc $env:DP_URL) + "'"
  $actions = "<actions><action content='Read it' activationType='protocol' arguments='" + (Esc $env:DP_URL) + "'/></actions>"
}
$lines = ($env:DP_BODY -split "`n" | ForEach-Object { '<text>' + (Esc $_) + '</text>' }) -join ''
$xml = "<toast$launch><visual><binding template='ToastGeneric'><text>" + (Esc $env:DP_TITLE) + "</text>$lines</binding></visual>$actions</toast>"
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
$toast = New-Object Windows.UI.Notifications.ToastNotification $doc
$toast.Tag = 'dailypicks'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('%APP%').Show($toast)
""".replace("%KEY%", APP_KEY).replace("%APP%", APP_ID)


def windows_command(title: str, body: str, url: str | None) -> tuple[list[str], dict[str, str]]:
    encoded = base64.b64encode(WINDOWS_SCRIPT.encode("utf-16-le")).decode()
    env = {**os.environ, "DP_TITLE": title, "DP_BODY": body, "DP_URL": url or ""}
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], env


def notify(title: str, body: str, url: str | None = None) -> bool:
    """Show a notification. Returns False (and logs why) if it couldn't be shown; never raises."""
    title, body = title[:120], body[:400]
    system = platform.system()
    try:
        if system == "Windows":
            cmd, env = windows_command(title, body, url)
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif system == "Darwin":
            r = subprocess.run(["osascript", "-e", "on run argv", "-e",
                                "display notification (item 2 of argv) with title (item 1 of argv)",
                                "-e", "end run", title, body], capture_output=True, text=True, timeout=15)
        else:
            r = subprocess.run(["notify-send", "--app-name=Daily Picks", title, body],
                               capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("notification failed: %s", exc)
        return False
    if r.returncode != 0:
        log.warning("notification failed: %s", (r.stderr or r.stdout).strip()[:300])
        return False
    return True


def remove_registration() -> None:
    """Forget the Windows notification name (called by `autostart remove`)."""
    if platform.system() != "Windows":
        return
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\AppUserModelId\DailyPicks")
    except OSError:
        pass
