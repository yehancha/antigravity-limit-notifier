"""Unit tests for notification formatting and command builders."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from antigravity_limit_notifier.notifier import (
    build_linux_command,
    build_macos_command,
    build_warning_message,
    build_windows_command,
)
from antigravity_limit_notifier.pacing import evaluate_bucket


class NotifierTests(unittest.TestCase):
    def _sample_warning(self, bucket_id: str, window: str, remaining: float, hours_left: float):
        now = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        reset = now + timedelta(hours=hours_left)
        return evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": bucket_id,
                "name": "Limit Remaining",
                "window": window,
                "remaining_fraction": remaining,
                "reset_time": reset.isoformat(),
            },
            now=now,
        )

    def test_single_warning_message(self) -> None:
        w = self._sample_warning("gemini-weekly", "weekly", 0.77, 140.0)
        title, subtitle, body = build_warning_message([w])
        self.assertEqual(title, "Antigravity Quota Pace Warning")
        self.assertIn("Gemini (Weekly)", subtitle)
        self.assertIn("77.0%", body)
        self.assertIn("floor", body)

    def test_multi_warning_message(self) -> None:
        local_tz = datetime.now().astimezone().tzinfo
        now = datetime(2026, 12, 16, 16, 0, 0, tzinfo=local_tz)  # 4:00 PM local
        # Weekly safe at 5:00 PM (+1h), 5h safe at 8:00 PM (+4h) -> notification shows ONLY 8:00 PM
        w_weekly = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-weekly",
                "name": "Weekly",
                "window": "weekly",
                "remaining_fraction": 139.0 / 168.0,
                "reset_time": (now + timedelta(hours=140)).isoformat(),
            },
            now=now,
        )
        w_5h = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-5h",
                "name": "5h",
                "window": "5h",
                "remaining_fraction": 0.0,
                "reset_time": (now + timedelta(hours=4)).isoformat(),
            },
            now=now,
        )
        title, subtitle, body = build_warning_message([w_weekly, w_5h], now=now)
        self.assertEqual(subtitle, "2 limits below safe floor")
        self.assertIn("Gemini (Weekly)", body)
        self.assertIn("Gemini (5h)", body)
        self.assertIn("Blocked by: Now", body)
        self.assertIn("Safe to resume: 8:00 PM", body)
        self.assertNotIn("5:00 PM", body)

        # Even if only w_weekly triggers a notification while w_5h is muted in all_warnings,
        # the notification still reports the earliest blocked-by and furthest safe resume across all warnings.
        _, _, single_body = build_warning_message([w_weekly], all_warnings=[w_weekly, w_5h], now=now)
        self.assertIn("Blocked by: Now", single_body)
        self.assertIn("Safe to resume: 8:00 PM", single_body)
        self.assertNotIn("5:00 PM", single_body)

    def test_multi_warning_earliest_blocked_by_time(self) -> None:
        local_tz = datetime.now().astimezone().tzinfo
        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=local_tz)  # 12:00 PM local
        # Weekly: 28h elapsed, 75% left -> blocks in 84h (Dec 20, 12:00 AM)
        w_weekly = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-weekly",
                "name": "Weekly",
                "window": "weekly",
                "remaining_fraction": 0.75,
                "reset_time": (now + timedelta(hours=140)).isoformat(),
            },
            now=now,
        )
        # 5h: 1h elapsed, 50% left -> blocks in 1h (1:00 PM)
        w_5h = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-5h",
                "name": "5h",
                "window": "5h",
                "remaining_fraction": 0.50,
                "reset_time": (now + timedelta(hours=4)).isoformat(),
            },
            now=now,
        )
        _, _, body = build_warning_message([w_weekly, w_5h], now=now)
        self.assertIn("Blocked by: 1:00 PM", body)
        self.assertNotIn("Dec 20", body)

    def test_macos_command_passes_arguments_safely(self) -> None:
        cmd = build_macos_command('Title "quoted"', "Sub", "Body 'test'", sound="default")
        self.assertEqual(cmd[0], "/usr/bin/osascript")
        self.assertIn("--", cmd)
        idx = cmd.index("--")
        self.assertEqual(cmd[idx + 1 :], ['Title "quoted"', "Sub", "Body 'test'", "default"])

    def test_linux_command(self) -> None:
        cmd = build_linux_command("Title", "Sub", "Body", urgency="critical")
        self.assertIn("--urgency=critical", cmd)
        self.assertEqual(cmd[-2:], ["Title", "Sub\nBody"])

    def test_windows_command_escapes_xml(self) -> None:
        cmd = build_windows_command("A & B", "Sub <1>", "50% < 80%'s")
        self.assertEqual(cmd[0], "powershell")
        script = cmd[-1]
        self.assertIn("A &amp; B", script)
        self.assertIn("Sub &lt;1&gt;", script)
        self.assertIn("80%''s", script)


if __name__ == "__main__":
    unittest.main()
