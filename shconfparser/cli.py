"""Command-line interface for shconfparser.

Every command and its options explain themselves with ``--help``, including
examples. Output is coloured only on a terminal; pipes, files and ``--json``
stay plain.
"""

import argparse
import json
import logging
import sys
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional

from . import __version__, color
from . import packs as packs_mod
from .color import paint
from .exceptions import PackError
from .packs import Pack, PackRegistry, Segment
from .parser import Parser

HELP_FMT = argparse.RawDescriptionHelpFormatter

EXIT_OK, EXIT_EMPTY, EXIT_ERROR = 0, 1, 2

EXIT_TEXT = """exit codes:
  0   success
  1   nothing found (query matched nothing, split found no commands, pack examples failed)
  2   bad usage or input (missing file, unknown command or pack, table header not found)"""

PACKS_TEXT = """packs:
  A pack describes one network OS: its prompt, the command names, and how each
  command's output is shaped (tree, table with headers, or lines). The OS is
  detected from the capture unless you pass --os. List them: shconfparser pack list"""

INPUT_TEXT = (
    "FILE is a text file, or '-' to read standard input. If FILE is a capture of\n"
    "several show commands, use --command NAME to pick one (see: shconfparser split FILE)."
)


class CliError(Exception):
    """A user-facing error: printed in red, exit code 2."""


class ColorParser(argparse.ArgumentParser):
    """ArgumentParser whose help and usage are coloured on a terminal."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if sys.version_info >= (3, 14):
            kwargs["color"] = False  # same look on every Python version
        super().__init__(*args, **kwargs)

    def format_help(self) -> str:
        return color.color_help(super().format_help())

    def format_usage(self) -> str:
        return color.color_help(super().format_usage())

    def error(self, message: str) -> "Any":
        self.print_usage(sys.stderr)
        sys.stderr.write(f"{paint('error:', *color.ERROR, err=True)} {message}\n")
        sys.exit(EXIT_ERROR)


def _sub(
    sub: "argparse._SubParsersAction[Any]",
    name: str,
    help: str,
    description: str,
    examples: List[str],
    **kw: Any,
) -> argparse.ArgumentParser:
    """Add a subcommand whose --help shows a description and an Examples section."""
    epilog = "Examples:\n" + "\n".join(f"  {e}" for e in examples) if examples else None
    parser: argparse.ArgumentParser = sub.add_parser(
        name, help=help, description=description, epilog=epilog, formatter_class=HELP_FMT, **kw
    )
    return parser


# ---------------------------------------------------------------- input


def _read(path: str) -> List[str]:
    if path == "-":
        return sys.stdin.readlines()
    try:
        with open(path, encoding="utf-8") as f:
            return f.readlines()
    except FileNotFoundError:
        raise CliError(f"file not found: {path}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise CliError(f"cannot read {path}: {e}") from None


def _registry(ns: argparse.Namespace) -> PackRegistry:
    reg = packs_mod.registry(getattr(ns, "pack_dir", None) or [])
    for name, err in reg.errors.items():
        logging.warning("pack %s not loaded: %s", name, err)
    return reg


def _pack(ns: argparse.Namespace, lines: List[str]) -> Pack:
    try:
        pack = _registry(ns).resolve(getattr(ns, "os", None), lines)
    except PackError as e:
        raise CliError(str(e)) from None
    logging.info("using pack %s", pack.name)
    return pack


def _segments(ns: argparse.Namespace, lines: List[str]) -> "tuple[Pack, OrderedDict[str, Segment]]":
    pack = _pack(ns, lines)
    try:
        return pack, _registry(ns).split(lines, pack, ns.prompt)
    except PackError as e:
        raise CliError(str(e)) from None


def _select(ns: argparse.Namespace) -> "tuple[List[str], Optional[Segment]]":
    """Return the lines to parse (whole FILE, or one command) and its segment."""
    lines = _read(ns.file)
    if not getattr(ns, "command", None):
        return lines, None
    _, parts = _segments(ns, lines)
    if ns.command not in parts:
        found = ", ".join(parts) or "none"
        raise CliError(f"command '{ns.command}' not in {ns.file} (found: {found})")
    seg = parts[ns.command]
    return (seg.spec.clean(seg.lines) if seg.spec else seg.lines), seg


# ---------------------------------------------------------------- output


def _emit(data: Any, ns: argparse.Namespace) -> None:
    if getattr(ns, "output", "json") == "yaml":
        print(color.color_yaml(color.to_yaml(data)))
    else:
        print(color.color_json(json.dumps(data, indent=ns.indent)))


def _parser(style: str = "modern") -> Parser:
    return Parser(output_format="legacy" if style == "legacy" else "json")


def _headers(text: str) -> List[str]:
    names = [h.strip() for h in text.split(",") if h.strip()]
    if not names:
        raise CliError("--headers needs at least one column name")
    return names


# ---------------------------------------------------------------- commands


def cmd_split(ns: argparse.Namespace) -> int:
    pack, parts = _segments(ns, _read(ns.file))
    if ns.json:
        print(json.dumps({k: seg.lines for k, seg in parts.items()}, indent=2))
        return EXIT_OK if parts else EXIT_EMPTY
    if not parts:
        print(
            paint("no show commands found", *color.WARN)
            + paint(f"  (pack {pack.name}, prompt: {ns.prompt or pack.prompt})", *color.NOTE)
        )
        return EXIT_EMPTY
    width = max(len(k) for k in parts)
    print(paint(f"pack: {pack.name}", *color.NOTE))
    print(paint(f"{'COMMAND':<{width}}  {'TYPE':<5}  {'LINES':>5}  SOURCE", *color.HEADING))
    for name, seg in parts.items():
        kind = paint(f"{seg.type:<5}", *color.TYPE.get(seg.type, color.NOTE))
        print(
            f"{paint(f'{name:<{width}}', *color.COMMAND)}  {kind}  {len(seg.lines):>5}  "
            f"{paint(seg.prompt_line.strip(), *color.NOTE)}"
        )
    return EXIT_OK


def cmd_tree(ns: argparse.Namespace) -> int:
    lines, _ = _select(ns)
    try:
        tree = _parser(ns.style).parse_tree(lines)
    except Exception as e:
        raise CliError(f"cannot parse tree: {e}") from None
    _emit(tree, ns)
    return EXIT_OK


def cmd_table(ns: argparse.Namespace) -> int:
    lines, seg = _select(ns)
    spec = seg.spec if seg else None
    if ns.headers:
        headers = _headers(ns.headers)
    elif spec and spec.headers:
        headers = spec.headers
    else:
        where = f"pack {seg.spec.origin if seg and seg.spec else 'for this command'}"
        raise CliError(
            "no table headers: pass --headers, or use --command NAME for a command whose "
            f"pack defines headers ({where} has none)"
        )
    end = ns.end if ns.end is not None else (spec.end if spec and spec.end else "#")
    table = _parser().parse_table(lines, headers, pattern=end)
    if table is None:
        raise CliError(f"table header not found: {', '.join(headers)}")
    _emit(table, ns)
    return EXIT_OK


def cmd_data(ns: argparse.Namespace) -> int:
    lines = [ln.rstrip() for ln in _select(ns)[0] if ln.strip()]
    _emit(lines, ns)
    return EXIT_OK


def cmd_query(ns: argparse.Namespace) -> int:
    p = _parser()
    try:
        tree = p.parse_tree(_select(ns)[0])
    except Exception as e:
        raise CliError(f"cannot parse tree: {e}") from None
    result = p.xpath(ns.xpath, tree=tree, context=ns.context)
    if ns.json:
        print(
            json.dumps(
                {
                    "query": ns.xpath,
                    "count": result.count,
                    "matches": result.matches,
                    "paths": result.paths,
                    "error": result.error,
                },
                indent=2,
            )
        )
        return EXIT_OK if result.success else EXIT_EMPTY
    if not result.success:
        print(paint("no match", *color.WARN) + paint(f"  {result.error or ns.xpath}", *color.NOTE))
        return EXIT_EMPTY
    paths = result.paths or [[] for _ in result.matches]
    for path, match in zip(paths, result.matches):
        where = "/" + "/".join(path) if path else ns.xpath
        value = match if isinstance(match, str) else json.dumps(match)
        print(f"{paint(where, *color.KEY)}  {paint(str(value), *color.STRING)}")
    print(paint(f"{result.count} match(es)", *color.NOTE))
    return EXIT_OK


def cmd_parse(ns: argparse.Namespace) -> int:
    reg = _registry(ns)
    lines = _read(ns.file)
    pack, parts = _segments(ns, lines)
    if not parts:
        raise CliError(
            f"no show commands found in {ns.file} (pack {pack.name}); "
            "use 'tree', 'table' or 'data' for a single output"
        )
    overrides: Dict[str, List[str]] = {}
    for spec in ns.table or []:
        name, sep, cols = spec.partition("=")
        if not sep:
            raise CliError(f"--table must look like NAME=Header 1,Header 2 (got '{spec}')")
        overrides[name.strip()] = _headers(cols)
    p = _parser(ns.style)
    result: Dict[str, Any] = OrderedDict()
    for name, seg in parts.items():
        if name in overrides:
            base = seg.spec.to_dict() if seg.spec else {"name": name, "match": "."}
            base.pop("from", None)
            base.update(type="table", headers=overrides[name])
            seg.spec = packs_mod.CommandSpec(**base, origin="--table")
        result[name] = reg.parse_segment(seg, p)
    if ns.with_meta:
        result = OrderedDict(
            [
                ("_meta", {"pack": pack.name, "file": ns.file, "commands": list(parts)}),
                *result.items(),
            ]
        )
    _emit(result, ns)
    return EXIT_OK


def cmd_detect(ns: argparse.Namespace) -> int:
    pack, evidence = _registry(ns).detect(_read(ns.file))
    found = evidence is not None
    if ns.json:
        print(json.dumps({"pack": pack.name, "matched": evidence, "chain": pack.chain}, indent=2))
        return EXIT_OK if found else EXIT_EMPTY
    if not found:
        print(
            paint("unknown OS", *color.WARN)
            + paint("  using core (generic names, no table headers)", *color.NOTE)
        )
        return EXIT_EMPTY
    print(f"{paint(pack.name, *color.OK)}  {paint('matched: ' + str(evidence), *color.NOTE)}")
    print(paint("chain: " + " -> ".join(pack.chain), *color.NOTE))
    return EXIT_OK


def cmd_pack_list(ns: argparse.Namespace) -> int:
    reg = _registry(ns)
    if ns.json:
        rows = [
            {
                "name": n,
                "version": reg.packs[n].version,
                "extends": reg.packs[n].extends,
                "source": reg.packs[n].source,
                "summary": reg.packs[n].summary,
            }
            for n in reg.names()
        ]
        print(json.dumps({"packs": rows, "errors": reg.errors}, indent=2))
        return EXIT_OK
    width = max([len(n) for n in reg.names()] + [4])
    print(paint(f"{'PACK':<{width}}  {'VERSION':<7}  {'EXTENDS':<10}  SUMMARY", *color.HEADING))
    for name in reg.names():
        pk = reg.packs[name]
        src = "" if pk.source == "built-in" else paint(f"  [{pk.source}]", *color.NOTE)
        extends = f"{pk.extends or '-':<10}"
        print(
            f"{paint(f'{name:<{width}}', *color.COMMAND)}  {pk.version:<7}  "
            f"{paint(extends, *color.NOTE)}  {pk.summary}{src}"
        )
    for name, err in reg.errors.items():
        print(
            f"{paint(f'{name:<{width}}', *color.ERROR)}  {paint('not loaded: ' + err, *color.ERROR)}"
        )
    return EXIT_OK


def cmd_pack_show(ns: argparse.Namespace) -> int:
    try:
        pack = _registry(ns).get(ns.name)
    except PackError as e:
        raise CliError(str(e)) from None
    if ns.json:
        print(json.dumps(pack.to_dict(), indent=2))
        return EXIT_OK
    print(f"{paint(pack.name, *color.COMMAND)} {pack.version}  {pack.summary}")
    print(paint("chain:  ", *color.NOTE) + " -> ".join(pack.chain))
    print(paint("prompt: ", *color.NOTE) + pack.prompt)
    if pack.detect:
        print(paint("detect: ", *color.NOTE) + " | ".join(pack.detect))
    cmds = pack.commands if ns.all else [c for c in pack.commands if c.origin == pack.name]
    print()
    width = max([len(c.name) for c in cmds] + [7])
    print(
        paint(f"{'COMMAND':<{width}}  {'TYPE':<5}  {'FROM':<12}  MATCH / HEADERS", *color.HEADING)
    )
    for c in cmds:
        detail = c.match + (
            paint("  [" + ", ".join(c.headers) + "]", *color.NOTE) if c.headers else ""
        )
        print(
            f"{paint(f'{c.name:<{width}}', *color.COMMAND)}  "
            f"{paint(f'{c.type:<5}', *color.TYPE.get(c.type, color.NOTE))}  "
            f"{paint(f'{c.origin:<12}', *color.NOTE)}  {detail}"
        )
    hidden = len(pack.commands) - len(cmds)
    if hidden:
        print(paint(f"... and {hidden} inherited command(s); use --all to list them", *color.NOTE))
    return EXIT_OK


def cmd_pack_validate(ns: argparse.Namespace) -> int:
    report = _registry(ns).validate(ns.names or None)
    if ns.json:
        print(json.dumps({"ok": not any(report.values()), "packs": report}, indent=2))
        return EXIT_OK if not any(report.values()) else EXIT_EMPTY
    failed = 0
    for name, failures in report.items():
        if failures:
            failed += 1
            print(f"{paint('FAIL', *color.ERROR)}  {paint(name, *color.COMMAND)}")
            for f in failures:
                print(paint(f"      {f}", *color.NOTE))
        else:
            print(f"{paint('ok  ', *color.OK)}  {paint(name, *color.COMMAND)}")
    summary = f"{len(report) - failed} ok, {failed} failed"
    print(paint(summary, *(color.WARN if failed else color.NOTE)))
    return EXIT_EMPTY if failed else EXIT_OK


def cmd_pack_new(ns: argparse.Namespace) -> int:
    try:
        files = packs_mod.scaffold(ns.name, ns.out, extends=ns.extends)
    except PackError as e:
        raise CliError(str(e)) from None
    for f in files:
        print(f"{paint('created', *color.OK)}  {f}")
    print(
        paint(
            f"next: edit the TODOs, then run: shconfparser --pack-dir {ns.out} pack validate {ns.name}",
            *color.NOTE,
        )
    )
    return EXIT_OK


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = ColorParser(
        prog="shconfparser",
        formatter_class=HELP_FMT,
        description=(
            "Parse network show command output into trees, tables and JSON/YAML without\n"
            "templates (Template-Free Parsing). Works with any vendor's CLI output."
        ),
        epilog=PACKS_TEXT
        + "\n\n"
        + EXIT_TEXT
        + """

Examples:
  shconfparser parse data/shcommands.txt                 # detect OS, parse every command
  shconfparser parse data/shcommands.txt --os cisco/ios -o yaml
  shconfparser split data/shcommands.txt
  shconfparser table data/shcommands.txt --command cdp_neighbors
  shconfparser tree data/shrun.txt --style legacy
  shconfparser query data/shrun.txt "//duplex" --context partial
  shconfparser detect data/shcommands.txt
  shconfparser pack list
  shconfparser parse --help""",
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"shconfparser {__version__}",
        help="show the installed shconfparser version and exit",
    )
    p.add_argument(
        "--color",
        metavar="WHEN",
        choices=["auto", "always", "never"],
        help="colour output: auto, always or never (default: auto = only on a terminal; "
        "honours NO_COLOR and FORCE_COLOR); works before or after the command",
    )
    p.add_argument("--no-color", action="store_true", help="same as --color never")
    p.add_argument(
        "--pack-dir",
        metavar="DIR",
        action="append",
        help="extra folder of your own packs; repeatable; same-named packs override built-in "
        "ones (default: built-in packs plus $SHCONFPARSER_PACKS); place before the command",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="show info logs on stderr (default: warnings and errors only)",
    )
    sub = p.add_subparsers(dest="cmd", required=True, title="commands", metavar="COMMAND")

    def input_opts(sp: argparse.ArgumentParser, command: bool = True) -> None:
        sp.add_argument("file", metavar="FILE", help="input text file, or '-' for standard input")
        g = sp.add_argument_group("input", INPUT_TEXT)
        if command:
            g.add_argument(
                "--command",
                metavar="NAME",
                help="pick one command from a multi-command capture, e.g. running, "
                "cdp_neighbors (default: use the whole file)",
            )
        g.add_argument(
            "--os",
            metavar="PACK",
            default="auto",
            help="OS pack that names the commands and knows their shape, e.g. cisco/nx-os "
            "(default: auto = detect from the capture; see: shconfparser pack list)",
        )
        g.add_argument(
            "--prompt",
            metavar="REGEX",
            help="regex for the prompt line that starts each command; optional named groups "
            "host and cmd (default: the pack's prompt, which matches R1#, R1(config)#, "
            "RP/0/RSP0/CPU0:R1#)",
        )

    def output_opts(sp: argparse.ArgumentParser, style: bool = False) -> None:
        g = sp.add_argument_group("output")
        g.add_argument(
            "--output",
            "-o",
            metavar="FORMAT",
            choices=["json", "yaml"],
            default="json",
            help="json or yaml (default: json)",
        )
        g.add_argument(
            "--indent", metavar="N", type=int, default=2, help="JSON indent in spaces (default: 2)"
        )
        if style:
            g.add_argument(
                "--style",
                metavar="STYLE",
                choices=["modern", "legacy"],
                default="modern",
                help="modern: nested keys, e.g. {interface: {Fa0/0: {duplex: auto}}}; "
                "legacy: full lines as keys, e.g. {'interface Fa0/0': {'duplex auto': ''}} "
                "(default: modern)",
            )

    # split
    sp = _sub(
        sub,
        "split",
        "list the show commands in a capture and their line counts",
        "Find each show command in a capture (a file holding the output of several\n"
        "commands) and list the name you pass to --command, how the OS pack will parse\n"
        "it (tree, table or data), its line count and the prompt line it came from.\n"
        "Commands the pack doesn't know are named from their text, e.g. ip_ospf_neighbor.\n"
        "Use --json to get each command's lines.",
        [
            "shconfparser split data/shcommands.txt",
            "shconfparser split data/shcommands.txt --os cisco/ios",
            "shconfparser split data/shcommands.txt --json",
            "shconfparser split capture.txt --prompt '^(?P<host>\\S+)>\\s*(?P<cmd>.*)$'   # '>' prompts only",
            "cat capture.txt | shconfparser split -",
        ],
    )
    input_opts(sp, command=False)
    sp.add_argument(
        "--json", action="store_true", help="print {command: [output lines]} as JSON (no colour)"
    )
    sp.set_defaults(func=cmd_split)

    # parse
    sp = _sub(
        sub,
        "parse",
        "split a capture and parse every command in one go",
        "Detect the OS (or use --os), split the capture into commands, and parse each\n"
        "one the way the OS pack says:\n"
        "  tree   configs (show running-config)            -> nested object\n"
        "  table  column output (show cdp neighbors, ...)   -> list of rows\n"
        "  data   everything else (show version, ...)       -> list of lines\n"
        "Prints one JSON/YAML object keyed by command name. See which command gets\n"
        "which type with: shconfparser split FILE",
        [
            "shconfparser parse data/shcommands.txt",
            "shconfparser parse data/shcommands.txt -o yaml",
            "shconfparser parse nexus.txt --os cisco/nx-os",
            "shconfparser parse data/shcommands.txt --with-meta > parsed.json",
            "shconfparser parse cap.txt --table 'ip_ospf_neighbor=Neighbor ID,Pri,State,Dead Time,Address,Interface'",
            "shconfparser --pack-dir ./my-packs parse cap.txt --os acme/os",
        ],
    )
    input_opts(sp, command=False)
    sp.add_argument(
        "--table",
        metavar="NAME=HEADERS",
        action="append",
        help="parse command NAME as a table with these comma-separated headers, overriding "
        "the pack; repeatable (default: headers from the pack)",
    )
    sp.add_argument(
        "--with-meta",
        action="store_true",
        help="add a _meta key with the pack used and the commands found",
    )
    output_opts(sp, style=True)
    sp.set_defaults(func=cmd_parse)

    # tree
    sp = _sub(
        sub,
        "tree",
        "parse a config (show running-config) into a tree",
        "Build a tree from indentation: each line is a key and indented lines below it\n"
        "are its children. Single pass, O(n), any vendor. Lines '!', 'end' and blank\n"
        "lines are skipped. See docs/ALGORITHM.md (TFP-T).",
        [
            "shconfparser tree data/shrun.txt",
            "shconfparser tree data/shrun.txt -o yaml",
            "shconfparser tree data/shrun.txt --style legacy",
            "shconfparser tree data/shcommands.txt --command running",
            "ssh r1 'show run' | shconfparser tree -",
        ],
    )
    input_opts(sp)
    output_opts(sp, style=True)
    sp.set_defaults(func=cmd_tree)

    # table
    sp = _sub(
        sub,
        "table",
        "parse column output (show cdp neighbors, show ip int brief) into rows",
        "Find the header line, take each column's start from where its header name\n"
        "appears, and slice every row at those positions, so values with spaces\n"
        "('Fas 0/0') stay whole. Separator lines (---, ===) are skipped. Prints a list\n"
        "of {header: value} rows. With --command, headers come from the OS pack.\n"
        "See docs/ALGORITHM.md (TFP-C).",
        [
            "shconfparser table data/shcommands.txt --command cdp_neighbors",
            "shconfparser table data/shcommands.txt --command ip_interface_brief -o yaml",
            "shconfparser table cdp.txt --headers 'Device ID,Local Intrfce,Holdtme,Capability,Platform,Port ID'",
            "shconfparser table nexus.txt --command cdp_neighbors --os cisco/nx-os",
        ],
    )
    input_opts(sp)
    sp.add_argument(
        "--headers",
        metavar="NAMES",
        help="comma-separated column headers exactly as printed, e.g. 'Interface,IP-Address,Status' "
        "(default: from the pack, when --command names a table command)",
    )
    sp.add_argument(
        "--end",
        metavar="TEXT",
        help="the table ends at the first line containing TEXT (default: the pack's end text, "
        "else '#', the prompt)",
    )
    output_opts(sp)
    sp.set_defaults(func=cmd_table)

    # data
    sp = _sub(
        sub,
        "data",
        "return unstructured output (show version) as a list of lines",
        "For output with no tree or table shape, such as show version. Prints the\n"
        "non-empty lines as a JSON/YAML list.",
        [
            "shconfparser data version.txt",
            "shconfparser data data/shcommands.txt --command version",
            "shconfparser data data/shcommands.txt --command version -o yaml",
        ],
    )
    input_opts(sp)
    output_opts(sp)
    sp.set_defaults(func=cmd_data)

    # query
    sp = _sub(
        sub,
        "query",
        "run an XPath query on a config",
        "Parse FILE as a tree (modern style) and run an XPath-style query on it.\n"
        "  /hostname                 absolute path\n"
        "  //duplex                  find anywhere\n"
        "  /interface/*/duplex       wildcard\n"
        "  /interface[Fast*]         predicate\n"
        "Prints each match with its path. Exit code 1 if nothing matches.\n"
        "See docs/XPATH_GUIDE.md.",
        [
            "shconfparser query data/shrun.txt /hostname",
            "shconfparser query data/shrun.txt //duplex",
            "shconfparser query data/shrun.txt '/interface/*/duplex' --context partial",
            "shconfparser query data/shcommands.txt //duplex --command running --json",
            "shconfparser query data/shrun.txt //ospf --json > ospf.json",
        ],
    )
    input_opts(sp)
    sp.add_argument("xpath", metavar="XPATH", help="query, e.g. /hostname or //duplex")
    sp.add_argument(
        "--context",
        metavar="LEVEL",
        choices=["none", "partial", "full"],
        default="none",
        help="none: just values; partial: from the wildcard down; full: from the root (default: none)",
    )
    sp.add_argument(
        "--json",
        action="store_true",
        help="print {query, count, matches, paths} as JSON (no colour)",
    )
    sp.set_defaults(func=cmd_query)

    # detect
    sp = _sub(
        sub,
        "detect",
        "guess which OS pack matches a capture",
        "Search the capture for each pack's detect text (usually from show version)\n"
        "and print the most specific match, e.g. cisco/ios-xe over cisco/ios.\n"
        "Exit code 1 if no pack matches (parse then uses core: generic names, no headers).",
        [
            "shconfparser detect data/shcommands.txt",
            "shconfparser detect capture.txt --json",
            "ssh r1 'show version' | shconfparser detect -",
        ],
    )
    sp.add_argument("file", metavar="FILE", help="input text file, or '-' for standard input")
    sp.add_argument("--json", action="store_true", help="print {pack, matched, chain} as JSON")
    sp.set_defaults(func=cmd_detect)

    # pack
    pk = _sub(
        sub,
        "pack",
        "list, show, validate or create OS packs",
        "Packs live in the installed package (built-in), in $SHCONFPARSER_PACKS and in\n"
        "--pack-dir folders. Each is a folder with pack.yaml and one entry file.\n"
        "A pack can extend another (cisco/ios-xe extends cisco/ios extends core) and\n"
        "only list what differs. See docs/PACKS.md.",
        [
            "shconfparser pack list",
            "shconfparser pack show cisco/nx-os",
            "shconfparser pack validate",
            "shconfparser pack new acme/os --out ./my-packs",
            "shconfparser pack show --help",
        ],
    )
    pks = pk.add_subparsers(
        dest="pack_cmd", required=True, title="pack commands", metavar="SUBCOMMAND"
    )

    sp = _sub(
        pks,
        "list",
        "list available packs, their versions and what they extend",
        "List every loaded pack. Packs that failed to load are shown in red with the reason.",
        [
            "shconfparser pack list",
            "shconfparser pack list --json",
            "shconfparser --pack-dir ./my-packs pack list",
        ],
    )
    sp.add_argument("--json", action="store_true", help="print {packs, errors} as JSON")
    sp.set_defaults(func=cmd_pack_list)

    sp = _sub(
        pks,
        "show",
        "show a pack's prompt, detect text and commands",
        "Show one pack after 'extends' is applied: its chain, prompt, detect text, and\n"
        "each command's type, the pack it came from, its match regex and headers.\n"
        "By default only the pack's own commands are listed; --all adds inherited ones.",
        [
            "shconfparser pack show cisco/ios",
            "shconfparser pack show cisco/nx-os --all",
            "shconfparser pack show core --json",
        ],
    )
    sp.add_argument("name", metavar="PACK", help="pack name, e.g. cisco/ios-xe")
    sp.add_argument(
        "--all", action="store_true", help="include inherited commands (default: own only)"
    )
    sp.add_argument("--json", action="store_true", help="print the resolved pack as JSON")
    sp.set_defaults(func=cmd_pack_show)

    sp = _sub(
        pks,
        "validate",
        "check packs load and their examples parse as expected",
        "Load each pack (schema, regexes, extends) and run its examples: sample output\n"
        "with the expected type, row count and values. Exit code 1 if any fail.\n"
        "Run this after editing a pack.",
        [
            "shconfparser pack validate",
            "shconfparser pack validate cisco/ios cisco/nx-os",
            "shconfparser --pack-dir ./my-packs pack validate acme/os",
            "shconfparser pack validate --json",
        ],
    )
    sp.add_argument("names", metavar="PACK", nargs="*", help="packs to check (default: all)")
    sp.add_argument(
        "--json", action="store_true", help="print {ok, packs: {name: [failures]}} as JSON"
    )
    sp.set_defaults(func=cmd_pack_validate)

    sp = _sub(
        pks,
        "new",
        "create a starter pack to fill in",
        "Write PACK/pack.yaml and the entry file under --out, with TODOs, one example\n"
        "command and one example to edit. Then point --pack-dir at --out.",
        [
            "shconfparser pack new acme/os --out ./my-packs",
            "shconfparser pack new cisco/wlc --extends cisco/ios --out ./my-packs",
        ],
    )
    sp.add_argument("name", metavar="PACK", help="new pack name, e.g. acme/os")
    sp.add_argument(
        "--out", metavar="DIR", required=True, help="folder to create the pack in (required)"
    )
    sp.add_argument(
        "--extends",
        metavar="PACK",
        default="core",
        help="pack to inherit prompt and commands from (default: core)",
    )
    sp.set_defaults(func=cmd_pack_new)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    mode, args = color.pop_color_args(list(sys.argv[1:] if argv is None else argv))
    color.setup(mode)
    ns = build_parser().parse_args(args)
    logging.getLogger().setLevel(logging.INFO if ns.verbose else logging.WARNING)
    func: Callable[[argparse.Namespace], int] = ns.func
    try:
        return func(ns)
    except CliError as e:
        sys.stderr.write(f"{paint('error:', *color.ERROR, err=True)} {e}\n")
        return EXIT_ERROR
    except BrokenPipeError:
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
