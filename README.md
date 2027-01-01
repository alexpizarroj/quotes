# Quotes

A personal collection of quotes, plus a daily job that picks one and publishes it for home-screen widgets.

**Setting up on a Mac?** Point a coding agent (Claude Code, Codex and the like) at this repository and ask it to set up everything. It follows [`docs/mac-setup.md`](docs/mac-setup.md): the tools, the clone, the development environment and its checks, and the desktop widget, stopping for you where only you can act.

**An app with accounts** is being built in [`app`](app/README.md). Except for Development and License, the rest of this page is about the single-person version that runs today.

## How it works

- [`quotes.md`](quotes.md) is the collection. Add quotes by appending to it.
- Every day at 04:17 Bolivia time, the [workflow](.github/workflows/daily.yml) runs [`scripts/pick.py`](scripts/pick.py). The first run of the day, Bolivia time, picks one quote, records it in `history.json` and publishes it to GitHub Pages; later runs reuse that pick. No quote repeats until all the others have been shown.
- Widgets read the published files:

| File | Contents |
|---|---|
| `today.json` | Today's quote: `text`, `short`, `paragraphs`, `author`, `source`, `tags`, `date` |
| `widget.png` | Today's quote drawn as a card (1140×600, transparent corners), for image widgets |
| `today.txt` | Today's quote as plain text |
| `quotes.json` | Every quote |
| `history.json` | Which quote was shown on which day |
| `index.html` | A page showing today's quote |

Base URL: <https://alexpizarroj.github.io/quotes/>

## Getting a different quote today

Run the workflow by hand: on GitHub, open **Actions → Quote of the day → Run workflow** and leave "Pick a different quote for today" ticked. From a terminal:

```bash
gh workflow run daily.yml -R alexpizarroj/quotes
```

Each run replaces today's quote with one not yet shown today. The widgets pick it up on their next refresh, within about an hour on both the Mac and Android.

## Daily trigger

The workflow has no GitHub schedule: an hourly cron ran only about three times a day, at random hours. Instead, a systemd user timer on an always-on Linux machine dispatches it with `reroll=false`, so a second run the same day reuses the pick. Linger must be on (`loginctl enable-linger`) and `gh` logged in.

`~/.config/systemd/user/quote-of-the-day.service`:

```ini
[Unit]
Description=Dispatch the quote-of-the-day workflow on alexpizarroj/quotes
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=2h
StartLimitBurst=12

[Service]
Type=oneshot
ExecStart=/usr/bin/gh workflow run daily.yml -R alexpizarroj/quotes -f reroll=false
Restart=on-failure
RestartSec=5min
```

`~/.config/systemd/user/quote-of-the-day.timer`:

```ini
[Unit]
Description=Pick the quote of the day at 04:17, Bolivia time

[Timer]
OnCalendar=*-*-* 04:17:00 America/La_Paz
Persistent=true

[Install]
WantedBy=timers.target
```

Enable it with `systemctl --user enable --now quote-of-the-day.timer`; check it with `systemctl --user list-timers quote-of-the-day.timer` and `journalctl --user -u quote-of-the-day`.

## Adding a quote

Append a block to `quotes.md`, separated from the previous one by a `---` line:

```markdown
Quote text, with line breaks as they should be displayed.

— Author, optional source #topic #topic
```

Spanish quotes get a `#es` tag. Check the file with `python3 scripts/pick.py --check`.

## Development

The scripts need only Python's standard library to run; the app also uses boto3, which Lambda provides. The checks use [uv](https://docs.astral.sh/uv/):

```bash
uv run ruff check .          # lint
uv run ruff format .         # format
uv run ty check              # types
uv run pytest                # tests, with 100% coverage required
```

The [Checks workflow](.github/workflows/checks.yml) runs all four on every push.

## Widgets

| Mac (ScriptWidget) | Android (KWGT) |
|---|---|
| <img src="docs/mac-widget.png" alt="Quote of the day as a large macOS desktop widget, above the Weather, Stocks and Calendar widgets" width="300"> | <img src="docs/android-widget.png" alt="Quote of the day card on an Android home screen" width="420"> |

- **Mac:** [`widgets/scriptwidget/quote-of-the-day`](widgets/scriptwidget/quote-of-the-day), a native desktop widget for the [ScriptWidget](https://github.com/everettjf/ScriptWidget) app. It comes in small, medium, large and extra large, and picks the biggest text size at which the whole quote fits. A quote with several paragraphs keeps them apart while the text stays comfortably big (17pt or more in the large widget); a longer one is set as a single block, so it doesn't have to shrink as far. **Large** is the recommended size: most quotes fit comfortably, as in the screenshot. Set it up with one command; it needs macOS 26 or later, Homebrew and Python:

  ```bash
  python3 -c "$(curl -fsSL https://raw.githubusercontent.com/alexpizarroj/quotes/main/scripts/install_mac_widget.py)"
  ```

  Or, from a clone, `python3 scripts/install_mac_widget.py`. It installs the ScriptWidget command-line tool, opens the app's App Store page if the app is missing (install it, open it once and run the command again), then checks the widget and copies it into the app's iCloud library, so it also reaches your other Macs. It also sets up the [update watchdog](#scriptwidget-updates-freeze-the-mac-widget). Run it again after changing the widget to update it. Adding the widget to the desktop is the one step macOS can't automate; the script prints how. To preview changes to the widget, run `scriptwidget preview widgets/scriptwidget/quote-of-the-day`.

- **Android:** [`widgets/android/README.md`](widgets/android/README.md), a KWGT widget.

### ScriptWidget updates freeze the Mac widget

When the App Store updates ScriptWidget, macOS keeps the widget's old background process (its extension) running. Every refresh that process serves fails, so the widget stays on the same quote, for days if nothing else restarts it. In the system log this shows up as `chronod` reporting `bundleStubNotSupported` and `timelineReloadFailed` for `com.everettjf.scriptwidget.macwidget`.

The installer works around it with a small watchdog, [`scripts/scriptwidget_watchdog.py`](scripts/scriptwidget_watchdog.py). A LaunchAgent (`io.github.alexpizarroj.quotes.scriptwidget-watchdog`) runs it when the app changes and once an hour. It stops the extension only if the extension started before the app's last update; macOS starts the updated one on the next refresh. It writes to `~/Library/Logs/quote-of-the-day/scriptwidget-watchdog.log` only when it acts.

- Check that it's loaded: `launchctl print gui/$(id -u)/io.github.alexpizarroj.quotes.scriptwidget-watchdog`
- Fix a frozen widget by hand: `pkill -f ScriptWidgetMacWidget.appex`
- Remove the watchdog once ScriptWidget handles updates itself: `python3 scripts/install_mac_widget.py --remove-watchdog`

## License

The code is under the [MIT license](LICENSE). The quotes belong to their authors and aren't covered by it.
