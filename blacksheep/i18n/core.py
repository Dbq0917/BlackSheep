"""
Core helpers for BlackSheep i18n.

This module is intentionally dependency-free (Python standard library only).
It knows how to read the three generations of message catalogs used by the
project:

* the current nested JSON format (``{"home": {"title": "..."}}``);
* the older flat JSON format (``{"home.title": "..."}``);
* the previous generation of line-by-line ``.properties`` files
  (``home.title=...`` / ``home.title: ...``).

Dotted keys (``home.title``) are the single lookup vocabulary: nested JSON is
flattened to dotted paths and flat dotted keys are kept as-is, so every
format can be queried with the same key.
"""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

__all__ = [
    "SafeHTML",
    "escape_html",
    "escape_value",
    "render_message",
    "parse_properties",
    "dump_properties",
    "parse_json_catalog",
    "flatten_catalog",
    "unflatten_dotted",
    "dotted_get",
    "normalize_locale",
    "locale_ladder",
    "parse_accept_language",
    "match_locale",
    "atomic_write_text",
    "JSON_SUFFIXES",
    "LINE_SUFFIXES",
    "SUPPORTED_SUFFIXES",
]

JSON_SUFFIXES = {".json"}
LINE_SUFFIXES = {".properties", ".lang", ".txt"}
SUPPORTED_SUFFIXES = JSON_SUFFIXES | LINE_SUFFIXES

#: ``{name}``, ``{ name }`` and ``{{name}}`` style named placeholders.
PLACEHOLDER_RE = re.compile(r"\{+\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}+")
#: ``%(name)s`` style named placeholders (legacy Python formatting).
PERCENT_NAMED_RE = re.compile(r"%\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)s")
UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")

_PROPERTY_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "\\": "\\",
    "=": "=",
    ":": ":",
    "#": "#",
    "!": "!",
    " ": " ",
}


class SafeHTML(str):
    """A string containing trusted HTML that must not be escaped.

    Values wrapped in ``SafeHTML`` are interpolated verbatim. All other values
    are HTML-escaped before substitution so user content such as
    ``<script>`` can never be injected into a page.
    """


def escape_html(value: Any) -> str:
    """Escape a value for safe insertion into an HTML text node/attribute."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def escape_value(value: Any) -> str:
    """Return the HTML-safe representation of a placeholder value."""
    if isinstance(value, SafeHTML):
        return str(value)
    return escape_html(value)


def _make_replacer(params: Mapping[str, Any], escape: bool):
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        # A missing value leaves an empty slot instead of leaking the
        # placeholder syntax or raising KeyError.
        if name not in params or params[name] is None:
            return ""
        value = params[name]
        if not escape or isinstance(value, SafeHTML):
            return str(value)
        return html.escape(str(value), quote=True)

    return replace


def render_message(
    template: str,
    params: Mapping[str, Any] | None = None,
    *,
    escape: bool = True,
) -> str:
    """Replace named placeholders in a message template.

    ``escape=True`` (the default for HTML pages) HTML-escapes every provided
    value. Values marked with :class:`SafeHTML` are always passed through.
    Missing parameters are replaced by an empty string.
    """
    if not template:
        return ""
    params = params or {}
    replacer = _make_replacer(params, escape)
    rendered = PLACEHOLDER_RE.sub(replacer, template)
    if "%" in rendered:
        rendered = PERCENT_NAMED_RE.sub(replacer, rendered)
    return rendered


def _decode_unicode_escapes(text: str) -> str:
    return UNICODE_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 16)), text)


def _unescape_property_fragment(text: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            next_char = text[index + 1]
            if next_char == "u" and index + 5 < len(text) + 1:
                hex_digits = text[index + 2 : index + 6]
                if re.fullmatch(r"[0-9a-fA-F]{4}", hex_digits):
                    result.append(chr(int(hex_digits, 16)))
                    index += 6
                    continue
            result.append(_PROPERTY_ESCAPES.get(next_char, next_char))
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


def _split_property_line(line: str) -> tuple[str, str, str]:
    """Split one ``key separator value`` line, honoring backslash escapes."""
    length = len(line)
    index = 0
    while index < length:
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char in "=:":
            return line[:index], char, line[index + 1 :]
        if char.isspace():
            end_of_space = index
            while end_of_space < length and line[end_of_space].isspace():
                end_of_space += 1
            if end_of_space < length and line[end_of_space] in "=:":
                end_of_space += 1
            return line[:index], " ", line[end_of_space:]
        index += 1
    return line, "", ""


def parse_properties(text: str) -> dict[str, str]:
    """Parse a line-by-line legacy catalog (Java ``.properties`` style).

    Supports ``key=value`` and ``key: value`` separators, ``#``/``!``
    comments, blank lines, surrounding whitespace, ``\\uXXXX`` escapes and
    the common backslash escapes. Parsing is line-tolerant: a malformed line
    is ignored instead of aborting the whole catalog.
    """
    messages: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line[0] in "#!":
            continue
        raw_key, _separator, raw_value = _split_property_line(line)
        key = _unescape_property_fragment(raw_key.strip())
        value = _unescape_property_fragment(raw_value.strip())
        if key:
            messages[key] = value
    return messages


def _escape_property_fragment(value: Any) -> str:
    text = str(value)
    text = text.replace("\\", "\\\\")
    text = text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return text


def dump_properties(messages: Mapping[str, Any]) -> str:
    """Serialize a flat dotted mapping to line-by-line properties text."""
    lines = [
        f"{key}={_escape_property_fragment(value)}" for key, value in messages.items()
    ]
    return "\n".join(lines) + "\n"


def parse_json_catalog(text: str) -> dict[str, Any]:
    """Parse a JSON catalog root. Raises ``json.JSONDecodeError`` on bad JSON."""
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("JSON message catalog root must be an object")
    return data


def flatten_catalog(data: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten a nested JSON catalog to ``dotted.key -> string``.

    Keys that already contain dots (the flat legacy format) are preserved as
    literal dotted paths.
    """
    flat: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            flat.update(flatten_catalog(value, path))
        elif value is None:
            continue
        elif isinstance(value, (list, tuple, set)):
            flat[path] = " ".join(str(item) for item in value)
        else:
            flat[path] = str(value)
    return flat


def unflatten_dotted(flat: Mapping[str, Any]) -> dict[str, Any]:
    """Build a nested object from a ``dotted.key -> value`` mapping."""
    root: dict[str, Any] = {}
    for dotted_key, value in flat.items():
        parts = str(dotted_key).split(".")
        node = root
        for part in parts[:-1]:
            existing = node.get(part)
            if not isinstance(existing, dict):
                existing = {}
                node[part] = existing
            node = existing
        node[parts[-1]] = value
    return root


def dotted_get(data: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """Resolve a dotted key in a nested mapping, or read a literal flat key."""
    if key in data:
        return data[key]
    current: Any = data
    for part in key.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return default
    return current


def normalize_locale(locale: str | None) -> str:
    """Normalize a locale tag: trim and use ``-`` as region separator."""
    if locale is None:
        return ""
    return str(locale).strip().replace("_", "-")


def locale_ladder(locale: str, fallback_locales: Sequence[str] = ("en",)) -> list[str]:
    """Return the ordered fallback ladder for a locale.

    ``fr-FR`` -> ``fr`` -> ``en`` -> ``en`` language part ... The final
    step (the key itself) is handled by the translator.
    """
    chain: list[str] = []

    def add(tag: str | None) -> None:
        normalized = normalize_locale(tag)
        if normalized and normalized not in chain:
            chain.append(normalized)

    add(locale)
    add(normalize_locale(locale).split("-", 1)[0])
    for fallback in fallback_locales:
        add(fallback)
        add(normalize_locale(fallback).split("-", 1)[0])
    return chain


def parse_accept_language(header: str | None) -> list[tuple[str, float]]:
    """Parse an ``Accept-Language`` header into ``(tag, q)`` pairs, q-sorted."""
    entries: list[tuple[str, float]] = []
    if not header:
        return entries
    for part in header.split(","):
        part = part.strip()
        if not part:
            continue
        tag = part
        quality = 1.0
        if ";" in part:
            tag, *parameters = part.split(";")
            tag = tag.strip()
            for parameter in parameters:
                parameter = parameter.strip()
                if parameter.lower().startswith("q="):
                    try:
                        quality = float(parameter.split("=", 1)[1])
                    except (ValueError, IndexError):
                        quality = 1.0
        if tag and tag != "*":
            entries.append((tag, max(0.0, min(1.0, quality))))
    entries.sort(key=lambda item: item[1], reverse=True)
    return entries


def match_locale(tags: Sequence[str], available_locales: Sequence[str]) -> str | None:
    """Match requested tags against catalog locales.

    Exact tag match wins; otherwise the language part (``fr`` for
    ``fr-FR``) is matched.
    """
    available = [normalize_locale(item) for item in available_locales]
    available_set = set(available)
    language_map: dict[str, str] = {}
    for locale in available:
        language_map.setdefault(locale.split("-", 1)[0], locale)
    for tag in tags:
        normalized = normalize_locale(tag)
        if not normalized:
            continue
        if normalized in available_set:
            return normalized
        language = normalized.split("-", 1)[0]
        if language in language_map:
            return language_map[language]
    return None


def atomic_write_text(
    target: str | Path, content: str, *, encoding: str = "utf-8"
) -> None:
    """Write text atomically: temp file in the same directory, fsync, replace.

    A power loss at any point leaves either the previous complete file or the
    new complete file at ``target``; a half-written file never appears at the
    final path.
    """
    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.", suffix=".tmp", dir=str(target_path.parent)
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target_path)
        _fsync_directory(target_path.parent)
    except BaseException:
        try:
            temporary_path.unlink()
        except OSError:
            pass
        raise


def _fsync_directory(directory: Path) -> None:
    try:
        flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            flags |= os.O_DIRECTORY
        descriptor = os.open(str(directory), flags)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        # Some filesystems (e.g. certain network mounts) do not support
        # directory fsync; the rename itself is still atomic.
        pass
