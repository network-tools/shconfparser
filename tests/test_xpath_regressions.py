"""Regression tests for ordered paths and literal XPath glob matching."""

import unittest

from shconfparser.xpath import XPath


class TestXPathRegressions(unittest.TestCase):
    def setUp(self):
        self.xpath = XPath()
        self.interfaces = {
            "FastEthernet0/0": {"duplex": "auto"},
            "FastEthernet0/0.100": {"duplex": "full"},
            "FastEthernet0/01": {"duplex": "half"},
            "FastEthernet0/0x100": {"duplex": "wrong"},
        }

    def test_predicate_after_plain_segment(self):
        tree = {"router": {"interface": self.interfaces}}
        result = self.xpath.query(tree, "/router/interface[FastEthernet0/0]/duplex")
        self.assertEqual(result.matches, ["auto"])
        self.assertEqual(result.paths, [["router", "interface", "FastEthernet0/0", "duplex"]])

    def test_predicate_matches_entire_identifier(self):
        result = self.xpath.query(
            {"interface": self.interfaces}, "/interface[fastethernet0/0]/duplex"
        )
        self.assertEqual(result.matches, ["auto"])

    def test_predicate_treats_dot_as_literal(self):
        result = self.xpath.query(
            {"interface": self.interfaces}, "/interface[FastEthernet0/0.100]/duplex"
        )
        self.assertEqual(result.matches, ["full"])

    def test_wildcard_segment_matches_entire_literal_pattern(self):
        tree = {"root": {"a.b": 1, "axb": 2, "a.bc": 3, "xa.b": 4}}
        result = self.xpath.query(tree, "/root/*.b")
        self.assertEqual(result.matches, [1, 4])
        self.assertEqual(result.paths, [["root", "a.b"], ["root", "xa.b"]])

    def test_explicit_wildcard_can_match_multiple_identifiers(self):
        result = self.xpath.query(
            {"interface": self.interfaces}, "/interface[FastEthernet0/0*]/duplex"
        )
        self.assertEqual(result.matches, ["auto", "full", "half", "wrong"])

    def test_multiple_predicates_preserve_intervening_segments(self):
        tree = {"router": {"vrf": {"core": {"interface": {"xe/0": {"policy": {"in": "ok"}}}}}}}
        result = self.xpath.query(tree, "/router/vrf[core]/interface[xe/0]/policy/in")
        self.assertEqual(result.matches, ["ok"])

    def test_recursive_context_preserves_full_path(self):
        tree = {"site": {"router": {"interface": self.interfaces}}}
        result = self.xpath.query(
            tree, "//router/interface[FastEthernet0/0]/duplex", context="full"
        )
        self.assertEqual(
            result.matches,
            [{"site": {"router": {"interface": {"FastEthernet0/0": {"duplex": "auto"}}}}}],
        )
