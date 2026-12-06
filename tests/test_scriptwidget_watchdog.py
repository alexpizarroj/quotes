"""Behaviour of the watchdog: it stops ScriptWidget's widget extension only after an app update."""

import os
import signal
import subprocess
from pathlib import Path

import pytest

import scriptwidget_watchdog as watchdog

UPDATED_AT = 1_800_000_000.0


@pytest.fixture
def app(tmp_path: Path) -> Path:
    """A ScriptWidget.app whose widget extension was last updated at UPDATED_AT."""
    path = tmp_path / "ScriptWidget.app"
    info = path / watchdog.EXTENSION / "Contents" / "Info.plist"
    info.parent.mkdir(parents=True)
    info.write_text("<plist/>")
    os.utime(info, (UPDATED_AT, UPDATED_AT))
    return path


def ps_output(app: Path, *rows: tuple[int, str]) -> str:
    """`ps` lines for extension processes, mixed with unrelated ones."""
    binary = app / watchdog.EXTENSION_BINARY
    lines = [
        "    1 30-00:00:00 /sbin/launchd",
        "  777    01:00 /bin/zsh -c grep ScriptWidgetMacWidget",
    ]
    lines += [f"{pid:>5} {elapsed:>11} {binary} -BSServiceDomains {{}}" for pid, elapsed in rows]
    return "\n".join(lines) + "\n"


class Killer:
    def __init__(self, gone: tuple[int, ...] = ()) -> None:
        self.killed: list[tuple[int, int]] = []
        self.gone = gone

    def __call__(self, pid: int, sig: int) -> None:
        if pid in self.gone:
            raise ProcessLookupError(pid)
        self.killed.append((pid, sig))


class TestReadsProcesses:
    @pytest.mark.parametrize(
        ("text", "seconds"),
        [("00:07", 7), ("29:24", 1764), ("01:02:03", 3723), ("4-16:46:37", 405_997)],
    )
    def test_parses_ps_elapsed_time(self, text, seconds):
        assert watchdog.parse_elapsed(text) == seconds

    def test_finds_only_the_extension(self, app):
        output = ps_output(app, (948, "4-00:00:00"), (18382, "05:00")) + "garbage\n"
        binary = str(app / watchdog.EXTENSION_BINARY)

        assert watchdog.extension_processes(output, binary) == [(948, 345_600), (18382, 300)]


class TestDecidesWhatIsStale:
    def test_only_processes_started_by_the_update(self):
        now = UPDATED_AT + 100
        processes = [(1, 200), (2, 100), (3, 50)]

        assert watchdog.stale(processes, UPDATED_AT, now) == [1, 2]


class TestRuns:
    def test_stops_an_extension_older_than_the_update(self, app, capsys):
        kill = Killer()
        now = UPDATED_AT + 3600
        output = ps_output(app, (948, "2-00:00:00"), (18382, "10:00"))

        assert watchdog.main([str(app)], ps=lambda: output, kill=kill, clock=lambda: now) == 0
        assert kill.killed == [(948, signal.SIGTERM)]
        assert "Stopped widget extension 948" in capsys.readouterr().out

    def test_leaves_an_up_to_date_extension_alone(self, app, capsys):
        kill = Killer()
        output = ps_output(app, (18382, "10:00"))

        watchdog.main([str(app)], ps=lambda: output, kill=kill, clock=lambda: UPDATED_AT + 3600)

        assert kill.killed == []
        assert capsys.readouterr().out == ""

    def test_ignores_a_process_that_already_ended(self, app, capsys):
        kill = Killer(gone=(948,))
        output = ps_output(app, (948, "2-00:00:00"))

        watchdog.main([str(app)], ps=lambda: output, kill=kill, clock=lambda: UPDATED_AT + 60)

        assert capsys.readouterr().out == ""

    def test_does_nothing_without_the_app(self, tmp_path):
        def ps() -> str:
            raise AssertionError("should not list processes")

        assert watchdog.main([str(tmp_path / "missing.app")], ps=ps) == 0

    def test_defaults_to_the_installed_app(self, monkeypatch):
        monkeypatch.setattr(watchdog.sys, "argv", ["scriptwidget_watchdog.py"])
        monkeypatch.setattr(watchdog, "DEFAULT_APP", Path("/nonexistent/ScriptWidget.app"))

        assert watchdog.main() == 0

    def test_lists_real_processes(self):
        assert str(os.getpid()) in watchdog.list_processes()

    def test_runs_on_the_python_that_ships_with_macos(self, app):
        system_python = Path("/usr/bin/python3")
        if not system_python.exists():
            pytest.skip("no system Python here")
        script = Path(watchdog.__file__)
        result = subprocess.run(  # noqa: S603 - fixed interpreter and test files
            [str(system_python), str(script), str(app)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert (result.returncode, result.stderr) == (0, "")
