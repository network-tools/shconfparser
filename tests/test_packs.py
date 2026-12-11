"""Tests for OS packs: YAML loader, pack loading, extends, detect, split and parse."""

import json
from collections import OrderedDict
from pathlib import Path

import pytest

from shconfparser import Parser, _yaml, cli
from shconfparser.exceptions import PackError
from shconfparser.packs import BUILTIN_DIR, PackRegistry, scaffold, slug

DATA = Path(__file__).resolve().parent.parent / "data"
CAPTURE = DATA / "shcommands.txt"
PACK_FILES = sorted(BUILTIN_DIR.rglob("*.yaml"))


@pytest.fixture(scope="module")
def reg():
    return PackRegistry()


def write_pack(root, name, entry, version="1.0.0", depends=None, summary="test pack"):
    folder = root / name
    folder.mkdir(parents=True)
    deps = depends if depends is not None else (["core"] if name != "core" else [])
    (folder / "pack.yaml").write_text(
        f"name: {name}\nversion: {version}\nsummary: {summary}\ndepends: [{', '.join(deps)}]\n"
    )
    (folder / (name.rsplit("/", 1)[-1] + ".yaml")).write_text(
        f"schema: shconfparser/v1\nid: {name}\n" + entry
    )
    return folder


# ---------------------------------------------------------------- YAML loader


@pytest.mark.parametrize("path", PACK_FILES, ids=lambda p: p.relative_to(BUILTIN_DIR).as_posix())
def test_builtin_packs_read_the_same_as_pyyaml(path):
    yaml = pytest.importorskip("yaml")
    text = path.read_text(encoding="utf-8")
    assert _yaml.load(text, str(path)) == yaml.safe_load(text)


@pytest.mark.parametrize(
    "text",
    [
        "a: 1\nb: [x, 'y z', {k: v}]\nc:\n  - 1\n  - d: 2\n    e: ~\n",
        "s: 'it''s'\nd: \"tab\\tq\"\nyes_: yes\nf: 1.5\nv: 1.0.0\nu: http://x/y#z\n",
        "lit: |\n  one\n\n  two\nstrip: |-\n  x\nempty: {}\nnone: []\n",
        "- - a\n  - b\n- c\n",
    ],
)
def test_yaml_subset_matches_pyyaml(text):
    yaml = pytest.importorskip("yaml")
    assert _yaml.load(text) == yaml.safe_load(text)


@pytest.mark.parametrize(
    "text, message",
    [
        ("a: [1,\n  2]", "one line"),
        ("a: &x 1", "unsupported"),
        ("a: >\n  t", "folded"),
        ("a: 1\na: 2", "duplicate"),
        ("a:\n\tb: 1", "tabs"),
        ('a: "\\s+"', "single quotes"),
        ("a: 1\n  b: 2", "indentation"),
        ("a: 1\n---\nb: 2", "documents"),
        ("a: [x, OK?, y]", "quote values ending in '?'"),
    ],
)
def test_yaml_rejects_with_line_number(text, message):
    with pytest.raises(_yaml.YamlError) as e:
        _yaml.load(text, "f.yaml")
    assert message in str(e.value) and str(e.value).startswith("f.yaml:")


# ---------------------------------------------------------------- built-in packs


def test_builtin_packs_load_and_examples_pass(reg):
    assert not reg.errors
    assert {"core", "cisco/ios", "cisco/ios-xe", "cisco/nx-os", "cisco/ios-xr", "cisco/asa"} <= set(
        reg.names()
    )
    assert reg.validate() == {name: [] for name in reg.names()}


def test_extends_chain_and_override(reg):
    nx = reg.get("cisco/nx-os")
    assert nx.chain == ["cisco/nx-os", "cisco/ios", "core"]
    cdp = nx.command("cdp_neighbors")
    assert cdp.origin == "cisco/nx-os" and cdp.headers[0] == "Device-ID"
    assert cdp.match == reg.get("core").command("cdp_neighbors").match  # inherited match
    mac = nx.command("mac_address_table")
    assert mac.type == "data" and not mac.headers  # type change drops table-only fields
    assert reg.get("cisco/ios").command("cdp_neighbors").headers[0] == "Device ID"


def test_more_specific_command_wins(reg):
    ios = reg.get("cisco/ios")
    assert ios.match("sh cdp nei detail").name == "cdp_neighbors_detail"
    assert ios.match("show cdp neighbors").name == "cdp_neighbors"
    assert ios.match("display interface brief").name == "interfaces_brief"
    assert ios.match("show lldp neighbors").name == "lldp_neighbors"  # own command before core
    assert ios.match("show nothing-known") is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Cisco IOS Software, C3750E Software", "cisco/ios"),
        (
            "Cisco IOS XE Software, Version 17.09.04a\nCisco IOS Software [Cupertino]",
            "cisco/ios-xe",
        ),
        ("Cisco Nexus Operating System (NX-OS) Software", "cisco/nx-os"),
        ("RP/0/RSP0/CPU0:pe1#show version\nCisco IOS XR Software, Version 7.3.2", "cisco/ios-xr"),
        ("Cisco Adaptive Security Appliance Software Version 9.16(4)", "cisco/asa"),
        ("JUNOS Software Release [21.4R3]", "core"),
    ],
)
def test_detect_prefers_most_specific(reg, text, expected):
    assert reg.detect(text.splitlines())[0].name == expected


# ---------------------------------------------------------------- split


def test_split_matches_legacy_names_on_sample(reg):
    lines = CAPTURE.read_text().splitlines()
    parts = reg.split(lines, reg.get("cisco/ios"))
    legacy = Parser().split(CAPTURE.read_text().splitlines(keepends=True))
    assert list(parts) == list(legacy)
    for name, seg in parts.items():
        # Same content minus the prompt line. Legacy also kept bare 'R1#' lines
        # inside the previous command; packs end the command there instead.
        old = [ln.rstrip() for ln in legacy[name][1:] if ln.strip() != "R1#"]
        assert [ln.rstrip() for ln in seg.lines] == old[: len(seg.lines)]
        assert not any(ln.strip() for ln in old[len(seg.lines) :])


def test_split_ignores_hash_inside_output_and_other_hosts(reg):
    lines = [
        "R1#show interfaces description",
        "Gi0/1  up  up  link to R2#core",
        "R2#show version",  # another host's prompt in pasted text: not a command
        "R1#show version",
        "Cisco IOS Software",
        "R1#",
    ]
    parts = reg.split(lines, reg.get("cisco/ios"))
    assert list(parts) == ["interface_description", "version"]
    assert parts["interface_description"].lines == lines[1:3]
    assert parts["version"].lines == ["Cisco IOS Software"]


def test_split_names_unknown_and_repeated_commands(reg):
    lines = ["sw#show ip ospf neighbor", "x", "sw#show version", "a", "sw#show ver", "b"]
    parts = reg.split(lines, reg.get("core"))
    assert list(parts) == ["ip_ospf_neighbor", "version", "version_2"]
    assert parts["ip_ospf_neighbor"].type == "data"


def test_split_xr_and_asa_prompts(reg):
    xr = ["RP/0/RSP0/CPU0:pe1#show ipv4 int brief", "Interface  IP-Address", "RP/0/RSP0/CPU0:pe1#"]
    assert list(reg.split(xr, reg.get("cisco/ios-xr"))) == ["ip_interface_brief"]
    asa = ["fw1/pri/act# show nameif", "Interface Name Security", "fw1/pri/act# "]
    assert list(reg.split(asa, reg.get("cisco/asa"))) == ["nameif"]


def test_slug():
    assert slug("sh  ip OSPF nei") == "ip_ospf_nei"
    assert slug("display bgp peer") == "bgp_peer"
    assert slug("show") == "command"


# ---------------------------------------------------------------- Parser API


def test_parse_all_detects_and_parses_everything():
    p = Parser(output_format="json")
    data = p.parse_all(CAPTURE.read_text().splitlines())
    assert p.detect_os(CAPTURE.read_text().splitlines()) == "cisco/ios"
    assert data["running"]["hostname"] == "R1"
    assert "Building" not in data["running"]  # skip: removed the banner
    assert data["cdp_neighbors"][0]["Port ID"] == "Fas 0/0"
    assert data["ip_interface_brief"][1]["Status"] == "administratively down"
    assert isinstance(data["version"], list)


def test_parse_all_legacy_style_and_unknown_pack():
    data = Parser().parse_all(CAPTURE.read_text().splitlines(), os="cisco/ios")
    assert isinstance(data["running"], OrderedDict) and "hostname R1" in data["running"]
    with pytest.raises(PackError, match="unknown pack"):
        Parser().parse_all(["R1#sh ver"], os="nope/os")


def test_table_row_with_empty_last_column_is_kept():
    lines = [
        "Interface   Status   Description",
        "Gi0/0       up       uplink",
        "Gi0/1       down",
        "long-dev-name",
        "            up       wrapped row",
    ]
    rows = Parser().parse_table(lines, ["Interface", "Status", "Description"])
    assert [r.get("Interface") for r in rows] == ["Gi0/0", "Gi0/1", "long-dev-name"]
    assert "Description" not in rows[1]


# ---------------------------------------------------------------- user packs


def test_user_pack_extends_builtin_and_overrides(tmp_path):
    write_pack(
        tmp_path,
        "acme/os",
        "extends: cisco/ios\ndetect: ['AcmeOS']\ncommands:\n"
        "  - { name: neighbors, match: '^{show} nbr', type: table, headers: [Peer, State] }\n"
        "examples:\n  - input: |\n      a#show nbr\n      Peer   State\n      p1     up\n"
        "    expect:\n      neighbors: { type: table, count: 1, first: { Peer: p1 } }\n",
        depends=["core", "cisco/ios"],
    )
    write_pack(tmp_path, "cisco/ios", "extends: core\nsummary: replaced\n", version="9.0.0")
    reg = PackRegistry([tmp_path])
    assert not reg.errors
    assert reg.get("cisco/ios").version == "9.0.0"  # user folder wins
    assert reg.get("acme/os").chain == ["acme/os", "cisco/ios", "core"]
    assert reg.detect(["AcmeOS 1.0"])[0].name == "acme/os"
    assert reg.validate(["acme/os"]) == {"acme/os": []}


@pytest.mark.parametrize(
    "name, entry, depends, error",
    [
        ("x/a", "extends: x/b\n", ["core", "x/b"], "loop"),
        ("x/c", "extends: cisco/ios\n", ["core"], "list it in pack.yaml 'depends'"),
        ("x/d", "commands:\n  - { name: t, match: '(', type: tree }\n", None, "invalid regex"),
        ("x/e", "commands:\n  - { name: t, match: 'x', type: table }\n", None, "needs 'headers'"),
        ("x/f", "commands:\n  - { name: t, match: 'x', kind: tree }\n", None, "unknown field"),
        ("x/g", "commands:\n  - { name: Bad-Name, match: 'x' }\n", None, "lower_snake_case"),
        ("x/h", "depends_on: []\n", None, "unknown field"),
    ],
)
def test_bad_packs_report_errors_and_do_not_load(tmp_path, name, entry, depends, error):
    if name == "x/a":
        write_pack(tmp_path, "x/b", "extends: x/a\n", depends=["core", "x/a"])
    write_pack(
        tmp_path,
        name,
        "extends: core\n" + entry if "extends" not in entry else entry,
        depends=depends,
    )
    reg = PackRegistry([tmp_path])
    assert name not in reg.packs and error in reg.errors[name]
    assert "cisco/ios" in reg.packs  # one bad pack doesn't break the others
    with pytest.raises(PackError, match="failed to load"):
        reg.get(name)


def test_scaffold_creates_a_valid_pack(tmp_path):
    files = scaffold("acme/os", tmp_path, extends="cisco/ios")
    assert [f.name for f in files] == ["pack.yaml", "os.yaml"]
    reg = PackRegistry([tmp_path])
    assert not reg.errors and reg.validate(["acme/os"]) == {"acme/os": []}
    with pytest.raises(PackError, match="already exists"):
        scaffold("acme/os", tmp_path)


def test_env_var_adds_pack_dir(tmp_path, monkeypatch):
    write_pack(tmp_path, "envos", "extends: core\n")
    monkeypatch.setenv("SHCONFPARSER_PACKS", str(tmp_path))
    assert "envos" in PackRegistry().packs


# ---------------------------------------------------------------- CLI


def run(capsys, *args):
    rc = cli.main([str(a) for a in args])
    out, err = capsys.readouterr()
    return rc, out, err


def test_cli_detect(capsys):
    rc, out, _ = run(capsys, "detect", CAPTURE, "--json")
    assert rc == 0 and json.loads(out)["pack"] == "cisco/ios"


def test_cli_parse_uses_pack_headers_and_meta(capsys):
    rc, out, _ = run(capsys, "parse", CAPTURE, "--with-meta")
    data = json.loads(out)
    assert rc == 0 and data["_meta"]["pack"] == "cisco/ios"
    assert data["cdp_neighbors"][0]["Device ID"] == "R2"


def test_cli_table_headers_from_pack_and_errors(capsys):
    rc, out, _ = run(capsys, "table", CAPTURE, "--command", "ip_interface_brief")
    assert rc == 0 and json.loads(out)[0]["Interface"] == "FastEthernet0/0"
    rc, _, err = run(capsys, "table", CAPTURE, "--command", "version")
    assert rc == 2 and "no table headers" in err
    rc, _, err = run(capsys, "parse", CAPTURE, "--os", "nope/os")
    assert rc == 2 and "unknown pack" in err


def test_cli_pack_commands(capsys, tmp_path):
    rc, out, _ = run(capsys, "pack", "list", "--json")
    assert rc == 0 and "cisco/nx-os" in [p["name"] for p in json.loads(out)["packs"]]
    rc, out, _ = run(capsys, "pack", "show", "cisco/nx-os", "--json")
    assert json.loads(out)["chain"] == ["cisco/nx-os", "cisco/ios", "core"]
    rc, out, _ = run(capsys, "pack", "validate", "--json")
    assert rc == 0 and json.loads(out)["ok"] is True
    rc, out, _ = run(capsys, "pack", "new", "acme/os", "--out", tmp_path)
    assert rc == 0 and (tmp_path / "acme/os/os.yaml").exists()
    rc, out, _ = run(capsys, "--pack-dir", tmp_path, "pack", "validate", "acme/os")
    assert rc == 0 and "1 ok" in out


def test_cli_pack_validate_fails_on_broken_example(capsys, tmp_path):
    write_pack(
        tmp_path,
        "bad",
        "extends: core\nexamples:\n  - input: |\n      r#show version\n      x\n"
        "    expect:\n      version: { type: table }\n",
    )
    rc, out, _ = run(capsys, "--pack-dir", tmp_path, "pack", "validate", "bad")
    assert rc == 1 and "type is data, expected table" in out


@pytest.mark.parametrize(
    "args",
    [
        ["detect"],
        ["pack"],
        ["pack", "list"],
        ["pack", "show"],
        ["pack", "validate"],
        ["pack", "new"],
    ],
)
def test_new_commands_have_help_with_examples(capsys, args):
    with pytest.raises(SystemExit) as e:
        cli.main([*args, "--help"])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "Examples:" in out
