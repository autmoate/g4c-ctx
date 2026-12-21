# g4c-ctx

Erster testgetriebener Schritt: ein lokaler Telegram-Textchat mit dem
originalen Gemma 4 E2B IT. Die Engine wird einmal pro Prozess geladen und
bleibt warm. Jeder Chat und jedes Gruppenthema erhält einen eigenen
Gesprächszustand; die Inferenz wird serialisiert.

`/summary preview` und `/summary` konsolidieren den Gesprächsstand im RAM.
Noch nicht enthalten: dauerhaftes Gedächtnis, separate Vergangenheitsdatei,
Kalenderänderungen, Erinnerungsjobs, Sprachein- und -ausgabe sowie automatische
Zusammenfassungen.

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
`.env`-Datei. Im Testbetrieb unter systemd werden die Variablen über
`EnvironmentFile` bereitgestellt; die echte Datei bleibt beim Betreiber.

## Variablen

| Variable | Bedeutung |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot-Token |
| `TELEGRAM_ALLOWED_USER_IDS` | erlaubte numerische Nutzer-IDs, Komma-getrennt |
| `TELEGRAM_ALLOWED_GROUP_IDS` | erlaubte negative Gruppen-IDs, leer = alle Gruppen gesperrt |
| `GEMMA_MODEL_PATH` | Pfad zum lokalen Modell |
| `STATE_DIR` | reservierter Zustandsordner; der aktuelle Stand liegt nur im RAM |
| `TIMEZONE` | lokale Zeitzone, Standard `Europe/Berlin` |
| `CONTEXT_TOKENS` | Kontextbudget, Standard `4096` |
| `OUTPUT_TOKENS` | Antwortlimit, Standard `320` |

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
- `/reset` löscht Verlauf, unkonsolidierte Beiträge und den In-Memory-Stand.
- `/status` zeigt nur Anzahl, offene Beiträge und Terminanzahl.
- `/summary preview` zeigt einen Vorschlag mit Notiz, offenen Punkten und
  chronologischer Terminliste, ohne den Stand zu ändern.
- `/summary` übernimmt bei unveränderten Beiträgen die letzte Vorschau ohne
  neue Modellgenerierung. Sonst wird einmal konsolidiert und der gespeicherte
  Stand angezeigt.

Der konsolidierte Stand enthält kurze Referenzen (`T1`, `T2`, ...). Neue
Termine, Verschiebungen und Absagen werden gegen Quellbeiträge und Referenzen
geprüft. Bei ungültiger oder abgeschnittener Modellantwort bleiben der bisherige
Stand und alle unkonsolidierten Beiträge erhalten.

Audio, Dokumente und andere Medien werden noch nicht verarbeitet. Verlauf und
konsolidierter Stand liegen nur im RAM und gehen bei einem Neustart verloren.

## Prompts

Alle verhaltenssteuernden Texte stehen in `modules/prompts.py`. Änderungen
werden erst nach einem Neustart des Prozesses geladen. Prompt und Zeitanker
werden nicht automatisch optimiert.

## Zeitbezug

Vor jedem Modellaufruf wird der Zeitpunkt der ursprünglichen Telegram-Nachricht
in der lokalen Zeitzone als Datenblock mitgegeben. Ein um 23:58 Uhr gesendetes
„morgen“ bleibt daher auch nach Mitternacht an den ursprünglichen Kalendertag
gebunden.

## Zusammenfassung und Gedächtnis

Die Konsolidierung nutzt einen eigenen Prompt in `modules/prompts.py` und
liefert ein festes JSON-Schema. Die Anwendung vergibt Referenzen, prüft Quellen,
Daten, Uhrzeiten und widersprüchliche Änderungen und wendet den Vorschlag erst
auf den aktiven Stand an, wenn `/summary` bestätigt.

Nach einer erfolgreichen Übernahme wird der bisherige Chatkontext verworfen und
mit dem neuen Stand neu begonnen. Es gibt noch keine Datei-Persistenz und keine
Auslagerung vergangener Zeiträume; beides ist ein späterer Schritt.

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

## Tests

```bash
.venv/bin/python -m unittest discover -v
```

Die Tests verwenden ausschließlich synthetische Daten, Fake-Engines und keine
Telegram-Verbindung. Ein echter Modelltest ist separat und nicht Teil der
Offline-Suite.
