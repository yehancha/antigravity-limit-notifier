"""Unit tests for Smart re-alert state tracking and persistence."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from antigravity_limit_notifier.pacing import evaluate_bucket
from antigravity_limit_notifier.state import (
    apply_state_updates,
    decide_alerts,
    load_state,
    save_state,
)


def _make_assessment(
    bucket_id: str,
    window: str,
    remaining: float,
    hours_left: float,
    *,
    now: datetime | None = None,
):
    base = now or datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
    reset = base + timedelta(hours=hours_left)
    return evaluate_bucket(
        group_name="Gemini Models",
        bucket={
            "id": bucket_id,
            "name": "Limit Remaining",
            "window": window,
            "remaining_fraction": remaining,
            "reset_time": reset.isoformat(),
        },
        now=base,
    )


class SmartRealertTests(unittest.TestCase):
    def test_first_dip_alerts_then_idle_is_muted(self) -> None:
        t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        # Hour 0: 76.5% remaining vs ~83.3% floor -> WARNING
        a0 = _make_assessment("gemini-weekly", "weekly", 0.765, 140.0, now=t0)
        d0 = decide_alerts([a0], {}, mode="smart", realert_drop_percent=0.5)
        self.assertEqual([x.bucket_id for x in d0.to_notify], ["gemini-weekly"])
        self.assertEqual(d0.suppressed, [])

        state = apply_state_updates({}, notified=d0.to_notify, cleared_ids=d0.cleared_ids, now=t0)

        # Hour 1: user paused (still 76.5% remaining, 139h left => floor ~82.7%, still WARNING)
        t1 = t0 + timedelta(hours=1)
        a1 = _make_assessment("gemini-weekly", "weekly", 0.765, 139.0, now=t1)
        self.assertTrue(a1.over_budget)
        d1 = decide_alerts([a1], state, mode="smart", realert_drop_percent=0.5)
        self.assertEqual(d1.to_notify, [])
        self.assertEqual([x.bucket_id for x in d1.suppressed], ["gemini-weekly"])

    def test_additional_usage_realerts_including_cumulative_drip(self) -> None:
        t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        a0 = _make_assessment("gemini-weekly", "weekly", 0.765, 140.0, now=t0)
        d0 = decide_alerts([a0], {}, mode="smart", realert_drop_percent=0.5)
        state = apply_state_updates({}, notified=d0.to_notify, cleared_ids=[], now=t0)

        # Hour 1: tiny 0.3% drop (< 0.5% threshold) -> muted, anchor stays at 76.5%
        t1 = t0 + timedelta(hours=1)
        a1 = _make_assessment("gemini-weekly", "weekly", 0.762, 139.0, now=t1)
        d1 = decide_alerts([a1], state, mode="smart", realert_drop_percent=0.5)
        self.assertEqual(d1.to_notify, [])
        self.assertEqual(len(d1.suppressed), 1)

        # Hour 2: another 0.3% drop (total 0.6% below 76.5% anchor) -> re-alerts!
        t2 = t0 + timedelta(hours=2)
        a2 = _make_assessment("gemini-weekly", "weekly", 0.759, 138.0, now=t2)
        d2 = decide_alerts([a2], state, mode="smart", realert_drop_percent=0.5)
        self.assertEqual([x.bucket_id for x in d2.to_notify], ["gemini-weekly"])

    def test_recovery_clears_state_and_future_dip_alerts_again(self) -> None:
        t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        a0 = _make_assessment("gemini-5h", "5h", 0.60, 4.0, now=t0)  # 60% vs 80%
        d0 = decide_alerts([a0], {}, mode="smart")
        state = apply_state_updates({}, notified=d0.to_notify, cleared_ids=[], now=t0)

        # Later: user paused until safe floor drops to 40%, remaining still 60% -> OK!
        t1 = t0 + timedelta(hours=2)
        a1 = _make_assessment("gemini-5h", "5h", 0.60, 2.0, now=t1)  # 60% vs 40%
        self.assertFalse(a1.over_budget)
        d1 = decide_alerts([a1], state, mode="smart")
        self.assertEqual(d1.cleared_ids, ["gemini-5h"])
        state = apply_state_updates(state, notified=[], cleared_ids=d1.cleared_ids, now=t1)
        self.assertEqual(state, {})

        # Next dip -> alerts immediately even with tiny drop below new floor
        t2 = t0 + timedelta(hours=2, minutes=30)
        a2 = _make_assessment("gemini-5h", "5h", 0.29, 1.5, now=t2)  # 29% vs 30%
        d2 = decide_alerts([a2], state, mode="smart")
        self.assertEqual([x.bucket_id for x in d2.to_notify], ["gemini-5h"])

    def test_exhausted_alerts_once_then_mutes_at_zero(self) -> None:
        t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        a0 = _make_assessment("gemini-5h", "5h", 0.002, 2.0, now=t0)
        d0 = decide_alerts([a0], {}, mode="smart", realert_drop_percent=0.5)
        state = apply_state_updates({}, notified=d0.to_notify, cleared_ids=[], now=t0)

        # Hits 0.0% (drop of only 0.2%, < 0.5%) -> still alerts because just exhausted!
        t1 = t0 + timedelta(minutes=10)
        a1 = _make_assessment("gemini-5h", "5h", 0.0, 1.83, now=t1)
        d1 = decide_alerts([a1], state, mode="smart", realert_drop_percent=0.5)
        self.assertEqual([x.bucket_id for x in d1.to_notify], ["gemini-5h"])
        state = apply_state_updates(state, notified=d1.to_notify, cleared_ids=[], now=t1)

        # Still at 0.0% an hour later -> muted while waiting for reset
        t2 = t1 + timedelta(hours=1)
        a2 = _make_assessment("gemini-5h", "5h", 0.0, 0.83, now=t2)
        d2 = decide_alerts([a2], state, mode="smart", realert_drop_percent=0.5)
        self.assertEqual(d2.to_notify, [])
        self.assertEqual([x.bucket_id for x in d2.suppressed], ["gemini-5h"])

    def test_new_quota_window_triggers_fresh_alert(self) -> None:
        t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        a0 = _make_assessment("gemini-5h", "5h", 0.50, 4.0, now=t0)
        d0 = decide_alerts([a0], {}, mode="smart")
        state = apply_state_updates({}, notified=d0.to_notify, cleared_ids=[], now=t0)

        # 6 hours later: new 5h window started, remaining is 0.60 (higher than old 0.50!) vs 0.80 floor
        t1 = t0 + timedelta(hours=6)
        a1 = _make_assessment("gemini-5h", "5h", 0.60, 4.0, now=t1)
        d1 = decide_alerts([a1], state, mode="smart")
        self.assertEqual([x.bucket_id for x in d1.to_notify], ["gemini-5h"])

    def test_once_and_always_modes(self) -> None:
        t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
        a0 = _make_assessment("gemini-weekly", "weekly", 0.70, 140.0, now=t0)
        state = apply_state_updates({}, notified=[a0], cleared_ids=[], now=t0)

        t1 = t0 + timedelta(hours=1)
        a1 = _make_assessment("gemini-weekly", "weekly", 0.50, 139.0, now=t1)
        d_once = decide_alerts([a1], state, mode="once")
        self.assertEqual(d_once.to_notify, [])
        self.assertEqual(len(d_once.suppressed), 1)

        d_always = decide_alerts([a1], state, mode="always")
        self.assertEqual([x.bucket_id for x in d_always.to_notify], ["gemini-weekly"])

    def test_state_persistence_and_corrupt_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "state.json"
            self.assertEqual(load_state(path), {})

            t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
            a0 = _make_assessment("gemini-weekly", "weekly", 0.765, 140.0, now=t0)
            state = apply_state_updates({}, notified=[a0], cleared_ids=[], now=t0)
            save_state(path, state)

            reloaded = load_state(path)
            self.assertIn("gemini-weekly", reloaded)
            self.assertAlmostEqual(reloaded["gemini-weekly"].last_notified_remaining, 0.765)

            # Corrupt JSON should fail open cleanly
            path.write_text("{broken json", encoding="utf-8")
            self.assertEqual(load_state(path), {})


if __name__ == "__main__":
    unittest.main()
