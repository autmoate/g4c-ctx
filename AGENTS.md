# AGENTS.md — g4c-ctx

Neuer, testgetriebener Textchat-Stand. Produktsprache Deutsch; Code und IDs englisch.

## Harte Regeln
- `.env`, `.env.*`, Override-Dateien und lokale Varianten niemals lesen, ausgeben, loggen, kopieren oder committen. Nur `.env.example` als Namensquelle verwenden.
- Keine echten Nutzer-/Chat-IDs, Hostnames, IP-Adressen, privaten Pfade, Tokens oder Produktionsdaten in Code, Tests, Reports, Logs oder Commits. Platzhalter verwenden.
- Keine Produktionslogs, Chatverläufe oder Nutzdaten auslesen. Keine `.env`-Autosuche, kein `load_dotenv`; nur gezielte Prozessvariablen.
- Kein Commit, Push, Training, Download, Benchmark, Deployment, Systemd-Eingriff oder Merge nach `main` ohne ausdrückliche Freigabe.
- Vor Commit/Push den Datenschutzcheck ausführen: `python3 scripts/check_privacy.py --staged` bzw. `--all`.

## Einstieg
- `app.py` → `modules/telegram_bot.py` → `modules/context.py` → `modules/gemma.py`.
- Summary-Schema und Validierung: `modules/summary.py`.
- Prompts und Zeitformat: `modules/prompts.py`.
- Konfiguration ausschließlich aus Prozessvariablen: `modules/config.py`.
- Lokaler Test: `.venv/bin/python -m unittest discover -v`.

## Aktueller Stand
- Nur Telegram-Textchat mit dem originalen Gemma 4 E2B IT.
- Eine warme Engine pro Prozess; Gespräche getrennt pro Chat, Nutzer und Thema; Inferenz serialisiert.
- Verlauf und konsolidierter Stand nur im RAM. Neustart verwirft beides.
- `/reset`, `/status`, `/summary preview`, `/summary`.
- Summary prüft Quellen, Referenzen, Datum, Uhrzeit und Konflikte; die
  Anwendung vergibt die Terminreferenzen. Vorschau ändert nichts.
- Die inhaltliche Qualität des Originalmodells für Summary-JSON ist noch offen;
  der erste echte Lauf war nicht zuverlässig. `/summary preview` prüfen.
- Noch keine Datei-Persistenz, keine Vergangenheitsauslagerung, kein Kalender,
  keine Erinnerungen, keine Sprache, keine Automatik.
- Telegram-Gruppen: Absender und Gruppe müssen erlaubt sein; Antwort nur auf Ansprache, Reply oder Befehl.

## Datenschutz
- Fail-closed bei fehlendem Token, leerer Nutzerliste oder ungültigen IDs.
- Unbekannte, Bots, Kanäle und anonyme Absender ohne Antwort verwerfen.
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen.
- Gruppenantworten sind öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
