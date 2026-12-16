"""Quota fetching and safe-floor pacing math for Google Antigravity."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

WINDOW_NAMED_SECONDS: dict[str, float] = {
    "hourly": 3600.0,
    "daily": 86400.0,
    "weekly": 7.0 * 86400.0,
}

_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*$", re.IGNORECASE)
_UNIT_SECONDS: dict[str, float] = {
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
    "w": 7.0 * 86400.0,
}


class QuotaFetchError(RuntimeError):
    """Raised when quota data cannot be fetched or parsed from `agy`."""


@dataclass(frozen=True)
class BucketAssessment:
    """Pacing evaluation for a single model-group quota bucket."""

    group_name: str
    bucket_id: str
    bucket_name: str
    window: str
    window_seconds: float
    remaining_fraction: float
    reset_time: datetime | None
    time_remaining_seconds: float | None
    safe_floor_fraction: float | None
    delta_fraction: float | None
    burn_rate: float | None
    over_budget: bool
    safe_resume_at: datetime | None = None
    safe_resume_in_seconds: float | None = None
    blocked_by_at: datetime | None = None
    blocked_in_seconds: float | None = None

    @property
    def remaining_percent(self) -> float:
        return self.remaining_fraction * 100.0

    @property
    def safe_floor_percent(self) -> float | None:
        if self.safe_floor_fraction is None:
            return None
        return self.safe_floor_fraction * 100.0

    @property
    def delta_percent(self) -> float | None:
        if self.delta_fraction is None:
            return None
        return self.delta_fraction * 100.0

    @property
    def short_label(self) -> str:
        """Compact label suitable for desktop notifications."""
        group = self.group_name
        if group.lower().endswith(" models"):
            group = group[:-7]
        win = "Weekly" if self.window.lower() == "weekly" else self.window
        return f"{group} ({win})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_name": self.group_name,
            "bucket_id": self.bucket_id,
            "bucket_name": self.bucket_name,
            "window": self.window,
            "window_seconds": self.window_seconds,
            "remaining_percent": round(self.remaining_percent, 2),
            "safe_floor_percent": (
                round(self.safe_floor_percent, 2)
                if self.safe_floor_percent is not None
                else None
            ),
            "delta_percent": (
                round(self.delta_percent, 2) if self.delta_percent is not None else None
            ),
            "burn_rate": round(self.burn_rate, 2) if self.burn_rate is not None else None,
            "reset_time": self.reset_time.isoformat() if self.reset_time else None,
            "time_remaining_seconds": (
                round(self.time_remaining_seconds, 1)
                if self.time_remaining_seconds is not None
                else None
            ),
            "safe_resume_at": (
                self.safe_resume_at.isoformat() if self.safe_resume_at else None
            ),
            "safe_resume_in_seconds": (
                round(self.safe_resume_in_seconds, 1)
                if self.safe_resume_in_seconds is not None
                else None
            ),
            "blocked_by_at": (
                self.blocked_by_at.isoformat() if self.blocked_by_at else None
            ),
            "blocked_in_seconds": (
                round(self.blocked_in_seconds, 1)
                if self.blocked_in_seconds is not None
                else None
            ),
            "over_budget": self.over_budget,
        }


def parse_window_seconds(window: str) -> float:
    """Convert an Antigravity window identifier (e.g. 'weekly', '5h') into seconds."""
    key = window.strip().lower()
    if key in WINDOW_NAMED_SECONDS:
        return WINDOW_NAMED_SECONDS[key]
    match = _DURATION_RE.match(key)
    if match:
        amount = float(match.group(1))
        unit = match.group(2).lower()
        seconds = amount * _UNIT_SECONDS[unit]
        if seconds > 0:
            return seconds
    raise ValueError(f"Unsupported quota window duration: {window!r}")


def parse_iso_utc(timestamp: str) -> datetime:
    """Parse an ISO-8601 timestamp (including trailing 'Z') as timezone-aware UTC."""
    normalized = timestamp.strip()
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_agy_binary(configured: str | None = None) -> str:
    """Locate the `agy` CLI binary across PATH and standard installation paths."""
    candidates: list[str] = []
    if configured:
        candidates.append(os.path.expanduser(configured))
    env_bin = os.environ.get("AGY_BIN")
    if env_bin:
        candidates.append(os.path.expanduser(env_bin))

    found_in_path = shutil.which("agy")
    if found_in_path:
        candidates.append(found_in_path)

    home = Path.home()
    exe = "agy.exe" if platform.system() == "Windows" else "agy"
    standard_paths = [
        home / ".gemini" / "bin" / exe,
        home / ".local" / "bin" / exe,
        Path("/opt/homebrew/bin") / exe,
        Path("/usr/local/bin") / exe,
    ]
    candidates.extend(str(p) for p in standard_paths)

    for candidate in candidates:
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)

    raise QuotaFetchError(
        "Could not find the `agy` CLI binary. Install Antigravity CLI or pass --agy-bin / set AGY_BIN."
    )


def fetch_usage_payload(agy_bin: str, timeout_seconds: int = 30) -> dict[str, Any]:
    """Execute `agy usage --json` and return the decoded JSON payload."""
    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError as exc:
        raise QuotaFetchError(f"agy binary not found at {agy_bin!r}") from exc
    except subprocess.TimeoutExpired as exc:
        raise QuotaFetchError(
            f"`{agy_bin} usage --json` timed out after {timeout_seconds}s"
        ) from exc
    except OSError as exc:
        raise QuotaFetchError(f"Failed to execute `{agy_bin}`: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise QuotaFetchError(
            f"`{agy_bin} usage --json` exited with status {proc.returncode}: {detail}"
        )

    stdout = proc.stdout.strip()
    if not stdout:
        raise QuotaFetchError("`agy usage --json` returned empty output.")

    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        start = stdout.find("{")
        end = stdout.rfind("}")
        if start == -1 or end <= start:
            raise QuotaFetchError(
                f"Could not parse JSON from `agy usage --json`: {stdout[:200]!r}"
            )
        try:
            payload = json.loads(stdout[start : end + 1])
        except json.JSONDecodeError as exc:
            raise QuotaFetchError(f"Invalid JSON from `agy usage --json`: {exc}") from exc

    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        raise QuotaFetchError(
            f"Unexpected `agy usage --json` status: {payload.get('status')!r}"
        )

    return payload


def evaluate_bucket(
    *,
    group_name: str,
    bucket: dict[str, Any],
    now: datetime,
    tolerance_percent: float = 0.0,
) -> BucketAssessment:
    """Evaluate a single quota bucket against its linear even-usage safe floor.

    Safe floor math:
        For a window of length W and remaining time until reset t_rem in [0, W]:
            safe_floor = t_rem / W
        Example: 1 day into a 7-day weekly window, t_rem = 6 days,
            safe_floor = 6 / 7 = 85.7142...%
        If remaining_fraction < safe_floor - tolerance, the user is burning quota
        faster than the sustainable even-usage pace.
    """
    bucket_id = str(bucket.get("id", ""))
    bucket_name = str(bucket.get("name", bucket_id))
    window = str(bucket.get("window", ""))
    window_seconds = parse_window_seconds(window)
    remaining_fraction = float(bucket.get("remaining_fraction", 1.0))
    remaining_fraction = max(0.0, min(1.0, remaining_fraction))

    reset_raw = bucket.get("reset_time")
    if not reset_raw:
        return BucketAssessment(
            group_name=group_name,
            bucket_id=bucket_id,
            bucket_name=bucket_name,
            window=window,
            window_seconds=window_seconds,
            remaining_fraction=remaining_fraction,
            reset_time=None,
            time_remaining_seconds=None,
            safe_floor_fraction=None,
            delta_fraction=None,
            burn_rate=None,
            over_budget=False,
        )

    now_utc = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    reset_dt = parse_iso_utc(str(reset_raw))
    raw_remaining = (reset_dt - now_utc).total_seconds()
    time_remaining_seconds = max(0.0, min(window_seconds, raw_remaining))
    safe_floor_fraction = time_remaining_seconds / window_seconds
    delta_fraction = remaining_fraction - safe_floor_fraction

    tolerance_fraction = max(0.0, tolerance_percent) / 100.0
    deficit_fraction = safe_floor_fraction - remaining_fraction

    if time_remaining_seconds <= 0.0:
        over_budget = False
    elif remaining_fraction <= 0.0:
        over_budget = True
    elif tolerance_fraction > 0.0:
        over_budget = deficit_fraction >= (tolerance_fraction - 1e-9)
    else:
        over_budget = remaining_fraction < safe_floor_fraction

    elapsed_fraction = 1.0 - safe_floor_fraction
    used_fraction = 1.0 - remaining_fraction
    burn_rate = (used_fraction / elapsed_fraction) if elapsed_fraction >= 0.005 else None

    # Safe-to-resume time: assuming usage pauses now (remaining stays constant),
    # remaining >= (reset_time - t) / W  <=>  t >= reset_time - remaining * W.
    safe_resume_at: datetime | None = None
    safe_resume_in_seconds: float | None = None
    if over_budget:
        needed_remaining_sec = remaining_fraction * window_seconds
        wait_seconds = max(0.0, min(time_remaining_seconds, time_remaining_seconds - needed_remaining_sec))
        safe_resume_in_seconds = wait_seconds
        safe_resume_at = now_utc + timedelta(seconds=wait_seconds)

    # Projected Blocked-by time: if usage continues at the current average pace
    # (used_fraction / elapsed_seconds), remaining hits 0 in remaining * elapsed / used.
    # Only occurs before reset when remaining_fraction < safe_floor_fraction.
    blocked_by_at: datetime | None = None
    blocked_in_seconds: float | None = None
    elapsed_seconds = window_seconds - time_remaining_seconds
    if time_remaining_seconds > 0.0:
        if remaining_fraction <= 0.0:
            blocked_in_seconds = 0.0
            blocked_by_at = now_utc
        elif (
            remaining_fraction < safe_floor_fraction
            and elapsed_seconds > 0.0
            and used_fraction > 0.0
        ):
            projected_sec = remaining_fraction * (elapsed_seconds / used_fraction)
            if projected_sec < time_remaining_seconds:
                blocked_in_seconds = max(0.0, projected_sec)
                blocked_by_at = now_utc + timedelta(seconds=blocked_in_seconds)

    return BucketAssessment(
        group_name=group_name,
        bucket_id=bucket_id,
        bucket_name=bucket_name,
        window=window,
        window_seconds=window_seconds,
        remaining_fraction=remaining_fraction,
        reset_time=reset_dt,
        time_remaining_seconds=time_remaining_seconds,
        safe_floor_fraction=safe_floor_fraction,
        delta_fraction=delta_fraction,
        burn_rate=burn_rate,
        over_budget=over_budget,
        safe_resume_at=safe_resume_at,
        safe_resume_in_seconds=safe_resume_in_seconds,
        blocked_by_at=blocked_by_at,
        blocked_in_seconds=blocked_in_seconds,
    )


def evaluate_usage_payload(
    payload: dict[str, Any],
    *,
    now: datetime | None = None,
    tolerance_percent: float = 0.0,
    include_buckets: tuple[str, ...] = (),
    exclude_buckets: tuple[str, ...] = (),
) -> list[BucketAssessment]:
    """Evaluate all quota buckets from an `agy usage --json` payload."""
    current_time = now or datetime.now(timezone.utc)
    command = payload.get("command") or {}
    data = command.get("data") or {}
    groups = data.get("groups") or []

    include_set = {item.lower() for item in include_buckets}
    exclude_set = {item.lower() for item in exclude_buckets}

    assessments: list[BucketAssessment] = []
    for group in groups:
        group_name = str(group.get("name", "Unknown"))
        for bucket in group.get("buckets") or []:
            bucket_id = str(bucket.get("id", "")).lower()
            window = str(bucket.get("window", "")).lower()
            if include_set and bucket_id not in include_set and window not in include_set:
                continue
            if exclude_set and (bucket_id in exclude_set or window in exclude_set):
                continue
            assessments.append(
                evaluate_bucket(
                    group_name=group_name,
                    bucket=bucket,
                    now=current_time,
                    tolerance_percent=tolerance_percent,
                )
            )
    return assessments


def furthest_safe_resume_time(assessments: list[BucketAssessment]) -> datetime | None:
    """Return the latest (furthest) safe-to-resume timestamp across assessments."""
    times = [a.safe_resume_at for a in assessments if a.over_budget and a.safe_resume_at is not None]
    return max(times) if times else None


def earliest_blocked_by_time(assessments: list[BucketAssessment]) -> datetime | None:
    """Return the soonest (earliest) projected blocked-by timestamp across assessments."""
    times = [a.blocked_by_at for a in assessments if a.blocked_by_at is not None]
    return min(times) if times else None


def format_local_time(dt: datetime, *, now: datetime | None = None) -> str:
    """Format a timezone-aware timestamp in local time (e.g. '5:30 PM', 'Tomorrow 2:15 PM', 'Dec 18, 9:00 AM')."""
    now_local = (now or datetime.now(timezone.utc)).astimezone()
    dt_local = dt.astimezone(now_local.tzinfo)

    hour_12 = dt_local.hour % 12 or 12
    ampm = "AM" if dt_local.hour < 12 else "PM"
    time_part = f"{hour_12}:{dt_local.minute:02d} {ampm}"

    day_diff = (dt_local.date() - now_local.date()).days
    if day_diff == 0:
        return time_part
    if day_diff == 1:
        return f"Tomorrow {time_part}"
    month = dt_local.strftime("%b")
    return f"{month} {dt_local.day}, {time_part}"


def format_duration_short(seconds: float | None) -> str:
    """Format remaining duration concisely, e.g. '5d 20h' or '3h 42m'."""
    if seconds is None:
        return "-"
    total_minutes = int(round(max(0.0, seconds) / 60.0))
    days, rem_min = divmod(total_minutes, 1440)
    hours, minutes = divmod(rem_min, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"
