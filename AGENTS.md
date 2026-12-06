# Agent notes

This repository is a quote collection with a daily pick, published to <https://alexpizarroj.github.io/quotes/> and shown by home-screen widgets. [README.md](README.md) explains how it all fits together.

## "Set up everything for this repository on my Mac"

Work through these steps in order. Skip any that are already done; every command here is safe to run again. Stop and hand over to the person at the steps marked **(person)**, then carry on once they're done. Finish with the checklist at the end and report what's done and anything left.

### 1. Tools

- **Homebrew** **(person)**: if `brew` is missing, ask the person to install it from <https://brew.sh>. The installer asks for their password.
- **Command-line tools**: `brew install git gh uv`. uv installs the Python version the checks need on its own.
- **GitHub sign-in** **(person)**: if `gh auth status` fails, ask the person to run `gh auth login`. It's interactive and opens a browser. They need it to push changes and to request a different quote of the day.
- **Google Chrome** (optional): only `scripts/render.sh` uses it, and the daily workflow runs that script on GitHub. Skip it unless the person wants to render `widget.png` locally.

### 2. The clone

```bash
gh repo clone alexpizarroj/quotes ~/code/quotes
```

Use another folder if the person prefers one. Without write access to `alexpizarroj/quotes`, they can still do all of this from a clone, but changes go back through a fork and pull request.

### 3. The development environment

From the clone:

```bash
uv sync --locked
```

Then confirm it works. These are the same checks the Checks workflow runs on every push:

```bash
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run pytest                    # needs 100% coverage
python3 scripts/pick.py --check  # validates quotes.md
```

### 4. The Mac widget

```bash
python3 scripts/install_mac_widget.py
```

It needs macOS 26 or later. It installs the ScriptWidget command-line tool, checks that the ScriptWidget app is installed and copies the widget into the app's iCloud library. It also loads the update watchdog, a LaunchAgent that keeps the widget refreshing after ScriptWidget updates; see the README's "ScriptWidget updates freeze the Mac widget". The script stops with a message when it needs the person:

- **(person)** The ScriptWidget app is missing. The script opens its App Store page. The person installs the app and opens it once, then you run the script again. Don't try to install App Store apps yourself.
- **(person)** ScriptWidget's iCloud library is missing. iCloud Drive must be on and the app opened once.
- **(person)** Putting the widget on the desktop. Relay the steps the script prints at the end: right-click the desktop, choose "Edit Widgets…", drag ScriptWidget's Large widget onto the desktop, then right-click it, choose "Edit Widget" and pick "Quote of the Day".

### Checklist

- [ ] `brew`, `git`, `gh` and `uv` are installed, and `gh auth status` passes.
- [ ] The checks in step 3 pass.
- [ ] `launchctl print gui/$(id -u)/io.github.alexpizarroj.quotes.scriptwidget-watchdog` shows the watchdog loaded.
- [ ] The desktop widget shows the same quote as `curl -s https://alexpizarroj.github.io/quotes/today.json`. Ask the person to look, or take a screenshot if you're allowed to.

### Not part of the Mac setup

- **The daily trigger.** A systemd timer on an always-on Linux machine starts the daily workflow; see the README's "Daily trigger". A Mac doesn't need it.
- **The Android widget.** It's set up by hand in KWGT on the phone: [widgets/android/README.md](widgets/android/README.md).

## Everyday tasks

- **Add quotes.** Append blocks to `quotes.md` in the format the README describes, run `python3 scripts/pick.py --check`, then commit and push. Run `git pull --rebase` first: the daily workflow commits `history.json` every day.
- **A different quote today.** `gh workflow run daily.yml -R alexpizarroj/quotes`. The widgets pick it up on their next refresh, within about an hour.
- **Preview the published files.** Don't run `pick.py` without `--check` in the clone: it rewrites `history.json`, which only the daily workflow should change. Point it at a copy instead:

  ```bash
  tmp=$(mktemp -d) && cp quotes.md history.json "$tmp"
  python3 scripts/pick.py --root "$tmp" && open "$tmp/site/index.html"
  ```

- **Preview a change to the Mac widget.** `scriptwidget preview widgets/scriptwidget/quote-of-the-day`. Then run `python3 scripts/install_mac_widget.py` again to put the new version on the desktop.
- **Widget stuck on an old quote.** Read the README section on ScriptWidget updates before changing anything else.

## Working on the code

Scripts use only Python's standard library. Run the checks in step 3 before committing. `scripts/scriptwidget_watchdog.py` runs on the Python that ships with macOS (3.9), so keep it free of newer syntax; a test runs it with `/usr/bin/python3`.
