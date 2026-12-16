"""Unit tests for safe-floor pacing math and `agy usage --json` parsing."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from antigravity_limit_notifier.config import Config, DEFAULT_TOLERANCE_PERCENT
from antigravity_limit_notifier.pacing import (
    earliest_blocked_by_time,
    evaluate_bucket,
    evaluate_usage_payload,
    format_duration_short,
    format_local_time,
    furthest_safe_resume_time,
    parse_iso_utc,
    parse_window_seconds,
)


class PacingMathTests(unittest.TestCase):
    def test_parse_window_seconds(self) -> None:
        self.assertEqual(parse_window_seconds("weekly"), 7 * 86400)
        self.assertEqual(parse_window_seconds("5h"), 5 * 3600)
        self.assertEqual(parse_window_seconds("24h"), 86400)
        self.assertEqual(parse_window_seconds("30m"), 1800)
        self.assertEqual(parse_window_seconds("2d"), 2 * 86400)
        with self.assertRaises(ValueError):
            parse_window_seconds("unknown")

    def test_day_one_weekly_safe_floor_exact(self) -> None:
        """End of Day 1 of 7-day weekly window => safe floor is exactly 6/7 = 85.714285...%."""
        now = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        reset_time = now + timedelta(days=6)
        bucket = {
            "id": "gemini-weekly",
            "name": "Weekly Limit Remaining",
            "window": "weekly",
            "remaining_fraction": 0.8572,
            "reset_time": reset_time.isoformat().replace("+00:00", "Z"),
        }
        result = evaluate_bucket(group_name="Gemini Models", bucket=bucket, now=now)
        self.assertAlmostEqual(result.safe_floor_percent, 600.0 / 7.0, places=6)
        self.assertFalse(result.over_budget)

        # Dropping below 85.7142...% triggers warning
        bucket_below = {**bucket, "remaining_fraction": 0.85}
        result_below = evaluate_bucket(group_name="Gemini Models", bucket=bucket_below, now=now)
        self.assertTrue(result_below.over_budget)
        self.assertAlmostEqual(result_below.delta_percent, 85.0 - (600.0 / 7.0), places=4)
        self.assertAlmostEqual(result_below.burn_rate, (0.15 / (1.0 / 7.0)), places=4)

    def test_five_hour_window_pacing(self) -> None:
        """Halfway through 5-hour window (2.5h left) => safe floor is 50.0%."""
        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
        reset_time = now + timedelta(hours=2, minutes=30)
        bucket_ok = {
            "id": "gemini-5h",
            "name": "Five Hour Limit Remaining",
            "window": "5h",
            "remaining_fraction": 0.50,
            "reset_time": reset_time.isoformat(),
        }
        res_ok = evaluate_bucket(group_name="Gemini Models", bucket=bucket_ok, now=now)
        self.assertAlmostEqual(res_ok.safe_floor_percent, 50.0, places=6)
        self.assertFalse(res_ok.over_budget)

        bucket_warn = {**bucket_ok, "remaining_fraction": 0.499}
        res_warn = evaluate_bucket(group_name="Gemini Models", bucket=bucket_warn, now=now)
        self.assertTrue(res_warn.over_budget)

    def test_tolerance_grace_margin(self) -> None:
        self.assertEqual(DEFAULT_TOLERANCE_PERCENT, 5.0)
        self.assertEqual(Config().tolerance_percent, 5.0)

        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
        reset_time = now + timedelta(hours=2, minutes=30)
        bucket = {
            "id": "gemini-5h",
            "name": "Five Hour Limit Remaining",
            "window": "5h",
            "remaining_fraction": 0.451,  # -4.9% below 50% floor
            "reset_time": reset_time.isoformat(),
        }
        res_strict = evaluate_bucket(
            group_name="Gemini Models", bucket=bucket, now=now, tolerance_percent=0.0
        )
        res_default_ok = evaluate_bucket(
            group_name="Gemini Models", bucket=bucket, now=now, tolerance_percent=5.0
        )
        self.assertTrue(res_strict.over_budget)
        self.assertFalse(res_default_ok.over_budget)

        # Exact -5.0% delta ("5% or more") triggers warning
        bucket_exact_5 = {**bucket, "remaining_fraction": 0.45}
        res_exact_5 = evaluate_bucket(
            group_name="Gemini Models", bucket=bucket_exact_5, now=now, tolerance_percent=5.0
        )
        self.assertTrue(res_exact_5.over_budget)

        # Exhausted (0%) is always over budget while time remains, even with tolerance
        bucket_zero = {**bucket, "remaining_fraction": 0.0}
        res_zero = evaluate_bucket(
            group_name="Gemini Models", bucket=bucket_zero, now=now, tolerance_percent=5.0
        )
        self.assertTrue(res_zero.over_budget)

    def test_unused_bucket_without_reset_time(self) -> None:
        now = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        bucket = {
            "id": "3p-weekly",
            "name": "Weekly Limit Remaining",
            "window": "weekly",
            "remaining_fraction": 1.0,
        }
        result = evaluate_bucket(group_name="Claude and GPT models", bucket=bucket, now=now)
        self.assertFalse(result.over_budget)
        self.assertIsNone(result.safe_floor_fraction)
        self.assertIsNone(result.reset_time)

    def test_expired_reset_time_is_not_warning(self) -> None:
        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
        past = now - timedelta(minutes=5)
        bucket = {
            "id": "gemini-5h",
            "name": "Five Hour Limit Remaining",
            "window": "5h",
            "remaining_fraction": 0.05,
            "reset_time": past.isoformat(),
        }
        result = evaluate_bucket(group_name="Gemini Models", bucket=bucket, now=now)
        self.assertEqual(result.time_remaining_seconds, 0.0)
        self.assertEqual(result.safe_floor_fraction, 0.0)
        self.assertFalse(result.over_budget)

    def test_real_agy_payload_parsing_and_filtering(self) -> None:
        payload = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.771554,
                                    "reset_time": "2026-12-21T15:53:46Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.691196,
                                    "reset_time": "2026-12-15T22:56:48Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 1,
                                },
                                {
                                    "id": "3p-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 1,
                                },
                            ],
                        },
                    ]
                },
            },
        }
        now = parse_iso_utc("2026-12-15T19:14:00Z")
        results = evaluate_usage_payload(payload, now=now)
        self.assertEqual(len(results), 4)
        self.assertTrue(results[0].over_budget)   # Gemini weekly ~77.2% vs ~83.7%
        self.assertTrue(results[1].over_budget)   # Gemini 5h ~69.1% vs ~74.3%
        self.assertFalse(results[2].over_budget)  # 3P weekly 100%
        self.assertFalse(results[3].over_budget)  # 3P 5h 100%

        only_weekly = evaluate_usage_payload(payload, now=now, include_buckets=("weekly",))
        self.assertEqual([r.bucket_id for r in only_weekly], ["gemini-weekly", "3p-weekly"])

        no_5h = evaluate_usage_payload(payload, now=now, exclude_buckets=("5h",))
        self.assertEqual([r.bucket_id for r in no_5h], ["gemini-weekly", "3p-weekly"])

    def test_format_duration_short(self) -> None:
        self.assertEqual(format_duration_short(None), "-")
        self.assertEqual(format_duration_short(5 * 86400 + 20 * 3600), "5d 20h")
        self.assertEqual(format_duration_short(3 * 3600 + 42 * 60), "3h 42m")
        self.assertEqual(format_duration_short(12 * 60), "12m")

    def test_safe_resume_time_math(self) -> None:
        """Weekly (7d), 6d remaining, 75% left => safe when 5.25d remain => +18h wait."""
        now = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        reset_time = now + timedelta(days=6)
        res = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-weekly",
                "name": "Weekly Limit Remaining",
                "window": "weekly",
                "remaining_fraction": 0.75,
                "reset_time": reset_time.isoformat(),
            },
            now=now,
        )
        self.assertTrue(res.over_budget)
        self.assertAlmostEqual(res.safe_resume_in_seconds, 18 * 3600, places=3)
        self.assertEqual(res.safe_resume_at, now + timedelta(hours=18))

        # Exhausted (0% left) => safe to resume only at full reset_time
        res_zero = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-5h",
                "name": "Five Hour Limit Remaining",
                "window": "5h",
                "remaining_fraction": 0.0,
                "reset_time": (now + timedelta(hours=3)).isoformat(),
            },
            now=now,
        )
        self.assertEqual(res_zero.safe_resume_at, now + timedelta(hours=3))

        # OK bucket => safe_resume_at is None (safe now)
        res_ok = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-weekly",
                "name": "Weekly Limit Remaining",
                "window": "weekly",
                "remaining_fraction": 0.90,
                "reset_time": reset_time.isoformat(),
            },
            now=now,
        )
        self.assertIsNone(res_ok.safe_resume_at)

    def test_furthest_safe_resume_and_formatting(self) -> None:
        """Weekly safe at +1h (5pm) vs 5h safe at +4h (8pm) => furthest is +4h (8pm)."""
        local_tz = datetime.now().astimezone().tzinfo
        now = datetime(2026, 12, 16, 16, 0, 0, tzinfo=local_tz)  # 4:00 PM local
        # Weekly: 168h window, 140h left, safe_resume = +1h => needed_rem = 139h => r = 139/168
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
        # 5h: 5h window, 4h left, safe_resume = +4h => r = 0.0 (exhausted until 8:00 PM)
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
        furthest = furthest_safe_resume_time([w_weekly, w_5h])
        self.assertIsNotNone(furthest)
        self.assertEqual(format_local_time(furthest, now=now), "8:00 PM")

        tomorrow = now + timedelta(days=1, hours=1)
        self.assertEqual(format_local_time(tomorrow, now=now), "Tomorrow 5:00 PM")

        later = now + timedelta(days=2, hours=1)
        self.assertEqual(format_local_time(later, now=now), "Dec 18, 5:00 PM")

    def test_blocked_by_math_and_earliest(self) -> None:
        """Weekly (168h): 28h elapsed (140h left), 75% remaining => 25% used in 28h => blocks in 84h."""
        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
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
        self.assertAlmostEqual(w_weekly.blocked_in_seconds, 84 * 3600, places=3)
        self.assertEqual(w_weekly.blocked_by_at, now + timedelta(hours=84))

        # 5h window: 1h elapsed (4h left), 50% remaining => 50% used in 1h => blocks in 1h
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
        self.assertAlmostEqual(w_5h.blocked_in_seconds, 3600.0, places=3)
        self.assertEqual(w_5h.blocked_by_at, now + timedelta(hours=1))

        # Earliest blocked-by across both is 5h (+1h), NOT weekly (+84h)
        self.assertEqual(earliest_blocked_by_time([w_weekly, w_5h]), now + timedelta(hours=1))

        # Safe bucket (remaining >= safe_floor) => won't block before reset => None
        w_ok = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-weekly",
                "name": "Weekly",
                "window": "weekly",
                "remaining_fraction": 0.90,
                "reset_time": (now + timedelta(hours=140)).isoformat(),
            },
            now=now,
        )
        self.assertIsNone(w_ok.blocked_by_at)
        self.assertIsNone(w_ok.blocked_in_seconds)

        # Already exhausted (0%) => blocked right now (0s)
        w_zero = evaluate_bucket(
            group_name="Gemini Models",
            bucket={
                "id": "gemini-5h",
                "name": "5h",
                "window": "5h",
                "remaining_fraction": 0.0,
                "reset_time": (now + timedelta(hours=3)).isoformat(),
            },
            now=now,
        )
        self.assertEqual(w_zero.blocked_in_seconds, 0.0)
        self.assertEqual(w_zero.blocked_by_at, now)


if __name__ == "__main__":
    unittest.main()
