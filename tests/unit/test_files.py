"""Upload keys, safe names, the type table and upload checks (ADR-0023 §1-3, M43)."""

from __future__ import annotations

import re

import pytest

from faststudio import ConfigurationError
from faststudio._files import (
    KEY_PATTERN,
    MAX_KEY_LENGTH,
    SCRIPT_TYPES,
    TYPES,
    check_upload,
    download_type,
    is_key,
    name_of,
    new_key,
    safe_name,
    sniff_raster,
)
from faststudio.storage import Upload

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
GIF = b"GIF89a" + b"\x00" * 16
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 8
PDF = b"%PDF-1.7\n" + b"\x00" * 16
ZIP = b"PK\x03\x04" + b"\x00" * 16
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        ("photo.png", "photo.png"),
        ("My Photo (1).JPG", "My_Photo__1_.JPG"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\a\\report.pdf", "report.pdf"),
        ("фото.jpg", "file.jpg"),
        ("-=cmd.csv", "cmd.csv"),
        ("...hidden", "hidden"),
        (".png", "png"),
        ("", "file"),
        ("a" * 300 + ".pdf", "a" * 96 + ".pdf"),
        ("archive.tar.gz", "archive.tar.gz"),
        ("name.verylongextension", "name.verylongextension"[:100]),
        ("".join(chr(c) for c in (0xFF26, 0xFF55, 0xFF4C, 0xFF4C)) + ".txt", "Full.txt"),
        ("x\x00y.txt", "x_y.txt"),
        ("CON", "file_CON"),
        ("nul.txt", "file_nul.txt"),
        ("aux.tar.gz", "file_aux.tar.gz"),
        ("COM1.png", "file_COM1.png"),
        ("console.txt", "console.txt"),
        ("name.", "name"),
        ("name...", "name"),
    ],
)
def test_safe_name(original: str, expected: str) -> None:
    assert safe_name(original) == expected


def test_safe_name_keeps_only_short_extensions() -> None:
    name = safe_name("a" * 200 + ".abcdefghijk")  # 11 characters: not an extension
    assert len(name) == 100
    assert not name.endswith(".abcdefghijk")


def test_new_keys_are_random_valid_and_bounded() -> None:
    first, second = new_key("x" * 500 + ".pdf"), new_key("x" * 500 + ".pdf")
    assert first != second
    for key in (first, second):
        assert is_key(key)
        assert len(key) <= MAX_KEY_LENGTH
        assert name_of(key).endswith(".pdf")


@pytest.mark.parametrize(
    "value",
    [
        None,
        42,
        "",
        "photo.png",
        "0" * 32 + "/",
        "0" * 32 + "/.hidden",
        "0" * 32 + "/../x",
        "0" * 31 + "/a.png",
        "A" * 32 + "/a.png",  # upper-case hex is not generated
        "0" * 32 + "/a" + "b" * 100,
        "0" * 32 + "/a/b",
        "0" * 32 + "/a.png\n",
        "/" + "0" * 32 + "/a.png",
    ],
)
def test_invalid_keys(value: object) -> None:
    assert not is_key(value)


def test_key_pattern_matches_the_adr() -> None:
    assert KEY_PATTERN.pattern == r"[0-9a-f]{32}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
    assert is_key("0" * 32 + "/a.png")


def test_the_type_table_has_no_script_capable_type() -> None:
    assert not set(TYPES.values()) & SCRIPT_TYPES
    for extension in ("html", "htm", "svg", "xml", "js", "mjs", "xhtml"):
        assert extension not in TYPES


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.pdf", "application/pdf"),
        ("a.PNG", "image/png"),
        ("a.jpeg", "image/jpeg"),
        ("a.svg", "application/octet-stream"),
        ("a.html", "application/octet-stream"),
        ("README", "application/octet-stream"),
    ],
)
def test_download_type(name: str, expected: str) -> None:
    assert download_type(name) == expected


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (PNG, "image/png"),
        (JPEG, "image/jpeg"),
        (GIF, "image/gif"),
        (b"GIF87a" + b"\x00" * 6, "image/gif"),
        (WEBP, "image/webp"),
        (b"RIFF\x10\x00\x00\x00WAVE" + b"\x00" * 4, None),
        (b"RIFF\x10\x00\x00\x00WEB", None),  # truncated
        (SVG, None),
        (PDF, None),
        (b"", None),
    ],
)
def test_sniff_raster(head: bytes, expected: str | None) -> None:
    assert sniff_raster(head) == expected


IMAGE = Upload(kind="image")
ANY_FILE = Upload()
PDF_ONLY = Upload(accept=("application/pdf",))


@pytest.mark.parametrize(
    ("upload", "name", "head"),
    [
        (IMAGE, "a.png", PNG),
        (IMAGE, "renamed.txt", JPEG),  # images go by their bytes, never their name
        (Upload(kind="image", accept=("image/webp",)), "a.webp", WEBP),
        (ANY_FILE, "a.pdf", PDF),
        (ANY_FILE, "a.docx", ZIP),
        (ANY_FILE, "old.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 8),
        (ANY_FILE, "notes.txt", b"hello"),
        (ANY_FILE, "page.html", b"<html>"),  # unknown: stored, sent as octet-stream
        (ANY_FILE, "README", b"hello"),
        (PDF_ONLY, "contract.PDF", PDF),
    ],
)
def test_accepted_uploads(upload: Upload, name: str, head: bytes) -> None:
    assert check_upload(upload, name, head) is None


@pytest.mark.parametrize(
    ("upload", "name", "head"),
    [
        (IMAGE, "a.svg", SVG),
        (IMAGE, "a.png", SVG),  # SVG renamed to .png
        (IMAGE, "a.png", PNG[:4]),  # truncated header
        (IMAGE, "a.png", PDF),
        (Upload(kind="image", accept=("image/png",)), "a.jpg", JPEG),
        (ANY_FILE, "a.pdf", b"<html><script>"),  # a known extension with other bytes
        (ANY_FILE, "a.png", SVG),
        (ANY_FILE, "a.docx", PDF),
        (ANY_FILE, "old.xls", ZIP),
        (PDF_ONLY, "a.txt", b"hello"),
        (PDF_ONLY, "noextension", PDF),  # unknown extensions only when accept is None
        (PDF_ONLY, "a.png", PNG),
        (ANY_FILE, "empty.txt", b""),
    ],
)
def test_refused_uploads(upload: Upload, name: str, head: bytes) -> None:
    message = check_upload(upload, name, head)
    assert message is not None
    assert name not in message  # never echoes the client's name


def test_upload_defaults() -> None:
    upload = Upload()
    assert (upload.kind, upload.max_bytes, upload.accept) == ("file", 10 * 2**20, None)


def test_upload_arguments_are_keyword_only() -> None:
    with pytest.raises(TypeError):
        Upload("image")  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"kind": "video"}, "kind"),
        ({"max_bytes": 0}, "max_bytes"),
        ({"max_bytes": 2**30 + 1}, "max_bytes"),
        ({"max_bytes": True}, "max_bytes"),
        ({"max_bytes": 1.5}, "max_bytes"),
        ({"accept": ()}, "accept"),
        ({"accept": "application/pdf"}, "accept"),
        ({"accept": ("text/html",)}, "script"),
        ({"accept": ("image/svg+xml",)}, "script"),
        ({"accept": ("application/xml",)}, "script"),
        ({"accept": ("video/mp4",)}, "type table"),
        ({"accept": ("application/pdf", "application/pdf")}, "twice"),
        ({"kind": "image", "accept": ("application/pdf",)}, "image"),
    ],
)
def test_invalid_upload_options(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigurationError, match=re.escape(message)):
        Upload(**kwargs)  # type: ignore[arg-type]


def test_upload_accept_becomes_a_tuple() -> None:
    assert Upload(accept=["application/pdf"]).accept == ("application/pdf",)  # type: ignore[arg-type]


def test_upload_max_bytes_bounds() -> None:
    assert Upload(max_bytes=1).max_bytes == 1
    assert Upload(max_bytes=2**30).max_bytes == 2**30


def test_uploads_need_no_multipart_parser() -> None:
    """Uploads are a raw body (ADR-0023 §5): python-multipart stays out of the dependencies."""
    import tomllib  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    project = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text())
    dependencies = project["project"]["dependencies"]
    assert not [d for d in dependencies if "multipart" in d.lower()]
    for extra in project["project"].get("optional-dependencies", {}).values():
        assert not [d for d in extra if "multipart" in d.lower()]
