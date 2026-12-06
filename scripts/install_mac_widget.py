"""Set up the quote of the day as a native macOS desktop widget, using ScriptWidget.

From a clone:   python3 scripts/install_mac_widget.py
Without one:    python3 -c "$(curl -fsSL https://raw.githubusercontent.com/alexpizarroj/quotes/main/scripts/install_mac_widget.py)"

Safe to run again: each step is skipped when it is already done, and the widget is replaced with
the latest version. It needs macOS 26 or later and Homebrew. It installs the ScriptWidget
command-line tool, checks that the ScriptWidget app is installed (opening its App Store page if
not), validates the widget and copies it into the app's iCloud library, which also syncs it to
your other Macs. Adding the widget to the desktop is the one step macOS can't automate; the script
prints how.

It also sets up a small watchdog (scripts/scriptwidget_watchdog.py, run by a LaunchAgent): after
the App Store updates ScriptWidget, macOS keeps the old widget extension running and the widget
stops refreshing until that process ends. The watchdog ends it. Once ScriptWidget fixes this,
remove the watchdog with:  python3 scripts/install_mac_widget.py --remove-watchdog
"""

import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path

RAW_ROOT = "https://raw.githubusercontent.com/alexpizarroj/quotes/main"
RAW_BASE = f"{RAW_ROOT}/widgets/scriptwidget"
PACKAGE_NAME = "quote-of-the-day"
PACKAGE_FILES = ("widget.json", "main.jsx")
# The app names a widget's folder after the "name" in its widget.json.
WIDGET_NAME = "Quote of the Day"
CLI_FORMULA = "everettjf/tap/scriptwidget-cli"
APP_STORE_URL = "macappstore://apps.apple.com/app/id1555600758"
APP_PATHS = (Path("/Applications/ScriptWidget.app"), Path.home() / "Applications/ScriptWidget.app")
# Where the Mac app keeps its widgets when iCloud Drive is on (its default).
SCRIPTS_DIR = Path.home() / "Library/Mobile Documents/iCloud~ScriptWidget/Documents/Scripts"
MINIMUM_MACOS = 26

# Run as `python3 -c "$(curl ...)"`, the script has no file, so there is no clone to install from
# and the files are downloaded instead.
HERE = Path(__file__).resolve().parent if "__file__" in globals() else Path("/nonexistent")
LOCAL_PACKAGE = HERE.parent / "widgets" / "scriptwidget" / PACKAGE_NAME

WATCHDOG_SCRIPT = "scriptwidget_watchdog.py"
LOCAL_WATCHDOG = HERE / WATCHDOG_SCRIPT
WATCHDOG_LABEL = "io.github.alexpizarroj.quotes.scriptwidget-watchdog"
# The watchdog runs on the Python that ships with macOS, which Homebrew's upgrades don't move.
SYSTEM_PYTHON = "/usr/bin/python3"
SUPPORT_DIR = Path.home() / "Library/Application Support/quote-of-the-day"
LAUNCH_AGENTS_DIR = Path.home() / "Library/LaunchAgents"
LOG_FILE = Path.home() / "Library/Logs/quote-of-the-day/scriptwidget-watchdog.log"
# Besides running when the app changes, the watchdog checks hourly in case macOS missed the change.
WATCHDOG_INTERVAL = 3600

FINAL_STEPS = f"""\
"{WIDGET_NAME}" is now in ScriptWidget's library. If the app was already open and doesn't list it,
quit and reopen it. Then add the widget to the desktop:
  1. Right-click the desktop and choose "Edit Widgets…"
  2. Search for ScriptWidget and drag the Large widget onto the desktop (it fits quotes best)
  3. Right-click the widget, choose "Edit Widget" and pick "{WIDGET_NAME}"
"""


class SetupError(Exception):
    """A problem the person running the script has to fix before trying again."""


def run(command: list[str]) -> None:
    subprocess.run(command, check=True)  # noqa: S603 - fixed commands, no shell


def run_quietly(command: list[str]) -> None:
    """Run a command whose failure is expected and harmless, such as unloading a missing job."""
    subprocess.run(command, check=False, capture_output=True)  # noqa: S603 - fixed commands


def step(message: str) -> None:
    print(f"\n==> {message}")


def check_macos(system: str, version: str) -> None:
    if system != "Darwin":
        raise SetupError("This script sets up a macOS widget; run it on a Mac.")
    major = int(version.split(".", maxsplit=1)[0] or 0)
    if major < MINIMUM_MACOS:
        raise SetupError(f"ScriptWidget needs macOS {MINIMUM_MACOS} or later; this is {version}.")


def ensure_cli(which: Callable[[str], str | None], runner: Callable[[list[str]], None]) -> str:
    """Return the path of the scriptwidget tool, installing it with Homebrew if needed."""
    found = which("scriptwidget")
    if found:
        print(f"Already installed: {found}")
        return found
    brew = which("brew")
    if not brew:
        raise SetupError("Homebrew is required. Install it from https://brew.sh and run again.")
    runner([brew, "install", CLI_FORMULA])
    found = which("scriptwidget")
    if not found:
        raise SetupError("Homebrew finished, but the scriptwidget command isn't on the PATH.")
    return found


def find_app(paths: tuple[Path, ...] = APP_PATHS) -> Path | None:
    return next((path for path in paths if path.exists()), None)


def ensure_app(app: Path | None, runner: Callable[[list[str]], None]) -> Path:
    """Return the ScriptWidget app, or open its App Store page and stop if it's missing."""
    if app:
        print(f"Already installed: {app}")
        return app
    runner(["open", APP_STORE_URL])
    raise SetupError(
        "The ScriptWidget app isn't installed. Its App Store page is open: "
        "install it, open it once, then run this script again."
    )


def ensure_library(scripts_dir: Path) -> Path:
    """Return the app's widget library, which exists once the app has been opened."""
    if not scripts_dir.is_dir():
        raise SetupError(
            "ScriptWidget's iCloud library wasn't found. Make sure iCloud Drive is on, "
            "open ScriptWidget once, then run this script again."
        )
    return scripts_dir


def fetch_package(destination: Path, download: Callable[[str], bytes]) -> Path:
    """Download the widget package, for when the script runs without a clone of the repo."""
    package = destination / PACKAGE_NAME
    package.mkdir(parents=True)
    for name in PACKAGE_FILES:
        (package / name).write_bytes(download(f"{RAW_BASE}/{PACKAGE_NAME}/{name}"))
    return package


def download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - fixed https URL
        return response.read()


def install_widget(
    cli: str, package: Path, scripts_dir: Path, runner: Callable[[list[str]], None]
) -> Path:
    """Validate the package, then copy it into the library, replacing any older version."""
    runner([cli, "check", str(package)])
    target = scripts_dir / WIDGET_NAME
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(package, target)
    print(f"Installed: {target}")
    return target


def watchdog_agent(script: Path, app: Path, log_file: Path) -> dict:
    """The LaunchAgent that runs the watchdog when the app changes, hourly and at login."""
    return {
        "Label": WATCHDOG_LABEL,
        "ProgramArguments": [SYSTEM_PYTHON, str(script), str(app)],
        "WatchPaths": [str(app), str(app / "Contents/Info.plist")],
        "StartInterval": WATCHDOG_INTERVAL,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": str(log_file),
        "StandardErrorPath": str(log_file),
    }


def install_watchdog(  # noqa: PLR0913 - each argument lets the tests stand in for the real system
    script: Path,
    app: Path,
    *,
    support_dir: Path,
    agents_dir: Path,
    log_file: Path,
    uid: int,
    runner: Callable[[list[str]], None],
    quiet_runner: Callable[[list[str]], None],
) -> Path:
    """Copy the watchdog somewhere stable and (re)load its LaunchAgent. Returns the agent's file."""
    support_dir.mkdir(parents=True, exist_ok=True)
    installed = support_dir / WATCHDOG_SCRIPT
    shutil.copyfile(script, installed)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    agents_dir.mkdir(parents=True, exist_ok=True)
    agent = agents_dir / f"{WATCHDOG_LABEL}.plist"
    agent.write_bytes(plistlib.dumps(watchdog_agent(installed, app, log_file)))
    quiet_runner(["launchctl", "bootout", f"gui/{uid}/{WATCHDOG_LABEL}"])
    runner(["launchctl", "bootstrap", f"gui/{uid}", str(agent)])
    print(f"Installed: {agent}")
    return agent


def remove_watchdog(
    *,
    support_dir: Path,
    agents_dir: Path,
    uid: int,
    quiet_runner: Callable[[list[str]], None],
) -> None:
    quiet_runner(["launchctl", "bootout", f"gui/{uid}/{WATCHDOG_LABEL}"])
    (agents_dir / f"{WATCHDOG_LABEL}.plist").unlink(missing_ok=True)
    (support_dir / WATCHDOG_SCRIPT).unlink(missing_ok=True)
    print("Removed the ScriptWidget update watchdog.")


def fail(message: str) -> int:
    # Flush the progress so far first, so the error appears after it when output is piped.
    sys.stdout.flush()
    print(f"\n{message}", file=sys.stderr)
    return 1


def this_system() -> tuple[str, str]:
    return platform.system(), platform.mac_ver()[0]


def main(  # noqa: PLR0913 - each argument lets the tests stand in for the real system
    argv: list[str] | None = None,
    *,
    system: Callable[[], tuple[str, str]] = this_system,
    which: Callable[[str], str | None] = shutil.which,
    runner: Callable[[list[str]], None] = run,
    quiet_runner: Callable[[list[str]], None] = run_quietly,
    app: Path | None = None,
    scripts_dir: Path = SCRIPTS_DIR,
    local_package: Path = LOCAL_PACKAGE,
    local_watchdog: Path = LOCAL_WATCHDOG,
    support_dir: Path = SUPPORT_DIR,
    agents_dir: Path = LAUNCH_AGENTS_DIR,
    log_file: Path = LOG_FILE,
    uid: int | None = None,
    downloader: Callable[[str], bytes] = download,
) -> int:
    args = sys.argv[1:] if argv is None else argv
    user = os.getuid() if uid is None else uid
    try:
        check_macos(*system())
        if args == ["--remove-watchdog"]:
            remove_watchdog(
                support_dir=support_dir, agents_dir=agents_dir, uid=user, quiet_runner=quiet_runner
            )
            return 0
        if args:
            raise SetupError("Usage: install_mac_widget.py [--remove-watchdog]")
        step("ScriptWidget command-line tool")
        cli = ensure_cli(which, runner)
        step("ScriptWidget app")
        installed_app = ensure_app(app or find_app(), runner)
        library = ensure_library(scripts_dir)
        with tempfile.TemporaryDirectory(prefix="quote-widget-") as workdir:
            step(f"Installing the {WIDGET_NAME} widget")
            package = (
                local_package
                if local_package.is_dir()
                else fetch_package(Path(workdir), downloader)
            )
            install_widget(cli, package, library, runner)
            step("Keeping the widget refreshing after ScriptWidget updates")
            watchdog = local_watchdog
            if not watchdog.is_file():
                watchdog = Path(workdir) / WATCHDOG_SCRIPT
                watchdog.write_bytes(downloader(f"{RAW_ROOT}/scripts/{WATCHDOG_SCRIPT}"))
            install_watchdog(
                watchdog,
                installed_app,
                support_dir=support_dir,
                agents_dir=agents_dir,
                log_file=log_file,
                uid=user,
                runner=runner,
                quiet_runner=quiet_runner,
            )
    except SetupError as error:
        return fail(str(error))
    except subprocess.CalledProcessError as error:
        return fail(f"This command failed: {' '.join(error.cmd)}")
    step("Last step, by hand")
    print(FINAL_STEPS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
