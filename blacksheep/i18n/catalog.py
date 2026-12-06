"""
File-backed message catalog store.

The store reads message files from a directory, watches their modification
signatures on every lookup (so edits are picked up by the next request and
processes on other machines reading the same files stay consistent), and
resolves keys through a locale fallback ladder.

A broken catalog file is recorded as an :class:`CatalogIssue` and skipped;
the file is never modified or removed, so the page keeps rendering using the
remaining languages and, as a last resort, the dotted key itself.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from .core import (
    JSON_SUFFIXES,
    SUPPORTED_SUFFIXES,
    atomic_write_text,
    dump_properties,
    flatten_catalog,
    locale_ladder,
    normalize_locale,
    parse_json_catalog,
    parse_properties,
    render_message,
    unflatten_dotted,
)

logger = logging.getLogger("blacksheep.i18n")

__all__ = [
    "CatalogIssue",
    "LocaleCatalog",
    "MessageStore",
    "Translator",
]


@dataclass
class CatalogIssue:
    """A non-fatal problem encountered while loading one catalog file."""

    locale: str
    path: str
    kind: str
    message: str


@dataclass
class LocaleCatalog:
    """All messages available for one locale, merged from its source files."""

    locale: str
    messages: dict[str, str] = field(default_factory=dict)
    sources: dict[str, tuple[int, int]] = field(default_factory=dict)
    issues: list[CatalogIssue] = field(default_factory=list)

    def get(self, key: str) -> str | None:
        value = self.messages.get(key)
        if value is None or value == "":
            return None
        return value


class MessageStore:
    """Loads and resolves message catalogs from a directory.

    Parameters
    ----------
    directory:
        Directory containing one catalog file per locale, e.g.
        ``en.json`` (nested or flat), ``fr.properties`` (line-by-line
        legacy) or ``de.lang``.
    default_locale:
        The ultimate fallback language (the "兜底语种").
    fallback_locales:
        Optional explicit fallback chain. Defaults to
        ``[default_locale]``.
    """

    def __init__(
        self,
        directory: str | Path,
        *,
        default_locale: str = "en",
        fallback_locales: Sequence[str] = (),
    ) -> None:
        self.directory = Path(directory)
        self.default_locale = normalize_locale(default_locale) or "en"
        self.fallback_locales: tuple[str, ...] = tuple(
            normalize_locale(item)
            for item in (fallback_locales or [self.default_locale])
            if normalize_locale(item)
        )
        self._lock = threading.RLock()
        self._catalogs: dict[str, LocaleCatalog] = {}
        self._file_locales: dict[Path, str] = {}
        self._file_signatures: dict[Path, tuple[int, int]] = {}
        self.issues: list[CatalogIssue] = []
        self._refresh(force=True)

    # ------------------------------------------------------------------
    # Loading / hot reload
    # ------------------------------------------------------------------

    @staticmethod
    def _signature(path: Path) -> tuple[int, int]:
        stat_result = path.stat()
        return stat_result.st_mtime_ns, stat_result.st_size

    @staticmethod
    def _read_text(path: Path) -> str:
        raw = path.read_bytes()
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            # Legacy .properties files are often ISO-8859-1 with \uXXXX
            # escapes; latin-1 always decodes and the escapes are handled
            # by the properties parser.
            return raw.decode("latin-1")

    @staticmethod
    def _source_sort_key(path: Path) -> tuple[int, str]:
        # Legacy line formats load first so the current JSON catalog wins
        # when the same key is provided by several files for one locale.
        format_rank = 1 if path.suffix.lower() in (".json",) else 0
        return format_rank, str(path)

    def _refresh(self, *, force: bool = False) -> None:
        """Re-scan the catalog directory and reload changed files.

        Called on every translation lookup. The stat-based signature makes
        an external edit visible on the next call without any restart or
        explicit reload; deleted files are reconciled too.
        """
        with self._lock:
            try:
                entries = list(self.directory.iterdir())
            except FileNotFoundError:
                if self._catalogs or self._file_locales:
                    logger.warning(
                        "i18n catalog directory disappeared: %s", self.directory
                    )
                self._catalogs.clear()
                self._file_locales.clear()
                self._file_signatures.clear()
                self.issues.clear()
                return
            except OSError as exc:
                logger.warning("i18n catalog directory cannot be read: %s", exc)
                return

            current_files: dict[Path, str] = {}
            current_signatures: dict[Path, tuple[int, int]] = {}
            for path in entries:
                if not path.is_file():
                    continue
                if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                    continue
                locale = normalize_locale(path.stem)
                if not locale:
                    continue
                try:
                    current_signatures[path] = self._signature(path)
                except OSError:
                    continue
                current_files[path] = locale

            changed_locales: set[str] = set()
            if force:
                changed_locales.update(current_files.values())
            else:
                for path, locale in current_files.items():
                    if self._file_signatures.get(path) != current_signatures[path]:
                        changed_locales.add(locale)
                for path in self._file_locales:
                    if path not in current_files:
                        changed_locales.add(self._file_locales[path])

            self._file_locales = current_files
            self._file_signatures = current_signatures

            if not changed_locales:
                return

            for locale in changed_locales:
                self._rebuild_locale(locale, current_files)

            active_locales = set(current_files.values())
            for locale in list(self._catalogs):
                if locale not in active_locales:
                    self._catalogs.pop(locale, None)

            # Re-derive the issue list from the current catalogs so that a
            # file repaired after a parse error no longer reports stale issues.
            self.issues = [
                issue for catalog in self._catalogs.values() for issue in catalog.issues
            ]

    def _rebuild_locale(self, locale: str, files: Mapping[Path, str]) -> None:
        catalog = LocaleCatalog(locale=locale)
        locale_files = sorted(
            (path for path, file_locale in files.items() if file_locale == locale),
            key=self._source_sort_key,
        )
        for path in locale_files:
            try:
                text = self._read_text(path)
                suffix = path.suffix.lower()
                if suffix in JSON_SUFFIXES:
                    data = parse_json_catalog(text)
                    messages = flatten_catalog(data)
                else:
                    messages = parse_properties(text)
                catalog.messages.update(messages)
                catalog.sources[str(path)] = self._file_signatures.get(path, (0, 0))
                logger.debug(
                    "loaded %s message(s) for locale %s from %s",
                    len(messages),
                    locale,
                    path,
                )
            except Exception as exc:  # noqa: BLE001 - catalogs must never break pages
                issue = CatalogIssue(
                    locale=locale,
                    path=str(path),
                    kind="parse",
                    message=f"{type(exc).__name__}: {exc}",
                )
                catalog.issues.append(issue)
                logger.warning(
                    "i18n catalog file is broken and was skipped "
                    "(the file is left untouched): %s -> %s",
                    path,
                    issue.message,
                )
        self._catalogs[locale] = catalog

    def reload(self) -> None:
        """Force an immediate rescan of the catalog directory."""
        self._refresh(force=True)

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    @property
    def available_locales(self) -> list[str]:
        """Locales that currently have at least one catalog file."""
        self._refresh()
        return sorted(self._catalogs)

    def catalog_for(self, locale: str) -> LocaleCatalog | None:
        self._refresh()
        return self._catalogs.get(normalize_locale(locale))

    def translate(
        self,
        key: str,
        *,
        locale: str | None = None,
        params: Mapping[str, Any] | None = None,
        escape: bool = True,
        default: str | None = None,
    ) -> str:
        """Translate ``key`` for ``locale`` using the fallback ladder.

        Resolution order is: the requested locale (e.g. ``fr-FR``), its
        language part (``fr``), the configured fallback locales (``en``),
        and finally the dotted key itself. Placeholders in the winning
        message are rendered with ``params``.
        """
        self._refresh()
        requested = (
            normalize_locale(locale or self.default_locale) or self.default_locale
        )
        for candidate in locale_ladder(requested, self.fallback_locales):
            catalog = self._catalogs.get(candidate)
            if catalog is None:
                continue
            template = catalog.get(key)
            if template is not None:
                return render_message(template, params, escape=escape)
        return key if default is None else default

    def translator(self, locale: str | None = None) -> "Translator":
        """Return a :class:`Translator` bound to ``locale``."""
        return Translator(self, locale or self.default_locale)

    # ------------------------------------------------------------------
    # Atomic writing
    # ------------------------------------------------------------------

    def save(
        self,
        locale: str,
        messages: Mapping[str, Any],
        *,
        fmt: str = "json",
        path: str | Path | None = None,
        nested: bool = True,
    ) -> Path:
        """Persist a catalog atomically.

        The write goes to a temporary file in the same directory and is
        atomically renamed over the target, so a crash mid-write can never
        leave a half-written catalog at the final path. The store is
        refreshed afterwards so the new copy is visible immediately.

        Returns the target path.
        """
        normalized = normalize_locale(locale) or self.default_locale
        fmt = fmt.lower()
        if fmt not in {"json", "properties"}:
            raise ValueError(f"unsupported catalog format: {fmt!r}")
        target = (
            Path(path) if path is not None else self.directory / f"{normalized}.{fmt}"
        )

        if fmt == "json":
            payload: Any = unflatten_dotted(messages) if nested else dict(messages)
            content = (
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False)
                + "\n"
            )
        else:
            flat = {
                str(key): ("" if value is None else str(value))
                for key, value in messages.items()
            }
            content = dump_properties(flat)

        atomic_write_text(target, content)
        self._refresh(force=True)
        return target


class Translator:
    """A locale-bound view over a :class:`MessageStore`."""

    def __init__(self, store: MessageStore, locale: str) -> None:
        self.store = store
        self.locale = normalize_locale(locale) or store.default_locale

    def t(self, key: str, **params: Any) -> str:
        """Translate ``key``; keyword arguments fill named placeholders."""
        return self.store.translate(key, locale=self.locale, params=params)

    def translate(
        self,
        key: str,
        params: Mapping[str, Any] | None = None,
        *,
        escape: bool = True,
    ) -> str:
        """Translate ``key`` with an explicit parameter mapping."""
        return self.store.translate(
            key, locale=self.locale, params=params, escape=escape
        )

    def __call__(self, key: str, **params: Any) -> str:
        return self.t(key, **params)

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"Translator(locale={self.locale!r}, directory={self.store.directory!r})"
