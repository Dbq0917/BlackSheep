"""Runnable localized homepage example for ``blacksheep.i18n``.

The ``locales/`` directory mixes the three supported catalog generations:

* ``en.json``  -- current nested JSON, the complete fallback language;
* ``fr.json``  -- current nested JSON with one entry missing (the body),
                  so the French page transparently falls back to English
                  for that single key;
* ``de.properties`` -- the previous generation of line-by-line files;
* ``es.json``  -- the even older flat JSON with dotted literal keys.

Run with the project dependencies installed::

    python examples/i18n_home/app.py

Then try:

    curl -H 'Accept-Language: fr-FR,fr;q=0.9' http://127.0.0.1:8000/
    curl 'http://127.0.0.1:8000/?lang=de&name=<script>x</script>'
"""

from __future__ import annotations

from pathlib import Path

from blacksheep import Application, html, json
from blacksheep.i18n import I18n

LOCALES_DIR = Path(__file__).resolve().parent / "locales"

i18n = I18n(LOCALES_DIR, default_locale="en")

app = Application(show_error_details=True)
app.middlewares.append(i18n.middleware())


def render_home(request, name: str) -> str:
    return (
        "<!doctype html>"
        '<html lang="' + request.locale + '">'
        "<head><meta charset='utf-8'>"
        "<title>" + request.t("home.title") + "</title></head>"
        "<body>"
        "<header><nav>"
        f"<a href=\"/\">{request.t('nav.home')}</a>"
        f"<a href=\"/about\">{request.t('nav.about')}</a>"
        "</nav></header>"
        "<main>"
        f"<h1>{request.t('home.title')}</h1>"
        f"<p class=\"body\">{request.t('home.body')}</p>"
        f"<p class=\"greeting\">{request.t('home.greeting', name=name)}</p>"
        "</main>"
        f"<footer>{request.t('footer.rights')}</footer>"
        "</body></html>"
    )


@app.router.route("/")
async def home(request):
    name = (request.query.get("name") or ["colleague"])[0]
    return html(render_home(request, name))


@app.router.route("/locale")
async def locale_info(request):
    return json(
        {
            "locale": request.locale,
            "available_locales": i18n.store.available_locales,
        }
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
