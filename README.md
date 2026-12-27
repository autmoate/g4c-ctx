# g4c-ctx

Lokaler Telegram-Testkalender mit Gemma 4 E2B IT und optionaler
Spracherkennung über Parakeet. Der Kalender läuft ausschließlich im RAM.
Er ist für Tests mit Beispieldaten gedacht.

## Was gespeichert wird

Die erste Text- oder Sprachnachricht startet je Privatnutzer oder Gruppe einen
Kalender mit vier synthetischen Terminen relativ zum Nachrichtendatum. Vorher
kann `/status` null Termine melden. Eine Anfrage bekommt den Kalenderstand und
bis zu sechs Gesprächsrunden. Die Kontextanzeige enthält die Antwortreserve.
`/reset` setzt diesen Kalender samt Verlauf zurück, in Gruppen für alle Mitglieder.
Ein Prozessneustart verwirft alle Änderungen. Frühere Kalenderdateien werden
weder geladen noch gelöscht. Der Bot verwaltet keine Telegram-Chatverläufe auf
den Telegram-Servern.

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
| `STATE_DIR` | Basisverzeichnis für den Parakeet-Cache |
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
