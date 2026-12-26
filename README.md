# g4c-ctx

Erster testgetriebener Schritt: ein lokaler Telegram-Textchat mit dem
originalen Gemma 4 E2B IT. Die Engine wird einmal pro Prozess geladen und
bleibt warm. Jeder Chat und jedes Gruppenthema erhält einen eigenen
Gesprächszustand; die Inferenz wird serialisiert.

`/summary preview` und `/summary` konsolidieren den Gesprächsstand. Privat wird
pro User eine Markdown-Datei gespeichert, in Gruppen ein gemeinsamer
Gruppenkalender. Zusätzlich läuft täglich um 00:05 eine stille Konsolidierung
und bei 70 % Kontext eine automatische Konsolidierung. Spracheingabe läuft
optional über einen lokalen Parakeet-Worker; Sprachausgabe ist noch nicht aktiv.

## Voraussetzungen

- Python 3.11 oder neuer
- lokale Datei `models/gemma4-e2b/model.litertlm`
- `litert-lm==0.20.1`, `python-telegram-bot==22.8`
- Telegram-Bot-Token und numerische Allowlist

Das aktuelle Originalmodell ist lokal unter `models/gemma4-e2b/` vorhanden
(SHA256 `181938105e0eefd105961417e8da75903eacda102c4fce9ce90f50b97139a63c`)
und wird nicht versioniert. Das Fine-Tuning-Modell gehört nicht zu diesem Repo.

## Einrichtung

```bash
cp .env.example .env
$EDITOR .env
.venv/bin/python -m unittest discover -v
.venv/bin/python app.py --check
.venv/bin/python app.py
```

Die Anwendung liest ausschließlich Prozessvariablen. Sie sucht und lädt keine
`.env`-Datei. Für den echten Betrieb Secrets nicht im Repo halten: eine
root-only Datei außerhalb des Repos, üblicherweise unter `/etc`, und per
systemd `EnvironmentFile` einbinden. `.env` im Repo nur als lokale
Entwicklungskopie, niemals committen.

## Variablen

| Variable | Bedeutung |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot-Token |
| `TELEGRAM_ALLOWED_USER_IDS` | erlaubte numerische Nutzer-IDs, Komma-getrennt |
| `TELEGRAM_ALLOWED_GROUP_IDS` | erlaubte negative Gruppen-IDs, leer = alle Gruppen gesperrt |
| `TELEGRAM_USER_LABELS` | optionale feste Labels: `<id>:Name,<id>:Name` |
| `GEMMA_MODEL_PATH` | Pfad zum lokalen Modell |
| `STATE_DIR` | lokaler Ordner für Markdown-Summaries und Backups |
| `TIMEZONE` | lokale Zeitzone, Standard `Europe/Berlin` |
| `CONTEXT_TOKENS` | Kontextbudget, Standard `4096` |
| `OUTPUT_TOKENS` | Antwortlimit, Standard `320` |
| `AUTO_SUMMARY_RATIO` | automatische Konsolidierung, Standard `0.70` |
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

## Bedienung

- Privatchat: erlaubter Absender genügt.
- Gruppe: Absender und Gruppe müssen erlaubt sein. Antworten erfolgen nur auf
  direkte Ansprache, Antwort auf den Bot oder einen Befehl.
- Kanäle, Bots, anonyme Absender und unbekannte Befehle werden ohne Antwort
  verworfen.
- Gruppenantworten sind für alle Mitlesenden sichtbar. Private Chat-Inhalte
  werden nie in Gruppen ausgegeben.
- `/reset` löscht Verlauf und unkonsolidierte Beiträge und lädt den gespeicherten
  Stand neu. Die Datei wird nicht gelöscht.
- `/status` zeigt nur Anzahl, offene Beiträge und Terminanzahl.
- `/summary preview` zeigt einen Vorschlag mit chronologischer Terminliste,
  ohne den Stand zu ändern.
- `/summary` übernimmt bei unveränderten Beiträgen die letzte Vorschau ohne
  neue Modellgenerierung. Sonst wird einmal konsolidiert und der gespeicherte
  Stand angezeigt.
- `/deleteall` warnt und löscht den gespeicherten Stand samt Backup erst nach
  `/deleteall confirm` innerhalb von 120 Sekunden.
- Dauert eine Antwort länger als 9 Sekunden, erscheint „Einen Moment…“ und wird
  nach Abschluss durch die Antwort ersetzt. In Gruppen nur bei Fragen/Befehlen.
- Antworten und `/summary` werden als einfacher Telegram-Text ohne Markdown
  ausgegeben. Interne Referenzen wie `T1` bleiben im gespeicherten Stand und im
  Summary-Prompt, erscheinen aber nicht in der Nutzerausgabe.
- Reine Zeitraumlisten (`heute`, `diese Woche`, `nächsten Monat`, `dieses Jahr`,
  `letzte Woche`, ...) werden deterministisch aus dem gespeicherten Stand
  beantwortet. Vergangene Termine bleiben gespeichert, sind aber nicht im
  Chat- oder Summary-Kontext und werden in der normalen Summary-Anzeige
  ausgeblendet; explizite Vergangenheitszeiträume funktionieren.

In Gruppen ist der Kalender gemeinsam: alle erlaubten Mitglieder lesen und
ändern denselben Gruppenstand. Jeder Termin trägt den Namen des ursprünglichen
Absenders. Gruppenantworten sind für alle sichtbar. Normale Aussagen werden nur
mit einem ✅ quittiert; Fragen und Befehle erhalten Text. Der Bot reagiert wie
bisher auf Mention, Reply und Befehle.

Der konsolidierte Stand enthält kurze Referenzen (`T1`, `T2`, ...). Neue
Termine, Verschiebungen und Absagen werden gegen Quellbeiträge und Referenzen
geprüft. Bei ungültiger oder abgeschnittener Modellantwort bleiben der bisherige
Stand und alle unkonsolidierten Beiträge erhalten.

Sprachnachrichten werden nach der Freigabe lokal mit FFmpeg nach 16 kHz mono
konvertiert und über Parakeet transkribiert. Das Transkript wird direkt als
Textnachricht an Gemma gegeben; es gibt keinen zusätzlichen Wrapper-Prompt.
Ausgeschriebene Tages-/Monatsordinalien werden vorher zu Ziffern normalisiert.
Gemma antwortet normal und fragt bei Unklarheiten nach. Dokumente und TTS sind
noch nicht aktiv.

Der Chatverlauf und unkonsolidierte Nachrichten liegen nur im RAM; nach einem
Neustart ist nur der letzte gespeicherte Summary-Stand da.

## Prompts

Alle verhaltenssteuernden Texte stehen in `modules/prompts.py`. Änderungen
werden erst nach einem Neustart des Prozesses geladen. Prompt und Zeitanker
werden nicht automatisch optimiert.

## Zeitbezug

Vor jedem Modellaufruf wird der Zeitpunkt der ursprünglichen Telegram-Nachricht
in der lokalen Zeitzone als Datenblock mitgegeben. Ein um 23:58 Uhr gesendetes
„morgen“ bleibt daher auch nach Mitternacht an den ursprünglichen Kalendertag
gebunden.

## Zusammenfassung und Persistenz

Die Konsolidierung nutzt einen eigenen Prompt in `modules/prompts.py` und
liefert ein festes JSON-Schema. Die Anwendung vergibt Referenzen, prüft Quellen,
Daten, Uhrzeiten und widersprüchliche Änderungen und wendet den Vorschlag erst
auf den aktiven Stand an, wenn `/summary` bestätigt.

Dateien liegen unter `STATE_DIR/summaries/`:

- `summary_user_<id>.md` für private Chats,
- `summary_group_<id>.md` für Gruppen,
- jeweils mit `*.md.bak` als vorheriger Stand.

Die Dateien sind Markdown und enthalten die User-/Gruppen-ID im Titel und
Terminzeilen. Ältere Notiz-/Offen-Abschnitte werden noch gelesen, aber nicht
mehr vom Modell erzeugt. Sie werden nicht versioniert. Schreiben erfolgt
atomar; bei defekter Hauptdatei wird das Backup versucht. Ist beides unlesbar,
blockiert der Bot den Zugriff, statt still zu überschreiben.

Die Engine bleibt always-on. Summary-Dateien werden beim ersten Zugriff auf den
User bzw. die Gruppe geladen. Es gibt keinen Init-Modellaufruf: Der Stand wird
wie bisher als Datenblock in die nächste Anfrage injiziert. Nach erfolgreicher
Übernahme wird der Chatkontext verworfen und mit dem neuen Stand begonnen.

Täglich um 00:05 werden nur Sessions mit unkonsolidierten Beiträgen einmalig
konsolidiert. Der Lauf schreibt Datei und Backup, sendet aber keine
Telegram-Nachricht. Ohne Pending wird kein Modell aufgerufen. Zusätzlich wird
vor einer neuen Nachricht bei 70 % des Kontexts automatisch konsolidiert. Passt
die Auto-Summary nicht, bleiben Pending und Stand erhalten; erst danach greift
die normale Kontextkürzung als Notfall.

8192 und Thinking sind mit dem aktuellen Originalmodell nicht verfügbar:
Der Probe-Lauf meldet `max_context_tokens=4096` und
`supports_thinking=false`. Der Default bleibt 4096; Thinking bleibt aus.

Bekannte Grenze: In ersten echten Läufen mit dem Originalmodell waren
Summary-Vorschläge inhaltlich nicht zuverlässig (falsches Datum, verfehlte
Korrektur, fehlender Termin). Die Anwendung verhindert strukturell ungültige
Übernahmen, kann aber inhaltlich falsche, formal gültige Vorschläge nicht
erkennen. `/summary preview` ist deshalb der sichere Einstieg.

## Kontextgrenze

Das vollständige Chat-Template wird mit dem Engine-Tokenizer gezählt. Reicht der
Platz nicht, werden älteste Beitragspaare entfernt und der Chat sichtbar
gewarnt. Eine einzelne zu große Nachricht wird nicht still gekürzt. Erreicht die
Antwort das Ausgabelimit, weist die Anwendung darauf hin.

## Dienst

`deploy/systemd/g4c-ctx.service.example` ist eine inaktive Vorlage. Für
den lokalen Test wird ein separater Dienst mit eigenem Arbeitsverzeichnis,
externem Zustandsordner und restriktiven Rechten verwendet. Keine automatische
Installation oder Aktivierung aus dem Repository.

## Spracheingabe

Ein separates Parakeet-venv ist erforderlich:

```bash
python3 -m venv .venv-parakeet
.venv-parakeet/bin/pip install mediapipe==1.2.3 numpy==2.5.5 soundfile==0.14.0
```

Danach `PARAKEET_ENABLED=1`, `PARAKEET_VENV_PYTHON` und die Modellpfade setzen.
Der Worker wird bei `PARAKEET_PRELOAD=1` schon beim Dienststart geladen und
bleibt warm. Bei `PARAKEET_PRELOAD=0` startet er erst bei der ersten
Voice-Nachricht. Es gibt keine Cloud-Inferenz und keine dauerhafte Audioablage.
In Gruppen muss die Voice-Nachricht eine Antwort auf den Bot sein, weil sie
keinen Mention-Text enthält.

## Tests

```bash
.venv/bin/python -m unittest discover -v
```

Die Tests verwenden ausschließlich synthetische Daten, Fake-Engines und keine
Telegram-Verbindung. Ein echter Modelltest ist separat und nicht Teil der
Offline-Suite. `pending` bezeichnet Nachrichten seit dem letzten erfolgreichen
Summary; sie sind noch nicht im Markdown-Stand und überleben keinen Neustart.
