"""Unit tests for OS scheduler manifest generators."""

from __future__ import annotations

import plistlib
import unittest
from pathlib import Path
from unittest import mock

from antigravity_limit_notifier import scheduler
from antigravity_limit_notifier.scheduler import (
    DEFAULT_INTERVAL_MINUTES,
    LAUNCHD_LABEL,
    build_linux_units,
    build_macos_plist,
    build_windows_task_args,
)


class SchedulerTests(unittest.TestCase):
    def test_macos_plist_default_interval(self) -> None:
        self.assertEqual(DEFAULT_INTERVAL_MINUTES, 10)
        plist = build_macos_plist(
            python_exe="/usr/bin/python3",
            agy_bin="/Users/tester/.gemini/bin/agy",
            log_dir=Path("/tmp/test-logs"),
        )
        self.assertEqual(plist["Label"], LAUNCHD_LABEL)
        self.assertEqual(plist["StartInterval"], 600)
        self.assertNotIn("StartCalendarInterval", plist)
        self.assertTrue(plist["RunAtLoad"])
        self.assertEqual(plist["ProcessType"], "Background")
        self.assertTrue(plist["LowPriorityIO"])
        self.assertEqual(plist["LimitLoadToSessionType"], "Aqua")
        self.assertIn("--agy-bin", plist["ProgramArguments"])
        # Must serialize to valid XML plist
        raw = plistlib.dumps(plist, fmt=plistlib.FMT_XML)
        self.assertIn(b"io.github.antigravity-limit-notifier", raw)

    def test_macos_plist_on_the_hour(self) -> None:
        plist = build_macos_plist(on_the_hour=True, python_exe="/usr/bin/python3")
        self.assertEqual(plist["StartCalendarInterval"], {"Minute": 0})
        self.assertNotIn("StartInterval", plist)

    def test_linux_systemd_units(self) -> None:
        service, timer = build_linux_units(
            python_exe="/usr/bin/python3",
            agy_bin="/home/tester/.gemini/bin/agy",
        )
        self.assertIn("Type=oneshot", service)
        self.assertIn("Nice=10", service)
        self.assertIn("OnUnitActiveSec=10m", timer)
        self.assertIn("Persistent=true", timer)

        _, timer_hourly = build_linux_units(on_the_hour=True, python_exe="/usr/bin/python3")
        self.assertIn("OnCalendar=hourly", timer_hourly)

    def test_windows_task_args_zero_install_and_installed(self) -> None:
        args = build_windows_task_args(
            python_exe="C:/Python312/python.exe",
            agy_bin="C:/Users/tester/.gemini/bin/agy.exe",
        )
        self.assertEqual(args[0], "C:/Python312/python.exe")
        self.assertTrue(args[1].endswith("antigravity-limit-notifier"))
        self.assertEqual(args[2], "check")
        self.assertIn("--agy-bin", args)

        with mock.patch.object(scheduler, "_launcher_script", return_value=None):
            installed_args = build_windows_task_args(python_exe="C:/Python312/python.exe")
        self.assertEqual(
            installed_args,
            ["C:/Python312/python.exe", "-m", "antigravity_limit_notifier", "check"],
        )


if __name__ == "__main__":
    unittest.main()
