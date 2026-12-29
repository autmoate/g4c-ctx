# g4c-ctx Timer

Lokaler Telegram-Timer mit Gemma 4 E2B IT und optionaler lokaler
Spracherkennung über Parakeet. Gespeichert werden ausschließlich einmalige
Timer in einer lokalen SQLite-Datei.

## Verhalten

Jede an den Bot adressierte Text- oder Sprachnachricht erzeugt zunächst einen
Timerentwurf. Der vollständige Nachrichtentext beziehungsweise das
Parakeet-Transkript bleibt der Timerinhalt. Gemma liefert höchstens einen
optionalen Zeitvorschlag; ungültige, fehlende oder abgeschnittene Antworten
führen zu einer offenen Zeitauswahl. Es gibt keinen allgemeinen Chat und keine
Intent-Klassifikation.

Ein Entwurf wird erst nach einer ausdrücklichen Bestätigung gespeichert.
Schnellwahl, manuelle Zeit `TT.MM.JJJJ HH:MM`, Änderung und bestätigtes Löschen
laufen über Telegram-Buttons. Gespeicherte Timer bleiben bei `/reset` erhalten;
`/reset` verwirft nur offene Entwürfe.

Fällige Timer versendet ein Scheduler im Bot-Prozess ohne Modellaufruf. Die
Zustellung ist at-least-once: Ein Absturz zwischen erfolgreichem Telegram-Versand
und dem Speichern des Versandstatus kann zu einer Wiederholung führen. Überfällige
Timer werden nach einem Neustart nachgeholt; gelöschte oder verschobene Timer
werden vor dem Versand erneut geprüft.

## Start

Python ab 3.11 mit den Abhängigkeiten aus `pyproject.toml`, ein lokales
LiteRT-Modell und für Spracheingabe ein separates Parakeet-venv werden benötigt.
Die Anwendung liest nur Prozessvariablen. Das externe systemd-EnvironmentFile
bleibt außerhalb des Repositorys.

```bash
python -m unittest discover -v
python app.py --check
python app.py
```

Der Timerdienst wird manuell gestartet und nicht aktiviert:

```bash
systemctl start g4c-ctx-timer.service
systemctl status g4c-ctx-timer.service
```

Die Vorlage steht in `deploy/systemd/g4c-ctx-timer.service.example`. Sie besitzt
bewusst keinen `[Install]`-Abschnitt und `Restart=no`. Pro Bot-Token darf nur ein
Polling-Dienst laufen.

## Befehle

- `/start`, `/help`: kurze Bedienhilfe
- `/status`: offene Timer und Schedulerstatus
- `/liste`: überfällige, heutige, morgige, kommende und alle offenen Timer
- `/reset`: offene Entwürfe verwerfen; gespeicherte Timer bleiben erhalten

Nur erlaubte Nutzer können den Bot ansprechen. Gruppen benötigen zusätzlich
eine freigegebene Gruppen-ID; leere Gruppenliste sperrt alle Gruppen. In
Gruppen wird der Bot per Erwähnung, Antwort oder Befehl angesprochen.
Sprachnachrichten dort nur als Antwort auf den Bot. Ändern und Löschen eines
gespeicherten Timers ist nur für den Ersteller möglich.

## Speicherung

Die Timer liegen in `STATE_DIR/timers.sqlite3`. Die Datenbank enthält ID,
Chat-ID, Ersteller-ID, Inhalt, Fälligkeit in UTC und Versandzeitpunkt. Der
Dienst verwendet einen eigenen State-Bereich; bestehende Kalenderdatenbanken
werden nicht geöffnet oder verändert.

## Variablen

| Variable | Bedeutung |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot-Token |
| `TELEGRAM_ALLOWED_USER_IDS` | erlaubte numerische Nutzer-IDs, Komma-getrennt |
| `TELEGRAM_ALLOWED_GROUP_IDS` | erlaubte negative Gruppen-IDs, leer = alle Gruppen gesperrt |
| `TELEGRAM_USER_LABELS` | optionale feste Labels: `<id>:Name,<id>:Name` |
| `GEMMA_MODEL_PATH` | Pfad zum lokalen Modell |
| `STATE_DIR` | Basisverzeichnis für `timers.sqlite3` und Parakeet-Cache |
| `TIMEZONE` | lokale Zeitzone, Standard `Europe/Berlin` |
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

Fehlt das Token, ist die Nutzerliste leer oder enthält eine ID keinen gültigen
Ganzzahlwert, startet die Anwendung nicht.
