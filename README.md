# g4c-ctx development: natural chat with local time analysis

Lokaler deutschsprachiger Telegram-Assistent auf Basis von Gemma 4 E2B IT,
optionaler lokaler Spracherkennung über Parakeet und unabhängiger
Duckling-Zeitanalyse. Der Branch ist ein Entwicklungsstand, kein
produktionsreifer Erinnerungsdienst.

## Architektur

```text
Telegram
  → Autorisierung und Adressierung
  → Text oder Parakeet
  → Gemma (natürlicher Dialog)        ─┐
  → Duckling (Zeitangaben)             ├─ unabhängig
  → Python-Zeitresolver (Validierung) ─┘
  → Telegram-Antwort
```

Gemma erhält ausschließlich die ursprüngliche Nutzernachricht beziehungsweise
das unveränderte Parakeet-Transkript und den bisherigen Gesprächskontext.
Duckling erhält dieselbe ursprüngliche Eingabe, aber keine Modellantwort.
Duckling-Ergebnisse werden nicht in den Gemma-Prompt übernommen.

Es gibt keine Intent-Klassifikation, keine automatische Erinnerung, keine
Speicherung und keine Zustellung. Jede generierte Antwort trägt den
deterministischen Hinweis:

```text
🧪 Testbetrieb · keine Speicherung oder Zustellung
```

## Eingefrorene Runtime

| Parameter | Wert |
|---|---|
| Modell | Gemma 4 E2B IT |
| Runtime | LiteRT-LM 0.20.1 |
| Backend | CPU / XNNPACK |
| Kontext | 4.096 Token |
| Maximale Ausgabe | 320 Token |
| Thinking | aus |
| Spekulatives Decoding | aus |
| Constrained Decoding | aus |
| Response-Format | keines |
| Tool-Calling | aus |
| Sampling | unverändert (top_p=0,0, temperature=0,0 laut Metadaten) |
| Konversation | native LiteRT-Konversation |
| Systemprompt | ausschließlich `modules/prompts.py` |

Die Runtime, der Systemprompt, die Kontextverwaltung und Parakeet bleiben
gegenüber `runtime-v1` unverändert.

## Zeitauflösung

- `modules/duckling.py` spricht den lokalen Duckling-Dienst an.
- `modules/time_resolver.py` normalisiert strukturierte Duckling-Ergebnisse
  deterministisch.
- Relative Dauern werden über UTC und den ursprünglichen Telegram-Zeitpunkt
  berechnet.
- Sommerzeitlücken werden `invalid`, doppelte lokale Stunden `ambiguous`.
- Fehlende Uhrzeiten, mehrere Zeitangaben und widersprüchliche Fragmente werden
  nicht geraten.
- Duckling-Fehler und Timeouts beeinträchtigen den natürlichen Chat nicht.
- Duckling- und Parakeet-Hosts müssen Loopback-Adressen sein; der Start bricht
  sonst mit einem Konfigurationsfehler ab.

Duckling ist ein separater lokaler Dienst. Das Repository enthält weder
Modellgewichte noch Container-Images.

## Telegram

- Private Chats: nur Nutzer aus `TELEGRAM_ALLOWED_USER_IDS`.
- Gruppen: erlaubter Nutzer **und** erlaubte Gruppen-ID.
- Gruppen werden nur per eigener `@Mention` oder direkter Antwort auf den Bot
  angesprochen.
- Gruppenbefehle benötigen `@botname` oder eine direkte Antwort auf den Bot.
- Unadressierte Gruppen-Voice wird vor jedem Download verworfen.
- Unbekannte Nutzer, Gruppen, Bots, anonyme Absender und `sender_chat` werden
  ohne Antwort ignoriert.
- Private und Gruppenkontexte sind getrennt.

Alle Berechtigungs- und Adressierungsprüfungen laufen vor Dateidownload,
Parakeet, Duckling, Gemma, Kontextänderung, Platzhalter und Debugausgabe.

## Sprache

Parakeet läuft lokal über den bestehenden Worker und wird wiederverwendet.
Transkripte werden unverändert an Gemma und Duckling übergeben. Temporäre Audios
liegen nur im geschützten Cache und werden nach der Verarbeitung entfernt.
Kein Cloud-STT.

## Debugmodus

`/debug` schaltet für den autorisierten Nutzer im jeweiligen Chat eine
RAM-Diagnose ein oder aus. Standard: aus. In Gruppen ist der Zustand an den
Nutzer gebunden.

Angezeigt werden:

- erkanntes Zeitfragment,
- Resolver-Status,
- aufgelöster lokaler Zeitpunkt,
- Gemma-Latenz,
- Duckling-Latenz,
- bei Sprache zusätzlich Parakeet-Transkript und STT-Latenz.

Keine Telegram-IDs, Tokens, Pfade oder Konfigurationsgeheimnisse. Die Diagnose
wird nicht persistiert und verändert die fachliche Verarbeitung nicht.

## Befehle

- `/start`, `/help`: Bedienhilfe
- `/status`: Kontextbudget und Nachrichtenzahl
- `/reset`: neues Gespräch für diese Sitzung
- `/debug`: Zeitdiagnose für Nutzer und Chat ein/aus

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
keinen `[Install]`-Abschnitt und `Restart=no`. Token und Allowlists kommen aus
einer externen Environment-Datei. Die Anwendung liest selbst keine `.env`.
Duckling muss lokal erreichbar sein.

## Konfiguration

Nur generische Platzhalter verwenden; keine Secrets in Dateien im Repository.

| Variable | Bedeutung |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot-Token |
| `TELEGRAM_ALLOWED_USER_IDS` | erlaubte numerische Nutzer-IDs, Komma-getrennt |
| `TELEGRAM_ALLOWED_GROUP_IDS` | erlaubte negative Gruppen-IDs, leer = alle Gruppen gesperrt |
| `GEMMA_MODEL_PATH` | lokales Gemma-Modell |
| `STATE_DIR` | Basisverzeichnis für den Parakeet-Cache |
| `CONTEXT_TOKENS` | Kontextbudget, Standard `4096` |
| `OUTPUT_TOKENS` | Ausgabelimit, Standard `320` |
| `PARAKEET_ENABLED` | lokale Spracheingabe, Standard `0` |
| `PARAKEET_PRELOAD` | Worker beim Dienststart laden, Standard `1` |
| `PARAKEET_VENV_PYTHON` | Python des separaten Parakeet-venv |
| `PARAKEET_MODEL_PATH` | lokales Parakeet-Modell |
| `PARAKEET_WORKER` | Pfad zu `scripts/parakeet_worker.py` |
| `PARAKEET_CACHE` | Cache unter `STATE_DIR` |
| `PARAKEET_HOST` | Loopback-Host, Standard `127.0.0.1` |
| `PARAKEET_PORT` | lokaler Worker-Port, Standard `8093` |
| `PARAKEET_START_TIMEOUT` | Startzeitlimit, Standard `60` |
| `PARAKEET_TIMEOUT` | Transkriptionslimit, Standard `120` |
| `PARAKEET_MAX_BYTES` | maximale Audiodatei |
| `PARAKEET_MAX_SECONDS` | maximale Audiodauer |
| `DUCKLING_HOST` | Loopback-Host, Standard `127.0.0.1` |
| `DUCKLING_PORT` | lokaler Duckling-Port, Standard `18739` |
| `DUCKLING_TIMEOUT` | Zeitlimit je Anfrage, Standard `3.0` |

## Bekannte Grenzen

- Keine Intent-Erkennung und keine Erinnerungsaktion.
- Keine Persistenz, kein Scheduler, keine Zustellung.
- Duckling bleibt ein externer lokaler Dienst; bei Ausfall antwortet Gemma
  weiter, die Zeitdiagnose zeigt den Fehler.
- Fragmentierte Datumsangaben können `ambiguous` bleiben.
- Bekannte Duckling-Grenzen wie „12 Uhr ein“ werden nicht durch eigene
  Sprachregexe korrigiert.
- Bei vollem Kontext werden älteste vollständige Gesprächszüge verworfen.
- Telegram-Zustellung bleibt at-least-once; in diesem Stand gibt es keine
  fachliche Zustellung.

## Tests

Die Offline-Tests verwenden temporäre Daten und keine echten Telegram-Nachrichten.
Sie decken Konfiguration, Runtime-Kontext, Zugriffskontrolle, Adressierung,
Voice-Pfad, Debugmodus, Originalzeit, Duckling-Fehler/Timeout, Zeitresolver,
Sommerzeit, Fragmente und fehlende Zeitangaben ab.
