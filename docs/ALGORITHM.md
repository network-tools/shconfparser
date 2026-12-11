# Template-Free Parsing (TFP)

shconfparser implements **Template-Free Parsing (TFP)**. TFP turns network CLI output into structured data **without regex templates** (TextFSM, TTP, Genie). It doesn't need per-command templates because it reads the structure the device already prints:

- **Indentation** gives the hierarchy in configs (`show running-config`).
- **Header column positions** give the fields in tables (`show cdp neighbors`, `show ip interface brief`).
- **The CLI prompt** marks where one command's output ends and the next begins in a combined capture.

Run TFP on output from a vendor or command it has never seen, and it still returns a usable tree or table.

---

## Contents

- [Pipeline](#pipeline)
- [TFP-S: Segmentation](#tfp-s-segmentation)
- [TFP-T: Indent-stack tree](#tfp-t-indent-stack-tree)
- [TFP-F: Key folding (modern format)](#tfp-f-key-folding-modern-format)
- [TFP-C: Column-anchor table](#tfp-c-column-anchor-table)
- [Complexity](#complexity)
- [Benchmark](#benchmark)
- [How TFP compares](#how-tfp-compares)
- [Limitations](#limitations)
- [Citing](#citing)

---

## Pipeline

```
raw capture ──► TFP-S (segment by prompt) ──► per-command lines
                                               │
                     ┌─────────────────────────┼──────────────────────────┐
                     ▼                         ▼                          ▼
           TFP-T indent-stack tree   TFP-C column-anchor table     parse_data (lines)
                     │
                     ▼
           TFP-F key folding  ──►  JSON / YAML  ──►  XPath queries
```

| Stage | Code | API |
|---|---|---|
| TFP-S | `shconfparser/shsplit.py` | `Parser.split()` |
| TFP-T | `shconfparser/tree_parser.py` | `Parser.parse_tree()` |
| TFP-F | `shconfparser/parser.py` (`_tree_to_yaml_structure`) | `Parser(output_format='json' \| 'yaml')` |
| TFP-C | `shconfparser/table_parser.py` | `Parser.parse_table()` |

---

## TFP-S: Segmentation

**Input:** one file holding the output of several show commands.
**Output:** an ordered map from command name to that command's output lines.

Segmentation is driven by an [OS pack](PACKS.md), which supplies the prompt regex and the command table.

1. Scan the file line by line. A line that matches the pack's prompt (`R1#`, `R1(config)#`, `RP/0/RSP0/CPU0:R1#`, `fw/pri/act#`) starts a new segment.
2. **Hostname lock.** The first prompt that runs a known or `show` command fixes the hostname. After that, only prompts with that hostname start segments, so `#` or `>` inside output is never mistaken for a prompt. A bare prompt (`R1#`) closes the current segment.
3. Name the segment by the first matching command regex in the pack (`'^{show} ip int\w* br'` → `ip_interface_brief`, with `{show}` matching `sh`, `show`, `dis` and so on). A command the pack doesn't know is named from its text (`show ip ospf neighbor` → `ip_ospf_neighbor`). The pack also gives each segment its parse type: tree, table (with headers) or data.

The legacy `Parser.split()` keeps the older fixed keyword table, for backward compatibility.
3. Add every following line to the current segment until the next prompt line.

---

## TFP-T: Indent-stack tree

**Input:** configuration lines.
**Output:** a nested `OrderedDict` in which each line is a key. A line with children maps to a dict, and a leaf maps to `""`.

**Preprocessing**

- Indent is the number of leading spaces after expanding tabs to 4.
- The lines `!`, `end`, and empty lines are skipped.

**Algorithm**

```
root  = {}
stack = [(-1, root)]                        # open parents: (indent, dict)

for i, (line, indent) in enumerate(nodes):
    while stack.top.indent >= indent:       # close parents at the same or deeper indent
        stack.pop()
    parent = stack.top.dict

    if next_indent(i) > indent:             # the next line is deeper, so this line has children
        parent[line] = {}
        stack.push((indent, parent[line]))
    else:
        parent[line] = ""                   # leaf
return root
```

**Properties**

- **Single pass, O(n).** Each line is pushed at most once and popped at most once.
- **No line is dropped.** If a line dedents to an indent that matches no open parent (`parent` at 0, `a` at 3, `b` at 2), it attaches to the nearest shallower parent. In this example `b` becomes a sibling of `a`.
- **Order-preserving.** Keys keep the device's line order.
- **Vendor-agnostic.** Any 1, 2, or 4-space or tab indentation works, and output may start indented.

**Example**

```
interface FastEthernet0/0
 ip address 1.1.1.1 255.255.255.0
 duplex auto
router ospf 1
 network 1.1.1.0 0.0.0.255 area 0
```

```python
{
  "interface FastEthernet0/0": {"ip address 1.1.1.1 255.255.255.0": "", "duplex auto": ""},
  "router ospf 1": {"network 1.1.1.0 0.0.0.255 area 0": ""}
}
```

---

## TFP-F: Key folding (modern format)

With `output_format='json'` or `'yaml'`, the TFP-T tree goes through one more step. It splits each key on spaces and nests the words, so you can query the result with XPath.

| Key kind | Rule | Example |
|---|---|---|
| Container (has children) | All words except the last become path segments, and the last word is the identifier | `interface Fa0/0 {...}` → `interface: {Fa0/0: {...}}` |
| Leaf, 1 word | `key: null` | `shutdown` → `shutdown: null` |
| Leaf, 2 words | `word1: word2` | `hostname R1` → `hostname: R1` |
| Leaf, 3+ words | `word1: {word2: rest}` (at most 2 levels) | `ip address 1.1.1.1 255.0.0.0` → `ip: {address: "1.1.1.1 255.0.0.0"}` |

Leaves are capped at 2 levels so values such as IP and mask pairs stay together.

---

## TFP-C: Column-anchor table

**Input:** lines of table output plus the expected header names.
**Output:** a list of dicts, one per row.

1. **Find the header.** Build a regex from the header names joined by `\s+` and locate the first matching line.
2. **Anchor the columns.** Each column starts where its header name appears: `start[k] = header_line.find(name[k])`.
3. **Slice the rows.** For each row after the header, take `row[start[k]:start[k+1]].strip()` for each column. The last column runs to the end of the line.
4. **Skip separator lines** (`---` and `===`). **Stop** at the end pattern (default: the prompt `#`) or at a line shorter than 2 characters.
5. **Handle wrapped cells.** A line shorter than the last column's start is treated as an overflow of the first column (for example a long CDP `Device ID`), and its values are carried into the next row.

Slicing by column position keeps values that contain spaces, such as `Fas 0/0` or `R S I`. Splitting on whitespace would break them apart.

---

## Complexity

| Stage | Time | Space |
|---|---|---|
| TFP-S | O(n · k), with k = lookup-table entries (constant) | O(n) |
| TFP-T | **O(n)** | O(n) for the tree, O(d) for the stack (d = max depth) |
| TFP-F | O(n · w), with w = words per key | O(n) |
| TFP-C | O(n · c), with c = number of columns | O(n · c) |

Here n is the number of lines. Each stage is linear in input size.

---

## Benchmark

This benchmark compares TFP-T with the recursive builder used before 3.2, on a synthetic `show running-config` made of interface blocks with 6 children each (Python 3.10). Both produced identical trees at every size where both ran.

| Lines | TFP-T (indent stack) | Pre-3.2 recursive | Speed-up |
|---:|---:|---:|---:|
| 7,000 | 1.1 ms | 7.2 ms | ~7× |
| 70,000 | 12.3 ms | 665 ms | ~54× |
| 700,000 | 172 ms | not run (quadratic) | — |

The old builder copied the rest of the line list for every block (`tree[i+1:]`), which made it O(n²). TFP-T needs no copies.

The comparison is checked by a differential test (`tests/test_tree_algorithm.py`). It runs both builders on 500 random, well-formed configs and requires identical output.

---

## How TFP compares

| | **TFP (shconfparser)** | TextFSM / ntc-templates | TTP | ciscoconfparse |
|---|---|---|---|---|
| Templates needed | **None** | One per command and vendor | One per command | None |
| Unknown commands and vendors | **Works** | Fails without a template | Fails without a template | Configs only |
| Configs (tree) | ✅ | ❌ | ✅ | ✅ |
| Show tables | ✅ | ✅ | ✅ | ❌ |
| Typed fields (int, IP) | ❌ (strings) | ✅ | ✅ | ❌ |
| Dependencies | **Zero** | textfsm | ttp | several |

TFP gives you broad coverage with no setup. Template engines give you precise, typed fields for each command. You can use both: TFP for breadth, and a template where you need exact typed values.

---

## Limitations

- Values are strings. TFP does not convert types.
- TFP-T depends on indentation. Flat configs that use `exit` for structure, or brace-based configs (Junos `{ }`), need normalizing first.
- TFP-C needs the header names, and assumes columns are aligned with them.
- If a key repeats under the same parent (for example two `interface Gi1` blocks), the last one wins.
- TFP-S needs a prompt that includes the hostname. Captures without prompts (only raw output) have to be parsed one command at a time with `tree`, `table` or `data`.

---

## Citing

> Kotari, K. K. *Template-Free Parsing (TFP): single-pass structuring of network CLI output.* shconfparser, https://github.com/network-tools/shconfparser
