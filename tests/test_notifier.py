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
        w1 = self._sample_warning("gemini-weekly", "weekly", 0.77, 140.0)
        w2 = self._sample_warning("gemini-5h", "5h", 0.60, 4.0)
        title, subtitle, body = build_warning_message([w1, w2])
        self.assertEqual(subtitle, "2 limits below safe floor")
        self.assertIn("Gemini (Weekly)", body)
        self.assertIn("Gemini (5h)", body)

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
