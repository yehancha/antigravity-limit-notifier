"""Command-line interface for Antigravity Limit Notifier."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from . import __version__
from .config import Config
from .notifier import NotificationError, build_warning_message, send_notification
from .pacing import (
    BucketAssessment,
    QuotaFetchError,
    earliest_blocked_by_time,
    evaluate_usage_payload,
    fetch_usage_payload,
    format_duration_short,
    format_local_time,
    furthest_safe_resume_time,
    resolve_agy_binary,
)
from .scheduler import (
    SchedulerError,
    install_schedule,
    schedule_status,
    uninstall_schedule,
)
from .state import (
    NOTIFY_MODES,
    apply_state_updates,
    decide_alerts,
    default_state_path,
    load_state,
    save_state,
)


def _format_table(
    assessments: list[BucketAssessment],
    *,
    suppressed_ids: set[str] | None = None,
    now: datetime | None = None,
) -> str:
    suppressed = suppressed_ids or set()
    headers = (
        "Model Group",
        "Window",
        "Remaining",
        "Safe Floor",
        "Delta",
        "Pace",
        "Resets In",
        "Blocked By",
        "Safe Resume",
        "Status",
    )
    rows: list[tuple[str, ...]] = []
    for item in assessments:
        floor_str = f"{item.safe_floor_percent:.1f}%" if item.safe_floor_percent is not None else "-"
        delta_str = f"{item.delta_percent:+.1f}%" if item.delta_percent is not None else "-"
        pace_str = f"{item.burn_rate:.2f}x" if item.burn_rate is not None else "-"
        reset_str = format_duration_short(item.time_remaining_seconds)
        if item.blocked_by_at is not None:
            if item.blocked_in_seconds is not None and item.blocked_in_seconds <= 0.0:
                blocked_str = "Now"
            else:
                b_when = format_local_time(item.blocked_by_at, now=now)
                b_wait = format_duration_short(item.blocked_in_seconds)
                blocked_str = f"{b_when} ({b_wait})"
        else:
            blocked_str = "-"
        if item.over_budget and item.safe_resume_at is not None:
            when_str = format_local_time(item.safe_resume_at, now=now)
            wait_str = format_duration_short(item.safe_resume_in_seconds)
            resume_str = f"{when_str} ({wait_str})"
        else:
            resume_str = "Now"
        if not item.over_budget:
            status_str = "OK"
        elif item.bucket_id in suppressed:
            status_str = "WARNING (muted)"
        else:
            status_str = "WARNING"
        rows.append(
            (
                item.group_name,
                item.window,
                f"{item.remaining_percent:.1f}%",
                floor_str,
                delta_str,
                pace_str,
                reset_str,
                blocked_str,
                resume_str,
                status_str,
            )
        )

    widths = [
        max(len(headers[i]), *(len(r[i]) for r in rows)) if rows else len(headers[i])
        for i in range(len(headers))
    ]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    lines = [fmt.format(*headers), fmt.format(*("-" * w for w in widths))]
    lines.extend(fmt.format(*row) for row in rows)
    return "\n".join(lines)


def _cmd_check(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    agy_configured = args.agy_bin or cfg.agy_bin
    tolerance = args.tolerance if args.tolerance is not None else cfg.tolerance_percent
    notify_mode = args.notify_mode or cfg.notify_mode
    realert_drop = (
        args.realert_drop if args.realert_drop is not None else cfg.realert_drop_percent
    )
    state_path = Path(args.state_file or cfg.state_file) if (args.state_file or cfg.state_file) else default_state_path()
    sound = None if args.no_sound else cfg.sound

    try:
        agy_bin = resolve_agy_binary(agy_configured)
        payload = fetch_usage_payload(agy_bin, timeout_seconds=cfg.timeout_seconds)
        assessments = evaluate_usage_payload(
            payload,
            tolerance_percent=tolerance,
            include_buckets=cfg.include_buckets,
            exclude_buckets=cfg.exclude_buckets,
        )
    except QuotaFetchError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if not args.dry_run and cfg.notify_on_error:
            try:
                send_notification(
                    "Antigravity Quota Check Failed",
                    "Could not fetch model usage",
                    str(exc),
                    sound=sound,
                )
            except NotificationError as notify_exc:
                print(f"Notification error: {notify_exc}", file=sys.stderr)
        return 2

    prev_state = {} if notify_mode == "always" else load_state(state_path)
    decision = decide_alerts(
        assessments,
        prev_state,
        mode=notify_mode,
        realert_drop_percent=realert_drop,
    )
    warnings = [item for item in assessments if item.over_budget]
    suppressed_ids = {item.bucket_id for item in decision.suppressed}
    now_utc = datetime.now(timezone.utc)
    earliest_blocked = earliest_blocked_by_time(warnings)
    furthest_resume = furthest_safe_resume_time(warnings)

    alert_sent = False
    if decision.to_notify and not args.dry_run:
        title, subtitle, body = build_warning_message(
            decision.to_notify,
            all_warnings=warnings,
            now=now_utc,
        )
        try:
            send_notification(title, subtitle, body, sound=sound)
            alert_sent = True
        except NotificationError as exc:
            print(f"Notification error: {exc}", file=sys.stderr)
            return 3

    if not args.dry_run and notify_mode != "always":
        if alert_sent or decision.cleared_ids:
            new_state = apply_state_updates(
                prev_state,
                notified=decision.to_notify if alert_sent else [],
                cleared_ids=decision.cleared_ids,
                now=now_utc,
            )
            save_state(state_path, new_state)

    if args.json:
        output = {
            "checked_at": now_utc.isoformat(),
            "tolerance_percent": tolerance,
            "notify_mode": notify_mode,
            "realert_drop_percent": realert_drop,
            "warnings_count": len(warnings),
            "earliest_blocked_by_at": earliest_blocked.isoformat() if earliest_blocked else None,
            "furthest_safe_resume_at": furthest_resume.isoformat() if furthest_resume else None,
            "notified_buckets": [item.bucket_id for item in decision.to_notify],
            "suppressed_buckets": [item.bucket_id for item in decision.suppressed],
            "alert_sent": alert_sent,
            "buckets": [item.to_dict() for item in assessments],
        }
        print(json.dumps(output, indent=2))
    elif not args.quiet:
        now_local = now_utc.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        print(f"[{now_local}] Antigravity quota pacing check (mode: {notify_mode})")
        print(_format_table(assessments, suppressed_ids=suppressed_ids, now=now_utc))
        if earliest_blocked is not None:
            blocked_display = (
                "Now"
                if (earliest_blocked - now_utc).total_seconds() <= 0.0
                else format_local_time(earliest_blocked, now=now_utc)
            )
            print(f"Earliest blocked by (at current pace): {blocked_display}")
        if furthest_resume is not None:
            print(f"Safe to resume (all limits): {format_local_time(furthest_resume, now=now_utc)}")
        if decision.suppressed and not decision.to_notify:
            print("Notification muted: no additional quota consumed since last warning.")

    return 1 if (warnings and args.exit_on_warning) else 0


def _cmd_install(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    agy_configured = args.agy_bin or cfg.agy_bin
    tolerance = args.tolerance if args.tolerance is not None else cfg.tolerance_percent

    try:
        agy_bin = resolve_agy_binary(agy_configured)
    except QuotaFetchError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        unit_path = install_schedule(
            interval_minutes=args.interval_minutes,
            on_the_hour=args.on_the_hour,
            run_at_load=not args.no_run_at_load,
            agy_bin=agy_bin,
            tolerance_percent=tolerance,
            config_path=args.config,
            notify_mode=args.notify_mode,
            realert_drop_percent=args.realert_drop,
        )
    except (SchedulerError, ValueError) as exc:
        print(f"Error installing schedule: {exc}", file=sys.stderr)
        return 2

    cadence = "every hour on the hour (:00)" if args.on_the_hour else f"every {args.interval_minutes} minutes"
    print(f"Installed schedule ({cadence}): {unit_path}")
    print(f"Using agy binary: {agy_bin}")
    return 0


def _cmd_uninstall(_args: argparse.Namespace) -> int:
    try:
        removed = uninstall_schedule()
    except SchedulerError as exc:
        print(f"Error uninstalling schedule: {exc}", file=sys.stderr)
        return 2

    if removed:
        print("Uninstalled Antigravity Limit Notifier schedule.")
    else:
        print("No installed schedule was found.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    try:
        info = schedule_status()
    except SchedulerError as exc:
        print(f"Error checking schedule status: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print(f"Platform:  {info['platform']}")
        print(f"Installed: {'yes' if info['installed'] else 'no'}")
        print(f"Active:    {'yes' if info['active'] else 'no'}")
        print(f"Unit path: {info['unit_path']}")
        print(f"Logs:      {info['log_dir']}")
        print(f"State:     {info['state_file']}")
    return 0


def _cmd_test_notify(args: argparse.Namespace) -> int:
    sound = None if args.no_sound else "default"
    try:
        send_notification(
            "Antigravity Quota Pace Warning",
            "Test notification",
            "Notifications are working. Hourly pacing alerts will appear like this.",
            sound=sound,
        )
    except NotificationError as exc:
        print(f"Notification error: {exc}", file=sys.stderr)
        return 3
    print("Sent test desktop notification.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="antigravity-limit-notifier",
        description="Lightweight hourly quota pacing notifier for Google Antigravity models.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_check = sub.add_parser("check", help="Check current quotas against safe floors and notify if over-using.")
    p_check.add_argument("--agy-bin", help="Path to the `agy` CLI binary.")
    p_check.add_argument("--config", help="Path to optional config.json file.")
    p_check.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help="Grace margin in percentage points below the safe floor before alerting (default: 0.0).",
    )
    p_check.add_argument(
        "--notify-mode",
        choices=NOTIFY_MODES,
        default=None,
        help="Alert deduplication mode: 'smart' (default), 'once', or 'always'.",
    )
    p_check.add_argument(
        "--realert-drop",
        type=float,
        default=None,
        help="In smart mode, minimum additional %% drop since last alert to re-notify (default: 0.5).",
    )
    p_check.add_argument("--state-file", help="Override path to state.json.")
    p_check.add_argument("--dry-run", action="store_true", help="Evaluate and print without sending a desktop notification.")
    p_check.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_check.add_argument("--quiet", action="store_true", help="Suppress stdout table output.")
    p_check.add_argument("--no-sound", action="store_true", help="Send silent desktop notifications.")
    p_check.add_argument(
        "--exit-on-warning",
        action="store_true",
        help="Exit with code 1 when any quota bucket is below its safe floor.",
    )
    p_check.set_defaults(func=_cmd_check)

    p_install = sub.add_parser("install", help="Install and enable the OS-native recurring schedule.")
    p_install.add_argument(
        "--interval-minutes",
        type=int,
        default=60,
        help="Check interval in minutes (default: 60).",
    )
    p_install.add_argument(
        "--on-the-hour",
        action="store_true",
        help="Run at minute :00 of every hour instead of fixed interval (macOS/Linux).",
    )
    p_install.add_argument(
        "--no-run-at-load",
        action="store_true",
        help="Do not trigger an immediate check on login/install (macOS).",
    )
    p_install.add_argument("--agy-bin", help="Explicit path to the `agy` CLI binary.")
    p_install.add_argument("--config", help="Path to optional config.json file.")
    p_install.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help="Grace margin in percentage points below the safe floor before alerting (default: 0.0).",
    )
    p_install.add_argument(
        "--notify-mode",
        choices=NOTIFY_MODES,
        default=None,
        help="Alert deduplication mode: 'smart' (default), 'once', or 'always'.",
    )
    p_install.add_argument(
        "--realert-drop",
        type=float,
        default=None,
        help="In smart mode, minimum additional %% drop since last alert to re-notify (default: 0.5).",
    )
    p_install.set_defaults(func=_cmd_install)

    p_uninstall = sub.add_parser("uninstall", help="Disable and remove the OS-native schedule.")
    p_uninstall.set_defaults(func=_cmd_uninstall)

    p_status = sub.add_parser("status", help="Show OS-native schedule installation status.")
    p_status.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_status.set_defaults(func=_cmd_status)

    p_test = sub.add_parser("test-notify", help="Send a test native desktop notification.")
    p_test.add_argument("--no-sound", action="store_true", help="Send without sound.")
    p_test.set_defaults(func=_cmd_test_notify)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
