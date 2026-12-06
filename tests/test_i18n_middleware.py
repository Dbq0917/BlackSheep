"""End-to-end tests for the BlackSheep i18n middleware and homepage rendering.

These tests build a real BlackSheep application and drive it through the
in-process TestClient, covering the original incident reports:

* a French colleague opening the homepage gets French title/body;
* one missing entry falls back per key instead of blanking the block;
* removing the fallback catalog never makes the interface error;
* a broken catalog stays on disk and the page still opens;
* placeholder values are substituted and HTML-escaped;
* editing a catalog file changes the next response without restart.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from blacksheep import Application
from blacksheep.i18n import I18n, I18nMiddleware, MessageStore
from blacksheep.server.responses import html
from blacksheep.server.responses import json as json_response
from blacksheep.server.responses import text
from blacksheep.testing import TestClient

EN_MESSAGES = {
    "home": {
        "title": "Welcome to Acme",
        "body": "English body from the fallback catalog.",
        "greeting": "Hello, {name}!",
    },
    "nav": {"home": "Home"},
}

FR_MESSAGES = {
    "home": {
        "title": "Bienvenue chez Acme",
        # home.body is absent on purpose.
        "greeting": "Bonjour, {name} !",
    },
    "nav": {"home": "Accueil"},
}


def bump_mtime(path: Path, seconds: float = 2.0) -> None:
    future = time.time() + seconds
    os.utime(path, (future, future))


def build_locale_dir(tmp_path: Path) -> Path:
    locale_dir = tmp_path / "locales"
    locale_dir.mkdir()
    (locale_dir / "en.json").write_text(
        json.dumps(EN_MESSAGES, ensure_ascii=False), encoding="utf-8"
    )
    (locale_dir / "fr.json").write_text(
        json.dumps(FR_MESSAGES, ensure_ascii=False), encoding="utf-8"
    )
    return locale_dir


def build_app(locale_dir: Path, *, use_facade: bool = True):
    i18n = I18n(locale_dir, default_locale="en") if use_facade else None
    store = i18n.store if i18n is not None else MessageStore(locale_dir)

    app = Application(show_error_details=True)
    app.middlewares.append(
        i18n.middleware() if i18n is not None else I18nMiddleware(store)
    )

    @app.router.route("/")
    async def home(request):
        name = (request.query.get("name") or ["colleague"])[0]
        page = (
            "<!doctype html><html><body>"
            f"<h1>{request.t('home.title')}</h1>"
            f"<p class='body'>{request.t('home.body')}</p>"
            f"<p class='greeting'>{request.t('home.greeting', name=name)}</p>"
            f"<nav>{request.t('nav.home')}</nav>"
            "</body></html>"
        )
        return html(page)

    @app.router.route("/greeting")
    async def greeting_without_params(request):
        # No parameters are passed: the missing placeholder becomes an empty slot.
        return text(request.t("home.greeting"))

    @app.router.route("/i18n")
    async def translate_key(request):
        key = (request.query.get("key") or [""])[0]
        return text(request.t(key))

    @app.router.route("/locale")
    async def locale_info(request):
        return json_response({"locale": request.locale})

    return app, i18n or I18n(store=store)


async def make_client(tmp_path: Path):
    locale_dir = build_locale_dir(tmp_path)
    app, i18n = build_app(locale_dir)
    await app.start()
    return TestClient(app), app, i18n, locale_dir


async def test_french_colleague_sees_french_title_and_fallback_body(tmp_path):
    client, _app, _i18n, _dir = await make_client(tmp_path)
    response = await client.get(
        "/", headers={"accept-language": "fr-FR,fr;q=0.9,en;q=0.8"}
    )
    assert response.status == 200
    body = await response.text()
    assert "Bienvenue chez Acme" in body
    assert "Accueil" in body
    # The missing French body entry is served from the English fallback.
    assert "English body from the fallback catalog." in body
    # The response advertises the selected language.
    assert response.get_first_header(b"content-language") == b"fr"


async def test_query_lang_overrides_accept_language(tmp_path):
    client, _app, _i18n, _dir = await make_client(tmp_path)
    response = await client.get(
        "/", query={"lang": "en"}, headers={"accept-language": "fr-FR,fr;q=0.9"}
    )
    body = await response.text()
    assert "Welcome to Acme" in body
    assert "Bienvenue chez Acme" not in body
    assert response.get_first_header(b"content-language") == b"en"


async def test_cookie_locale_is_used_when_present(tmp_path):
    client, _app, _i18n, _dir = await make_client(tmp_path)
    response = await client.get("/", cookies={"lang": "fr"})
    assert response.status == 200
    assert "Bienvenue chez Acme" in await response.text()


async def test_unknown_accept_language_falls_back_to_default(tmp_path):
    client, _app, _i18n, _dir = await make_client(tmp_path)
    response = await client.get("/", headers={"accept-language": "ja-JP,ja;q=0.9"})
    body = await response.text()
    assert "Welcome to Acme" in body
    assert response.get_first_header(b"content-language") == b"en"


async def test_missing_fallback_file_shows_key_and_api_keeps_working(tmp_path):
    client, _app, i18n, locale_dir = await make_client(tmp_path)
    (locale_dir / "en.json").unlink()

    key_response = await client.get(
        "/i18n", query={"key": "home.body"}, headers={"accept-language": "fr"}
    )
    assert key_response.status == 200
    assert await key_response.text() == "home.body"

    home_response = await client.get("/", headers={"accept-language": "fr-FR,fr;q=0.9"})
    assert home_response.status == 200
    body = await home_response.text()
    # French entries still render...
    assert "Bienvenue chez Acme" in body
    # ...and the vanished fallback key is exposed as the dotted key name,
    # never a blank block or a 500.
    assert "home.body" in body
    assert i18n.store.available_locales == ["fr"]


async def test_removing_every_catalog_still_returns_keys_with_200(tmp_path):
    client, _app, _i18n, locale_dir = await make_client(tmp_path)
    for catalog_file in list(locale_dir.iterdir()):
        catalog_file.unlink()

    key_response = await client.get("/i18n", query={"key": "anything.here"})
    assert key_response.status == 200
    assert await key_response.text() == "anything.here"

    home_response = await client.get("/")
    assert home_response.status == 200
    home_body = await home_response.text()
    assert "home.title" in home_body
    assert "home.body" in home_body


async def test_broken_french_file_remains_and_page_opens(tmp_path):
    client, _app, i18n, locale_dir = await make_client(tmp_path)
    broken = locale_dir / "fr.json"
    broken_content = '{"home": {"title": "Cassé", "greeting": "x"'
    broken.write_text(broken_content, encoding="utf-8")
    bump_mtime(broken)

    response = await client.get("/", headers={"accept-language": "fr-FR,fr;q=0.9"})
    assert response.status == 200
    body = await response.text()
    # The broken French catalog is skipped; English fallback serves the page.
    assert "Welcome to Acme" in body
    assert "English body from the fallback catalog." in body
    # The broken file is left on disk unchanged and the issue is recorded.
    assert broken.read_text(encoding="utf-8") == broken_content
    assert any(issue.locale == "fr" for issue in i18n.store.issues)


async def test_placeholder_value_is_substituted_and_escaped(tmp_path):
    client, _app, _i18n, _dir = await make_client(tmp_path)
    malicious_name = "<script>alert(1)</script>"
    response = await client.get(
        "/", query={"name": malicious_name}, headers={"accept-language": "fr"}
    )
    assert response.status == 200
    body = await response.text()
    assert "Bonjour, " in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in body


async def test_missing_placeholder_value_becomes_empty_slot(tmp_path):
    client, _app, _i18n, _dir = await make_client(tmp_path)
    response = await client.get("/greeting", headers={"accept-language": "fr"})
    assert response.status == 200
    assert await response.text() == "Bonjour,  !"


async def test_catalog_edit_is_visible_on_next_request(tmp_path):
    client, _app, _i18n, locale_dir = await make_client(tmp_path)
    fr_path = locale_dir / "fr.json"

    first = await client.get("/", headers={"accept-language": "fr"})
    assert "Bienvenue chez Acme" in await first.text()

    fr_path.write_text(
        json.dumps(
            {
                "home": {
                    "title": "Nouveau titre français",
                    "greeting": "Bonjour, {name} !",
                },
                "nav": {"home": "Nouvel accueil"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    bump_mtime(fr_path)

    second = await client.get("/", headers={"accept-language": "fr"})
    body = await second.text()
    assert "Nouveau titre français" in body
    assert "Nouvel accueil" in body
    assert "Bienvenue chez Acme" not in body


async def test_locale_endpoint_reports_resolved_locale(tmp_path):
    client, _app, _i18n, _dir = await make_client(tmp_path)
    response = await client.get(
        "/locale", headers={"accept-language": "fr-FR,fr;q=0.9"}
    )
    assert response.status == 200
    assert (await response.json()) == {"locale": "fr"}


async def test_middleware_accepts_raw_message_store(tmp_path):
    locale_dir = build_locale_dir(tmp_path)
    app, i18n = build_app(locale_dir, use_facade=False)
    await app.start()
    client = TestClient(app)
    response = await client.get("/locale", headers={"accept-language": "fr-FR"})
    assert (await response.json())["locale"] == "fr"
    assert isinstance(i18n, I18n)
