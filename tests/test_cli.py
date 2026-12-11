"""Tests for the shconfparser CLI: help, commands, colour rules and exit codes."""

import io
import json
import os
from pathlib import Path

import pytest

from shconfparser import cli, color

DATA = Path(__file__).resolve().parent.parent / "data"
CAPTURE = str(DATA / "shcommands.txt")
RUN = str(DATA / "shrun.txt")
CDP = "Device ID,Local Intrfce,Holdtme,Capability,Platform,Port ID"


class Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("NO_COLOR", "FORCE_COLOR", "TERM", "WT_SESSION", "TERM_PROGRAM"):
        monkeypatch.delenv(var, raising=False)


def run(capsys, *args):
    rc = cli.main(list(args))
    out, err = capsys.readouterr()
    return rc, out, err


# ---------------------------------------------------------------- help


@pytest.mark.parametrize("command", ["split", "parse", "tree", "table", "data", "query"])
def test_every_command_has_help_with_examples(capsys, command):
    with pytest.raises(SystemExit) as e:
        cli.main([command, "--help"])
    out = capsys.readouterr().out
    assert e.value.code == 0
    assert "Examples:" in out and f"shconfparser {command}" in out


def test_top_help_lists_commands_exit_codes_and_examples(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    for text in ("commands:", "split", "query", "exit codes:", "Examples:"):
        assert text in out
    assert "\033[" not in out  # captured output is not a terminal


def test_help_is_coloured_when_forced(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--color", "always", "tree", "--help"])
    out = capsys.readouterr().out
    assert "\033[34;1musage:" in out
    assert "\033[32m  shconfparser tree" in out


# ---------------------------------------------------------------- commands


def test_split_lists_commands(capsys):
    rc, out, _ = run(capsys, "split", CAPTURE)
    assert rc == 0
    for name in ("running", "version", "cdp_neighbors", "ip_interface_brief"):
        assert name in out


def test_split_json(capsys):
    rc, out, _ = run(capsys, "split", CAPTURE, "--json")
    assert rc == 0 and set(json.loads(out)) >= {"running", "cdp_neighbors"}


def test_tree_modern_and_legacy(capsys):
    _, out, _ = run(capsys, "tree", RUN)
    assert json.loads(out)["hostname"] == "R1"
    _, out, _ = run(capsys, "tree", RUN, "--style", "legacy")
    assert "hostname R1" in json.loads(out)


def test_table_from_capture(capsys):
    rc, out, _ = run(capsys, "table", CAPTURE, "--command", "cdp_neighbors", "--headers", CDP)
    rows = json.loads(out)
    assert rc == 0 and rows[0]["Device ID"] == "R2" and rows[0]["Port ID"] == "Fas 0/0"


def test_table_bad_header_is_error(capsys):
    rc, _, err = run(capsys, "table", CAPTURE, "--command", "cdp_neighbors", "--headers", "Nope")
    assert rc == 2 and "header not found" in err


def test_data_lines(capsys):
    _, out, _ = run(capsys, "data", CAPTURE, "--command", "version")
    assert any("Cisco IOS Software" in line for line in json.loads(out))


def test_parse_whole_capture(capsys):
    rc, out, _ = run(capsys, "parse", CAPTURE, "--table", f"cdp_neighbors={CDP}")
    data = json.loads(out)
    assert rc == 0
    assert data["running"]["hostname"] == "R1"
    assert data["cdp_neighbors"][0]["Device ID"] == "R2"
    assert isinstance(data["version"], list)


def test_query_match_and_no_match(capsys):
    rc, out, _ = run(capsys, "query", RUN, "/hostname", "--json")
    assert rc == 0 and json.loads(out)["matches"] == ["R1"]
    rc, _, _ = run(capsys, "query", RUN, "//does-not-exist")
    assert rc == 1


def test_unknown_command_and_missing_file(capsys):
    rc, _, err = run(capsys, "tree", CAPTURE, "--command", "bogus")
    assert rc == 2 and "found: running" in err
    rc, _, err = run(capsys, "tree", "no/such/file.txt")
    assert rc == 2 and "file not found" in err


def test_stdin(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("hostname R9\ninterface Gi1\n duplex auto\n"))
    _, out, _ = run(capsys, "tree", "-")
    assert json.loads(out)["hostname"] == "R9"


def test_yaml_output_is_valid_yaml(capsys):
    yaml = pytest.importorskip("yaml")
    _, out, _ = run(capsys, "parse", CAPTURE, "-o", "yaml", "--table", f"cdp_neighbors={CDP}")
    _, js, _ = run(capsys, "parse", CAPTURE, "--table", f"cdp_neighbors={CDP}")
    assert yaml.safe_load(out) == json.loads(js)


# ---------------------------------------------------------------- colour rules


def test_color_flag_after_command_and_json_stays_plain(capsys):
    rc, out, _ = run(capsys, "query", RUN, "/hostname", "--color=always")
    assert rc == 0 and "\033[" in out
    rc, out, _ = run(capsys, "query", RUN, "/hostname", "--json", "--color", "always")
    assert "\033[" not in out and json.loads(out)["count"] == 1


def test_no_color_env_wins_over_always(capsys, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    _, out, _ = run(capsys, "--color", "always", "split", CAPTURE)
    assert "\033[" not in out


def test_force_color_env(capsys, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    _, out, _ = run(capsys, "split", CAPTURE)
    assert "\033[" in out


def test_decide_color_tty_pipe_dumb(monkeypatch):
    assert color.decide_color("auto", Tty()) is True
    assert color.decide_color("auto", io.StringIO()) is False
    assert color.decide_color("never", Tty()) is False
    monkeypatch.setenv("TERM", "dumb")
    assert color.decide_color("auto", Tty()) is False


def test_windows_classic_console(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(color, "_win_vt", lambda stream: False)
    assert color.decide_color("auto", Tty()) is False  # VT could not be enabled
    monkeypatch.setattr(color, "_win_vt", lambda stream: True)
    assert color.decide_color("auto", Tty()) is True


def test_windows_terminal(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(color, "_win_vt", lambda stream: False)
    monkeypatch.setenv("WT_SESSION", "1")
    assert color.decide_color("auto", Tty()) is True


def test_pop_color_args():
    assert color.pop_color_args(["tree", "f", "--color", "always"]) == ("always", ["tree", "f"])
    assert color.pop_color_args(["--no-color", "tree"]) == ("never", ["tree"])
    assert color.pop_color_args(["query", "f", "/x", "--json", "--color=always"])[0] == "never"
