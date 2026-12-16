"""Upload keys, safe names and FastStudio's file type table (ADR-0023 §2-3; private).

A key is ``<32 lowercase hex>/<safe name>``. The safe name is ASCII so a key
never depends on Unicode normalization, filesystem byte limits or the
database character set; the original name is not kept.

Types come from a fixed table, never from the stdlib ``mimetypes`` (which
reads host files and differs between machines). The table holds no
script-capable type: such files are always sent as
``application/octet-stream`` attachments.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, TypeGuard

from faststudio._i18n import Text

if TYPE_CHECKING:
    from faststudio.storage import Upload

__all__ = [
    "KEY_PATTERN",
    "MAX_KEY_LENGTH",
    "OCTET_STREAM",
    "RASTER_TYPES",
    "SCRIPT_TYPES",
    "SNIFF_BYTES",
    "TYPES",
    "check_upload",
    "download_type",
    "is_key",
    "name_of",
    "new_key",
    "safe_name",
    "sniff_raster",
]

MAX_NAME_LENGTH = 100
MAX_EXTENSION_LENGTH = 10
#: 32 hex characters, "/", and the name.
MAX_KEY_LENGTH = 32 + 1 + MAX_NAME_LENGTH
KEY_PATTERN = re.compile(r"[0-9a-f]{32}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
#: Leading bytes buffered before an upload is checked (WebP needs 12).
SNIFF_BYTES = 12
OCTET_STREAM = "application/octet-stream"

_ALLOWED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
_EXTENSION = re.compile(r"[A-Za-z0-9]{1,%d}" % MAX_EXTENSION_LENGTH)  # noqa: UP031

#: Windows device names: never a file's stem (with any extension).
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{device}{n}" for device in ("COM", "LPT") for n in "0123456789"}
)

_ZIP = "zip"
_OLE = "ole"

#: Extension (lower case) -> media type. No script-capable type, ever.
TYPES: Mapping[str, str] = MappingProxyType(
    {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "webp": "image/webp",
        "pdf": "application/pdf",
        "zip": "application/zip",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "odt": "application/vnd.oasis.opendocument.text",
        "ods": "application/vnd.oasis.opendocument.spreadsheet",
        "odp": "application/vnd.oasis.opendocument.presentation",
        "doc": "application/msword",
        "xls": "application/vnd.ms-excel",
        "ppt": "application/vnd.ms-powerpoint",
        "txt": "text/plain",
        "csv": "text/csv",
    }
)

#: Signatures FastStudio knows, by media type: a file with one of these types
#: must start with its signature.
_SIGNATURES: Mapping[str, str] = MappingProxyType(
    {
        "image/png": "image/png",
        "image/jpeg": "image/jpeg",
        "image/gif": "image/gif",
        "image/webp": "image/webp",
        "application/pdf": "application/pdf",
        "application/zip": _ZIP,
        TYPES["docx"]: _ZIP,
        TYPES["xlsx"]: _ZIP,
        TYPES["pptx"]: _ZIP,
        TYPES["odt"]: _ZIP,
        TYPES["ods"]: _ZIP,
        TYPES["odp"]: _ZIP,
        TYPES["doc"]: _OLE,
        TYPES["xls"]: _OLE,
        TYPES["ppt"]: _OLE,
    }
)

#: The only types ever shown inline (ADR-0023 §9).
RASTER_TYPES: frozenset[str] = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

#: Refused in `Upload(accept=...)`: documents a browser may run scripts in.
SCRIPT_TYPES: frozenset[str] = frozenset(
    {
        "text/html",
        "image/svg+xml",
        "application/xhtml+xml",
        "text/xml",
        "application/xml",
        "text/javascript",
        "application/javascript",
        "application/ecmascript",
        "text/ecmascript",
    }
)


def safe_name(original: str) -> str:
    """Return the ASCII name stored in a key (ADR-0023 §2).

    NFKC first; the last path segment only; every character outside
    ``[A-Za-z0-9._-]`` becomes ``_``; an extension of 1 to 10 letters or
    digits after a stem that is not only dots is kept; leading characters
    that are not letters or digits are dropped; at most 100 characters;
    ``file`` when nothing is left. Trailing dots go, and Windows device names
    (``CON``, ``NUL.txt``) get a ``file_`` prefix, so every platform stores
    the name as given.
    """
    text = unicodedata.normalize("NFKC", original)
    text = re.split(r"[/\\]", text)[-1]
    text = "".join(char if char in _ALLOWED else "_" for char in text)
    stem, _, extension = text.rpartition(".")
    if not stem.strip(".") or _EXTENSION.fullmatch(extension) is None:  # ".png" has none
        stem, extension = text, ""
    suffix = f".{extension}" if extension else ""
    stem = stem.lstrip("._-")[: MAX_NAME_LENGTH - len(suffix)].rstrip(".")
    if stem.partition(".")[0].upper() in _RESERVED:
        stem = f"file_{stem}"[: MAX_NAME_LENGTH - len(suffix)]  # CON, NUL.txt, aux.png ...
    return f"{stem or 'file'}{suffix}"


def new_key(original_name: str) -> str:
    """Return a new random key for a file named `original_name`."""
    key = f"{secrets.token_hex(16)}/{safe_name(original_name)}"
    if not is_key(key):  # pragma: no cover - safe_name always yields a valid name
        msg = "generated an invalid upload key"
        raise AssertionError(msg)
    return key


def is_key(value: object) -> TypeGuard[str]:
    """Whether `value` is a key FastStudio could have generated (checked on every read)."""
    return isinstance(value, str) and KEY_PATTERN.fullmatch(value) is not None


def name_of(key: str) -> str:
    """Return the safe name of a valid key."""
    return key.partition("/")[2]


def _extension(name: str) -> str:
    stem, dot, extension = name.rpartition(".")
    return extension.lower() if dot and stem else ""


def download_type(name: str) -> str:
    """Return the media type a stored file is sent with (unknown: octet-stream)."""
    return TYPES.get(_extension(name), OCTET_STREAM)


def sniff_raster(head: bytes) -> str | None:
    """Return the raster image type of these leading bytes, or None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(head) >= SNIFF_BYTES and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _matches(media_type: str, head: bytes) -> bool:
    signature = _SIGNATURES.get(media_type)
    if signature is None:
        return True  # text formats have no signature
    if signature == _ZIP:
        return head.startswith((b"PK\x03\x04", b"PK\x05\x06"))
    if signature == _OLE:
        return head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
    if signature == "application/pdf":
        return head.startswith(b"%PDF-")
    return sniff_raster(head) == signature


def _check_image(upload: Upload, head: bytes) -> str | None:
    """Images are judged by their bytes alone, never by their name."""
    found = sniff_raster(head)
    if found is None:
        return Text("issue.not_an_image")
    if upload.accept is not None and found not in upload.accept:
        return Text("issue.image_type_refused")
    return None


def check_upload(upload: Upload, name: str, head: bytes) -> str | None:
    """Check a new file's type (ADR-0023 §3); return why it is refused, or None.

    `name` is the safe name and `head` at least the first `SNIFF_BYTES` bytes
    (fewer only for shorter files). Messages never repeat the name; they are
    `_i18n.Text`, translated by the API layer.
    """
    if not head:
        return Text("issue.file_empty")
    if upload.kind == "image":
        return _check_image(upload, head)
    media_type = TYPES.get(_extension(name))
    if media_type is None:
        return None if upload.accept is None else Text("issue.file_type_refused")
    if not _matches(media_type, head):
        return Text("issue.file_content_mismatch")
    if upload.accept is not None and media_type not in upload.accept:
        return Text("issue.file_type_refused")
    return None
