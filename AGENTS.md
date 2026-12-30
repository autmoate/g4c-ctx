# AGENTS.md — g4c-ctx development

Lokaler deutschsprachiger Telegram-Chat mit Gemma 4 E2B IT, optionaler lokaler
Spracherkennung über Parakeet und unabhängiger Duckling-Zeitanalyse.
Produktsprache Deutsch; Code und IDs englisch.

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

- `app.py` lädt Konfiguration, initialisiert Engine, Kontextmanager, Duckling
  und Parakeet einmalig und startet `modules/telegram_bot.py`.
- `modules/prompts.py` enthält den einzigen Systemprompt. Keine zusätzlichen
  fachlichen Instruktionen, Datumsinformationen oder Ausgabevorgaben.
- `modules/context.py` verwaltet native LiteRT-Konversationen im RAM, getrennt
  nach privatem Nutzer und Gruppe. Bei Überlauf werden älteste vollständige
  Gesprächszüge entfernt.
- `modules/gemma.py` ist die unveränderte LiteRT-LM-Anbindung. Runtime-Werte:
  4.096 Kontext, 320 Ausgabetoken, Thinking aus, spekulatives Decoding aus,
  Constrained Decoding aus, kein Response-Format, kein Tool-Calling.
- `modules/duckling.py` ist ein lokaler HTTP-Client ohne Redirects und ohne
  Proxy. `modules/time_resolver.py` normalisiert Duckling-Rohdaten
  deterministisch. Beide sind unabhängig vom Gemma-Kontext.
- `modules/telegram_bot.py` enthält Transport, Berechtigungen, Adressierung,
  Befehle und den gemeinsamen Text-/Sprachpfad. Keine Modellaufrufe für
  administrative Befehle.
- `modules/diagnostics.py` enthält ausschließlich Testhinweis und kompakte
  Zeitdiagnose. Keine Klassifikation.
- `modules/stt.py` und `scripts/parakeet_worker.py` liefern unveränderte lokale
  Transkripte. Kein Cloud-STT.
- Es gibt keine Intent-Klassifikation, keine Persistenz, keinen Scheduler, keine
  automatische Erinnerung und keine Zustellung.

## Entwicklung

- `main` und `runtime-v1` sind der stabile Referenzstand. Der
  Entwicklungsbranch ändert sie nicht.
- Jedes Experiment startet vom ausdrücklich freigegebenen Referenzstand.
- Die abgenommene Runtime-Basis, der Systemprompt und die dokumentierten
  Runtime-Werte bleiben unverändert.
- Keine stillen Änderungen an Runtime, Sampling, Ausgabelimit, Kontextmanagement
  oder Systemprompt.
- Keine selbst entwickelten Sprach-Regexe, Zahlworttabellen oder
  Einzelfallheuristiken.
- KISS und geringer Wartungsaufwand. Keine zusätzlichen Features ohne Auftrag.

## Sicherheit / Verhalten

- Jedes Update läuft durch `_is_allowed`; unbekannte Nutzer, Bots, Kanäle und
  anonyme Absender werden ohne Antwort verworfen.
- Gruppen benötigen gleichzeitig erlaubten Nutzer und erlaubte Gruppen-ID;
  leere Gruppenliste sperrt alle Gruppen.
- Gruppenbefehle benötigen `@botname` oder eine direkte Antwort auf den Bot.
  Unadressierte Gruppen-Voice wird vor jedem Download verworfen.
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen. Gruppenantworten sind
  öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
- Telegram wird per Polling genutzt; kein Webhook. Sprache bleibt lokal.
- Pro Bot-Token darf nur ein Polling-Prozess laufen. Der Dienst wird manuell
  gestartet und nicht aktiviert.
