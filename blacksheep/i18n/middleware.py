"""
BlackSheep middleware that selects the request language and exposes a
locale-bound translator on the request.

Locale resolution order:

1. explicit ``?lang=...`` / ``?locale=...`` query parameter;
2. ``lang`` cookie;
3. the ``Accept-Language`` request header (q-values and region fallback);
4. the store default locale.

The middleware never raises for catalog problems: broken or missing files
are handled by :class:`~blacksheep.i18n.catalog.MessageStore` and the page
is still rendered.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from blacksheep.messages import Request, Response

from .catalog import MessageStore, Translator
from .core import match_locale, normalize_locale, parse_accept_language

logger = logging.getLogger("blacksheep.i18n")

__all__ = ["I18nMiddleware", "get_translator", "get_locale", "resolve_request_locale"]

LocaleResolver = Callable[[Request, MessageStore], str]


def get_translator(request: Request) -> Translator | None:
    """Return the translator attached to ``request`` by the i18n middleware."""
    translator = getattr(request, "translator", None)
    if translator is not None:
        return translator
    return request.scope.get("i18n_translator")


def get_locale(request: Request) -> str | None:
    """Return the locale selected for ``request`` by the i18n middleware."""
    locale = getattr(request, "locale", None)
    if locale:
        return locale
    return request.scope.get("i18n_locale")


def resolve_request_locale(
    request: Request,
    store: MessageStore,
    *,
    query_param: str = "lang",
    cookie_name: str = "lang",
    use_accept_language: bool = True,
) -> str:
    """Resolve the best locale for a request against the catalog store."""
    available = store.available_locales
    default = store.default_locale

    if query_param:
        values = request.query.get(query_param) or request.query.get("locale")
        if values:
            requested = normalize_locale(values[0])
            if requested:
                matched = match_locale([requested], available)
                return matched or requested

    if cookie_name:
        cookie_value = request.cookies.get(cookie_name)
        if cookie_value:
            requested = normalize_locale(cookie_value)
            if requested:
                matched = match_locale([requested], available)
                return matched or requested

    if use_accept_language:
        header_value = request.get_first_header(b"accept-language")
        if header_value:
            header_text = header_value.decode("latin-1", errors="ignore")
            tags = [tag for tag, _quality in parse_accept_language(header_text)]
            matched = match_locale(tags, available)
            if matched:
                return matched

    return default


class I18nMiddleware:
    """Attach ``request.locale`` and ``request.translator`` (``request.t``)."""

    def __init__(
        self,
        i18n: Any,
        *,
        query_param: str = "lang",
        cookie_name: str = "lang",
        use_accept_language: bool = True,
        set_content_language: bool = True,
        resolver: LocaleResolver | None = None,
    ) -> None:
        # Accept either an I18n facade or a raw MessageStore.
        self.i18n = i18n
        self.store: MessageStore = getattr(i18n, "store", i18n)
        self.query_param = query_param
        self.cookie_name = cookie_name
        self.use_accept_language = use_accept_language
        self.set_content_language = set_content_language
        self.resolver = resolver

    def resolve_locale(self, request: Request) -> str:
        if self.resolver is not None:
            return normalize_locale(self.resolver(request, self.store))
        return resolve_request_locale(
            request,
            self.store,
            query_param=self.query_param,
            cookie_name=self.cookie_name,
            use_accept_language=self.use_accept_language,
        )

    async def __call__(self, request: Request, handler: Callable[..., Any]) -> Response:
        locale = self.resolve_locale(request)
        translator = self.store.translator(locale)

        request.locale = locale
        request.translator = translator
        request.t = translator.t
        request.scope["i18n_locale"] = locale
        request.scope["i18n_translator"] = translator

        response = await handler(request)

        if self.set_content_language and isinstance(response, Response):
            try:
                response.add_header(
                    b"content-language", locale.encode("ascii", errors="ignore")
                )
            except Exception:  # noqa: BLE001 - header setting must not break pages
                logger.debug("could not set Content-Language header", exc_info=True)
        return response
