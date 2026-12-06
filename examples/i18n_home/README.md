# i18n homepage example

A minimal BlackSheep homepage rendered through `blacksheep.i18n`. The
`locales/` directory contains one catalog per language and deliberately mixes
the three supported file generations:

| File | Format | Role |
| --- | --- | --- |
| `en.json` | current nested JSON | complete fallback language (`en`) |
| `fr.json` | current nested JSON, one key missing | French page; the missing `home.body` falls back to English |
| `de.properties` | previous line-by-line `key=value` files | German, dotted keys |
| `es.json` | oldest flat JSON with dotted literal keys | Spanish |

## Run

From the repository root, with the project dependencies installed
(`pip install -r requirements.txt` and `pip install -e .` or `PYTHONPATH=.`):

```bash
python examples/i18n_home/app.py
```

Then:

```bash
# French colleague: French title/nav, English body for the missing entry
curl -H 'Accept-Language: fr-FR,fr;q=0.9' http://127.0.0.1:8000/

# Line-by-line legacy catalog
curl -H 'Accept-Language: de-DE' http://127.0.0.1:8000/

# Flat legacy JSON
curl -H 'Accept-Language: es' http://127.0.0.1:8000/

# Explicit override and HTML-escaped placeholder value
curl 'http://127.0.0.1:8000/?lang=en&name=<script>alert(1)</script>'

# Resolved locale and discovered catalogs
curl http://127.0.0.1:8000/locale
```

The middleware resolves the language from `?lang=...`, the `lang` cookie, or
`Accept-Language` (in that order). Missing keys walk
`fr-FR -> fr -> en -> the dotted key itself`; broken catalog files are skipped
and left on disk, so the page always returns. Catalog files are re-checked on
every lookup, so editing a file changes the next response without a restart.
