# g4c-ctx runtime base

Minimaler lokaler Telegram-Chat mit Gemma 4 E2B IT und optionaler lokaler
Spracherkennung über Parakeet. Kein Kalender, keine Timer, kein Duckling, keine
SQLite-Fachlogik.

## Verhalten

Adressierte Text- und Sprachnachrichten laufen durch genau eine native
LiteRT-Konversation. Gemma antwortet frei auf Deutsch; es gibt kein
Ausgabeprotokoll, kein JSON-Schema, kein Tool-Calling und kein Constrained
Decoding. Der Systemprompt steht ausschließlich in `modules/prompts.py`.

Der Gesprächsverlauf bleibt nur im RAM. Private und Gruppenkontexte sind
getrennt. Bei vollem Kontext werden die ältesten vollständigen Gesprächszüge
verworfen; `/reset` setzt nur die betreffende Sitzung zurück. Es gibt keine
Summary und keine Persistenz von Gesprächen.

## Start

```bash
python -m unittest discover -v
python app.py --check
python app.py
```

Der Dienst wird manuell gestartet und nicht aktiviert:

```bash
systemctl start g4c-ctx-chat.service
systemctl status g4c-ctx-chat.service
```

Die Vorlage steht in `deploy/systemd/g4c-ctx-chat.service.example`; sie besitzt
keinen `[Install]`-Abschnitt und `Restart=no`. Parakeet wird lokal und
vorgeladen betrieben.

## Befehle

- `/start`, `/help`: kurze Bedienhilfe
- `/status`: Kontextbudget und Nachrichtenzahl
- `/reset`: neues Gespräch für diese Sitzung

Nur erlaubte Nutzer können den Bot ansprechen. Gruppen benötigen zusätzlich
eine freigegebene Gruppen-ID; leere Gruppenliste sperrt alle Gruppen. In
Gruppen wird der Bot per Erwähnung, Antwort oder Befehl angesprochen.

## Variablen

| Variable | Bedeutung |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot-Token |
| `TELEGRAM_ALLOWED_USER_IDS` | erlaubte numerische Nutzer-IDs, Komma-getrennt |
| `TELEGRAM_ALLOWED_GROUP_IDS` | erlaubte negative Gruppen-IDs, leer = alle Gruppen gesperrt |
| `GEMMA_MODEL_PATH` | Pfad zum lokalen Modell |
| `STATE_DIR` | Basisverzeichnis für den Parakeet-Cache |
| `CONTEXT_TOKENS` | Kontextbudget, Standard `4096` |
| `OUTPUT_TOKENS` | Ausgabelimit, Standard `320` |
| `PARAKEET_ENABLED` | lokale Spracheingabe, Standard `0` |
| `PARAKEET_PRELOAD` | Worker beim Dienststart laden, Standard `1` |
| `PARAKEET_VENV_PYTHON` | Python des separaten Parakeet-venv |
| `PARAKEET_MODEL_PATH` | lokales Parakeet-Modell |
| `PARAKEET_WORKER` | Pfad zu `scripts/parakeet_worker.py` |
| `PARAKEET_CACHE` | Cache unter `STATE_DIR` |
| `PARAKEET_PORT` | lokaler Worker-Port, Standard `8093` |
| `PARAKEET_START_TIMEOUT` | Startzeitlimit, Standard `60` |
| `PARAKEET_TIMEOUT` | Transkriptionslimit, Standard `120` |
| `PARAKEET_MAX_BYTES` | maximale Audiodatei |
| `PARAKEET_MAX_SECONDS` | maximale Audiodauer |
