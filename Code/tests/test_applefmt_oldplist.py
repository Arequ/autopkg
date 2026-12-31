#!/usr/local/autopkg/python
"""Tests for autopkglib.applefmt.oldplist. The results are those of plutil."""

import unittest

from autopkglib.applefmt.oldplist import OldPlistError, read_old_plist


class TestOldPlist(unittest.TestCase):
    def test_values(self):
        for text, expected in (
            ("{}", {}),
            ("{ a = 1; }", {"a": "1"}),
            ("{ 'a b' = b-c/d.e:f_$g; }", {"a b": "b-c/d.e:f_$g"}),
            ('{ a = (b, "c d"); }', {"a": ["b", "c d"]}),
            ("{ a = (b, c,); d = (); }", {"a": ["b", "c"], "d": []}),
            ("{ a = <0f 1A>; }", {"a": b"\x0f\x1a"}),
            ("{ a = { b = { c = d; }; }; }", {"a": {"b": {"c": "d"}}}),
            ("{ a; }", {"a": "a"}),
            ("{ a = 1; a = 2; }", {"a": "2"}),
            ("/* { */ // {\n { a /* x */ = 1; // y\n }", {"a": "1"}),
            (r'{ a = "\"\\\101\n\t\U00e9"; }', {"a": '"\\A\n\t\xe9'}),
            ('{ a = "\xe9"; }', {"a": "\xe9"}),
        ):
            with self.subTest(text=text):
                self.assertEqual(read_old_plist(text.encode()), expected)

    def test_what_macos_refuses(self):
        for text in (
            "{",
            "{ a = 1 }",
            "{ a = 1;; }",
            "{ a = ; }",
            "{ a = \xe9; }",
            "{ a = (b c); }",
            "{ a = <0>; }",
            "{ a = <xy>; }",
            '{ a = "b; }',
            "{ a = 1; } b",
        ):
            with self.subTest(text=text), self.assertRaises(OldPlistError):
                read_old_plist(text.encode())

    def test_not_utf8(self):
        with self.assertRaises(OldPlistError):
            read_old_plist(b'{ a = "\xff"; }')

    def test_too_deep(self):
        with self.assertRaises(OldPlistError):
            read_old_plist(b"{ a = " + b"(" * 100_000)


if __name__ == "__main__":
    unittest.main()
