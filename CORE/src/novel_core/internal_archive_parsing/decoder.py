"""Strict HTML decoding with AAArchive's charset precedence and warning codes."""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from email.message import Message

from charset_normalizer import from_bytes

_META_CHARSET = re.compile(
    rb"<meta\b[^>]*\bcharset\s*=\s*[\"']?\s*([-\w.]+)", re.IGNORECASE
)
_META_CONTENT_CHARSET = re.compile(
    rb"<meta\b[^>]*\bcontent\s*=\s*[\"'][^\"']*charset\s*=\s*"
    rb"([-\w.]+)",
    re.IGNORECASE,
)
_DECODER_REVISION = "2"


class HTMLDecodeError(ValueError):
    """Raw HTML could not be decoded strictly without dropping bytes."""


@dataclass(frozen=True, slots=True)
class HTMLDecodeResult:
    text: str
    encoding: str
    source: str
    warnings: tuple[str, ...]


def content_type_charset(content_type: str | None) -> str | None:
    if content_type is None:
        return None
    message = Message()
    message["content-type"] = content_type
    charset = message.get_param("charset")
    return charset if isinstance(charset, str) and charset.strip() else None


def decode_html_detailed(
    content: bytes,
    *,
    charset_hint: str | None = None,
    encoding_override: str | None = None,
) -> HTMLDecodeResult:
    candidates: list[tuple[str, str]] = []
    warnings: list[str] = []
    bom = _bom_encoding(content)
    if bom is not None:
        candidates.append((bom, "bom"))
    if encoding_override:
        candidates.append((encoding_override.strip().strip("\"'"), "override"))
    if charset_hint:
        candidates.append((charset_hint.strip().strip("\"'"), "http"))
    meta_charset = _meta_charset(content[:8192])
    if meta_charset:
        candidates.append((meta_charset, "meta"))

    declared_encodings: set[str] = set()
    for label, _ in candidates:
        try:
            declared_encodings.add(codecs.lookup(label).name)
        except LookupError:
            pass
    if len(declared_encodings) > 1:
        warnings.append("charset_declaration_conflict")

    seen: set[str] = set()
    for label, source in candidates:
        try:
            canonical = codecs.lookup(label).name
        except LookupError:
            warnings.append(f"invalid_{source}_charset")
            continue
        if canonical in seen:
            continue
        candidates_to_try = (
            (canonical, "cp932") if canonical == "shift_jis" else (canonical,)
        )
        for candidate in candidates_to_try:
            if candidate in seen:
                continue
            seen.add(candidate)
            try:
                text = content.decode(candidate, errors="strict")
            except LookupError, UnicodeDecodeError:
                continue
            return HTMLDecodeResult(text, candidate, source, tuple(warnings))
        warnings.append(f"{source}_charset_decode_failed")

    try:
        return HTMLDecodeResult(
            content.decode("utf-8", errors="strict"), "utf-8", "utf-8", tuple(warnings)
        )
    except UnicodeDecodeError:
        pass
    try:
        match = from_bytes(content).best()
    except OSError, ValueError:
        match = None
    if match is not None:
        try:
            detected_encoding = codecs.lookup(match.encoding).name
            return HTMLDecodeResult(
                content.decode(detected_encoding, errors="strict"),
                detected_encoding,
                "detected",
                tuple(warnings),
            )
        except LookupError, UnicodeDecodeError:
            warnings.append("detected_charset_decode_failed")
    raise HTMLDecodeError("HTML bytes could not be decoded without data loss")


def decoder_revision() -> str:
    return _DECODER_REVISION


def _bom_encoding(content: bytes) -> str | None:
    if content.startswith(codecs.BOM_UTF32_LE) or content.startswith(
        codecs.BOM_UTF32_BE
    ):
        return "utf-32"
    if content.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if content.startswith(codecs.BOM_UTF16_LE) or content.startswith(
        codecs.BOM_UTF16_BE
    ):
        return "utf-16"
    return None


def _meta_charset(sample: bytes) -> str | None:
    match = _META_CHARSET.search(sample) or _META_CONTENT_CHARSET.search(sample)
    return None if match is None else match.group(1).decode("ascii", errors="strict")
