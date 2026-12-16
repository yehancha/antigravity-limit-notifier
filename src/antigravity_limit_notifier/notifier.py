"""Cross-platform native desktop notifications using zero external dependencies."""

from __future__ import annotations

import platform
import shutil
import subprocess
from datetime import datetime, timezone
from xml.sax.saxutils import escape as xml_escape

from .pacing import (
    BucketAssessment,
    earliest_blocked_by_time,
    format_local_time,
    furthest_safe_resume_time,
)


class NotificationError(RuntimeError):
    """Raised when a native desktop notification cannot be delivered."""


def build_warning_message(
    warnings: list[BucketAssessment],
    *,
    all_warnings: list[BucketAssessment] | None = None,
    now: datetime | None = None,
) -> tuple[str, str, str]:
    """Build (title, subtitle, body) summarizing over-budget quota buckets.

    Across all active warnings, the notification includes:
      - A single 'Blocked by' time: the soonest (earliest) projected block time.
      - A single 'Safe to resume' time: the furthest (latest) safe-to-resume time.
    """
    title = "Antigravity Quota Pace Warning"
    count = len(warnings)
    scope = all_warnings if all_warnings is not None else warnings
    now_ref = now or datetime.now(timezone.utc)

    blocked_dt = earliest_blocked_by_time(scope)
    if blocked_dt is not None:
        if (blocked_dt - now_ref).total_seconds() <= 0.0:
            blocked_label = "Blocked by: Now"
        else:
            blocked_label = f"Blocked by: {format_local_time(blocked_dt, now=now_ref)}"
    else:
        blocked_label = ""

    resume_dt = furthest_safe_resume_time(scope)
    resume_label = (
        f"Safe to resume: {format_local_time(resume_dt, now=now_ref)}"
        if resume_dt is not None
        else ""
    )

    timing_parts = [p for p in (blocked_label, resume_label) if p]

    if count == 1:
        w = warnings[0]
        subtitle = f"{w.short_label} below safe floor"
        floor = w.safe_floor_percent or 0.0
        deficit = abs(w.delta_percent or 0.0)
        pace = f", {w.burn_rate:.1f}x pace" if w.burn_rate is not None else ""
        base = f"{w.remaining_percent:.1f}% left vs {floor:.1f}% floor (-{deficit:.1f}%{pace})."
        body = f"{base} {' • '.join(timing_parts)}." if timing_parts else base
        return title, subtitle, body

    subtitle = f"{count} limits below safe floor"
    parts: list[str] = []
    for w in warnings:
        floor = w.safe_floor_percent or 0.0
        parts.append(f"{w.short_label}: {w.remaining_percent:.1f}% vs {floor:.1f}%")
    parts.extend(timing_parts)
    body = " • ".join(parts)
    return title, subtitle, body


def build_macos_command(
    title: str,
    subtitle: str,
    body: str,
    *,
    sound: str | None = "default",
) -> list[str]:
    """Construct an injection-safe AppleScript `osascript` command."""
    if sound:
        script = (
            "on run argv\n"
            "  display notification (item 3 of argv) "
            "with title (item 1 of argv) "
            "subtitle (item 2 of argv) "
            "sound name (item 4 of argv)\n"
            "end run"
        )
        args = [title, subtitle, body, sound]
    else:
        script = (
            "on run argv\n"
            "  display notification (item 3 of argv) "
            "with title (item 1 of argv) "
            "subtitle (item 2 of argv)\n"
            "end run"
        )
        args = [title, subtitle, body]
    return ["/usr/bin/osascript", "-e", script, "--", *args]


def build_linux_command(
    title: str,
    subtitle: str,
    body: str,
    *,
    urgency: str = "normal",
) -> list[str]:
    """Construct a `notify-send` command for Linux desktops."""
    notify_send = shutil.which("notify-send") or "notify-send"
    full_body = f"{subtitle}\n{body}" if subtitle else body
    return [
        notify_send,
        "--app-name=Antigravity Limit Notifier",
        f"--urgency={urgency}",
        title,
        full_body,
    ]


def build_windows_command(title: str, subtitle: str, body: str) -> list[str]:
    """Construct a PowerShell WinRT toast notification command for Windows."""
    heading = xml_escape(title)
    line1 = xml_escape(subtitle)
    line2 = xml_escape(body)
    xml_payload = (
        "<toast><visual><binding template='ToastGeneric'>"
        f"<text>{heading}</text>"
        f"<text>{line1}</text>"
        f"<text>{line2}</text>"
        "</binding></visual></toast>"
    )
    # Single-quote escaping in PowerShell doubles single quotes.
    escaped_ps = xml_payload.replace("'", "''")
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$xml.LoadXml('{escaped_ps}'); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml; "
        "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Antigravity Limit Notifier'); "
        "$notifier.Show($toast);"
    )
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def send_notification(
    title: str,
    subtitle: str,
    body: str,
    *,
    sound: str | None = "default",
    urgency: str = "normal",
) -> None:
    """Deliver a native desktop notification on macOS, Linux, or Windows."""
    system = platform.system()
    if system == "Darwin":
        cmd = build_macos_command(title, subtitle, body, sound=sound)
    elif system == "Linux":
        cmd = build_linux_command(title, subtitle, body, urgency=urgency)
    elif system == "Windows":
        cmd = build_windows_command(title, subtitle, body)
    else:
        raise NotificationError(f"Unsupported platform for desktop notifications: {system}")

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except FileNotFoundError as exc:
        raise NotificationError(f"Notification tool not found: {cmd[0]!r}") from exc
    except subprocess.TimeoutExpired as exc:
        raise NotificationError("Notification command timed out.") from exc
    except OSError as exc:
        raise NotificationError(f"Failed to send notification: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise NotificationError(
            f"Notification command failed with exit code {proc.returncode}: {detail}"
        )
