"""Lightweight persistent state for Smart re-alert notification deduplication."""

from __future__ import annotations

import json
import os
import platform
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .pacing import BucketAssessment, parse_iso_utc

STATE_VERSION = 1
NOTIFY_MODES = ("smart", "once", "always")
_RESET_DRIFT_TOLERANCE_SECONDS = 60.0


def default_state_path() -> Path:
    """Return the platform-appropriate state file path."""
    system = platform.system()
    if system == "Darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "antigravity-limit-notifier"
            / "state.json"
        )
    if system == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "antigravity-limit-notifier" / "state.json"
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return base / "antigravity-limit-notifier" / "state.json"


@dataclass(frozen=True)
class BucketState:
    """Last-notified snapshot for a bucket currently in WARNING state."""

    last_notified_at: str
    last_notified_remaining: float
    last_notified_delta: float | None
    last_reset_time: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_notified_at": self.last_notified_at,
            "last_notified_remaining": self.last_notified_remaining,
            "last_notified_delta": self.last_notified_delta,
            "last_reset_time": self.last_reset_time,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BucketState | None:
        try:
            return cls(
                last_notified_at=str(raw["last_notified_at"]),
                last_notified_remaining=float(raw["last_notified_remaining"]),
                last_notified_delta=(
                    float(raw["last_notified_delta"])
                    if raw.get("last_notified_delta") is not None
                    else None
                ),
                last_reset_time=(
                    str(raw["last_reset_time"]) if raw.get("last_reset_time") else None
                ),
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True)
class AlertDecision:
    """Result of applying notification deduplication rules to assessments."""

    to_notify: list[BucketAssessment]
    suppressed: list[BucketAssessment]
    cleared_ids: list[str]


def load_state(path: Path) -> dict[str, BucketState]:
    """Load saved per-bucket warning state. Returns empty dict if absent or corrupt."""
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    buckets_raw = raw.get("buckets")
    if not isinstance(buckets_raw, dict):
        return {}

    result: dict[str, BucketState] = {}
    for bucket_id, entry in buckets_raw.items():
        if isinstance(entry, dict):
            parsed = BucketState.from_dict(entry)
            if parsed is not None:
                result[str(bucket_id)] = parsed
    return result


def save_state(path: Path, buckets: dict[str, BucketState]) -> None:
    """Atomically write warning state to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": STATE_VERSION,
        "buckets": {bid: state.to_dict() for bid, state in sorted(buckets.items())},
    }
    encoded = json.dumps(payload, indent=2) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _window_reset_changed(prev_reset_iso: str | None, current_reset: datetime | None) -> bool:
    """Return True if the bucket's reset timestamp indicates a new quota window."""
    if current_reset is None:
        return False
    if not prev_reset_iso:
        return True
    try:
        prev_dt = parse_iso_utc(prev_reset_iso)
    except ValueError:
        return True
    return abs((current_reset - prev_dt).total_seconds()) > _RESET_DRIFT_TOLERANCE_SECONDS


def decide_alerts(
    assessments: list[BucketAssessment],
    prev_state: dict[str, BucketState],
    *,
    mode: str = "smart",
    realert_drop_percent: float = 0.5,
) -> AlertDecision:
    """Decide which warning buckets should notify and which should be suppressed.

    Modes:
        - "smart": Notify on OK -> WARNING transition, on a new quota window, when
          remaining quota hits 0% for the first time, or when remaining quota drops
          by at least `realert_drop_percent` percentage points since the last alert.
          Stays silent while paused/recovering.
        - "once": Notify once per dip (OK -> WARNING or new window), then stay silent
          until the bucket returns to OK.
        - "always": Notify on every check while over budget (stateless).
    """
    if mode not in NOTIFY_MODES:
        raise ValueError(f"Unsupported notify mode: {mode!r} (expected one of {NOTIFY_MODES})")

    drop_threshold = max(0.0, realert_drop_percent) / 100.0
    to_notify: list[BucketAssessment] = []
    suppressed: list[BucketAssessment] = []
    cleared_ids: list[str] = []

    for item in assessments:
        bid = item.bucket_id
        prev = prev_state.get(bid)

        if not item.over_budget:
            if prev is not None:
                cleared_ids.append(bid)
            continue

        if mode == "always":
            to_notify.append(item)
            continue

        if prev is None or _window_reset_changed(prev.last_reset_time, item.reset_time):
            to_notify.append(item)
            continue

        if mode == "once":
            suppressed.append(item)
            continue

        # Smart mode: re-alert only if user consumed additional quota since last alert.
        just_exhausted = item.remaining_fraction <= 0.0 and prev.last_notified_remaining > 0.0
        consumed_more = (prev.last_notified_remaining - item.remaining_fraction) >= drop_threshold
        if just_exhausted or (consumed_more and item.remaining_fraction < prev.last_notified_remaining):
            to_notify.append(item)
        else:
            suppressed.append(item)

    return AlertDecision(
        to_notify=to_notify,
        suppressed=suppressed,
        cleared_ids=cleared_ids,
    )


def apply_state_updates(
    prev_state: dict[str, BucketState],
    *,
    notified: list[BucketAssessment],
    cleared_ids: list[str],
    now: datetime | None = None,
) -> dict[str, BucketState]:
    """Return updated state map after clearing recovered buckets and recording sent alerts."""
    updated = dict(prev_state)
    for bid in cleared_ids:
        updated.pop(bid, None)

    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    for item in notified:
        updated[item.bucket_id] = BucketState(
            last_notified_at=timestamp,
            last_notified_remaining=item.remaining_fraction,
            last_notified_delta=item.delta_fraction,
            last_reset_time=item.reset_time.isoformat() if item.reset_time else None,
        )
    return updated
