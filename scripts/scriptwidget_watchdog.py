"""Restart ScriptWidget's Mac widget extension after app updates, so the widget keeps refreshing.

When the App Store updates ScriptWidget, macOS keeps the old widget extension running. Every refresh
it serves then fails (WidgetKit logs `bundleStubNotSupported` and `timelineReloadFailed`), and the
widget stays on its last quote until that process ends, which can take days. This script stops the
extension only when it started before the app's last update; macOS launches the updated one on the
widget's next refresh. Otherwise it does nothing.

install_mac_widget.py sets it up as a LaunchAgent that runs when the app changes and once an hour.
Once ScriptWidget handles this itself, remove it with
    python3 scripts/install_mac_widget.py --remove-watchdog

Usage: python3 scriptwidget_watchdog.py [path/to/ScriptWidget.app]

It runs on the Python that ships with macOS (3.9), so it avoids newer syntax.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

DEFAULT_APP = Path("/Applications/ScriptWidget.app")
EXTENSION = "Contents/PlugIns/ScriptWidgetMacWidget.appex"
EXTENSION_BINARY = EXTENSION + "/Contents/MacOS/ScriptWidgetMacWidget"
# The columns asked of `ps`: pid, elapsed time and command line.
PS_COLUMNS = 3


def parse_elapsed(text: str) -> int:
    """Seconds from `ps` elapsed time, written as [[days-]hours:]minutes:seconds."""
    days, _, clock = text.strip().rpartition("-")
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds + int(days or 0) * 86_400


def extension_processes(ps_output: str, binary: str) -> list[tuple[int, int]]:
    """The (pid, seconds running) of each process running the extension, from `ps` output."""
    found = []
    for line in ps_output.splitlines():
        fields = line.split(None, PS_COLUMNS - 1)
        if len(fields) == PS_COLUMNS and fields[2].startswith(binary):
            found.append((int(fields[0]), parse_elapsed(fields[1])))
    return found


def stale(processes: list[tuple[int, int]], updated_at: float, now: float) -> list[int]:
    """The processes that started no later than the app's last update."""
    return [pid for pid, elapsed in processes if now - elapsed <= updated_at]


def list_processes() -> str:
    return subprocess.run(
        ["/bin/ps", "-axo", "pid=,etime=,command="],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def log(message: str) -> None:
    print(f"{datetime.now().isoformat(timespec='seconds')} {message}", flush=True)


def main(
    argv: list[str] | None = None,
    ps: Callable[[], str] = list_processes,
    kill: Callable[[int, int], None] = os.kill,
    clock: Callable[[], float] = time.time,
) -> int:
    args = sys.argv[1:] if argv is None else argv
    app = Path(args[0]) if args else DEFAULT_APP
    info = app / EXTENSION / "Contents/Info.plist"
    if not info.exists():
        return 0  # ScriptWidget isn't installed, or is mid-update; a later run will catch up.
    updated_at = info.stat().st_mtime
    binary = str(app / EXTENSION_BINARY)
    for pid in stale(extension_processes(ps(), binary), updated_at, clock()):
        try:
            kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        log(f"Stopped widget extension {pid}: it predates the ScriptWidget update.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
