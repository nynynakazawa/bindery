"""Read and edit JSON with comments (JSONC) without reformatting it.

Several agents keep their settings in JSON that allows ``//`` and ``/* */``
comments and trailing commas: Zed's ``settings.json``, Kilo Code's
``kilo.jsonc``, and often a hand-edited ``~/.claude/settings.json``. Parsing
such a file and dumping it back would delete the user's comments, so edits
here are made in place: the document is parsed only to find where things are,
the new text is spliced in at those offsets, and every byte outside the edited
span is left exactly as it was.

Every edit is checked before it is returned. The result is parsed again, both
by this module and - after comments and trailing commas are stripped - by
:func:`json.loads`, and must equal the original document with exactly the
requested change applied. Anything else raises :class:`JsoncError` so the
caller can leave the file untouched.

Standard library only, on purpose: this runs inside ``bindery install``.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field

__all__ = ["JsoncError", "loads", "strip", "set_member", "append_item"]


class JsoncError(ValueError):
    """The text is not JSONC, or an edit could not be applied safely."""


_MISSING = object()

_STRING = re.compile(r'"(?:[^"\\\x00-\x1f]|\\.)*"', re.DOTALL)
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_LITERALS = {"true": True, "false": False, "null": None}
_WHITESPACE = " \t\r\n\ufeff"


@dataclass
class _Node:
    start: int
    end: int
    value: object
    kind: str  # "object", "array" or "scalar"
    members: list["_Member"] = field(default_factory=list)
    items: list["_Node"] = field(default_factory=list)


@dataclass
class _Member:
    key: str
    key_start: int
    value: _Node


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def fail(self, message: str) -> JsoncError:
        line = self.text.count("\n", 0, self.pos) + 1
        return JsoncError(f"{message} (line {line})")

    def skip(self) -> None:
        text, length = self.text, len(self.text)
        while self.pos < length:
            char = text[self.pos]
            if char in _WHITESPACE:
                self.pos += 1
            elif text.startswith("//", self.pos):
                newline = text.find("\n", self.pos)
                self.pos = length if newline == -1 else newline + 1
            elif text.startswith("/*", self.pos):
                close = text.find("*/", self.pos + 2)
                if close == -1:
                    raise self.fail("unterminated comment")
                self.pos = close + 2
            else:
                return

    def peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def document(self) -> _Node | None:
        self.skip()
        if self.pos == len(self.text):
            return None
        node = self.value()
        self.skip()
        if self.pos != len(self.text):
            raise self.fail("unexpected text after the document")
        return node

    def value(self) -> _Node:
        char = self.peek()
        if char == "{":
            return self.object()
        if char == "[":
            return self.array()
        if char == '"':
            return self.string()
        start = self.pos
        number = _NUMBER.match(self.text, start)
        if number:
            self.pos = number.end()
            return _Node(start, self.pos, json.loads(number.group()), "scalar")
        for word, literal in _LITERALS.items():
            if self.text.startswith(word, start):
                self.pos = start + len(word)
                return _Node(start, self.pos, literal, "scalar")
        raise self.fail("expected a value")

    def string(self) -> _Node:
        start = self.pos
        match = _STRING.match(self.text, start)
        if not match:
            raise self.fail("invalid string")
        try:
            decoded = json.loads(match.group())
        except ValueError as exc:
            raise self.fail("invalid string escape") from exc
        self.pos = match.end()
        return _Node(start, self.pos, decoded, "scalar")

    def object(self) -> _Node:
        node = _Node(self.pos, -1, {}, "object")
        self.pos += 1
        self.skip()
        while self.peek() != "}":
            if self.peek() != '"':
                raise self.fail("expected a property name")
            key = self.string()
            self.skip()
            if self.peek() != ":":
                raise self.fail("expected ':'")
            self.pos += 1
            self.skip()
            value = self.value()
            node.members.append(_Member(key.value, key.start, value))
            node.value[key.value] = value.value  # last one wins, as in json.loads
            self.skip()
            if self.peek() == ",":
                self.pos += 1
                self.skip()
            elif self.peek() != "}":
                raise self.fail("expected ',' or '}'")
        self.pos += 1
        node.end = self.pos
        return node

    def array(self) -> _Node:
        node = _Node(self.pos, -1, [], "array")
        self.pos += 1
        self.skip()
        while self.peek() != "]":
            item = self.value()
            node.items.append(item)
            node.value.append(item.value)
            self.skip()
            if self.peek() == ",":
                self.pos += 1
                self.skip()
            elif self.peek() != "]":
                raise self.fail("expected ',' or ']'")
        self.pos += 1
        node.end = self.pos
        return node


def _parse(text: str) -> _Node | None:
    try:
        return _Parser(text).document()
    except RecursionError as exc:
        raise JsoncError("document is nested too deeply") from exc


def loads(text: str, *, empty: object = _MISSING) -> object:
    """Parse JSON or JSONC. A document with no value returns ``empty`` if given."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    root = _parse(text)
    if root is None:
        if empty is _MISSING:
            raise JsoncError("document is empty")
        return empty
    return root.value


def strip(text: str) -> str:
    """The same document as strict JSON: comments and trailing commas removed.

    Comments become a single space (or their newlines, for block comments) so
    that line numbers in a later error message still point at the right line.
    """
    out: list[str] = []
    i, length = 0, len(text)
    while i < length:
        char = text[i]
        if char == '"':
            match = _STRING.match(text, i)
            end = match.end() if match else length
            out.append(text[i:end])
            i = end
        elif text.startswith("//", i):
            newline = text.find("\n", i)
            i = length if newline == -1 else newline
            out.append(" ")
        elif text.startswith("/*", i):
            close = text.find("*/", i + 2)
            end = length if close == -1 else close + 2
            out.append(" " + "\n" * text.count("\n", i, end))
            i = end
        elif char == ",":
            probe = _Parser(text)
            probe.pos = i + 1
            try:
                probe.skip()
            except JsoncError:
                probe.pos = length
            if probe.peek() not in ("}", "]"):
                out.append(char)
            i += 1
        else:
            out.append(char)
            i += 1
    return "".join(out)


# ------------------------------------------------------------------ editing


def _line_indent(text: str, pos: int) -> str:
    start = text.rfind("\n", 0, pos) + 1
    end = start
    while end < pos and text[end] in " \t":
        end += 1
    return text[start:end]


def _indent_unit(text: str) -> str:
    """The document's own indentation step, so inserted lines match it."""
    widths = []
    for line in text.splitlines():
        stripped = line.lstrip(" \t")
        if stripped and stripped != line:
            prefix = line[: len(line) - len(stripped)]
            if "\t" in prefix:
                return "\t"
            widths.append(len(prefix))
    return " " * min(widths) if widths else "  "


def _render(value: object, indent: str, unit: str) -> str:
    # json.dumps never emits a raw newline inside a string, so every newline
    # in its output is layout and can be re-indented safely.
    return json.dumps(value, ensure_ascii=False, indent=unit).replace("\n", "\n" + indent)


def _after_last(text: str, end: int) -> tuple[int, bool]:
    """Where to insert after a container's last entry, and whether a comma follows it.

    Stays on the entry's own line: a trailing comma and a same-line comment
    remain attached to the entry they describe.
    """
    pos, length, comma = end, len(text), False
    while pos < length:
        if text[pos] in " \t":
            pos += 1
        elif text[pos] == "," and not comma:
            comma = True
            pos += 1
        elif text.startswith("/*", pos):
            close = text.find("*/", pos + 2)
            if close == -1 or "\n" in text[pos:close]:
                break
            pos = close + 2
        elif text.startswith("//", pos):
            newline = text.find("\n", pos)
            pos = length if newline == -1 else newline
            break
        else:
            break
    return pos, comma


def _insert(text: str, container: _Node, entries: list[_Node], first_start: int, rendered_entry: str) -> str:
    """Insert one entry (already rendered, unindented first line) into an object or array."""
    unit = _indent_unit(text)
    edits: list[tuple[int, int, str]] = []
    if entries:
        indent = _line_indent(text, first_start)
        if text.rfind("\n", container.start, first_start) == -1:
            # The first entry shares the bracket's line; indent one step in.
            indent = _line_indent(text, container.start) + unit
        last = entries[-1]
        where, comma = _after_last(text, last.end)
        body = rendered_entry.replace("\n", "\n" + indent)
        if comma:
            edits.append((where, where, f"\n{indent}{body},"))
        else:
            edits.append((last.end, last.end, ","))
            edits.append((where, where, f"\n{indent}{body}"))
    else:
        outer = _line_indent(text, container.start)
        indent = outer + unit
        body = rendered_entry.replace("\n", "\n" + indent)
        inner_start, inner_end = container.start + 1, container.end - 1
        between = text[inner_start:inner_end]
        if not between.strip():
            edits.append((inner_start, inner_end, f"\n{indent}{body}\n{outer}"))
        elif "\n" in between:
            edits.append((inner_start, inner_start, f"\n{indent}{body}"))
        else:
            edits.append((inner_start, inner_start, f"\n{indent}{body}"))
            edits.append((inner_end, inner_end, f"\n{outer}"))
    # Right to left, so earlier offsets stay valid; at the same offset the
    # edit listed first must end up first, so it is applied last.
    for start, end, replacement in reversed(sorted(edits, key=lambda edit: edit[0])):
        text = text[:start] + replacement + text[end:]
    return text


def _nest(path: list[str], value: object) -> object:
    for key in reversed(path):
        value = {key: value}
    return value


def _verify(updated: str, expected: object) -> str:
    try:
        reparsed = _parse(updated)
        strict = json.loads(strip(updated))
    except ValueError as exc:
        raise JsoncError(f"edit produced invalid JSON: {exc}") from exc
    if reparsed is None or reparsed.value != expected or strict != expected:
        raise JsoncError("edit did not produce the expected document")
    return updated


def _walk(root: _Node, path: list[str]) -> tuple[_Node, int, _Member | None]:
    """Follow ``path`` through objects; return the deepest object reached."""
    node = root
    for depth, key in enumerate(path):
        member = next((m for m in reversed(node.members) if m.key == key), None)
        if member is None or depth == len(path) - 1:
            return node, depth, member
        if member.value.kind != "object":
            raise JsoncError(f"{key!r} is not an object")
        node = member.value
    raise AssertionError("unreachable")


def _keeping_line_endings(text: str, edit) -> str:
    """Run ``edit`` so the lines it inserts end the way the file's lines do.

    Edits are built with ``\\n``. A file that uses CRLF throughout (written on
    Windows) is edited as LF and converted back, which restores every original
    byte and gives the inserted lines CRLF too. Files with mixed or LF endings
    are edited as they are.
    """
    if "\r\n" in text and text.count("\r\n") == text.count("\n"):
        return edit(text.replace("\r\n", "\n")).replace("\n", "\r\n")
    return edit(text)


def set_member(text: str, path: list[str], value: object) -> str:
    """Set ``path`` (a list of object keys) to ``value``, creating objects on the way."""
    return _keeping_line_endings(text, lambda lf: _set_member(lf, path, value))


def _set_member(text: str, path: list[str], value: object) -> str:
    if not path:
        raise ValueError("path must name at least one key")
    root = _parse(text)
    original = {} if root is None else root.value
    if not isinstance(original, dict):
        raise JsoncError("document is not an object")
    expected = copy.deepcopy(original)
    cursor = expected
    for key in path[:-1]:
        cursor = cursor.setdefault(key, {})
        if not isinstance(cursor, dict):
            raise JsoncError(f"{key!r} is not an object")
    cursor[path[-1]] = copy.deepcopy(value)

    unit = _indent_unit(text)
    if root is None:
        rendered = json.dumps(_nest(path, value), ensure_ascii=False, indent=unit) + "\n"
        prefix = text.rstrip()
        return _verify(prefix + ("\n" if prefix else "") + rendered, expected)

    node, depth, member = _walk(root, path)
    if member is not None:
        indent = _line_indent(text, member.key_start)
        start, end = member.value.start, member.value.end
        updated = text[:start] + _render(value, indent, unit) + text[end:]
    else:
        key = path[depth]
        entry = json.dumps(key, ensure_ascii=False) + ": " + json.dumps(
            _nest(path[depth + 1:], value), ensure_ascii=False, indent=unit)
        first = node.members[0].key_start if node.members else node.start
        updated = _insert(text, node, [m.value for m in node.members], first, entry)
    return _verify(updated, expected)


def append_item(text: str, path: list[str], value: object) -> str:
    """Append ``value`` to the array at ``path``, creating ``[value]`` if absent."""
    return _keeping_line_endings(text, lambda lf: _append_item(lf, path, value))


def _append_item(text: str, path: list[str], value: object) -> str:
    root = _parse(text)
    if root is None or root.kind != "object":
        return _set_member(text, path, [value])
    node, _depth, member = _walk(root, path)
    if member is None:
        return _set_member(text, path, [value])
    array = member.value
    if array.kind != "array":
        raise JsoncError(f"{path[-1]!r} is not an array")
    expected = copy.deepcopy(root.value)
    cursor = expected
    for key in path:
        cursor = cursor[key]
    cursor.append(copy.deepcopy(value))  # every step was checked by _walk
    rendered = json.dumps(value, ensure_ascii=False, indent=_indent_unit(text))
    first = array.items[0].start if array.items else array.start
    return _verify(_insert(text, array, array.items, first, rendered), expected)
