"""Unit and catalog-store tests for blacksheep.i18n.

Each test names the production incident it covers (French colleague seeing
English, missing entry blanking a block, removed fallback file crashing the
API, unreadable legacy files, dotted keys leaking, half-written files,
unreplaced/unescaped placeholders, stale caches across restarts).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from blacksheep.i18n import (
    I18n,
    MessageStore,
    SafeHTML,
    render_message,
)
from blacksheep.i18n.core import (
    locale_ladder,
    match_locale,
    parse_accept_language,
    parse_properties,
)


def write_file(directory: Path, name: str, content: str) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def bump_mtime(path: Path, seconds: float = 2.0) -> None:
    future = time.time() + seconds
    os.utime(path, (future, future))


EN_JSON = json.dumps(
    {
        "home": {
            "title": "Welcome",
            "body": "English body",
            "greeting": "Hello, {name}!",
        }
    },
    ensure_ascii=False,
)

FR_JSON = json.dumps(
    {
        "home": {
            "title": "Bienvenue",
            # NOTE: home.body intentionally missing -> must fall back to en.
            "greeting": "Bonjour, {name} !",
        }
    },
    ensure_ascii=False,
)


class TestPlaceholderRendering:
    def test_named_placeholder_is_replaced_with_passed_value(self):
        assert render_message("Hello, {name}!", {"name": "Ada"}) == "Hello, Ada!"

    def test_double_braces_and_spaces_are_supported(self):
        assert render_message("Hi {{ name }}!", {"name": "Ada"}) == "Hi Ada!"
        assert render_message("{name}", {"name": "x"}) == "x"

    def test_percent_named_placeholder_is_supported(self):
        assert render_message("Hello %(name)s!", {"name": "Ada"}) == "Hello Ada!"

    def test_value_is_html_escaped(self):
        rendered = render_message("Hi {name}", {"name": "<script>alert(1)</script>"})
        assert rendered == "Hi &lt;script&gt;alert(1)&lt;/script&gt;"
        assert "<script>" not in rendered

    def test_ampersand_and_quotes_are_escaped(self):
        rendered = render_message("{value}", {"value": "A&B \"C\" 'D'"})
        assert rendered == "A&amp;B &quot;C&quot; &#x27;D&#x27;"

    def test_missing_value_leaves_empty_slot(self):
        assert render_message("Hi {name} and {other}", {"name": "Ada"}) == (
            "Hi Ada and "
        )
        assert render_message("Hi {name}", {}) == "Hi "

    def test_none_value_leaves_empty_slot(self):
        assert render_message("{name}", {"name": None}) == ""

    def test_safe_html_value_is_not_escaped(self):
        assert render_message("<b>{name}</b>", {"name": SafeHTML("ok")}) == (
            "<b>ok</b>"
        )

    def test_escaping_can_be_disabled_for_plain_text(self):
        assert render_message("Hi {name}", {"name": "<a>"}, escape=False) == "Hi <a>"


class TestLegacyFormats:
    def test_line_by_line_properties_with_equals_and_colon(self):
        text = (
            "# a comment\n"
            "! another comment\n"
            "\n"
            "home.title=Bonjour\n"
            "home.body: Corps du message\n"
            "home.greeting=Bonjour, {name} !\n"
            "url=https://example.com/?a=1&b=2\n"
        )
        messages = parse_properties(text)
        assert messages["home.title"] == "Bonjour"
        assert messages["home.body"] == "Corps du message"
        assert messages["home.greeting"] == "Bonjour, {name} !"
        # The first separator only is split, so '=' inside the value is kept.
        assert messages["url"] == "https://example.com/?a=1&b=2"

    def test_properties_unicode_and_backslash_escapes(self):
        messages = parse_properties(
            r"title=Bienvenue \u00e0 Paris" + "\n" + r"path=C:\\tmp\\new"
        )
        assert messages["title"] == "Bienvenue à Paris"
        assert messages["path"] == r"C:\tmp\new"

    def test_flat_older_json_with_dotted_keys(self, tmp_path: Path):
        write_file(
            tmp_path,
            "es.json",
            json.dumps(
                {
                    "home.title": "Bienvenido",
                    "home.body": "Cuerpo",
                    "plain": "Llano",
                },
                ensure_ascii=False,
            ),
        )
        store = MessageStore(tmp_path, default_locale="en")
        assert store.translate("home.title", locale="es") == "Bienvenido"
        assert store.translate("home.body", locale="es") == "Cuerpo"
        assert store.translate("plain", locale="es") == "Llano"

    def test_line_by_line_legacy_file_is_read_by_store(self, tmp_path: Path):
        write_file(
            tmp_path,
            "fr.properties",
            "home.title=Bonjour le monde\n"
            "home.body=Texte legacy\n"
            "home.greeting=Salut, {name}!\n",
        )
        store = MessageStore(tmp_path)
        assert store.translate("home.title", locale="fr") == "Bonjour le monde"
        assert (
            store.translate("home.greeting", locale="fr", params={"name": "Ana"})
            == "Salut, Ana!"
        )


class TestFallbackChain:
    def test_page_renders_current_language(self, tmp_path: Path):
        write_file(tmp_path, "en.json", EN_JSON)
        write_file(tmp_path, "fr.json", FR_JSON)
        store = MessageStore(tmp_path, default_locale="en")
        assert store.translate("home.title", locale="fr") == "Bienvenue"
        assert store.translate("home.title", locale="en") == "Welcome"

    def test_missing_key_falls_back_one_layer_at_a_time(self, tmp_path: Path):
        # fr-FR has only the most specific key; fr adds one; en is the base.
        write_file(tmp_path, "fr-FR.json", json.dumps({"a": "from-fr-FR"}))
        write_file(tmp_path, "fr.json", json.dumps({"b": "from-fr"}))
        write_file(tmp_path, "en.json", json.dumps({"c": "from-en"}))
        store = MessageStore(tmp_path, default_locale="en")
        assert store.translate("a", locale="fr-FR") == "from-fr-FR"
        assert store.translate("b", locale="fr-FR") == "from-fr"
        assert store.translate("c", locale="fr-FR") == "from-en"
        # A key absent everywhere is surfaced as the dotted key name.
        assert store.translate("home.missing.key", locale="fr-FR") == "home.missing.key"

    def test_missing_entry_does_not_blank_sibling_block(self, tmp_path: Path):
        # The French catalog has the title but not the body: the body must
        # come from the fallback catalog instead of rendering an empty block.
        write_file(tmp_path, "en.json", EN_JSON)
        write_file(tmp_path, "fr.json", FR_JSON)
        store = MessageStore(tmp_path)
        title = store.translate("home.title", locale="fr")
        body = store.translate("home.body", locale="fr")
        assert title == "Bienvenue"
        assert body == "English body"

    def test_removed_fallback_file_does_not_raise_and_shows_key(self, tmp_path: Path):
        en_path = write_file(tmp_path, "en.json", EN_JSON)
        write_file(tmp_path, "fr.json", FR_JSON)
        store = MessageStore(tmp_path, default_locale="en")
        assert store.translate("home.body", locale="fr") == "English body"

        # The fallback language catalog is withdrawn (deleted).
        en_path.unlink()

        # French entries still render...
        assert store.translate("home.title", locale="fr") == "Bienvenue"
        # ...and a key that only existed in the removed fallback is shown
        # as the key name instead of crashing the interface.
        assert store.translate("home.body", locale="fr") == "home.body"
        assert store.translate("anything.at.all", locale="fr") == "anything.at.all"

    def test_empty_catalog_directory_returns_keys(self, tmp_path: Path):
        store = MessageStore(tmp_path)
        assert store.translate("home.title", locale="fr") == "home.title"
        assert store.translator("fr").t("home.title") == "home.title"

    def test_missing_catalog_directory_returns_keys(self, tmp_path: Path):
        missing = tmp_path / "does-not-exist"
        store = MessageStore(missing)
        assert store.available_locales == []
        assert store.translate("home.title", locale="fr-FR") == "home.title"
        i18n = I18n(missing)
        assert i18n.translator("fr-FR").t("any.key") == "any.key"

    def test_locale_ladder_and_header_matching(self):
        assert locale_ladder("fr-FR", ["en"]) == ["fr-FR", "fr", "en"]
        header = "fr-FR,fr;q=0.9,en;q=0.8"
        tags = [tag for tag, _ in parse_accept_language(header)]
        assert tags == ["fr-FR", "fr", "en"]
        assert match_locale(tags, ["en", "fr"]) == "fr"
        assert match_locale(["fr-FR"], ["en", "fr-FR"]) == "fr-FR"
        assert match_locale(["ja-JP"], ["en", "fr"]) is None


class TestBrokenFiles:
    def test_broken_catalog_is_kept_and_page_keeps_working(self, tmp_path: Path):
        en_path = write_file(tmp_path, "en.json", EN_JSON)
        fr_path = write_file(
            tmp_path,
            "fr.json",
            '{"home": {"title": "Cassé", "greeting": "x"',  # truncated JSON
        )
        original_broken_bytes = fr_path.read_bytes()
        store = MessageStore(tmp_path)

        # The broken file stays exactly where it was, untouched.
        assert fr_path.read_bytes() == original_broken_bytes
        assert store.issues and store.issues[0].locale == "fr"

        # The broken French catalog is skipped; the fallback serves English
        # and no exception escapes the translation call.
        assert store.translate("home.title", locale="fr") == "Welcome"
        assert store.translate("home.body", locale="fr") == "English body"
        assert en_path.exists()

    def test_half_written_file_after_power_loss_is_tolerated(self, tmp_path: Path):
        fr_path = write_file(tmp_path, "fr.json", FR_JSON)
        write_file(tmp_path, "en.json", EN_JSON)
        store = MessageStore(tmp_path)
        assert store.translate("home.title", locale="fr") == "Bienvenue"

        # Simulate a crash mid-write: the file is now a truncated prefix.
        fr_path.write_text('{"home": {"title": "Bie', encoding="utf-8")
        bump_mtime(fr_path)

        assert fr_path.exists()
        assert store.translate("home.title", locale="fr") == "Welcome"
        assert any(issue.path == str(fr_path) for issue in store.issues)

    def test_invalid_json_root_is_recorded(self, tmp_path: Path):
        write_file(tmp_path, "de.json", "[1, 2, 3]")
        store = MessageStore(tmp_path)
        assert store.issues
        assert store.translate("x", locale="de") == "x"

    def test_repaired_file_clears_stale_issues(self, tmp_path: Path):
        fr_path = write_file(tmp_path, "fr.json", '{"home": {"title": "Cassé",')
        write_file(tmp_path, "en.json", EN_JSON)
        store = MessageStore(tmp_path)
        assert any(issue.locale == "fr" for issue in store.issues)

        # The file is repaired (for example by re-saving a complete copy).
        fr_path.write_text(FR_JSON, encoding="utf-8")
        bump_mtime(fr_path)

        assert store.translate("home.title", locale="fr") == "Bienvenue"
        assert not [issue for issue in store.issues if issue.locale == "fr"]


class TestAtomicWriteAndReload:
    def test_save_json_is_atomic_and_round_trips(self, tmp_path: Path):
        store = MessageStore(tmp_path)
        target = store.save("fr", {"home.title": "Nouveau titre", "home.body": "Corps"})
        assert target == tmp_path / "fr.json"
        data = json.loads(target.read_text(encoding="utf-8"))
        assert data["home"]["title"] == "Nouveau titre"
        assert data["home"]["body"] == "Corps"
        # No temporary files are left behind.
        assert list(tmp_path.glob("*.tmp")) == []
        assert list(tmp_path.glob(".*.tmp")) == []
        # The same store sees the new copy immediately.
        assert store.translate("home.title", locale="fr") == "Nouveau titre"

    def test_save_properties_format(self, tmp_path: Path):
        store = MessageStore(tmp_path)
        target = store.save("fr", {"home.title": "Titre"}, fmt="properties")
        assert target == tmp_path / "fr.properties"
        assert (
            parse_properties(target.read_text(encoding="utf-8"))["home.title"]
            == "Titre"
        )

    def test_failed_replace_keeps_previous_file_and_cleans_temp(
        self, tmp_path: Path, monkeypatch
    ):
        store = MessageStore(tmp_path)
        target = write_file(tmp_path, "en.json", EN_JSON)

        import blacksheep.i18n.core as core_module

        def failing_replace(src, dst):
            raise OSError("simulated power loss during rename")

        monkeypatch.setattr(core_module.os, "replace", failing_replace)
        with pytest.raises(OSError):
            store.save("en", {"home.title": "Should not land"})

        # The previous complete file is intact...
        assert (
            json.loads(target.read_text(encoding="utf-8"))["home"]["title"] == "Welcome"
        )
        # ...and no temp file lingers.
        assert list(tmp_path.glob(".*.tmp")) == []

    def test_editing_file_takes_effect_on_next_call(self, tmp_path: Path):
        en_path = write_file(
            tmp_path, "en.json", json.dumps({"home": {"title": "Old"}})
        )
        store = MessageStore(tmp_path)
        assert store.translate("home.title", locale="en") == "Old"

        en_path.write_text(
            json.dumps({"home": {"title": "New copy"}}), encoding="utf-8"
        )
        bump_mtime(en_path)

        # Same process, same store instance: the next lookup sees the edit.
        assert store.translate("home.title", locale="en") == "New copy"

    def test_restart_and_second_machine_see_same_copy(self, tmp_path: Path):
        en_path = write_file(tmp_path, "en.json", json.dumps({"home": {"title": "V1"}}))
        first = MessageStore(tmp_path)
        assert first.translate("home.title", locale="en") == "V1"

        # Another machine/instance edits the shared catalog file.
        en_path.write_text(
            json.dumps({"home": {"title": "V2 shared"}}), encoding="utf-8"
        )
        bump_mtime(en_path)

        # A freshly started process (new store) reads the same persisted file.
        restarted = MessageStore(tmp_path)
        assert restarted.translate("home.title", locale="en") == "V2 shared"
        # The long-running instance also picks up the change on its next call.
        assert first.translate("home.title", locale="en") == "V2 shared"


class TestI18nFacade:
    def test_facade_translator_and_t(self, tmp_path: Path):
        write_file(tmp_path, "en.json", EN_JSON)
        i18n = I18n(tmp_path, default_locale="en")
        assert i18n.t("home.title") == "Welcome"
        translator = i18n.translator("en")
        assert translator.t("home.greeting", name="Grace") == "Hello, Grace!"
        assert isinstance(i18n.middleware(), type(i18n.middleware()))

    def test_facade_requires_directory_or_store(self):
        with pytest.raises(TypeError):
            I18n()
