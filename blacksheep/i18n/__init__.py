"""
BlackSheep i18n: resilient, file-backed message catalogs.

Quick start::

    from pathlib import Path
    from blacksheep import Application
    from blacksheep.i18n import I18n

    i18n = I18n(Path(__file__).parent / "locales", default_locale="en")
    app = Application()
    app.middlewares.append(i18n.middleware())

    @app.route("/")
    async def home(request):
        return html(
            f"<h1>{request.t('home.title')}</h1>"
            f"<p>{request.t('home.body', name='Ada')}</p>"
        )

Catalog files live in one directory, one file per locale:

* ``en.json`` / ``fr.json`` -- current nested JSON, or older flat JSON with
  dotted keys (``{"home.title": "Home"}``);
* ``fr.properties`` / ``de.lang`` -- the previous generation of line-by-line
  ``key=value`` files (``home.title=Home``).

Resolution for a key follows the locale ladder (``fr-FR`` -> ``fr`` ->
``en``) and then returns the dotted key itself. Broken catalog files are
skipped and left on disk; placeholder values are HTML-escaped and missing
values become empty slots. Catalog files are re-checked on every lookup, so
edits take effect on the next request without a restart.
"""

from __future__ import annotations

from .catalog import CatalogIssue, LocaleCatalog, MessageStore, Translator
from .core import (
    SafeHTML,
    atomic_write_text,
    dump_properties,
    escape_html,
    escape_value,
    flatten_catalog,
    match_locale,
    normalize_locale,
    parse_accept_language,
    parse_json_catalog,
    parse_properties,
    render_message,
)
from .middleware import (
    I18nMiddleware,
    get_locale,
    get_translator,
    resolve_request_locale,
)

__all__ = [
    "I18n",
    "I18nMiddleware",
    "MessageStore",
    "Translator",
    "LocaleCatalog",
    "CatalogIssue",
    "SafeHTML",
    "escape_html",
    "escape_value",
    "render_message",
    "parse_properties",
    "dump_properties",
    "parse_json_catalog",
    "flatten_catalog",
    "normalize_locale",
    "parse_accept_language",
    "match_locale",
    "atomic_write_text",
    "get_translator",
    "get_locale",
    "resolve_request_locale",
]


class I18n:
    """Convenience facade combining a :class:`MessageStore` and middleware."""

    def __init__(
        self,
        directory: str | None = None,
        *,
        store: MessageStore | None = None,
        default_locale: str = "en",
        fallback_locales: tuple[str, ...] | list[str] = (),
    ) -> None:
        if store is None:
            if directory is None:
                raise TypeError(
                    "I18n requires a catalog directory (or an explicit MessageStore)"
                )
            store = MessageStore(
                directory,
                default_locale=default_locale,
                fallback_locales=fallback_locales,
            )
        self.store = store
        self.default_locale = store.default_locale

    def translator(self, locale: str | None = None) -> Translator:
        """Return a translator bound to ``locale`` (default: fallback locale)."""
        return self.store.translator(locale or self.default_locale)

    def t(
        self,
        key: str,
        locale: str | None = None,
        **params: object,
    ) -> str:
        """Translate ``key`` directly using the facade default locale."""
        return self.store.translate(
            key,
            locale=locale or self.default_locale,
            params=params,
        )

    def middleware(
        self,
        *,
        query_param: str = "lang",
        cookie_name: str = "lang",
        use_accept_language: bool = True,
        set_content_language: bool = True,
        resolver=None,
    ) -> I18nMiddleware:
        """Create the BlackSheep middleware for this catalog."""
        return I18nMiddleware(
            self,
            query_param=query_param,
            cookie_name=cookie_name,
            use_accept_language=use_accept_language,
            set_content_language=set_content_language,
            resolver=resolver,
        )

    def resolve_locale(self, request) -> str:
        """Resolve the locale for a request using default middleware rules."""
        return self.middleware().resolve_locale(request)
