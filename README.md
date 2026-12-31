# g4c-ctx: natural Telegram chat with local reminders

Lokaler deutschsprachiger Telegram-Assistent auf Basis von Gemma 4 E2B IT,
optionaler lokaler Spracherkennung über Parakeet, unabhängiger
Duckling-Zeitanalyse, SQLite und einem asynchronen Scheduler im selben
Bot-Prozess.

## Architektur

```text
Telegram
  → Autorisierung und Adressierung
  → Text oder Parakeet
  → Gemma (natürlicher Dialog)        ─┐
  → Duckling (Zeitangaben)             ├─ unabhängig
  → Python-Zeitresolver (Validierung) ─┘
  → optionale Schaltfläche
  → Vorschau → Bestätigung → SQLite
  → Scheduler → Telegram-Zustellung
```

Gemma erhält ausschließlich die ursprüngliche Nutzernachricht beziehungsweise
das unveränderte Parakeet-Transkript und den bisherigen Gesprächskontext.
Duckling erhält dieselbe ursprüngliche Eingabe, aber keine Modellantwort.
Duckling-Ergebnisse werden nicht in den Gemma-Prompt übernommen. Gemma-Antworten
werden nicht maschinell als Erinnerungsauftrag interpretiert.

Es gibt keine automatische Intent-Klassifikation. Nur der Nutzer entscheidet
über die Schaltfläche, ob ein Erinnerungsentwurf geöffnet wird.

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

## Erinnerungsablauf

1. Gemma antwortet normal.
2. Python bietet bei einem eindeutigen zukünftigen Zeitpunkt eine optionale
   Schaltfläche an.
3. Die Schaltfläche öffnet eine deterministische Vorschau mit dem
   ursprünglichen Nutzertext.
4. Erst `✅ Bestätigen` schreibt atomar in SQLite.
5. Der Scheduler stellt fällige Erinnerungen im ursprünglichen Chat zu.

Eine Schaltfläche erscheint nur bei:

- `status == "resolved"`,
- vorhandenem Zeitfragment,
- zukünftigem UTC-Zeitpunkt,
- gültiger Nutzereingabe,
- autorisiertem und adressiertem Kontext.

Keine Schaltfläche bei fehlender, unvollständiger, mehrdeutiger oder ungültiger
Zeit, Parserfehlern, vergangenen Zeitpunkten, administrativen Befehlen oder
nicht autorisierten Nachrichten. Eine bloße Mitteilung mit eindeutigem
Zeitpunkt darf eine Schaltfläche anbieten.

Der gespeicherte Text ist immer die ursprüngliche Nachricht beziehungsweise das
unveränderte Transkript. Gemma erzeugt keinen Titel und keine umformulierte
Erinnerung.

## Entwürfe und Bestätigung

- Entwürfe liegen ausschließlich im RAM.
- Höchstens zehn Minuten gültig, spätestens bis zum Zielzeitpunkt.
- Gebunden an Chat, Nutzer, ursprüngliche Nachricht und Botnachricht.
- Callback-Daten enthalten nur eine kurze Aktion und eine zufällige,
  undurchsichtige Referenz.
- Ein anderes Gruppenmitglied kann fremde Entwürfe weder bestätigen noch
  verwerfen.
- Natürliche Antworten wie „Ja“ oder „Danke“ bestätigen nichts.
- Verwerfen ändert keine Datenbank.
- Nach einem Prozessneustart sind alte Buttons nicht mehr gültig.

## SQLite

Neue Datenbank: `STATE_DIR/reminders.sqlite3`.

```text
id, draft_token, chat_id, creator_id, message_thread_id,
text, due_utc, created_at, sent_at,
attempts, next_attempt_at, failed_at, last_error
```

- `draft_token` ist eindeutig und verhindert doppelte Inserts.
- Schreibvorgänge sind atomar.
- Erfolgsmeldung erst nach erfolgreichem Commit.
- Verzeichnis `0700`, Datenbank `0600`.
- Keine vorhandene Kalender-, Timer- oder Reminder-Datenbank wird geöffnet.
- `/reset` löscht den Gesprächskontext und offene Entwürfe des Nutzers, aber
  keine bestätigten Erinnerungen.

## Scheduler

Ein asynchroner Task im bestehenden Bot-Prozess prüft alle 15 Sekunden fällige
offene Erinnerungen.

- Kein zweiter Poller, kein Cronjob, kein zusätzlicher Daemon.
- Überfällige Erinnerungen werden nach einem manuellen Neustart nachgeholt.
- `sent_at` verhindert regulären Doppelversand.
- Temporäre Telegram-Fehler werden mit begrenztem Backoff wiederholt.
- Permanente Fehler werden terminal markiert.
- Entzogene Nutzer-, Gruppen- oder Chatberechtigungen verhindern die Zustellung.
- Ein Fehler einer Erinnerung beendet den Scheduler nicht.
- Modellinferenz läuft in Worker-Threads und blockiert den Scheduler nicht.

Ein Absturz zwischen erfolgreicher Telegram-Zustellung und dem Setzen von
`sent_at` kann zu einer Wiederholung führen (At-least-once). Es gibt keine
verteilte Transaktion.

## Telegram und Sprache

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
Callback und Zustellung prüfen die Berechtigungen erneut.

Parakeet und Duckling sind ausschließlich über Loopback erreichbar. Beide
HTTP-Clients ignorieren Prozess-Proxys und folgen keinen Redirects.
Transkripte werden unverändert verwendet. Temporäre Audios liegen nur im
geschützten Cache und werden entfernt.

## Debugmodus

`/debug` schaltet für den autorisierten Nutzer im jeweiligen Chat eine
RAM-Diagnose ein oder aus. Standard: aus. In Gruppen ist der Zustand an den
Nutzer gebunden.

Angezeigt werden:

- Zeitstatus,
- erkannte Zeitfragmente,
- berechneter lokaler Zeitpunkt,
- Gemma-Latenz,
- Duckling-Latenz,
- bei Sprache zusätzlich Parakeet-Transkript und STT-Latenz,
- ob eine Erinnerungsschaltfläche angeboten wurde und gegebenenfalls warum
  nicht.

Keine Telegram-IDs, Tokens, Pfade oder Konfigurationsgeheimnisse. Die Diagnose
wird nicht persistiert und verändert die fachliche Verarbeitung nicht.

## Befehle

- `/start`, `/help`: Bedienhilfe; nur bestätigte Erinnerungen werden gespeichert
- `/status`: Kontextbudget und Nachrichtenzahl
- `/reset`: neues Gespräch und offene Entwürfe des Nutzers verwerfen
- `/debug`: Zeitdiagnose für Nutzer und Chat ein/aus

## Start

```bash
python -m unittest discover -v
python app.py --check
python app.py
```

Der Testdienst wird manuell gestartet und nicht aktiviert:

```bash
systemctl start g4c-ctx-reminders.service
systemctl status g4c-ctx-reminders.service
```

Die Vorlage steht in `deploy/systemd/g4c-ctx-reminders.service.example`; sie
besitzt keinen `[Install]`-Abschnitt und `Restart=no`. Token und Allowlists
kommen aus einer externen Environment-Datei. Die Anwendung liest selbst keine
`.env`. Duckling muss lokal erreichbar sein.

## Konfiguration

Nur generische Platzhalter verwenden; keine Secrets in Dateien im Repository.

| Variable | Bedeutung |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot-Token |
| `TELEGRAM_ALLOWED_USER_IDS` | erlaubte numerische Nutzer-IDs, Komma-getrennt |
| `TELEGRAM_ALLOWED_GROUP_IDS` | erlaubte negative Gruppen-IDs, leer = alle Gruppen gesperrt |
| `GEMMA_MODEL_PATH` | lokales Gemma-Modell |
| `STATE_DIR` | Basisverzeichnis für Erinnerungsdatenbank und Parakeet-Cache |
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

## Zeitauflösung

- `modules/duckling.py` spricht den lokalen Duckling-Dienst an.
- `modules/time_resolver.py` normalisiert strukturierte Duckling-Ergebnisse
  deterministisch.
- Relative Dauern werden sekundengenau über UTC und den ursprünglichen
  Telegram-Zeitpunkt berechnet.
- Eine eingebettete Dauer hat Vorrang vor einem gleichzeitig gelieferten,
  gröberen absoluten Zeitpunkt; sie wird nur einmal addiert.
- Intervalle wie „ab 20 Uhr“ verwenden ihren Startzeitpunkt.
- Tagesintervalle wie „nächsten fünf Tage“ werden nicht als fällige Dauer
  interpretiert.
- Sommerzeitlücken werden `invalid`, doppelte lokale Stunden `ambiguous`.
- Fehlende Uhrzeiten, mehrere Zeitangaben und widersprüchliche Fragmente werden
  nicht geraten.
- Duckling-Fehler und Timeouts beeinträchtigen den natürlichen Chat nicht.
- Duckling- und Parakeet-Hosts müssen Loopback-Adressen sein.

## Bekannte Grenzen

- Keine automatische Intent-Erkennung; der Button kann auch bei einer bloßen
  Mitteilung mit klarem Zeitpunkt erscheinen.
- Keine Erinnerungslisten, Wiederholungen, Kalender oder Monatsansichten.
- Keine automatische Änderung oder Löschung per Freitext.
- Fehlende Bezüge wie „daran“ bleiben in der Vorschau sichtbar und werden nicht
  aus früheren Gesprächsteilen ergänzt.
- Gemma kann trotz Systemprompt gelegentlich eine falsche Zustandsbehauptung
  formulieren. Eine Gemma-Antwort ist niemals eine Speicherbestätigung.
- Duckling bleibt ein externer lokaler Dienst; bei Ausfall antwortet Gemma
  weiter, die Zeitdiagnose zeigt den Fehler.
- Fragmentierte Datumsangaben können `ambiguous` bleiben.
- Bekannte Duckling-Grenzen wie „12 Uhr ein“ werden nicht durch eigene
  Sprachregexe korrigiert.
- Bei vollem Kontext werden älteste vollständige Gesprächszüge verworfen.
- Telegram-Zustellung bleibt at-least-once.

## Tests

Die Offline-Tests verwenden temporäre Datenbanken, temporäre Audios und keine
echten Telegram-Nachrichten. Sie decken Konfiguration, Runtime-Kontext,
Zugriffskontrolle, Adressierung, Voice-Pfad, Debugmodus, Originalzeit,
Duckling-Fehler/Timeout, Proxy-/Redirect-Schutz, Zeitresolver, Sommerzeit,
Fragmente, Jahreswechsel, Entwürfe, Callback-Bindung, Bestätigung, doppelte
Bestätigung, SQLite-Persistenz über Prozesse, Scheduler, Wiederholung,
Berechtigungsentzug und Neustart ab.
