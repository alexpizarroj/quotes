# Mac setup

A runbook for an agent setting up this repository on a Mac. Take the steps in order and skip any that are already done; every command is safe to run again. At a **hand-off** the person acts and you wait for them, then carry on. Each step ends on a **done when** you can verify.

## 1. Tools

Install the command-line tools with `brew install git gh uv`. uv fetches the Python version the checks need.

- **Hand-off:** if `brew` is missing, the person installs Homebrew from <https://brew.sh> (it asks for their password).
- **Hand-off:** if `gh auth status` fails, the person runs `gh auth login`, which opens a browser. They need it to push and to reroll the daily quote.

**Done when** `brew`, `git`, `gh` and `uv` are on the PATH and `gh auth status` passes.

## 2. Clone

```bash
gh repo clone alexpizarroj/quotes ~/code/quotes
```

Without write access to `alexpizarroj/quotes`, changes go back through a fork and pull request.

**Done when** the clone exists and `git status` is clean.

## 3. Development environment

From the clone, run `uv sync --locked`, then every check in [the Checks workflow](../.github/workflows/checks.yml), plus `python3 scripts/pick.py --check`, which validates `quotes.md`.

**Done when** every check passes and `pytest` reports 100% coverage.

## 4. Mac widget

```bash
python3 scripts/install_mac_widget.py
```

It installs the widget and the update watchdog. When it stops with a message, the message names the hand-off:

- **Hand-off:** the ScriptWidget app is missing. The script opens its App Store page; the person installs the app and opens it once. Then run the script again.
- **Hand-off:** ScriptWidget's iCloud library is missing. The person turns on iCloud Drive and opens the app once.
- **Hand-off:** putting the widget on the desktop. Relay the steps the script prints at the end.

**Done when** `launchctl print gui/$(id -u)/io.github.alexpizarroj.quotes.scriptwidget-watchdog` shows the watchdog loaded, and the desktop widget shows the same quote as `curl -s https://alexpizarroj.github.io/quotes/today.json`. The person confirms the second part by looking, or you take a screenshot if you're allowed to.

## Finish

Report each step as done, or as waiting on its hand-off. Two things a Mac never needs: the daily trigger, which runs on a Linux machine (README, "Daily trigger"), and the Android widget, which is set up on the phone ([widgets/android/README.md](../widgets/android/README.md)).
