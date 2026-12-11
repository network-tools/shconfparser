"""A small, strict YAML subset loader for pack files (no dependencies).

Supported:
    block mappings and sequences, ``- key: value`` items, nested blocks,
    flow collections on one line (``[a, b]``, ``{ k: v }``),
    single- and double-quoted strings, ``#`` comments,
    literal block scalars (``|``, ``|-``, ``|+``),
    plain scalars resolved like PyYAML: null/~, booleans (true/false/yes/no/on/off),
    integers and simple floats.

Not supported (raises :class:`YamlError` with the line number):
    anchors/aliases, tags, multiple documents, folded scalars (``>``),
    complex keys, flow collections spanning several lines, tab indentation.

Shipped packs are checked against PyYAML in the test suite, so both read
them the same way.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["YamlError", "load"]


class YamlError(ValueError):
    """Invalid or unsupported YAML, with the source and line number."""

    def __init__(self, message: str, line: int = 0, source: str = "<string>") -> None:
        self.line = line
        self.source = source
        where = f"{source}:{line}" if line else source
        super().__init__(f"{where}: {message}")


_BOOL = {
    **dict.fromkeys(("true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"), True),
    **dict.fromkeys(("false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"), False),
}
_NULL = {"", "~", "null", "Null", "NULL"}
_INT = re.compile(r"[-+]?(0|[1-9][0-9]*)$")
_FLOAT = re.compile(r"[-+]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?$")
_ESCAPES = {"\\": "\\", '"': '"', "/": "/", "n": "\n", "t": "\t", "r": "\r", "0": "\0", " ": " "}


def _resolve(text: str) -> Any:
    if text in _NULL:
        return None
    if text in _BOOL:
        return _BOOL[text]
    if _INT.match(text):
        return int(text)
    if _FLOAT.match(text):
        return float(text)
    return text


class _Flow:
    """Parses one line's worth of inline value: scalar, quoted, [..] or {..}."""

    def __init__(self, text: str, line: int, source: str) -> None:
        self.s, self.i, self.line, self.source = text, 0, line, source

    def err(self, msg: str) -> YamlError:
        return YamlError(msg, self.line, self.source)

    def ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] == " ":
            self.i += 1

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def done(self) -> None:
        self.ws()
        if self.i < len(self.s) and self.s[self.i] != "#":
            raise self.err(f"unexpected text: {self.s[self.i:]!r}")

    def value(self, flow: bool) -> Any:
        self.ws()
        c = self.peek()
        if c == "[":
            return self.seq()
        if c == "{":
            return self.map()
        if c in ("'", '"'):
            return self.quoted()
        if c in ("&", "*", "!", "|", ">", "%", "@", "`"):
            raise self.err(f"unsupported YAML feature starting with {c!r}")
        return _resolve(self.plain(flow))

    def plain(self, flow: bool, key: bool = False) -> str:
        start = self.i
        while self.i < len(self.s):
            c = self.s[self.i]
            if c == "#" and self.i > start and self.s[self.i - 1] == " ":
                break
            if flow and c in ",]}":
                break
            if flow and c == "?" and self.s[self.i + 1 : self.i + 2] in ("", " ", ",", "]", "}"):
                raise self.err("quote values ending in '?' inside [ ] or { }, e.g. 'OK?'")
            if (
                (flow or key)
                and c == ":"
                and self.s[self.i + 1 : self.i + 2] in ("", " ", ",", "]", "}")
            ):
                break
            if c == "\t":
                raise self.err("tabs are not allowed")
            self.i += 1
        return self.s[start : self.i].strip()

    def quoted(self) -> str:
        q = self.s[self.i]
        self.i += 1
        out: List[str] = []
        while True:
            if self.i >= len(self.s):
                raise self.err("unterminated quoted string (multi-line strings are not supported)")
            c = self.s[self.i]
            if q == "'" and c == "'":
                if self.s[self.i + 1 : self.i + 2] == "'":
                    out.append("'")
                    self.i += 2
                    continue
                self.i += 1
                return "".join(out)
            if q == '"' and c == '"':
                self.i += 1
                return "".join(out)
            if q == '"' and c == "\\":
                e = self.s[self.i + 1 : self.i + 2]
                if e in _ESCAPES:
                    out.append(_ESCAPES[e])
                    self.i += 2
                    continue
                if e == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", self.s[self.i + 2 : self.i + 6]):
                    out.append(chr(int(self.s[self.i + 2 : self.i + 6], 16)))
                    self.i += 6
                    continue
                raise self.err(
                    f"invalid escape '\\{e}' in double quotes; use single quotes for regex"
                )
            out.append(c)
            self.i += 1

    def seq(self) -> List[Any]:
        self.i += 1
        items: List[Any] = []
        while True:
            self.ws()
            if self.peek() == "]":
                self.i += 1
                return items
            if not self.peek():
                raise self.err("unterminated '[' (flow collections must fit on one line)")
            items.append(self.value(flow=True))
            self.ws()
            if self.peek() == ",":
                self.i += 1
            elif self.peek() != "]":
                raise self.err("expected ',' or ']'")

    def map(self) -> Dict[str, Any]:
        self.i += 1
        out: Dict[str, Any] = {}
        while True:
            self.ws()
            if self.peek() == "}":
                self.i += 1
                return out
            if not self.peek():
                raise self.err("unterminated '{' (flow collections must fit on one line)")
            key = self.quoted() if self.peek() in ("'", '"') else self.plain(flow=True)
            self.ws()
            if self.peek() != ":":
                raise self.err(f"expected ':' after key {key!r}")
            self.i += 1
            if key in out:
                raise self.err(f"duplicate key {key!r}")
            self.ws()
            out[key] = None if self.peek() in (",", "}") else self.value(flow=True)
            self.ws()
            if self.peek() == ",":
                self.i += 1
            elif self.peek() != "}":
                raise self.err("expected ',' or '}'")


class _Loader:
    def __init__(self, text: str, source: str) -> None:
        self.lines = text.replace("\r\n", "\n").split("\n")
        self.pos = 0
        self.source = source

    def err(self, msg: str, line: Optional[int] = None) -> YamlError:
        return YamlError(msg, (self.pos if line is None else line) + 1, self.source)

    # -- line helpers
    def _significant(self) -> Optional[Tuple[int, str]]:
        """Skip blank/comment lines; return (indent, content) of the next line."""
        while self.pos < len(self.lines):
            raw = self.lines[self.pos]
            stripped = raw.lstrip(" ")
            if raw[: len(raw) - len(stripped)].count("\t") or stripped.startswith("\t"):
                raise self.err("tabs are not allowed in indentation")
            if stripped == "" or stripped.startswith("#"):
                self.pos += 1
                continue
            if stripped.startswith("---") or stripped.startswith("..."):
                if self.pos == 0 and stripped.strip() == "---":
                    self.pos += 1
                    continue
                raise self.err("multiple documents are not supported")
            return len(raw) - len(stripped), stripped
        return None

    def _split_key(self, content: str) -> Optional[Tuple[str, str]]:
        """Return (key, rest) if content is 'key: rest' / 'key:', else None."""
        if content.startswith(("[", "{", "- ")) or content == "-":
            return None
        f = _Flow(content, self.pos + 1, self.source)
        if content[0] in ("'", '"'):
            key = f.quoted()
            f.ws()
        else:
            if content[0] in ("?", "&", "*", "!", "|", ">"):
                return None
            key = f.plain(flow=False, key=True)
        if f.peek() != ":" or f.s[f.i + 1 : f.i + 2] not in ("", " "):
            return None
        return key, content[f.i + 1 :].strip()

    # -- block parsers
    def node(self, parent_indent: int) -> Any:
        sig = self._significant()
        if sig is None or sig[0] <= parent_indent:
            return None
        indent, content = sig
        if content == "-" or content.startswith("- "):
            return self.seq(indent)
        if self._split_key(content) is not None:
            return self.map(indent)
        f = _Flow(content, self.pos + 1, self.source)
        value = f.value(flow=False)
        f.done()
        self.pos += 1
        nxt = self._significant()
        if nxt is not None and nxt[0] > parent_indent and nxt[0] >= indent:
            raise self.err("multi-line plain scalars are not supported; use '|'")
        return value

    def map(self, indent: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        while True:
            sig = self._significant()
            if sig is None or sig[0] < indent:
                return out
            if sig[0] > indent:
                raise self.err("unexpected indentation")
            kv = self._split_key(sig[1])
            if kv is None:
                if sig[1] == "-" or sig[1].startswith("- "):
                    return out  # a sequence at the parent's level
                raise self.err(f"expected 'key: value', got {sig[1]!r}")
            key, rest = kv
            if key in out:
                raise self.err(f"duplicate key {key!r}")
            line = self.pos
            self.pos += 1
            out[key] = self._value_after_key(indent, rest, line)

    def _value_after_key(self, indent: int, rest: str, line: int) -> Any:
        if rest.split(" #")[0].strip() in ("|", "|-", "|+"):
            return self.literal(indent, rest.split(" #")[0].strip())
        if rest.startswith(">"):
            raise self.err("folded scalars ('>') are not supported; use '|'", line)
        if rest == "" or rest.startswith("#"):
            sig = self._significant()
            if sig is not None and sig[0] == indent and (sig[1] == "-" or sig[1].startswith("- ")):
                return self.seq(indent)
            return self.node(indent)
        f = _Flow(rest, line + 1, self.source)
        value = f.value(flow=False)
        f.done()
        return value

    def seq(self, indent: int) -> List[Any]:
        out: List[Any] = []
        while True:
            sig = self._significant()
            if sig is None or sig[0] < indent:
                return out
            if sig[0] > indent:
                raise self.err("unexpected indentation")
            content = sig[1]
            if not (content == "-" or content.startswith("- ")):
                return out
            item = content[1:].lstrip(" ")
            if item == "" or item.startswith("#"):
                self.pos += 1
                out.append(self.node(indent))
                continue
            # Re-read the item as if it started on its own line at its column.
            col = indent + (len(content) - len(item))
            self.lines[self.pos] = " " * col + item
            out.append(self.node(indent))

    def literal(self, indent: int, style: str) -> str:
        body: List[str] = []
        block_indent: Optional[int] = None
        while self.pos < len(self.lines):
            raw = self.lines[self.pos]
            if raw.strip() == "":
                body.append("")
                self.pos += 1
                continue
            cur = len(raw) - len(raw.lstrip(" "))
            if cur <= indent:
                break
            if block_indent is None:
                block_indent = cur
            if cur < block_indent:
                break
            body.append(raw[block_indent:])
            self.pos += 1
        # trailing blank lines belong to chomping, not content
        trailing = 0
        while body and body[-1] == "":
            body.pop()
            trailing += 1
        text = "\n".join(body)
        if style == "|-" or not body:
            return text
        if style == "|+":
            return text + "\n" * (trailing + 1)
        return text + "\n"


def load(text: str, source: str = "<string>") -> Any:
    """Parse ``text`` (the supported YAML subset) into Python objects."""
    loader = _Loader(text, source)
    value = loader.node(-1)
    if loader._significant() is not None:
        raise loader.err("unexpected content (check indentation)")
    return value
