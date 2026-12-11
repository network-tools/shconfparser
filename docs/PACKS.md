# OS packs

A **pack** describes one network OS for shconfparser. It covers:

- **`prompt`**: what the CLI prompt looks like. This is how a capture is split into separate commands.
- **`detect`**: text that only this OS prints, used to detect the OS automatically.
- **`commands`**: the name to give each command's output, and how that output is shaped: `tree`, `table` with column headers, or `data` (plain lines).
- **`examples`**: sample output with the results it should produce, checked in CI.

Packs never use regex templates for fields. They describe only the structure the device prints (prompts and header names), so parsing stays [template-free](ALGORITHM.md).

---

## Contents

- [Quick start](#quick-start)
- [Built-in packs](#built-in-packs)
- [Layout](#layout)
- [pack.yaml](#packyaml)
- [Entry file](#entry-file)
- [extends: inheriting from another pack](#extends-inheriting-from-another-pack)
- [Detection](#detection)
- [How a capture is split](#how-a-capture-is-split)
- [Writing your own pack](#writing-your-own-pack)
- [Contributing a pack](#contributing-a-pack)
- [YAML rules](#yaml-rules)
- [Python API](#python-api)

---

## Quick start

```bash
shconfparser detect capture.txt              # which OS is this?
shconfparser split capture.txt               # which commands, parsed how?
shconfparser parse capture.txt -o yaml       # parse everything
shconfparser parse capture.txt --os cisco/nx-os
shconfparser pack list
shconfparser pack show cisco/nx-os --all
```

```python
from shconfparser import Parser

p = Parser(output_format="json")
lines = p.read("capture.txt")
data = p.parse_all(lines)                    # detects the OS
data["cdp_neighbors"][0]["Device ID"]        # 'R2'
p.detect_os(lines)                           # 'cisco/ios'
```

---

## Built-in packs

| Pack | Extends | Covers |
|---|---|---|
| `core` | — | Any vendor. Generic prompt, command names, config trees. |
| `cisco/ios` | `core` | Classic IOS. Headers for `cdp`/`lldp` neighbors, `ip int brief`, `ip arp`, `mac address-table`, `interfaces description` |
| `cisco/ios-xe` | `cisco/ios` | Catalyst 9000, ISR 4000, ASR 1000, Catalyst 8000 |
| `cisco/nx-os` | `cisco/ios` | Nexus. NX-OS column headers (`Device-ID`, `Hldtme`, `Interface Status`) |
| `cisco/ios-xr` | `cisco/ios` | ASR 9000, NCS, 8000. `RP/0/RSP0/CPU0:host#` prompts, `show ipv4 int brief`, timestamp lines removed from configs |
| `cisco/asa` | `cisco/ios` | ASA. `show interface ip brief`, `show nameif`, `:` header lines removed from configs |

The command names stay the same across OSes. For example, `ip_interface_brief` is `show ip int brief` on IOS, `show ipv4 int brief` on IOS-XR and `show interface ip brief` on ASA. One script works on all of them.

---

## Layout

One pack per OS, grouped in vendor folders:

```
shconfparser/packs/
  core/
    pack.yaml          # metadata
    core.yaml          # entry: prompt, detect, commands, examples
  cisco/
    ios/      pack.yaml  ios.yaml
    ios-xe/   pack.yaml  ios-xe.yaml
    nx-os/    pack.yaml  nx-os.yaml
    ios-xr/   pack.yaml  ios-xr.yaml
    asa/      pack.yaml  asa.yaml
```

Packs are per OS rather than per vendor because OSes from the same vendor print different prompts and column headers. Shared parts go in a base pack, and each OS pack lists only what is different (see [extends](#extends-inheriting-from-another-pack)).

The pack name is its folder path (`cisco/ios-xe`). The entry file is named after the last part of the path (`ios-xe.yaml`), and each pack has exactly one entry file.

---

## pack.yaml

```yaml
name: cisco/nx-os          # must equal the folder path
version: 1.0.0             # bump on every change (CI checks)
summary: Cisco NX-OS (Nexus 3000/5000/7000/9000). Extends cisco/ios with NX-OS table headers.
depends: [core, cisco/ios] # must include the pack named in 'extends'
```

---

## Entry file

```yaml
schema: shconfparser/v1
id: cisco/ios              # must equal the pack name
summary: What this OS adds or changes
extends: core              # optional; inherit prompt and commands

prompt: '^(?P<host>[A-Za-z0-9_.:/@\[\]-]+)(?:\([^)]*\))?[#>]\s*(?P<cmd>.*)$'
detect:
  - 'Cisco IOS Software'

commands:
  - name: cdp_neighbors                 # lower_snake_case
    match: '^{show} cdp nei'            # regex on the command text
    type: table                         # tree | table | data (default: data)
    headers: [Device ID, Local Intrfce, Holdtme, Capability, Platform, Port ID]
    end: 'Total entries'                # optional: table stops at this text
  - name: running
    match: '^{show} run'
    type: tree
    skip: ['^Building configuration', '^Current configuration']   # lines to drop

examples:
  - detect: cisco/ios                   # optional: detect() must return this
    input: |
      R1#show cdp neighbors
      Device ID        Local Intrfce     Holdtme    Capability  Platform  Port ID
      R2               Fas 0/0            154        R S I      3725      Fas 0/0
    expect:
      cdp_neighbors: { type: table, count: 1, first: { Device ID: R2, Port ID: Fas 0/0 } }
```

### Fields

| Field | Required | Meaning |
|---|---|---|
| `schema` | yes | Always `shconfparser/v1` |
| `id` | yes | The pack name |
| `summary` | no | One line |
| `extends` | no | Pack to inherit from. It must also be listed in `depends`. |
| `prompt` | yes, unless inherited | Regex for a prompt line. Optional named groups: `host` (the device name) and `cmd` (the command typed after the prompt). |
| `detect` | no | Regexes searched in the whole capture (multi-line mode, so `^` matches the start of any line) |
| `commands` | no | List of command specs (below) |
| `examples` | no, but expected | Sample output with expected results |

### Command spec

| Field | Meaning |
|---|---|
| `name` | The key in the parsed result and the value for `--command`. Use `lower_snake_case`. |
| `match` | Regex searched in the lower-cased command text, with spaces collapsed. `{show}` matches any abbreviation of `show` or `display` (`sh`, `sho`, `dis`, ...). |
| `type` | `tree` (indented config), `table` (columns) or `data` (lines). Default: `data`. |
| `headers` | Column names exactly as printed. Required when `type: table`. |
| `end` | Text that ends the table. Default: the table runs until the next prompt. |
| `skip` | Regexes for lines to drop before parsing (banners, timestamps). |
| `summary` | Optional note |

**Order matters: the first match wins.** Put specific patterns (`cdp nei detail`) before general ones (`cdp nei`). A pack's own new commands are tried before the ones it inherits.

### Example checks (`expect`)

| Key | Check |
|---|---|
| `type` | `tree`, `table` or `data` |
| `count` | Number of rows (table), top-level keys (tree) or lines (data) |
| `first` | Table: a map of values the first row must have. Data: the first line. |
| `keys` | Tree: top-level keys that must exist (legacy style, full lines) |

---

## extends: inheriting from another pack

`cisco/nx-os` lists only what is different from IOS:

```yaml
extends: cisco/ios
commands:
  - name: cdp_neighbors          # same name: merged onto the parent's spec
    headers: [Device-ID, Local Intrfce, Hldtme, Capability, Platform, Port ID]
  - name: mac_address_table
    type: data                   # switching away from table drops headers/end
```

The rules:

- **Inherited:** the prompt (unless overridden) and every command.
- **Same command name:** the fields you set replace the parent's, and the rest are kept. Above, `match` comes from `core`, and `headers` from `nx-os`.
- **New command name:** added, and tried before the inherited ones.
- **`detect` is not inherited**, since each OS has its own text.
- **Chains** can be any depth: `cisco/ios-xe → cisco/ios → core`. A loop is reported as an error.

To see the result after inheritance is applied, run `shconfparser pack show cisco/nx-os --all`. It lists every command and which pack it came from.

---

## Detection

`detect` searches every pack's `detect` regexes across the whole capture. When several packs match, the one with the longest `extends` chain wins. IOS-XE output also contains "Cisco IOS Software", but `cisco/ios-xe` (chain length 3) beats `cisco/ios` (chain length 2).

If nothing matches, `core` is used. It gives generic names, config trees, and everything else as lines. To get tables, pass `--os` or add a pack for that OS.

The most reliable detection comes from captures that include `show version`.

---

## How a capture is split

1. A line that matches the pack's `prompt` starts a new command.
2. The first prompt whose command is known to the pack, or starts with `show`/`display`, sets the **hostname**. After that, only prompts with the same hostname count. That way an output line that happens to contain `#` or `>` (an interface description such as `link to R2#core`, or another device's prompt pasted into the output) is never mistaken for a new command.
3. A prompt with no command after it (`R1#`) ends the current command.
4. The command is named after the first matching command spec. If no spec matches, the name is built from the command text (`show ip ospf neighbor` → `ip_ospf_neighbor`). Repeated commands get `_2`, `_3` and so on.

Use `--prompt REGEX` (or `parse_all(prompt=...)`) for unusual prompts. Include `(?P<host>...)` and `(?P<cmd>...)` groups if you can.

---

## Writing your own pack

```bash
shconfparser pack new acme/os --extends core --out ./my-packs
# edit ./my-packs/acme/os/os.yaml: prompt, detect, commands, examples
shconfparser --pack-dir ./my-packs pack validate acme/os
shconfparser --pack-dir ./my-packs parse capture.txt --os acme/os
```

There are three ways to make your packs available:

- `--pack-dir DIR` on the CLI (repeatable).
- The `SHCONFPARSER_PACKS` environment variable, with folders separated by `:` (`;` on Windows).
- `PackRegistry(["./my-packs"])` or `Parser().parse_all(..., pack_dirs=["./my-packs"])` in Python.

**Override:** a pack in your folder with the same name as a built-in pack (for example `cisco/ios`) replaces the built-in one. Packs that extend it, such as `cisco/nx-os`, then inherit from your version.

**A broken pack doesn't stop the others.** It is listed in red in `pack list`, with the reason, and every other pack still loads.

---

## Contributing a pack

1. Add the folder under `shconfparser/packs/<vendor>/<os>/`.
2. Add at least one example per table command, using real output with hostnames and addresses changed.
3. Run `uv run shconfparser pack validate` and `uv run pytest tests/test_packs.py`.
4. Bump `version` in `pack.yaml` whenever you change a pack's files.

CI checks all of this:

- Every pack loads, and all of its examples pass (`shconfparser pack validate`).
- Every pack file reads the same with PyYAML as with the built-in loader.
- Packs changed in a pull request must have a higher version (`scripts/check_pack_versions.py`).

---

## YAML rules

The library has no dependencies, so packs are read by a small built-in loader. It supports a strict subset of YAML, and any file it accepts reads the same in PyYAML (the tests check this). In practice:

- **Use single quotes for regexes:** `'^{show} ip int\w* br'`. In double quotes, `\w` is an error.
- **Keep `[ ... ]` and `{ ... }` on one line.**
- **Quote values that end in `?` inside brackets**, for example `[Interface, 'OK?', Method]`. PyYAML can't read them unquoted.
- **Use `|` for multi-line text** (example inputs). `>` is not supported.
- **Not supported:** anchors (`&`), aliases (`*`), tags (`!`), multiple documents (`---`), and tabs for indentation.

Errors name the file and line, for example `ios.yaml:24: quote values ending in '?' inside [ ] or { }, e.g. 'OK?'`.

---

## Python API

```python
from shconfparser import Parser, PackRegistry

p = Parser(output_format="json")             # or "legacy" for full-line tree keys
data = p.parse_all(lines, os="auto")         # or os="cisco/nx-os", pack_dirs=[...], prompt=...

reg = PackRegistry(["./my-packs"])
pack, evidence = reg.detect(lines)           # (Pack, matched text or None)
for name, seg in reg.split(lines, pack).items():
    print(name, seg.type, seg.command, len(seg.lines))
    value = reg.parse_segment(seg, p)

reg.validate()                               # {pack: [failures]}, empty list = OK
reg.get("cisco/ios").command("cdp_neighbors").headers
```

`Parser.split()` still works, using the old fixed command table, so existing code isn't affected. Use `parse_all()` for OS-aware splitting.
