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
  → optionale Vorschau mit Buttons
  → Ein-Klick-Bestätigung → SQLite
  → Scheduler → Telegram-Zustellung
```

Gemma erhält ausschließlich die ursprüngliche Nutzernachricht beziehungsweise
das unveränderte Parakeet-Transkript und den bisherigen Gesprächskontext.
Duckling erhält dieselbe ursprüngliche Eingabe, aber keine Modellantwort.
Duckling-Ergebnisse werden nicht in den Gemma-Prompt übernommen. Gemma-Antworten
werden nicht maschinell als Erinnerungsauftrag interpretiert.

Es gibt keine automatische Intent-Klassifikation. Nur der Nutzer entscheidet
über die Schaltfläche, ob ein Erinnerungsentwurf gespeichert wird.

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
2. Python zeigt bei einem eindeutigen zukünftigen Zeitpunkt direkt unter der
   Antwort eine deterministische Vorschau mit dem ursprünglichen Nutzertext,
   dem Hinweis `Noch nicht gespeichert.` und den Buttons `🔔 Erinnern`,
   `✏️ Text ändern` und `Verwerfen`.
3. `🔔 Erinnern` schreibt atomar in SQLite. `Verwerfen` ändert nichts. Es gibt
   keinen zusätzlichen Bestätigungsdialog.
4. `✏️ Text ändern` fordert den neuen Erinnerungstext als Antwort auf die
   Vorschau an. Die Antwort wird ohne Gemma- oder Duckling-Aufruf übernommen;
   der Zeitpunkt bleibt unverändert.
5. Der Scheduler stellt fällige Erinnerungen im ursprünglichen Chat und, bei
   Forenthemen, im ursprünglichen Thema zu.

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

- Entwürfe liegen ausschließlich im RAM, maximal 64 gleichzeitig.
- Höchstens zehn Minuten gültig, spätestens bis zum Zielzeitpunkt.
- Gebunden an Chat, Nutzer, Forenthema, ursprüngliche Nachricht und Botnachricht.
- Callback-Daten enthalten nur eine kurze Aktion und eine zufällige,
  undurchsichtige Referenz (maximal 26 Byte, PTB-Limit 64 Byte).
- Ein anderes Gruppenmitglied kann fremde Entwürfe weder bestätigen noch
  verwerfen oder ändern.
- `✏️ Text ändern` rotiert die Referenz; ein alter Button bestätigt niemals
  versehentlich den geänderten Text.
- Natürliche Antworten wie „Ja“ oder „Danke“ bestätigen nichts.
- Verwerfen ändert keine Datenbank.
- Nach einem Prozessneustart sind alte Buttons nicht mehr gültig.

## Erinnerungsübersicht

`/erinnerungen` liest direkt aus SQLite und zeigt die offenen Erinnerungen des
aktuellen Chats und Forenthemas chronologisch, sechs Einträge pro Seite.

- Überfällige Einträge werden mit `überfällig` gekennzeichnet.
- In Gruppen wird, soweit der Sprecher seit Prozessstart bekannt ist, der
  Anzeigename des Erstellers ergänzt.
- Nur der Ersteller erhält Löschbuttons. Fremde Einträge sind lesbar, aber
  nicht löschbar.
- Löschen erfordert eine zweite Bestätigung und wartet auf eine laufende
  Zustellung; danach wird die Zeile nicht erneut versendet.
- Zugestellte Erinnerungen erscheinen nicht mehr in der Übersicht.
- Pagination und Löschbuttons sind an Chat, Nutzer und Thema gebunden.

## SQLite

Neue Datenbank: `STATE_DIR/reminders.sqlite3`.

```text
id, draft_token, chat_id, creator_id, message_thread_id,
text, due_utc, created_at, sent_at,
attempts, next_attempt_at, failed_at, last_error
```

- `draft_token` ist eindeutig und verhindert doppelte Inserts.
- Schreibvorgänge sind atomar; die Erfolgsmeldung erscheint erst nach dem
  Commit.
- Verzeichnis `0700`, Datenbank `0600`.
- Keine vorhandene Kalender-, Timer- oder Reminder-Datenbank wird geöffnet.
- `/reset` löscht den Gesprächskontext und offene Entwürfe des Nutzers, aber
  keine bestätigten Erinnerungen.
- Zugestellte Erinnerungen werden nach sieben Tagen anhand von `sent_at`
  entfernt. Offene, fehlgeschlagene und noch nicht zugestellte Einträge bleiben
  erhalten. Die Bereinigung läuft stündlich im Bot-Prozess, nicht per Cron.
- Fehlgeschlagene Einträge bleiben zur Diagnose in SQLite und werden nicht
  automatisch gelöscht.

## Scheduler

Ein asynchroner Task im bestehenden Bot-Prozess prüft alle 15 Sekunden fällige
offene Erinnerungen, maximal 500 pro Lauf.

- Kein zweiter Poller, kein Cronjob, kein zusätzlicher Daemon.
- Überfällige Erinnerungen werden nach einem manuellen Neustart nachgeholt.
- `sent_at` verhindert regulären Doppelversand.
- Temporäre Telegram-Fehler werden ohne feste Endgrenze wiederholt; der Backoff
  wächst bis maximal fünf Minuten. `RetryAfter` wird berücksichtigt.
- Permanente Fehler (`Forbidden`, `BadRequest`) werden terminal markiert.
- Ein globaler Authentifizierungsfehler pausiert den Versand, markiert aber
  nicht alle Einträge terminal.
- Entzogene Nutzer-, Gruppen- oder Chatberechtigungen verhindern die Zustellung.
- Ein Fehler einer Erinnerung beendet den Scheduler nicht.
- Modellinferenz läuft in Worker-Threads und blockiert den Scheduler nicht.
- Pro Erinnerung serialisiert ein Lock Zustellung und Löschung.

Ein Absturz zwischen erfolgreicher Telegram-Zustellung und dem Setzen von
`sent_at` kann zu einer Wiederholung führen (At-least-once). Es gibt keine
verteilte Transaktion.

## Telegram und Sprache

- Private Chats: nur Nutzer aus `TELEGRAM_ALLOWED_USER_IDS`.
- Gruppen: erlaubter Nutzer **und** erlaubte Gruppen-ID.
- Gruppen werden nur per eigener `@Mention` oder direkter Antwort auf den Bot
  angesprochen.
- Gruppenbefehle benötigen `@botname` oder eine direkte Antwort auf den Bot.
- Gruppen-Voice wird nur als direkte Antwort auf den Bot verarbeitet.
- Unadressierte Gruppen-Voice wird vor jedem Download verworfen.
- Unbekannte Nutzer, Gruppen, Bots, anonyme Absender und `sender_chat` werden
  ohne Antwort ignoriert.
- Private und Gruppenkontexte sind getrennt.
- Forenthemen verwenden getrennte Kontexte, Entwürfe und Erinnerungslisten.
  `message_thread_id` wird nur bei echten Themen gesetzt.
- In Gruppen erhält der Modelltext ein kurzes, stabiles Sprecherpräfix. Der
  Anzeigename wird bereinigt und begrenzt; gleichnamige Teilnehmer erhalten
  eine laufende Nummer. Duckling und die Erinnerung erhalten weiterhin den
  unveränderten Originaltext ohne Präfix. Private Chats erhalten kein Präfix.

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
- `/erinnerungen`: offene Erinnerungen im aktuellen Chat/Thema anzeigen,
  paginieren und eigene Einträge nach Bestätigung löschen
- `/debug`: Zeitdiagnose für Nutzer und Chat ein/aus

## Start

```bash
python -m unittest discover -s tests -v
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
  gröberen absoluten Zeitpunkt, wenn sie mit diesem vorwärts konsistent ist; sie
  wird nur einmal addiert. Widersprüchliche Fragmente werden nicht geraten.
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
- Keine Wiederholungen, Kalender oder Monatsansichten. Die Übersicht zeigt nur
  offene Erinnerungen des aktuellen Chats/Themas.
- Keine automatische Änderung oder Löschung per Freitext. Textänderung und
  Löschung erfolgen ausschließlich über die angebotenen Buttons.
- Fehlende Bezüge wie „daran“ bleiben in der Vorschau sichtbar und werden nicht
  aus früheren Gesprächsteilen ergänzt.
- Gemma kann trotz Systemprompt gelegentlich eine falsche Zustandsbehauptung
  formulieren. Eine Gemma-Antwort ist niemals eine Speicherbestätigung.
- Duckling bleibt ein externer lokaler Dienst; bei Ausfall antwortet Gemma
  weiter, die Zeitdiagnose zeigt den Fehler.
- Fragmentierte Datumsangaben können `ambiguous` bleiben. Kalenderdauern wie
  Monate oder Jahre werden ohne eindeutigen Zeitpunkt nicht geraten.
- Bekannte Duckling-Grenzen wie „12 Uhr ein“ werden nicht durch eigene
  Sprachregexe korrigiert.
- Bei vollem Kontext werden älteste vollständige Gesprächszüge verworfen.
- Telegram-Zustellung bleibt at-least-once.
- Zugestellte Erinnerungen werden nach sieben Tagen entfernt; fehlgeschlagene
  Einträge bleiben zur Diagnose erhalten.
- Ein Sprecherlabel für die Übersicht entsteht erst, wenn der Teilnehmer seit
  Prozessstart mindestens einmal geschrieben hat; dauerhafte Profile gibt es
  nicht.

## Tests

Die Offline-Tests verwenden temporäre Datenbanken, temporäre Audios und keine
echten Telegram-Nachrichten. Der vollständige Lauf umfasst **49
Telegram-Flow-Tests** und **137 Tests insgesamt**.

Abgedeckt sind unter anderem:

- Konfiguration, Runtime-Kontext, Zugriffskontrolle und Adressierung,
- Voice-Pfad, Debugmodus, Originalzeit und Duckling-Fehler/Timeout,
- Proxy-/Redirect-Schutz, Zeitresolver, Sommerzeit, Fragmente und Jahreswechsel,
- Ein-Klick-Vorschau, Textänderung, fremde/alte/abgelaufene Buttons,
- doppelte Bestätigung, Fehler nach Commit, SQLite-Persistenz über Prozesse,
- Übersicht, Pagination, Erstellerprüfung, Löschbestätigung und Löschrennen,
- Scheduler, Wiederholung, `RetryAfter`, Berechtigungsentzug und Neustart,
- Gruppen-/Themenbindung, Gruppen-Voice nur als Bot-Antwort und
  Sprecherregister mit gleichnamigen Teilnehmern.

Zusätzlich wurden auf dem VPS ein Lasttest mit 10.000 zukünftigen und 250
fälligen Einträgen, ein synthetischer Gemma- und Parakeet-Sprachtest sowie die
echte PTB-Tastatur (`python-telegram-bot` 22.8) geprüft. Der echte
Telegram-Abnahmetest bleibt dem Nutzer vorbehalten.
