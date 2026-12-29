# g4c-ctx Gemma Duckling

Lokaler Telegram-Erinnerungsassistent mit Gemma 4 E2B IT, Duckling und
optionaler lokaler Spracherkennung über Parakeet.

## Verhalten

Adressierte Text- und Sprachnachrichten laufen durch den normalen Gemma-Chat.
Gemma antwortet frei und entscheidet, ob eine Erinnerung gewünscht ist. Nur für
einen vollständigen Entwurf gibt sie eine einzelne Steuerzeile aus:

```text
ENTWURF | ZEIT | Werkstatt anrufen
ENTWURF | AB_JETZT | Kaffee
```

Das zweite Feld bezeichnet ausschließlich einen Kalenderzeitpunkt (`ZEIT`) oder
eine Dauer ab der ursprünglichen Nachrichtenzeit (`AB_JETZT`). Die konkrete Zeit
kommt nicht von Gemma, sondern aus Duckling. Gemma rechnet keine Zeiten aus.

Duckling läuft ausschließlich auf Loopback. Zeit und Dauer werden getrennt
abgefragt. Python prüft Kalenderbezug, lokale Wanduhr, DST-Lücke, doppelte Stunde,
Vergangenheit und mehrere oder fehlende Angaben. Bei Unklarheit wird gefragt.

Ein Entwurf wird erst nach einer ausdrücklichen Bestätigung per Inline-Button
gespeichert. Der Entwurf zeigt Inhalt, Wochentag, Datum und Uhrzeit sowie
Bestätigen, Ändern und Verwerfen. Ein „Danke“ oder „Ja“ schreibt nichts.
Gespeicherte Timer bleiben bei `/reset` erhalten. Der Scheduler versendet fällige
Timer ohne Modellaufruf; die Zustellung ist at-least-once.

## Start

```bash
python -m unittest discover -v
python app.py --check
python app.py
```

Der Timerdienst wird manuell gestartet und nicht aktiviert:

```bash
systemctl start g4c-ctx-gemma-duckling.service
systemctl status g4c-ctx-gemma-duckling.service
```

Duckling wird separat lokal gestartet, zum Beispiel als temporärer Container auf
`127.0.0.1:18739` ohne Restart-Policy. Die Vorlage des Bot-Dienstes steht in
`deploy/systemd/g4c-ctx-gemma-duckling.service.example`; sie besitzt keinen
`[Install]`-Abschnitt und `Restart=no`.

## Befehle

- `/start`, `/help`: kurze Bedienhilfe
- `/status`: offene Timer und Schedulerstatus
- `/liste`: überfällige, heutige, morgige, kommende und alle offenen Timer
- `/reset`: offene Entwürfe und Gesprächsbezug verwerfen

Nur erlaubte Nutzer können den Bot ansprechen. Gruppen benötigen zusätzlich
eine freigegebene Gruppen-ID; leere Gruppenliste sperrt alle Gruppen. In
Gruppen wird der Bot per Erwähnung, Antwort oder Befehl angesprochen.
Sprachnachrichten dort nur als Antwort auf den Bot. Ändern und Löschen eines
gespeicherten Timers ist nur für den Ersteller möglich.

## Speicherung

Die Timer liegen in `STATE_DIR/timers.sqlite3`. Die Datenbank enthält ID,
Chat-ID, Ersteller-ID, Inhalt, Fälligkeit in UTC und Versandzeitpunkt.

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
| `DUCKLING_HOST` | Duckling-Host, Standard `127.0.0.1` |
| `DUCKLING_PORT` | Duckling-Port, Standard `18739` |
| `DUCKLING_TIMEOUT` | Duckling-Timeout in Sekunden, Standard `3` |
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
