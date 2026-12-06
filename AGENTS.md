# Agent notes

This repository is a quote collection with a daily pick, published to <https://alexpizarroj.github.io/quotes/> and shown by home-screen widgets. [README.md](README.md) explains how it all fits together.

## "Set up the quote widget on my Mac"

Everything is done by one idempotent script. It needs macOS 26 or later, [Homebrew](https://brew.sh) and Python 3. Run it from a clone:

```bash
python3 scripts/install_mac_widget.py
```

Or without a clone:

```bash
python3 -c "$(curl -fsSL https://raw.githubusercontent.com/alexpizarroj/quotes/main/scripts/install_mac_widget.py)"
```

It installs the ScriptWidget command-line tool, checks that the ScriptWidget app is installed, copies the widget into the app's iCloud library and sets up the update watchdog (a LaunchAgent; see the README's "ScriptWidget updates freeze the Mac widget"). It stops with a message when something needs the person:

- **The ScriptWidget app is missing.** The script opens its App Store page. The person installs it and opens it once, then you run the script again. Don't try to install App Store apps yourself.
- **ScriptWidget's iCloud library is missing.** iCloud Drive must be on and the app opened once.

The one step only the person can do is putting the widget on the desktop. Relay the steps the script prints at the end: right-click the desktop, choose "Edit Widgets…", drag ScriptWidget's Large widget onto the desktop, then right-click it, choose "Edit Widget" and pick "Quote of the Day".

To check the result:

- `launchctl print gui/$(id -u)/io.github.alexpizarroj.quotes.scriptwidget-watchdog` shows the watchdog loaded.
- The widget shows the same quote as `curl -s https://alexpizarroj.github.io/quotes/today.json`. Ask the person to look, or take a screenshot if you have permission.

If the widget is stuck on an old quote, read the README section on ScriptWidget updates before changing anything else.

## Android

See [widgets/android/README.md](widgets/android/README.md). It's a manual KWGT setup on the phone.

## Working on the repository

Scripts use only Python's standard library. Run the checks with [uv](https://docs.astral.sh/uv/) before committing: `uv run ruff check .`, `uv run ruff format --check .`, `uv run ty check` and `uv run pytest`, which needs 100% coverage. `scripts/scriptwidget_watchdog.py` runs on the Python that ships with macOS (3.9), so keep it free of newer syntax; a test runs it with `/usr/bin/python3`.
