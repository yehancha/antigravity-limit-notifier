# antigravity-limit-notifier

[![Mentioned in Awesome Antigravity Plugins](https://img.shields.io/badge/Awesome-Antigravity%20Plugins-6366f1?logo=google&logoColor=white)](https://github.com/biTQ-m/awesome-antigravity-plugins)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776ab?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-0-brightgreen)](#why-it-is-efficient)

A lightweight, zero-dependency quota pacing notifier for **Google Antigravity** models (checks every 10 minutes by default).

It checks every active Antigravity quota window (Weekly and 5-Hour limits across Gemini and partner model groups) and sends a native desktop notification whenever your remaining quota drops below the **even-usage safe floor**—so you can pace usage and avoid hitting a blocker before reset.

> **Note:** This is an unofficial community tool and is not affiliated with, endorsed by, or supported by Google.

## Preview

**Desktop notification** (when a quota window drops below its safe-floor threshold):

<img src="docs/images/notification-preview.png" alt="Desktop notification showing quota pace warning, projected blocked-by time, and safe-to-resume time" width="420">

**CLI pacing check** (`antigravity-limit-notifier check --dry-run`):

![CLI pacing check output showing remaining quota, safe floor, delta, pace, blocked-by time, and safe-resume time](docs/images/cli-output.png)

## How the Safe Floor Works

For any quota window of duration $W$ (e.g., 7 days for `weekly`, 5 hours for `5h`) with remaining time until reset $t_{\text{rem}}$:

$$\text{safe\_floor} = \frac{t_{\text{rem}}}{W}$$

- **Example (Weekly limit, 7 days):** At the end of Day 1 ($t_{\text{rem}} = 6\text{ days}$), your remaining quota should be at or above $\frac{6}{7} \approx 85.71\%$ to stay on an even pace.
- **Example (5-Hour limit):** Halfway through the window ($t_{\text{rem}} = 2.5\text{ hours}$), your safe floor is $50.0\%$.
- **Warning threshold (Delta):** By default, a warning triggers when your remaining quota drops **5% or more** below the safe floor ($\text{Delta} \le -5.0\%$), or reaches `0%` before reset. Override anytime with `--tolerance` (e.g., `--tolerance 0` for strict alerting on any dip).
- **Blocked by time:** When you are burning faster than the even pace ($r < \text{safe\_floor}$), the notifier projects when quota will hit 0% if that pace continues: $T_{\text{blocked}} = T_{\text{now}} + r \cdot \frac{t_{\text{elapsed}}}{1 - r}$. The CLI table displays `Blocked By` for each limit, while desktop notifications display only the **soonest (earliest)** blocked-by time across all active warnings.
- **Safe to resume time:** When a bucket is below its safe floor, the notifier computes the exact time $T_{\text{resume}} = T_{\text{reset}} - r \cdot W$ when pausing lets your remaining quota $r$ catch back up to the safe floor. The CLI table displays the safe-to-resume time for each limit, while desktop notifications display a single **furthest safe-to-resume time** across all over-budget limits.
- If a bucket has not started yet (100% remaining, no active reset timer), it is treated as `OK`.
- Checking quota via `agy usage --json` consumes **0 tokens**.

## Smart Re-Alert (Anti-Spam)

By default (`--notify-mode smart`), `antigravity-limit-notifier` avoids repeat notification spam while you're paused and waiting for your quota to recover:

- **First dip (`OK → WARNING`):** Sends a desktop notification immediately.
- **Paused / recovering:** Stays muted (`WARNING (muted)`) on subsequent checks if you haven't consumed additional quota.
- **Continued usage while over budget:** Re-alerts whenever your remaining quota drops by at least **0.5 percentage points** (configurable via `--realert-drop`) since the last notification, or hits **0%**.
- **Recovery or new window:** Automatically resets state as soon as the bucket returns to `OK` or its reset window rolls over.

Alternative modes are available via `--notify-mode`: `once` (alert once per dip until recovery) and `always` (stateless alert on every scheduled check).

## Why It Is Efficient

- **Zero background daemon:** Uses your OS-native scheduler (`launchd` on macOS, `systemd --user` timers on Linux, Task Scheduler on Windows). Between checks it uses **0 MB RAM and 0% CPU**.
- **Survives reboots & sleep:** OS schedulers automatically persist across restarts and coalesce missed runs after wake.
- **Low-priority execution:** Configured with `ProcessType=Background` and `LowPriorityIO=true` on macOS (`Nice=10` / `IOSchedulingClass=idle` on Linux).
- **Zero third-party dependencies:** Pure Python 3.9+ standard library.

## Requirements

- Python **3.9+**
- [Antigravity CLI (`agy`)](https://antigravity.google/docs/cli/commands/usage) v1.5.22+ signed in with a Google Account (`agy usage --json` support)
- Linux desktop notifications require `notify-send` (`libnotify`). macOS (`osascript`) and Windows (PowerShell toast) work out of the box.

## Quick Start

Clone the repository (no `pip install` required):

```bash
git clone https://github.com/yehancha/antigravity-limit-notifier.git
cd antigravity-limit-notifier
```

### 1. Run a dry-run check

```bash
./scripts/antigravity-limit-notifier check --dry-run
```

Example output:

```text
[2026-12-16 01:18:00 UTC] Antigravity quota pacing check (mode: smart)
Model Group            Window  Remaining  Safe Floor  Delta  Pace   Resets In  Blocked By                Safe Resume        Status
---------------------  ------  ---------  ----------  -----  -----  ---------  ------------------------  -----------------  -------
Gemini Models          weekly  75.9%      83.4%       -7.6%  1.46x  5d 20h     Dec 19, 10:15 PM (3d 20h) 2:00 PM (12h 42m)  WARNING
Gemini Models          5h      63.9%      64.7%       -0.8%  1.02x  3h 14m     4:29 AM (3h 11m)          1:21 AM (3m)       WARNING
Claude and GPT models  weekly  100.0%     -           -      -      -          -                         Now                OK
Claude and GPT models  5h      100.0%     -           -      -      -          -                         Now                OK
Earliest blocked by (at current pace): 4:29 AM
Safe to resume (all limits): 2:00 PM
```

### 2. Test desktop notifications

```bash
./scripts/antigravity-limit-notifier test-notify
```

### 3. Install the recurring schedule (survives restarts)

```bash
./scripts/antigravity-limit-notifier install
```

*(On macOS, open **System Settings → Notifications → Script Editor** and switch the style from **Banners** to **Alerts** if you want notifications to stay on screen until dismissed.)*

Or run at minute `:00` of every hour (macOS / Linux):

```bash
./scripts/antigravity-limit-notifier install --on-the-hour
```

### 4. Check status or uninstall

```bash
./scripts/antigravity-limit-notifier status
./scripts/antigravity-limit-notifier uninstall
```

### Optional: Install as a Python CLI

```bash
pip install -e .
antigravity-limit-notifier install
```

## CLI Reference

| Command | Description |
| :--- | :--- |
| `check` | Fetch quotas, evaluate safe floors, and send a desktop notification if any bucket is over-budget. |
| `check --dry-run` | Print the pacing table without sending a notification. |
| `check --json` | Emit machine-readable JSON output. |
| `check --tolerance 2.0` | Minimum delta (percentage points below safe floor) required to trigger a warning (default: `5.0`). |
| `check --notify-mode smart` | Alert deduplication mode: `smart` (default), `once`, or `always`. |
| `check --realert-drop 1.0` | In `smart` mode, minimum additional % drop since the last alert to trigger a re-alert (default: `0.5`). |
| `check --exit-on-warning` | Return exit code `1` when any bucket is below its safe floor (useful in scripts). |
| `install` | Register and enable the OS-native recurring job (default: every 10 minutes). |
| `install --interval-minutes 30` | Use a custom check interval in minutes. |
| `install --on-the-hour` | Schedule at `:00` of every hour (macOS `StartCalendarInterval` / Linux `OnCalendar=hourly`). |
| `status` | Show whether the OS schedule is installed and active, plus unit/log paths. |
| `uninstall` | Disable and remove the OS-native schedule. |
| `test-notify` | Send a sample native desktop notification. |

## Optional Configuration File

You can optionally create `~/.config/antigravity-limit-notifier/config.json` (on Windows: `%APPDATA%\antigravity-limit-notifier\config.json`):

```json
{
  "agy_bin": null,
  "tolerance_percent": 5.0,
  "timeout_seconds": 30,
  "sound": "default",
  "include_buckets": [],
  "exclude_buckets": [],
  "notify_on_error": false,
  "notify_mode": "smart",
  "realert_drop_percent": 0.5,
  "state_file": null
}
```

- `tolerance_percent`: Minimum delta (percentage points below the safe floor) required to trigger a warning (default `5.0`, i.e. alerts at `-5.0%` or worse; set to `0.0` to alert on any dip; `0%` remaining before reset always alerts).
- `notify_mode`: `"smart"` (default), `"once"`, or `"always"`.
- `realert_drop_percent`: In `"smart"` mode, minimum additional percentage-point drop since the last alert required to send another notification (default `0.5`).
- `include_buckets` / `exclude_buckets`: Filter by bucket ID (e.g. `"gemini-weekly"`, `"gemini-5h"`, `"3p-weekly"`, `"3p-5h"`) or window (`"weekly"`, `"5h"`).
- `sound`: Notification sound name on macOS (`"default"`, `"Ping"`, `"Basso"`, etc., or `null` for silent).

## Where Schedules & Logs Live

| OS | Scheduler | Unit / Task Location | Logs |
| :--- | :--- | :--- | :--- |
| **macOS** | `launchd` (`LaunchAgent`) | `~/Library/LaunchAgents/io.github.antigravity-limit-notifier.plist` | `~/Library/Logs/antigravity-limit-notifier/` |
| **Linux** | `systemd --user` timer | `~/.config/systemd/user/antigravity-limit-notifier.{service,timer}` | `journalctl --user -u antigravity-limit-notifier.service` |
| **Windows** | Task Scheduler | Task `AntigravityLimitNotifier` | — |

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Contributing

Contributions, bug reports, and feature ideas are welcome!

- **Cross-platform testing:** This tool has been tested primarily on **macOS** (`launchd` + `osascript`). Feedback, bug reports, and pull requests from **Linux** (`systemd --user` + `notify-send`) and **Windows** (Task Scheduler + PowerShell toast) users are especially appreciated.
- **Zero-dependency design:** Please keep the runtime free of third-party Python dependencies (standard library only, Python 3.9+).
- **Before opening a PR:** Run the test suite (`PYTHONPATH=src python3 -m unittest discover -s tests -v`) and add unit tests for any new pacing, notification, state, or scheduler behavior.

Open an [issue](https://github.com/yehancha/antigravity-limit-notifier/issues) to discuss larger changes or submit a pull request directly.

## License

[MIT](LICENSE)
