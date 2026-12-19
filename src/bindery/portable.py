"""The one form a vault path and a note body take on the wire.

A vault travels between APFS, ext4 and NTFS. They disagree on what counts as
the same name (case, Unicode normalization), on which names are legal, and
the editors on them disagree on line endings. Sync compares content hashes,
so any of these differences turns into a phantom change or a conflict copy.

The canonical form is: ``/`` separators, NFC names, and LF line endings in
Markdown. Line endings are normalized only in what sync hashes and sends; a
note on disk is not rewritten for it. A name is renamed to NFC only when no
other file already has that name, and the rename is reported. Anything that
cannot be put into the canonical form unambiguously is reported or blocked
by the caller, never guessed at.
"""

from __future__ import annotations

import unicodedata

#: Files whose line endings are normalized. Only Markdown: the sync design
#: already treats ``.md`` as text (secret scanning, three-way conflicts), and
#: rewriting bytes of anything else could corrupt a binary attachment.
TEXT_SUFFIXES = (".md",)

#: Characters NTFS and the Win32 API refuse in a file name.
WINDOWS_FORBIDDEN = frozenset('<>:"|?*')

#: Device names Win32 maps to devices in every directory, with or without an
#: extension ("con.md" opens the console, not a file).
WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)


def is_text(rel: str) -> bool:
    return rel.lower().endswith(TEXT_SUFFIXES)


def canonical_bytes(rel: str, data: bytes) -> bytes:
    """The bytes sync hashes, encrypts and compares for ``rel``.

    CRLF becomes LF in Markdown so that a Windows editor saving a note does
    not make it differ from the same note on a Mac. A lone CR is left alone:
    nothing produces it any more, and it might be deliberate content.
    """
    if is_text(rel) and b"\r\n" in data:
        return data.replace(b"\r\n", b"\n")
    return data


def nfc(rel: str) -> str:
    return unicodedata.normalize("NFC", rel)


def windows_name_problem(rel: str) -> str | None:
    """Why ``rel`` cannot exist on Windows, or ``None`` if it can.

    ``rel`` is a ``/``-separated vault path. Each segment is checked on its
    own, because a reserved or trailing-dot directory is as unwritable as a
    file.
    """
    for segment in rel.split("/"):
        if not segment:
            continue
        bad = sorted({ch for ch in segment if ch in WINDOWS_FORBIDDEN or ord(ch) < 32})
        if bad:
            shown = " ".join(repr(ch) for ch in bad)
            return f"{segment!r} contains characters Windows does not allow: {shown}"
        if segment[-1] in " .":
            return f"{segment!r} ends with a space or a period"
        stem = segment.split(".", 1)[0].rstrip(" ")
        if stem.upper() in WINDOWS_RESERVED:
            return f"{segment!r} uses the reserved Windows device name {stem.upper()}"
    return None


def has_backslash(name: str) -> bool:
    """A POSIX file name containing ``\\``, which Bindery reads as a separator."""
    return "\\" in name


def case_key(rel: str) -> str:
    """Key under which macOS and Windows consider two paths the same file."""
    return nfc(rel).casefold()
