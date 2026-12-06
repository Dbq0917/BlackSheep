"""Tests for the shipped ``examples/i18n_home`` demo and its mixed-format catalogs."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from blacksheep.testing import TestClient

EXAMPLE_APP = Path(__file__).resolve().parents[1] / "examples" / "i18n_home" / "app.py"


def load_example_app():
    spec = importlib.util.spec_from_file_location("i18n_home_example", EXAMPLE_APP)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.app, module.i18n


async def test_example_home_french_uses_partial_json_and_english_fallback():
    app, i18n = load_example_app()
    await app.start()
    client = TestClient(app)

    response = await client.get(
        "/", headers={"accept-language": "fr-FR,fr;q=0.9,en;q=0.8"}
    )
    assert response.status == 200
    body = await response.text()
    assert "Bienvenue chez Acme" in body
    # fr.json omits home.body -> the complete en.json entry is used.
    assert "Our catalog keeps every language in sync" in body
    assert "Bonjour, colleague !" in body
    assert response.get_first_header(b"content-language") == b"fr"

    locale_response = await client.get("/locale")
    data = await locale_response.json()
    assert set(data["available_locales"]) == {"en", "fr", "de", "es"}
    assert data["locale"] == "en"


async def test_example_home_german_reads_line_by_line_properties():
    app, _i18n = load_example_app()
    await app.start()
    client = TestClient(app)

    response = await client.get("/", headers={"accept-language": "de-DE,de;q=0.9"})
    assert response.status == 200
    body = await response.text()
    assert "Willkommen bei Acme" in body
    assert "Unser Katalog hält alle Sprachen synchron" in body
    assert "Hallo, colleague!" in body
    assert response.get_first_header(b"content-language") == b"de"


async def test_example_home_spanish_reads_flat_legacy_json():
    app, _i18n = load_example_app()
    await app.start()
    client = TestClient(app)

    response = await client.get("/", headers={"accept-language": "es"})
    assert response.status == 200
    body = await response.text()
    assert "Bienvenido a Acme" in body
    assert "Nuestro catálogo mantiene sincronizados todos los idiomas" in body


async def test_example_home_escapes_placeholder_values():
    app, _i18n = load_example_app()
    await app.start()
    client = TestClient(app)

    response = await client.get(
        "/",
        query={"name": "<img src=x onerror=alert(1)>"},
        headers={"accept-language": "fr"},
    )
    assert response.status == 200
    body = await response.text()
    assert "&lt;img src=x onerror=alert(1)&gt;" in body
    assert "<img src=x onerror=alert(1)>" not in body
