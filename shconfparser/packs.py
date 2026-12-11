"""OS packs: per-OS descriptions of prompts, command names and output shapes.

A pack is a folder holding ``pack.yaml`` (name, version, summary, depends) and
one entry file (``<last-part-of-name>.yaml``) that says, for one network OS:

* ``prompt``   - regex for the CLI prompt line that starts each command,
* ``detect``   - regexes that identify this OS in a capture (e.g. show version),
* ``commands`` - for each command: a name, a regex on the command text, and
  how to parse its output (``tree``, ``table`` with ``headers``, or ``data``),
* ``examples`` - sample output with expected results, run by tests and
  ``shconfparser pack validate``.

Packs never describe fields with regex templates. They only describe the
structure the device prints (prompt, header names), so parsing stays
template-free. See docs/PACKS.md.
"""

import logging
import os
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple, Union

from . import _yaml
from .exceptions import PackError

if TYPE_CHECKING:  # pragma: no cover
    from .parser import Parser

logger = logging.getLogger(__name__)

BUILTIN_DIR = Path(__file__).resolve().parent / "packs"
ENV_VAR = "SHCONFPARSER_PACKS"
SCHEMA = "shconfparser/v1"
TYPES = ("tree", "table", "data")
CORE = "core"

# '{show}' in a command 'match' expands to any abbreviation of show / display.
SHOW = r"(?:sh(?:ow?)?|dis(?:p(?:l(?:ay?)?)?)?)"
NO_END = "\x00"  # table end marker that never occurs in text

_PACK_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*$")
_CMD_NAME = re.compile(r"[a-z0-9][a-z0-9_]*$")
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)$")

_PACK_KEYS = {"name", "version", "summary", "depends"}
_ENTRY_KEYS = {"schema", "id", "summary", "extends", "prompt", "detect", "commands", "examples"}
_CMD_KEYS = {"name", "match", "type", "headers", "end", "skip", "summary"}
_EXAMPLE_KEYS = {"input", "detect", "expect"}
_EXPECT_KEYS = {"type", "count", "first", "keys"}


def _compile(pattern: str, what: str, flags: int = 0) -> "re.Pattern[str]":
    try:
        return re.compile(pattern.replace("{show}", SHOW), flags)
    except re.error as e:
        raise PackError(f"{what}: invalid regex {pattern!r}: {e}") from None


def normalize_command(text: str) -> str:
    """Lower-case a command and collapse its whitespace: 'Sh  IP int' -> 'sh ip int'."""
    return " ".join(text.lower().split())


def slug(command: str) -> str:
    """Generic name for a command no pack knows: 'sh ip ospf nei' -> 'ip_ospf_nei'."""
    words = normalize_command(command).split()
    if words and re.fullmatch(SHOW, words[0]):
        words = words[1:]
    parts = [re.sub(r"[^a-z0-9]+", "_", w).strip("_") for w in words]
    return "_".join(p for p in parts if p) or "command"


@dataclass
class CommandSpec:
    """How to name and parse one command's output."""

    name: str
    match: str
    type: str = "data"
    headers: List[str] = field(default_factory=list)
    end: Optional[str] = None
    skip: List[str] = field(default_factory=list)
    summary: str = ""
    origin: str = ""  # pack that defined (or last overrode) this command

    def __post_init__(self) -> None:
        what = f"{self.origin}: command {self.name!r}"
        self.pattern = _compile(self.match, what, re.IGNORECASE)
        self.skip_patterns = [_compile(s, f"{what} skip") for s in self.skip]

    def matches(self, command: str) -> bool:
        return bool(self.pattern.search(normalize_command(command)))

    def clean(self, lines: Sequence[str]) -> List[str]:
        """Drop lines matched by any ``skip`` regex (banners, timestamps...)."""
        if not self.skip_patterns:
            return list(lines)
        return [ln for ln in lines if not any(p.search(ln) for p in self.skip_patterns)]

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"name": self.name, "match": self.match, "type": self.type}
        for key in ("headers", "end", "skip", "summary"):
            value = getattr(self, key)
            if value:
                out[key] = value
        out["from"] = self.origin
        return out


@dataclass
class Segment:
    """One command found in a capture, with its output lines."""

    name: str
    command: str
    prompt_line: str
    lines: List[str]
    spec: Optional[CommandSpec] = None

    @property
    def type(self) -> str:
        return self.spec.type if self.spec else "data"


@dataclass
class Pack:
    """A loaded and resolved pack."""

    name: str
    version: str
    summary: str
    path: Path
    source: str
    depends: List[str] = field(default_factory=list)
    extends: Optional[str] = None
    prompt: str = ""
    detect: List[str] = field(default_factory=list)
    commands: List[CommandSpec] = field(default_factory=list)
    examples: List[Dict[str, Any]] = field(default_factory=list)
    chain: List[str] = field(default_factory=list)  # [self, parent, ..., core]
    raw_commands: List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.prompt_re: Optional[re.Pattern[str]] = None
        self.detect_res: List[re.Pattern[str]] = []

    def match(self, command: str) -> Optional[CommandSpec]:
        """Return the first command spec whose regex matches ``command``."""
        for spec in self.commands:
            if spec.matches(command):
                return spec
        return None

    def command(self, name: str) -> Optional[CommandSpec]:
        return next((c for c in self.commands if c.name == name), None)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "summary": self.summary,
            "extends": self.extends,
            "chain": self.chain,
            "source": self.source,
            "prompt": self.prompt,
            "detect": self.detect,
            "commands": [c.to_dict() for c in self.commands],
            "examples": len(self.examples),
        }


# ---------------------------------------------------------------- loading


def _check_keys(obj: Any, allowed: set, what: str) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        raise PackError(f"{what}: expected a mapping")
    extra = sorted(set(obj) - allowed)
    if extra:
        raise PackError(
            f"{what}: unknown field(s) {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}"
        )
    return obj


def _str_list(value: Any, what: str) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise PackError(f"{what}: expected a list of strings")
    return list(value)


def _read_yaml(path: Path) -> Any:
    try:
        return _yaml.load(path.read_text(encoding="utf-8"), str(path))
    except _yaml.YamlError as e:
        raise PackError(str(e)) from None
    except OSError as e:
        raise PackError(f"{path}: {e}") from None


def version_tuple(version: str) -> Tuple[int, int, int]:
    m = _VERSION.match(version)
    if not m:
        raise PackError(f"version {version!r} must look like 1.2.3")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _load_pack(folder: Path, root: Path, source: str) -> Pack:
    name = folder.relative_to(root).as_posix()
    meta = _check_keys(_read_yaml(folder / "pack.yaml"), _PACK_KEYS, f"{name}/pack.yaml")
    if meta.get("name") != name:
        raise PackError(
            f"{name}/pack.yaml: name {meta.get('name')!r} must equal the folder path {name!r}"
        )
    if not _PACK_NAME.match(name):
        raise PackError(f"{name}: pack names are lower-case words joined by '/', e.g. cisco/ios-xe")
    version = str(meta.get("version", ""))
    version_tuple(version)
    summary = meta.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise PackError(f"{name}/pack.yaml: 'summary' is required")
    depends = _str_list(meta.get("depends"), f"{name}/pack.yaml depends")

    files = sorted(p for p in folder.glob("*.yaml") if p.name != "pack.yaml")
    expected = name.rsplit("/", 1)[-1] + ".yaml"
    if [p.name for p in files] != [expected]:
        raise PackError(
            f"{name}: expected exactly one entry file named {expected}, found {[p.name for p in files]}"
        )
    entry = _check_keys(_read_yaml(files[0]), _ENTRY_KEYS, f"{name}/{expected}")
    if entry.get("schema") != SCHEMA:
        raise PackError(f"{name}/{expected}: schema must be {SCHEMA!r}")
    if entry.get("id") != name:
        raise PackError(f"{name}/{expected}: id {entry.get('id')!r} must equal the pack name")

    commands = entry.get("commands") or []
    if not isinstance(commands, list):
        raise PackError(f"{name}/{expected}: 'commands' must be a list")
    seen = set()
    for i, cmd in enumerate(commands, 1):
        what = f"{name}/{expected} commands[{i}]"
        _check_keys(cmd, _CMD_KEYS, what)
        cname = cmd.get("name")
        if not isinstance(cname, str) or not _CMD_NAME.match(cname):
            raise PackError(f"{what}: 'name' must be lower_snake_case, got {cname!r}")
        if cname in seen:
            raise PackError(f"{what}: duplicate command name {cname!r}")
        seen.add(cname)
        if "type" in cmd and cmd["type"] not in TYPES:
            raise PackError(f"{what} ({cname}): type must be one of {', '.join(TYPES)}")
        for key in ("match", "end", "summary"):
            if key in cmd and not isinstance(cmd[key], str):
                raise PackError(f"{what} ({cname}): '{key}' must be a string")
        for key in ("headers", "skip"):
            if key in cmd:
                _str_list(cmd[key], f"{what} ({cname}) {key}")

    examples = entry.get("examples") or []
    if not isinstance(examples, list):
        raise PackError(f"{name}/{expected}: 'examples' must be a list")
    for i, ex in enumerate(examples, 1):
        what = f"{name}/{expected} examples[{i}]"
        _check_keys(ex, _EXAMPLE_KEYS, what)
        if not isinstance(ex.get("input"), str):
            raise PackError(f"{what}: 'input' (sample output, use '|') is required")
        for cname, exp in (ex.get("expect") or {}).items():
            _check_keys(exp, _EXPECT_KEYS, f"{what} expect.{cname}")

    for key in ("extends", "prompt", "summary"):
        if entry.get(key) is not None and not isinstance(entry[key], str):
            raise PackError(f"{name}/{expected}: '{key}' must be a string")

    return Pack(
        name=name,
        version=version,
        summary=summary.strip(),
        path=folder,
        source=source,
        depends=depends,
        extends=entry.get("extends"),
        prompt=entry.get("prompt") or "",
        detect=_str_list(entry.get("detect"), f"{name}/{expected} detect"),
        examples=examples,
        raw_commands=commands,
    )


class PackRegistry:
    """Loads packs from the built-in folder, ``$SHCONFPARSER_PACKS`` and ``dirs``.

    Later folders win: a pack in ``dirs`` with the same name as a built-in one
    replaces it. A pack that fails to load is recorded in :attr:`errors` and
    does not stop the others from loading.
    """

    def __init__(
        self, dirs: Optional[Sequence[Union[str, Path]]] = None, builtin: bool = True
    ) -> None:
        roots: List[Tuple[Path, str]] = []
        if builtin:
            roots.append((BUILTIN_DIR, "built-in"))
        for d in [p for p in os.environ.get(ENV_VAR, "").split(os.pathsep) if p] + list(dirs or []):
            roots.append((Path(d).expanduser().resolve(), str(d)))
        self.roots = roots
        self.packs: Dict[str, Pack] = {}
        self.errors: Dict[str, str] = {}
        for root, source in roots:
            if not root.is_dir():
                self.errors[str(root)] = f"pack folder not found: {root}"
                continue
            for meta in sorted(root.rglob("pack.yaml")):
                key = meta.parent.relative_to(root).as_posix()
                try:
                    self.packs[key] = _load_pack(meta.parent, root, source)
                    self.errors.pop(key, None)
                except PackError as e:
                    self.packs.pop(key, None)
                    self.errors[key] = str(e)
        for name in list(self.packs):
            try:
                self._resolve(name, [])
            except PackError as e:
                self.errors[name] = str(e)
        for name in self.errors:
            self.packs.pop(name, None)

    def __repr__(self) -> str:
        return f"PackRegistry(packs={len(self.packs)}, errors={len(self.errors)})"

    # -- resolution
    def _resolve(self, name: str, stack: List[str]) -> Pack:
        if name not in self.packs:
            reason = self.errors.get(name, "not found")
            raise PackError(f"pack {name!r}: {reason}")
        pack = self.packs[name]
        if pack.chain:
            return pack
        if name in stack:
            raise PackError(f"{name}: 'extends' loop: {' -> '.join(stack + [name])}")
        for dep in pack.depends:
            if dep not in self.packs and dep not in self.errors:
                raise PackError(f"{name}: depends on unknown pack {dep!r}")

        parent: Optional[Pack] = None
        if pack.extends:
            if pack.extends not in pack.depends:
                raise PackError(
                    f"{name}: extends {pack.extends!r}, so list it in pack.yaml 'depends'"
                )
            parent = self._resolve(pack.extends, stack + [name])

        inherited = list(parent.commands) if parent else []
        index = {c.name: i for i, c in enumerate(inherited)}
        new: List[CommandSpec] = []
        for raw in pack.raw_commands:
            if raw["name"] in index:  # override: merge onto the parent's command
                base = inherited[index[raw["name"]]].to_dict()
                base.pop("from")
                merged = {**base, **raw}
                if merged.get("type") != "table":  # headers/end only mean something for tables
                    merged.pop("headers", None)
                    merged.pop("end", None)
                inherited[index[raw["name"]]] = CommandSpec(**merged, origin=name)
            else:
                if not raw.get("match"):
                    raise PackError(f"{name}: command {raw['name']!r} needs a 'match' regex")
                new.append(CommandSpec(**raw, origin=name))
        for spec in new + inherited:
            if spec.type == "table" and not spec.headers:
                raise PackError(f"{spec.origin}: table command {spec.name!r} needs 'headers'")
        pack.commands = new + inherited  # own new commands are tried first

        pack.prompt = pack.prompt or (parent.prompt if parent else "")
        if not pack.prompt:
            raise PackError(f"{name}: 'prompt' is required (or extend a pack that has one)")
        pack.prompt_re = _compile(pack.prompt, f"{name}: prompt")
        pack.detect_res = [_compile(d, f"{name}: detect", re.MULTILINE) for d in pack.detect]
        pack.chain = [name] + (parent.chain if parent else [])
        return pack

    # -- lookup
    def names(self) -> List[str]:
        return sorted(self.packs)

    def get(self, name: str) -> Pack:
        """Return a pack by name, or raise PackError (with the load error if any)."""
        if name in self.packs:
            return self.packs[name]
        if name in self.errors:
            raise PackError(f"pack {name!r} failed to load: {self.errors[name]}")
        raise PackError(f"unknown pack {name!r}; available: {', '.join(self.names()) or 'none'}")

    def detect(self, lines: Sequence[str]) -> Tuple[Pack, Optional[str]]:
        """Guess the OS pack from a capture.

        Every pack's ``detect`` regexes are searched in the text. Among packs
        that match, the most specific one (longest ``extends`` chain) wins.
        Returns ``(pack, matched_text)``, or ``(core, None)`` if nothing matched.
        """
        text = "\n".join(ln.rstrip("\r\n") for ln in lines)
        best: Optional[Tuple[int, str, str]] = None
        for pack in self.packs.values():
            for rx in pack.detect_res:
                m = rx.search(text)
                if m:
                    cand = (len(pack.chain), pack.name, m.group(0))
                    if best is None or (cand[0], best[1]) > (best[0], cand[1]):
                        best = cand
                    break
        if best:
            return self.packs[best[1]], best[2]
        return self.get(CORE), None

    def resolve(self, os_name: Optional[str], lines: Sequence[str]) -> Pack:
        """``None`` or ``'auto'`` -> detect from ``lines``; otherwise the named pack."""
        if not os_name or os_name == "auto":
            return self.detect(lines)[0]
        return self.get(os_name)

    # -- splitting
    def split(
        self, lines: Sequence[str], pack: Pack, prompt: Optional[str] = None
    ) -> "OrderedDict[str, Segment]":
        """Split a capture into commands using the pack's prompt (TFP-S).

        A line matching the prompt regex starts a new command. The first
        prompt whose command looks like one (known to the pack, or starting
        with show/display) fixes the hostname; after that only prompts with the
        same hostname count, so output lines that happen to contain '#' or '>'
        are never mistaken for prompts. A prompt with no command ends the
        current command. Names come from the pack, or from the command text.
        """
        rx = _compile(prompt, "--prompt") if prompt else pack.prompt_re
        assert rx is not None
        has_cmd, has_host = "cmd" in rx.groupindex, "host" in rx.groupindex
        out: OrderedDict[str, Segment] = OrderedDict()
        host: Optional[str] = None
        current: Optional[Segment] = None
        show = re.compile(SHOW + r"\b", re.IGNORECASE)

        for raw in lines:
            line = raw.rstrip("\r\n")
            m = rx.match(line)
            if m:
                if has_cmd:
                    cmd = (m.group("cmd") or "").strip()
                else:
                    tail = re.split(r"[#>]", line, maxsplit=1)
                    cmd = tail[1].strip() if len(tail) > 1 else ""
                h = m.group("host") if has_host else None
                if host is None and cmd and (pack.match(cmd) or show.match(cmd)):
                    host = h
                if host is not None and h == host:
                    current = None
                    if cmd:
                        spec = pack.match(cmd)
                        name = spec.name if spec else slug(cmd)
                        n, unique = 2, name
                        while unique in out:
                            unique, n = f"{name}_{n}", n + 1
                        current = Segment(unique, cmd, line, [], spec)
                        out[unique] = current
                    continue
            if current is not None:
                current.lines.append(line)
        return out

    # -- parsing
    @staticmethod
    def parse_segment(segment: Segment, parser: "Parser") -> Any:
        """Parse one segment with its spec: tree, table (list of rows) or data (lines)."""
        spec = segment.spec
        lines = spec.clean(segment.lines) if spec else list(segment.lines)
        if segment.type == "tree":
            if not any(ln.strip() for ln in lines):
                return {}
            return parser.parse_tree(lines)
        if segment.type == "table" and spec:
            table = parser.parse_table(lines, spec.headers, pattern=spec.end or NO_END)
            if table is not None:
                return table
            logger.warning(
                "%s: table header not found (%s); returning lines",
                segment.name,
                ", ".join(spec.headers),
            )
        return [ln.rstrip() for ln in lines if ln.strip()]

    # -- validation
    def run_examples(self, pack: Pack) -> List[str]:
        """Run a pack's examples. Returns a list of failure messages (empty = pass)."""
        from .parser import Parser

        failures: List[str] = []
        parser = Parser(output_format="legacy", log_level=logging.WARNING)
        for i, ex in enumerate(pack.examples, 1):
            tag = f"{pack.name} example {i}"
            lines = ex["input"].splitlines()
            if ex.get("detect"):
                got = self.detect(lines)[0].name
                if got != ex["detect"]:
                    failures.append(f"{tag}: detected {got!r}, expected {ex['detect']!r}")
            segments = self.split(lines, pack)
            for cname, exp in (ex.get("expect") or {}).items():
                if cname not in segments:
                    found = ", ".join(segments) or "none"
                    failures.append(f"{tag}: command {cname!r} not found (found: {found})")
                    continue
                value = self.parse_segment(segments[cname], parser)
                failures += [f"{tag}: {cname}: {msg}" for msg in _check_expect(value, exp or {})]
        return failures

    def validate(self, names: Optional[Sequence[str]] = None) -> Dict[str, List[str]]:
        """Load errors plus example failures, per pack. Empty lists mean OK."""
        report: Dict[str, List[str]] = {}
        wanted = list(names) if names else sorted(set(self.packs) | set(self.errors))
        for name in wanted:
            if name in self.errors:
                report[name] = [self.errors[name]]
            elif name in self.packs:
                report[name] = self.run_examples(self.packs[name])
            else:
                report[name] = [f"unknown pack {name!r}"]
        return report


def _kind(value: Any) -> str:
    if isinstance(value, dict):
        return "tree"
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        return "table"
    return "data"


def _check_expect(value: Any, exp: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    kind = _kind(value)
    if "type" in exp and exp["type"] != kind:
        errs.append(f"type is {kind}, expected {exp['type']}")
    if "count" in exp and len(value) != exp["count"]:
        errs.append(f"count is {len(value)}, expected {exp['count']}")
    if "first" in exp:
        first = value[0] if isinstance(value, list) and value else None
        if isinstance(exp["first"], dict):
            for k, v in exp["first"].items():
                got = first.get(k) if isinstance(first, dict) else None
                if str(got) != str(v):
                    errs.append(f"first row {k!r} is {got!r}, expected {v!r}")
        elif str(first) != str(exp["first"]):
            errs.append(f"first item is {first!r}, expected {exp['first']!r}")
    for key in exp.get("keys") or []:
        if not (isinstance(value, dict) and key in value):
            errs.append(f"missing key {key!r}")
    return errs


def scaffold(name: str, dest: Union[str, Path], extends: Optional[str] = CORE) -> List[Path]:
    """Write a starter pack (pack.yaml + entry file) under ``dest/name``."""
    if not _PACK_NAME.match(name):
        raise PackError(
            f"pack names are lower-case words joined by '/', e.g. acme/os; got {name!r}"
        )
    folder = Path(dest) / name
    entry = folder / (name.rsplit("/", 1)[-1] + ".yaml")
    if folder.exists() and any(folder.iterdir()):
        raise PackError(f"{folder} already exists and is not empty")
    folder.mkdir(parents=True, exist_ok=True)
    depends = f"[{CORE}]" if extends in (None, CORE) else f"[{CORE}, {extends}]"
    (folder / "pack.yaml").write_text(
        f"name: {name}\nversion: 0.1.0\nsummary: TODO one line about this OS\ndepends: {depends}\n",
        encoding="utf-8",
    )
    lines = [f"schema: {SCHEMA}", f"id: {name}", "summary: TODO what this OS adds or changes"]
    if extends:
        lines.append(f"extends: {extends}")
    else:
        lines.append(r"prompt: '^(?P<host>[\w.:/@-]+?)(?:\([^)]*\))?[#>]\s*(?P<cmd>.*)$'")
    lines += [
        "detect:",
        "  - 'TODO text that only this OS prints, e.g. in show version'",
        "commands:",
        "  - name: interfaces_brief",
        "    match: '^{show} int\\w* br'",
        "    type: table",
        "    headers: [Interface, Status]",
        "examples:",
        "  - input: |",
        "      router#show interfaces brief",
        "      Interface    Status",
        "      eth0         up",
        "    expect:",
        "      interfaces_brief: { type: table, count: 1, first: { Interface: eth0 } }",
    ]
    entry.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [folder / "pack.yaml", entry]


_DEFAULT: Dict[Tuple[str, ...], PackRegistry] = {}


def registry(dirs: Optional[Sequence[Union[str, Path]]] = None) -> PackRegistry:
    """Cached registry for the built-in packs plus ``dirs`` (and $SHCONFPARSER_PACKS)."""
    key = tuple(str(d) for d in dirs or []) + (os.environ.get(ENV_VAR, ""),)
    if key not in _DEFAULT:
        _DEFAULT[key] = PackRegistry(dirs)
    return _DEFAULT[key]
