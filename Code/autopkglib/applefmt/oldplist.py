#!/usr/local/autopkg/python
"""Read property lists in the format from before XML, such as { a = "b"; }.

macOS still reads these, and a few old apps have one as their Info.plist.
Everything in them is text, except for dictionaries, lists and data.
"""

import re

__all__ = ["OldPlistError", "read_old_plist"]

_MAX_DEPTH = 100
_SKIPPED = re.compile(r"(?:\s+|//[^\n]*|/\*.*?\*/)*", re.DOTALL)
_WORD = re.compile(r"[A-Za-z0-9_$/:.\-]+")
_QUOTED = re.compile(r"""(["'])((?:\\.|(?!\1)[^\\])*)\1""", re.DOTALL)
_DATA = re.compile(r"<([0-9A-Fa-f\s]*)>")
_ESCAPE = re.compile(r"\\(?:U([0-9A-Fa-f]{1,4})|([0-7]{1,3})|(.))", re.DOTALL)
_LETTERS = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


class OldPlistError(Exception):
    """Raised for text that is not a dictionary in this format."""


def read_old_plist(data: bytes) -> dict:
    """Return the dictionary in data."""
    try:
        reader = _Reader(data.decode("utf-8-sig"))
    except UnicodeDecodeError as err:
        raise OldPlistError("The property list is not UTF-8") from err
    return reader.read()


class _Reader:
    def __init__(self, text: str):
        self._text = text
        self._at = 0
        self._depth = 0

    def read(self) -> dict:
        if not self._accept("{"):
            raise self._error("a dictionary")
        found = self._dictionary()
        self._skip()
        if self._at != len(self._text):
            raise self._error("the end")
        return found

    def _error(self, wanted: str) -> OldPlistError:
        line = self._text.count("\n", 0, self._at) + 1
        return OldPlistError(f"Expected {wanted} in line {line} of the property list")

    def _skip(self) -> None:
        self._at = _SKIPPED.match(self._text, self._at).end()

    def _accept(self, sign: str) -> bool:
        self._skip()
        if not self._text.startswith(sign, self._at):
            return False
        self._at += len(sign)
        return True

    def _expect(self, sign: str) -> None:
        if not self._accept(sign):
            raise self._error(repr(sign))

    def _take(self, pattern: re.Pattern[str]) -> re.Match[str] | None:
        match = pattern.match(self._text, self._at)
        if match:
            self._at = match.end()
        return match

    def _string(self) -> str:
        self._skip()
        if match := self._take(_QUOTED):
            return _ESCAPE.sub(self._unescape, match[2])
        if match := self._take(_WORD):
            return match[0]
        raise self._error("a value")

    def _unescape(self, match: re.Match[str]) -> str:
        unicode, octal, letter = match.groups()
        if unicode:
            return chr(int(unicode, 16))
        if octal:
            code = int(octal, 8)
            if code > 127:
                # These are in the character set of NeXTSTEP.
                raise self._error("only ASCII characters as octal numbers")
            return chr(code)
        return _LETTERS.get(letter, letter)

    def _value(self) -> str | bytes | list | dict:
        self._depth += 1
        if self._depth > _MAX_DEPTH:
            raise OldPlistError("The property list is nested too deeply")
        value: str | bytes | list | dict
        if self._accept("{"):
            value = self._dictionary()
        elif self._accept("("):
            value = self._list()
        elif match := self._take(_DATA):
            digits = "".join(match[1].split())
            if len(digits) % 2:
                raise self._error("an even number of digits")
            value = bytes.fromhex(digits)
        else:
            value = self._string()
        self._depth -= 1
        return value

    def _dictionary(self) -> dict:
        found: dict = {}
        while not self._accept("}"):
            key = self._string()
            # A key without a value has itself as the value.
            found[key] = self._value() if self._accept("=") else key
            self._expect(";")
        return found

    def _list(self) -> list:
        found: list = []
        while not self._accept(")"):
            found.append(self._value())
            if not self._accept(","):
                self._expect(")")
                break
        return found
