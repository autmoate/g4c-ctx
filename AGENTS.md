# AGENTS.md — g4c-ctx

Lokaler deutschsprachiger Telegram-Chat mit Gemma 4 E2B IT, optionaler lokaler
Spracherkennung über Parakeet, unabhängiger Duckling-Zeitanalyse, SQLite und
einem Scheduler im selben Bot-Prozess. Produktsprache Deutsch; Code und IDs
englisch.

## Harte Regeln

- `.env`, `.env.*`, Override-Dateien und lokale Varianten niemals lesen, ausgeben,
  loggen, kopieren oder committen. Nur `.env.example` als Namensquelle verwenden.
- Keine rekursiven Suchen über den Repo-Root ohne Ausschluss von `.env` und
  `.env.*`. Kein Scan, der Secrets erfassen und ausgeben kann.
- Secrets nur über Prozessvariablen; keine `.env`-Autosuche, kein `load_dotenv`.
- Keine echten Nutzer-/Chat-IDs, Hostnames, IP-Adressen, privaten Pfade, Tokens
  oder Produktionsdaten in Code, Tests, Reports, Logs oder Commits. Platzhalter
  verwenden.
- Keine Produktionslogs, Chatverläufe oder Nutzdaten auslesen.
- Vor Commit/Push den Datenschutzcheck ausführen:
  `python3 scripts/check_privacy.py --staged` bzw. `--all`.
- Kein Push, Merge, Training, Modellwechsel oder Systemd-Eingriff ohne
  ausdrückliche Freigabe.
- Duckling und Parakeet müssen lokal über Loopback erreichbar sein.

## Architektur

- `app.py` initialisiert Engine, Kontextmanager, Duckling, SQLite, Entwürfe und
  Parakeet einmalig und startet `modules/telegram_bot.py`.
- `modules/prompts.py` enthält den einzigen Systemprompt. Keine zusätzlichen
  verdeckten Prompts, Ausgabeprotokolle oder fachlichen Instruktionen.
- `modules/context.py` verwaltet native LiteRT-Konversationen im RAM, getrennt
  nach privatem Nutzer und Gruppe. Bei Überlauf werden älteste vollständige
  Gesprächszüge entfernt.
- `modules/gemma.py` ist die unveränderte LiteRT-LM-Anbindung. Runtime-Werte:
  4.096 Kontext, 320 Ausgabetoken, Thinking aus, spekulatives Decoding aus,
  Constrained Decoding aus, kein Response-Format, kein Tool-Calling.
- `modules/duckling.py` ist ein lokaler HTTP-Client ohne Redirects und ohne
  Proxy. `modules/time_resolver.py` normalisiert Duckling-Rohdaten
  deterministisch. Beide sind unabhängig vom Gemma-Kontext.
- `modules/reminder_store.py` ist die einzige SQLite-Persistenz für bestätigte
  Erinnerungen, offene Listen und die 7-Tage-Bereinigung zugestellter Zeilen.
  `modules/reminders.py` enthält kurzlebige Entwürfe, Callback-Daten,
  Ein-Klick-/Textänderungs-/Übersichtslogik, Formatierung und den asynchronen
  Scheduler.
- `modules/telegram_bot.py` enthält Transport, Berechtigungen, Adressierung,
  Befehle, Callback-Prüfung und den gemeinsamen Text-/Sprachpfad. Keine
  Modellaufrufe für administrative Befehle oder Buttoninteraktionen.
- `modules/speakers.py` enthält ausschließlich das flüchtige, bereinigte
  Sprecherregister für Gruppen; keine Persistenz und keine Telegram-IDs im
  Modelltext.
- `modules/diagnostics.py` enthält ausschließlich die kompakte Zeitdiagnose.
- `modules/local_http.py` baut lokale HTTP-Opener ohne Proxy und Redirects.
- `modules/stt.py` und `scripts/parakeet_worker.py` liefern unveränderte lokale
  Transkripte. Kein Cloud-STT.
- Es gibt keine Intent-Klassifikation, keinen MiniLM, kein ONNX, keine
  Kalenderfunktion, keine Wiederholungen und keine automatische Schreibaktion.

## Erinnerungen

- Eine Schaltfläche ist nur bei eindeutigem, zukünftigem `resolved`-Zeitpunkt
  mit Zeitfragment erlaubt.
- Der gespeicherte Text ist die ursprüngliche Nutzereingabe beziehungsweise das
  unveränderte Transkript. Keine Modelltitel, keine semantische Umformulierung.
- Keine Datenbankänderung vor ausdrücklicher Bestätigung.
- Entwürfe sind an Chat, Nutzer, Forenthema, ursprüngliche Nachricht und
  Botnachricht gebunden, höchstens zehn Minuten gültig und nur im RAM.
- Callback-Daten enthalten nur Aktionskennung und undurchsichtige Referenz.
- Bestätigungen sind einmalig; `draft_token` ist in SQLite eindeutig.
- Entwürfe und bestätigte Erinnerungen sind getrennt. `/reset` löscht keine
  bestätigten Erinnerungen.
- `/erinnerungen` liest offene Einträge direkt aus SQLite, paginiert und erlaubt
  Löschen nur durch den Ersteller nach Bestätigung.
- Textänderung erfolgt ausschließlich als Antwort auf die Vorschau und ohne
  Gemma-/Duckling-Aufruf; der Zeitpunkt bleibt unverändert.
- Der Scheduler läuft im selben Bot-Prozess. Kein Cronjob, kein zweiter Poller,
  kein weiterer Daemon. Temporäre Fehler werden ohne feste Endgrenze mit
  Backoff bis fünf Minuten wiederholt; permanente Fehler werden terminal.
- Zugestellte Erinnerungen werden nach sieben Tagen anhand von `sent_at`
  entfernt; offene und fehlgeschlagene Einträge bleiben erhalten.
- Zustellungen prüfen die aktuellen Allowlisten erneut.
- At-least-once zwischen Telegram-Versand und `sent_at` ist dokumentiert.

## Sicherheit / Verhalten

- Jedes Update läuft durch `_is_allowed`; unbekannte Nutzer, Bots, Kanäle und
  anonyme Absender werden ohne Antwort verworfen.
- Gruppen benötigen gleichzeitig erlaubten Nutzer und erlaubte Gruppen-ID;
  leere Gruppenliste sperrt alle Gruppen.
- Gruppenbefehle benötigen `@botname` oder eine direkte Antwort auf den Bot.
  Unadressierte Gruppen-Voice wird vor jedem Download verworfen.
- Jeder Callback prüft tatsächlichen Absender, Chat, Gruppe, Ersteller,
  Botnachricht, Entwurfsstatus und Ablauf.
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen. Gruppenantworten sind
  öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
- Telegram wird per Polling genutzt; kein Webhook. Sprache bleibt lokal.
- Pro Bot-Token darf nur ein Polling-Prozess laufen. Der Dienst wird manuell
  gestartet und nicht aktiviert.

## Entwicklung

- `main` und `runtime-v1` sind der stabile Referenzstand. Der
  Entwicklungsbranch ändert sie nicht.
- Jedes Experiment startet vom ausdrücklich freigegebenen Referenzstand.
- Die abgenommene Runtime-Basis und der Systemprompt werden nicht still
  verändert.
- Keine stillen Änderungen an Sampling, Ausgabelimit, Kontextmanagement oder
  Modell.
- Keine selbst entwickelten Sprach-Regexe, Zahlworttabellen oder
  Einzelfallheuristiken.
- KISS und geringer Wartungsaufwand. Keine zusätzlichen Features ohne Auftrag.
