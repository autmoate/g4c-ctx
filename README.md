# g4c-ctx

Lokaler Telegram-Kalender mit Gemma 4 E2B IT und optionaler
Spracherkennung über Parakeet. Termine werden dauerhaft in einer lokalen
SQLite-Datei gespeichert.

## Was gespeichert wird

Je Privatnutzer und je Gruppe gibt es einen eigenen Kalender in SQLite. Beim
ersten Zugriff ist er leer. Eine Anfrage bekommt aktuelle und zukünftige
Termine sowie bis zu sechs Gesprächsrunden. Vergangene, abgeschlossene Termine
bleiben gespeichert, werden aber nicht mehr in den Modellkontext gegeben.
Zeitraumabfragen und vollständige Listen liest Python aus dem gesamten
Datenbestand.

`/reset` löscht ausschließlich den Gesprächsverlauf; die Termine bleiben
erhalten. Ein Prozessneustart verliert keine Termine. Frühere Kalenderdateien
und Backups werden weder geladen noch gelöscht. Der Bot verwaltet keine
Telegram-Chatverläufe auf den Telegram-Servern.

Änderungen und Absagen sind nur für Termin-IDs erlaubt, die im übergebenen
Kalenderauszug enthalten waren. Eine ungültige Auswahl wird vollständig und
atomar abgelehnt. Das Feld `antworten` behauptet nie eine ausgeführte Änderung.

## Start

Python ab 3.11 mit den Abhängigkeiten aus `pyproject.toml` und ein lokales
LiteRT-Modell werden benötigt. Die Anwendung liest nur Prozessvariablen.
Das externe systemd-EnvironmentFile bleibt außerhalb des Repositorys.
Die Vorlage steht in `deploy/systemd/g4c-ctx.service.example`.
Pro Bot-Token darf nur ein Polling-Dienst laufen.

```bash
python -m unittest discover -v
python app.py --check
python app.py
```

Der frühere Aufruf `python app.py --calendar-intent` startet denselben Pfad.
`--experiment` ist entfallen. `/help`, `/status` und `/reset` bleiben verfügbar.

Nur erlaubte Nutzer können den Bot ansprechen. Gruppen benötigen zusätzlich
eine freigegebene Gruppen-ID. Erlaubte Mitglieder bearbeiten gemeinsam den
Gruppenkalender. Antworten sind für die ganze Gruppe sichtbar. Text per
Erwähnung oder Antwort, Sprachnachrichten als Antwort auf den Bot.

## Variablen

| Variable | Bedeutung |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot-Token |
| `TELEGRAM_ALLOWED_USER_IDS` | erlaubte numerische Nutzer-IDs, Komma-getrennt |
| `TELEGRAM_ALLOWED_GROUP_IDS` | erlaubte negative Gruppen-IDs, leer = alle Gruppen gesperrt |
| `TELEGRAM_USER_LABELS` | optionale feste Labels: `<id>:Name,<id>:Name` |
| `GEMMA_MODEL_PATH` | Pfad zum lokalen Modell |
| `STATE_DIR` | Basisverzeichnis für SQLite und Parakeet-Cache; Datenbank: `calendar.sqlite3` |
| `TIMEZONE` | lokale Zeitzone, Standard `Europe/Berlin` |
| `CONTEXT_TOKENS` | Kontextbudget, Standard `4096` |
| `OUTPUT_TOKENS` | Antwortlimit, Standard `320` |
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

Fehlt das Token, ist die Nutzerliste leer oder enthält eine ID keinen gültigen
Ganzzahlwert, startet die Anwendung nicht.
