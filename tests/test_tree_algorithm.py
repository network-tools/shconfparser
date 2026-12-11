"""Tests for the TFP indent-stack tree builder (docs/ALGORITHM.md)."""

import random
from collections import OrderedDict

from shconfparser.tree_parser import TreeParser


def _legacy_convert(tree, level=0):
    """Pre-3.2 recursive builder, kept as a reference for differential tests."""
    temp = OrderedDict()
    for i, node in enumerate(tree):
        nxt = tree[i + 1] if i + 1 < len(tree) else {"level": -1}
        if node["level"] > level:
            continue
        if node["level"] < level:
            return temp
        if nxt["level"] == level:
            temp[node["key"]] = ""
        elif nxt["level"] > level:
            temp[node["key"]] = _legacy_convert(tree[i + 1 :], level=nxt["level"])
        else:
            temp[node["key"]] = ""
            return temp
    return temp


def _random_config(rng, n):
    """Well-formed config: every dedent returns to an open ancestor's indent."""
    lines, levels = [], [0]
    for i in range(n):
        move = rng.choice(["same", "in", "out"])
        if move == "in" and lines:
            levels.append(levels[-1] + rng.choice([1, 2, 4]))
        elif move == "out" and len(levels) > 1:
            levels.pop()
        lines.append(" " * levels[-1] + f"cmd {i}")
    return lines


def _nodes(lines):
    p = TreeParser()
    return [{"key": ln.strip(), "level": p._space_level(ln)} for ln in lines]


def test_matches_legacy_on_well_formed_input():
    rng = random.Random(42)
    p = TreeParser()
    for _ in range(500):
        lines = _random_config(rng, rng.randint(1, 60))
        nodes = _nodes(lines)
        assert p._convert_to_dict(nodes) == _legacy_convert(nodes)


def test_misaligned_dedent_is_kept():
    # 'b' dedents to an indent (2) that matches no open parent (0 or 3).
    # The legacy builder silently dropped it; TFP attaches it to 'parent'.
    lines = ["parent", "   a", "  b", "    c", "top"]
    tree = TreeParser().parse_tree(lines)
    assert tree == OrderedDict(
        [("parent", OrderedDict([("a", ""), ("b", OrderedDict([("c", "")]))])), ("top", "")]
    )


def test_indented_first_line_is_kept():
    # Output that starts indented (common in show commands) used to return {}.
    tree = TreeParser().parse_tree(["  a", "    b", "  c"])
    assert tree == OrderedDict([("a", OrderedDict([("b", "")])), ("c", "")])


def test_every_line_appears_once():
    rng = random.Random(7)
    p = TreeParser()
    for _ in range(200):
        lines = [" " * rng.randint(0, 8) + f"cmd {i}" for i in range(rng.randint(1, 80))]
        tree = p.parse_tree(lines)

        def keys(t):
            for k, v in t.items():
                yield k
                if isinstance(v, OrderedDict):
                    yield from keys(v)

        assert sorted(keys(tree)) == sorted(ln.strip() for ln in lines)
