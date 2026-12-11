"""Terminal colour for the shconfparser CLI.

Colour is for people only: it is on when the stream is a terminal and off for
pipes, files and ``--json``. Honours ``NO_COLOR``, ``FORCE_COLOR`` and
``TERM=dumb``. On the classic Windows console it turns on VT processing, and
stays plain if that fails. Uses only the 16 basic ANSI colours.
"""

import os
import re
import sys
from typing import Any, Dict, List, Optional, TextIO

_STATE: Dict[str, bool] = {"out": False, "err": False}

CODES = {
    "reset": "0",
    "bold": "1",
    "dim": "2",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "bright_red": "91",
    "bright_green": "92",
    "bright_yellow": "93",
    "bright_blue": "94",
    "bright_magenta": "95",
    "bright_cyan": "96",
}

# Meaning-based palette. Red is reserved for errors.
HEADING = ("blue", "bold")
COMMAND = ("cyan", "bold")
FLAG = ("cyan",)
EXAMPLE = ("green",)
NOTE = ("dim",)
KEY = ("cyan",)
STRING = ("green",)
OK = ("bright_green", "bold")
WARN = ("bright_yellow", "bold")
ERROR = ("bright_red", "bold")
# How a command is parsed: tree / table / data.
TYPE = {"tree": ("bright_blue", "bold"), "table": ("bright_green", "bold"), "data": ("dim",)}


def _win_vt(stream: TextIO) -> bool:
    """Turn on ANSI processing on the classic Windows console."""
    try:
        import ctypes
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        h = k.GetStdHandle(-11 if stream is sys.stdout else -12)
        mode = wintypes.DWORD()
        if not k.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        return bool(mode.value & 4) or bool(k.SetConsoleMode(h, mode.value | 4))
    except Exception:
        return False


def _modern_win() -> bool:
    e = os.environ
    return bool(
        e.get("WT_SESSION") or e.get("TERM_PROGRAM") == "vscode" or "xterm" in e.get("TERM", "")
    )


def decide_color(mode: str = "auto", stream: Optional[TextIO] = None) -> bool:
    """Decide whether to colour ``stream`` for ``mode`` (auto, always, never)."""
    stream = stream or sys.stdout
    if mode == "never":
        return False
    if os.environ.get("NO_COLOR"):
        return False
    forced = mode == "always" or os.environ.get("FORCE_COLOR", "") not in ("", "0")
    if not forced:
        if os.environ.get("TERM") == "dumb":
            return False
        if not (hasattr(stream, "isatty") and stream.isatty()):
            return False
    if os.name == "nt" and not _modern_win():
        return _win_vt(stream) or forced
    return True


def setup(mode: str = "auto") -> None:
    """Set colour for stdout and stderr once, at CLI start-up."""
    _STATE["out"] = decide_color(mode, sys.stdout)
    _STATE["err"] = decide_color(mode, sys.stderr)


def enabled(err: bool = False) -> bool:
    return _STATE["err" if err else "out"]


def paint(text: str, *styles: str, err: bool = False) -> str:
    """Wrap ``text`` in ANSI codes when colour is on for that stream."""
    if not styles or not enabled(err):
        return text
    return f"\033[{';'.join(CODES[s] for s in styles)}m{text}\033[0m"


def pop_color_args(argv: List[str]) -> "tuple[str, List[str]]":
    """Read ``--color MODE`` / ``--color=MODE`` / ``--no-color`` anywhere in argv.

    Done before argparse so ``--help`` is coloured too and the flag works
    before or after the command. ``--json`` forces ``never``.
    """
    mode, rest, skip = "auto", [], False
    for i, arg in enumerate(argv):
        if skip:
            skip = False
            continue
        if arg == "--no-color":
            mode = "never"
        elif arg == "--color" and i + 1 < len(argv):
            mode, skip = argv[i + 1], True
        elif arg.startswith("--color="):
            mode = arg.split("=", 1)[1]
        else:
            rest.append(arg)
    if mode not in ("auto", "always", "never"):
        mode = "auto"
    if "--json" in rest:
        mode = "never"
    return mode, rest


# ---------------------------------------------------------------- help text

_HEAD_RE = re.compile(r"^(usage:|[A-Za-z][\w ()/,-]*:)(.*)$")
_OPT_RE = re.compile(r"^(  -\S.*?)(\s{2,}.*)?$")
_CMD_RE = re.compile(r"^(    )(\S+)(.*)$")
_EXIT_RE = re.compile(r"^(  )([0-9]+)(\s+.*)$")
_EXIT_STYLE = {"0": OK, "1": WARN, "2": ERROR}


def color_help(text: str) -> str:
    """Colour argparse help/usage text. Returns it unchanged when colour is off."""
    if not enabled():
        return text
    out, section = [], ""
    for line in text.split("\n"):
        head = _HEAD_RE.match(line)
        if head and not line.startswith(" "):
            section = head.group(1).lower()
            out.append(paint(head.group(1), *HEADING) + head.group(2))
            continue
        if section.startswith("examples"):
            if line.strip():
                cmd, sep, note = line.partition("  #")
                out.append(paint(cmd, *EXAMPLE) + (paint(sep + note, *NOTE) if sep else ""))
            else:
                out.append(line)
            continue
        if section.startswith("exit codes"):
            m = _EXIT_RE.match(line)
            if m:
                out.append(
                    m.group(1) + paint(m.group(2), *_EXIT_STYLE.get(m.group(2), OK)) + m.group(3)
                )
                continue
        if "commands" in section:
            m = _CMD_RE.match(line)
            if m:
                out.append(m.group(1) + paint(m.group(2), *COMMAND) + m.group(3))
                continue
        m = _OPT_RE.match(line)
        if m:
            out.append(paint(m.group(1), *FLAG) + (m.group(2) or ""))
            continue
        out.append(line)
    return "\n".join(out)


# ---------------------------------------------------------------- data output

_JSON_TOKEN = re.compile(r'("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b')
_YAML_KEY = re.compile(r"^(\s*(?:- )*)([^\s:#-][^:]*?|\"(?:\\.|[^\"\\])*\")(:)(?=\s|$)(.*)$")


def color_json(text: str) -> str:
    """Colour pretty-printed JSON: keys cyan, strings green, null/true/false dim."""
    if not enabled():
        return text

    def repl(m: "re.Match[str]") -> str:
        if m.group(1) is not None:
            if m.group(2):
                return paint(m.group(1), *KEY) + m.group(2)
            return paint(m.group(1), *STRING)
        return paint(m.group(3), *NOTE)

    return _JSON_TOKEN.sub(repl, text)


def color_yaml(text: str) -> str:
    """Colour YAML from :func:`to_yaml`: keys cyan, values green, null dim."""
    if not enabled():
        return text
    out = []
    for line in text.split("\n"):
        m = _YAML_KEY.match(line)
        if m:
            value = m.group(4)
            v = value.strip()
            styled = paint(value, *NOTE) if v in ("null", "{}", "[]") else paint(value, *STRING)
            out.append(m.group(1) + paint(m.group(2), *KEY) + m.group(3) + (styled if v else ""))
        elif line.lstrip().startswith("- "):
            dash = line.index("- ") + 2
            out.append(line[:dash] + paint(line[dash:], *STRING))
        else:
            out.append(line)
    return "\n".join(out)


# ---------------------------------------------------------------- YAML writer

_PLAIN = re.compile(r"[A-Za-z_./][\w./-]*(?: [\w./-]+)*")
_RESERVED = {"yes", "no", "true", "false", "null", "on", "off", "y", "n", "~"}


def _scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict) and not value:
        return "{}"
    if isinstance(value, list) and not value:
        return "[]"
    s = str(value)
    if _PLAIN.fullmatch(s) and s.lower() not in _RESERVED:
        return s
    import json

    return json.dumps(s)  # a JSON string is a valid YAML double-quoted scalar


def to_yaml(obj: Any, indent: int = 0) -> str:
    """Write dicts, lists and scalars as block YAML (no dependency on PyYAML)."""
    pad = "  " * indent
    if isinstance(obj, dict) and obj:
        lines = []
        for k, v in obj.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{_scalar(str(k))}:")
                lines.append(to_yaml(v, indent + 1))
            else:
                lines.append(f"{pad}{_scalar(str(k))}: {_scalar(v)}")
        return "\n".join(lines)
    if isinstance(obj, list) and obj:
        lines = []
        for v in obj:
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}- " + to_yaml(v, indent + 1).lstrip())
            else:
                lines.append(f"{pad}- {_scalar(v)}")
        return "\n".join(lines)
    return pad + _scalar(obj)
