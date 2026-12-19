"""OS-native recurring scheduler management (macOS launchd, Linux systemd, Windows Task Scheduler)."""

from __future__ import annotations

import os
import platform
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import default_log_dir
from .state import default_state_path

LAUNCHD_LABEL = "io.github.antigravity-limit-notifier"
SYSTEMD_UNIT = "antigravity-limit-notifier"
WINDOWS_TASK_NAME = "AntigravityLimitNotifier"
DEFAULT_INTERVAL_MINUTES = 10


class SchedulerError(RuntimeError):
    """Raised when installing, removing, or inspecting the OS schedule fails."""


def _source_root() -> Path:
    """Return the `src` root containing the `antigravity_limit_notifier` package."""
    return Path(__file__).resolve().parent.parent


def _launcher_script() -> Path | None:
    """Return the zero-install launcher script when running from a source checkout."""
    candidate = _source_root().parent / "scripts" / "antigravity-limit-notifier"
    return candidate if candidate.is_file() else None


def _build_check_args(
    *,
    python_exe: str | None = None,
    entry_args: list[str] | None = None,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
) -> list[str]:
    args = [
        python_exe or sys.executable,
        *(entry_args or ["-m", "antigravity_limit_notifier"]),
        "check",
    ]
    if agy_bin:
        args.extend(["--agy-bin", agy_bin])
    if tolerance_percent is not None:
        args.extend(["--tolerance", f"{tolerance_percent:g}"])
    if config_path:
        args.extend(["--config", config_path])
    if notify_mode and notify_mode != "smart":
        args.extend(["--notify-mode", notify_mode])
    if realert_drop_percent is not None:
        args.extend(["--realert-drop", f"{realert_drop_percent:g}"])
    return args


# ---------------------------------------------------------------------------
# macOS (launchd LaunchAgent)
# ---------------------------------------------------------------------------


def macos_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def build_macos_plist(
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    on_the_hour: bool = False,
    run_at_load: bool = True,
    python_exe: str | None = None,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
    log_dir: Path | None = None,
) -> dict[str, Any]:
    """Generate a launchd LaunchAgent plist dictionary."""
    if interval_minutes < 1:
        raise ValueError("interval_minutes must be >= 1")

    logs = log_dir or default_log_dir()
    home = Path.home()
    env_path = os.pathsep.join(
        [
            str(home / ".gemini" / "bin"),
            str(home / ".local" / "bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
    )

    env: dict[str, str] = {
        "PATH": env_path,
        "PYTHONPATH": str(_source_root()),
    }
    if agy_bin:
        env["AGY_BIN"] = agy_bin

    plist: dict[str, Any] = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": _build_check_args(
            python_exe=python_exe,
            agy_bin=agy_bin,
            tolerance_percent=tolerance_percent,
            config_path=config_path,
            notify_mode=notify_mode,
            realert_drop_percent=realert_drop_percent,
        ),
        "EnvironmentVariables": env,
        "RunAtLoad": run_at_load,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "LimitLoadToSessionType": "Aqua",
        "StandardOutPath": str(logs / "stdout.log"),
        "StandardErrorPath": str(logs / "stderr.log"),
    }

    if on_the_hour:
        plist["StartCalendarInterval"] = {"Minute": 0}
    else:
        plist["StartInterval"] = interval_minutes * 60

    return plist


def _macos_gui_domain() -> str:
    return f"gui/{os.getuid()}"


def install_macos_schedule(
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    on_the_hour: bool = False,
    run_at_load: bool = True,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
) -> Path:
    plist_path = macos_plist_path()
    logs = default_log_dir()
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)

    plist_data = build_macos_plist(
        interval_minutes=interval_minutes,
        on_the_hour=on_the_hour,
        run_at_load=run_at_load,
        agy_bin=agy_bin,
        tolerance_percent=tolerance_percent,
        config_path=config_path,
        notify_mode=notify_mode,
        realert_drop_percent=realert_drop_percent,
        log_dir=logs,
    )
    with plist_path.open("wb") as fh:
        plistlib.dump(plist_data, fh, fmt=plistlib.FMT_XML, sort_keys=True)

    domain = _macos_gui_domain()
    # Unload existing agent if already registered (ignore if absent).
    subprocess.run(
        ["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"],
        capture_output=True,
        text=True,
        check=False,
    )

    proc = subprocess.run(
        ["launchctl", "bootstrap", domain, str(plist_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise SchedulerError(f"launchctl bootstrap failed ({proc.returncode}): {detail}")

    return plist_path


def uninstall_macos_schedule() -> bool:
    plist_path = macos_plist_path()
    domain = _macos_gui_domain()
    subprocess.run(
        ["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if plist_path.exists():
        plist_path.unlink()
        return True
    return False


def status_macos_schedule() -> dict[str, Any]:
    plist_path = macos_plist_path()
    installed = plist_path.is_file()
    loaded = False
    if installed:
        proc = subprocess.run(
            ["launchctl", "print", f"{_macos_gui_domain()}/{LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        loaded = proc.returncode == 0
    return {
        "platform": "macOS (launchd)",
        "installed": installed,
        "active": loaded,
        "unit_path": str(plist_path),
        "log_dir": str(default_log_dir()),
        "state_file": str(default_state_path()),
    }


# ---------------------------------------------------------------------------
# Linux (systemd user timer)
# ---------------------------------------------------------------------------


def linux_unit_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "systemd" / "user"


def build_linux_units(
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    on_the_hour: bool = False,
    python_exe: str | None = None,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
) -> tuple[str, str]:
    """Generate (service_text, timer_text) for systemd --user."""
    if interval_minutes < 1:
        raise ValueError("interval_minutes must be >= 1")

    exec_args = _build_check_args(
        python_exe=python_exe,
        agy_bin=agy_bin,
        tolerance_percent=tolerance_percent,
        config_path=config_path,
        notify_mode=notify_mode,
        realert_drop_percent=realert_drop_percent,
    )
    quoted_exec = " ".join(f'"{arg}"' for arg in exec_args)
    env_lines = [
        f'Environment="PYTHONPATH={_source_root()}"',
        f'Environment="PATH={Path.home() / ".gemini" / "bin"}:{Path.home() / ".local" / "bin"}:/usr/local/bin:/usr/bin:/bin"',
    ]
    if agy_bin:
        env_lines.append(f'Environment="AGY_BIN={agy_bin}"')

    service_text = "\n".join(
        [
            "[Unit]",
            "Description=Antigravity Limit Notifier quota pace check",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=oneshot",
            "Nice=10",
            "IOSchedulingClass=idle",
            *env_lines,
            f"ExecStart={quoted_exec}",
            "",
        ]
    )

    schedule_lines = (
        ["OnCalendar=hourly"]
        if on_the_hour
        else ["OnBootSec=2m", f"OnUnitActiveSec={interval_minutes}m"]
    )
    timer_text = "\n".join(
        [
            "[Unit]",
            "Description=Run Antigravity Limit Notifier on schedule",
            "",
            "[Timer]",
            *schedule_lines,
            "Persistent=true",
            "RandomizedDelaySec=15s",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        ]
    )
    return service_text, timer_text


def install_linux_schedule(
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    on_the_hour: bool = False,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
) -> Path:
    unit_dir = linux_unit_dir()
    unit_dir.mkdir(parents=True, exist_ok=True)
    service_path = unit_dir / f"{SYSTEMD_UNIT}.service"
    timer_path = unit_dir / f"{SYSTEMD_UNIT}.timer"

    service_text, timer_text = build_linux_units(
        interval_minutes=interval_minutes,
        on_the_hour=on_the_hour,
        agy_bin=agy_bin,
        tolerance_percent=tolerance_percent,
        config_path=config_path,
        notify_mode=notify_mode,
        realert_drop_percent=realert_drop_percent,
    )
    service_path.write_text(service_text, encoding="utf-8")
    timer_path.write_text(timer_text, encoding="utf-8")

    for cmd in (
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", f"{SYSTEMD_UNIT}.timer"],
    ):
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise SchedulerError(f"{' '.join(cmd)} failed: {detail}")

    return timer_path


def uninstall_linux_schedule() -> bool:
    unit_dir = linux_unit_dir()
    service_path = unit_dir / f"{SYSTEMD_UNIT}.service"
    timer_path = unit_dir / f"{SYSTEMD_UNIT}.timer"
    subprocess.run(
        ["systemctl", "--user", "disable", "--now", f"{SYSTEMD_UNIT}.timer"],
        capture_output=True,
        text=True,
        check=False,
    )
    removed = False
    for path in (timer_path, service_path):
        if path.exists():
            path.unlink()
            removed = True
    subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        capture_output=True,
        text=True,
        check=False,
    )
    return removed


def status_linux_schedule() -> dict[str, Any]:
    timer_path = linux_unit_dir() / f"{SYSTEMD_UNIT}.timer"
    installed = timer_path.is_file()
    active = False
    if installed:
        proc = subprocess.run(
            ["systemctl", "--user", "is-active", f"{SYSTEMD_UNIT}.timer"],
            capture_output=True,
            text=True,
            check=False,
        )
        active = proc.returncode == 0
    return {
        "platform": "Linux (systemd --user)",
        "installed": installed,
        "active": active,
        "unit_path": str(timer_path),
        "log_dir": "journalctl --user -u antigravity-limit-notifier.service",
        "state_file": str(default_state_path()),
    }


# ---------------------------------------------------------------------------
# Windows (Task Scheduler)
# ---------------------------------------------------------------------------


def build_windows_task_args(
    *,
    python_exe: str | None = None,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
) -> list[str]:
    """Build Task Scheduler command arguments (works with or without `pip install`)."""
    launcher = _launcher_script()
    entry_args = [str(launcher)] if launcher is not None else None
    args = _build_check_args(
        python_exe=python_exe,
        entry_args=entry_args,
        agy_bin=agy_bin,
        tolerance_percent=tolerance_percent,
        config_path=config_path,
        notify_mode=notify_mode,
        realert_drop_percent=realert_drop_percent,
    )
    # Use pythonw.exe if available to avoid flashing a console window each hour.
    exe = Path(args[0])
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.is_file():
        args[0] = str(pythonw)
    return args


def install_windows_schedule(
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
) -> Path:
    if interval_minutes < 1:
        raise ValueError("interval_minutes must be >= 1")

    args = build_windows_task_args(
        agy_bin=agy_bin,
        tolerance_percent=tolerance_percent,
        config_path=config_path,
        notify_mode=notify_mode,
        realert_drop_percent=realert_drop_percent,
    )

    task_cmd = " ".join(f'"{a}"' for a in args)
    cmd = [
        "schtasks",
        "/Create",
        "/F",
        "/TN",
        WINDOWS_TASK_NAME,
        "/SC",
        "MINUTE",
        "/MO",
        str(interval_minutes),
        "/TR",
        task_cmd,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise SchedulerError(f"schtasks /Create failed: {detail}")
    return Path(WINDOWS_TASK_NAME)


def uninstall_windows_schedule() -> bool:
    proc = subprocess.run(
        ["schtasks", "/Delete", "/F", "/TN", WINDOWS_TASK_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def status_windows_schedule() -> dict[str, Any]:
    proc = subprocess.run(
        ["schtasks", "/Query", "/TN", WINDOWS_TASK_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    installed = proc.returncode == 0
    return {
        "platform": "Windows (Task Scheduler)",
        "installed": installed,
        "active": installed,
        "unit_path": WINDOWS_TASK_NAME,
        "log_dir": str(default_log_dir()),
        "state_file": str(default_state_path()),
    }


# ---------------------------------------------------------------------------
# Cross-platform dispatchers
# ---------------------------------------------------------------------------


def install_schedule(
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    on_the_hour: bool = False,
    run_at_load: bool = True,
    agy_bin: str | None = None,
    tolerance_percent: float | None = None,
    config_path: str | None = None,
    notify_mode: str | None = None,
    realert_drop_percent: float | None = None,
) -> Path:
    system = platform.system()
    if system == "Darwin":
        return install_macos_schedule(
            interval_minutes=interval_minutes,
            on_the_hour=on_the_hour,
            run_at_load=run_at_load,
            agy_bin=agy_bin,
            tolerance_percent=tolerance_percent,
            config_path=config_path,
            notify_mode=notify_mode,
            realert_drop_percent=realert_drop_percent,
        )
    if system == "Linux":
        return install_linux_schedule(
            interval_minutes=interval_minutes,
            on_the_hour=on_the_hour,
            agy_bin=agy_bin,
            tolerance_percent=tolerance_percent,
            config_path=config_path,
            notify_mode=notify_mode,
            realert_drop_percent=realert_drop_percent,
        )
    if system == "Windows":
        return install_windows_schedule(
            interval_minutes=interval_minutes,
            agy_bin=agy_bin,
            tolerance_percent=tolerance_percent,
            config_path=config_path,
            notify_mode=notify_mode,
            realert_drop_percent=realert_drop_percent,
        )
    raise SchedulerError(f"Unsupported OS for scheduling: {system}")


def uninstall_schedule() -> bool:
    system = platform.system()
    if system == "Darwin":
        return uninstall_macos_schedule()
    if system == "Linux":
        return uninstall_linux_schedule()
    if system == "Windows":
        return uninstall_windows_schedule()
    raise SchedulerError(f"Unsupported OS for scheduling: {system}")


def schedule_status() -> dict[str, Any]:
    system = platform.system()
    if system == "Darwin":
        return status_macos_schedule()
    if system == "Linux":
        return status_linux_schedule()
    if system == "Windows":
        return status_windows_schedule()
    raise SchedulerError(f"Unsupported OS for scheduling: {system}")
