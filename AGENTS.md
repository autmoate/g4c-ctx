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
- Chatverlauf und unkonsolidierte Beiträge liegen im RAM; Summary-Stand wird als
  Markdown pro User bzw. Gruppe unter `STATE_DIR/summaries/` gespeichert.
- Dateien: `summary_user_<id>.md`, `summary_group_<id>.md`, jeweils mit `.bak`.
  Atomar schreiben, bei defekter Hauptdatei Backup versuchen, sonst blockieren.
- `/reset` löscht nur RAM und lädt die Datei neu; `/deleteall` löscht Datei und
  Backup erst nach Warnung und `/deleteall confirm` innerhalb von 120 Sekunden.
- `/status`, `/summary preview`, `/summary`; täglich 00:05 und bei 70 % Kontext
  automatische Konsolidierung nur bei Pending; 00:05 ohne Telegram-Nachricht.
- Antworten über 9 Sekunden erhalten eine editierbare Statusnachricht, die
  durch die finale Antwort ersetzt wird; in Gruppen nur bei Fragen/Befehlen.
- Summary prüft Quellen, Referenzen, Datum, Uhrzeit und Konflikte; die
  Anwendung vergibt die Terminreferenzen. Vorschau ändert nichts.
- Die inhaltliche Qualität des Originalmodells für Summary-JSON ist noch offen;
  der erste echte Lauf war nicht zuverlässig. `/summary preview` prüfen.
- Kein Init-Modellaufruf; die Engine bleibt always-on, Summary-Dateien werden
  beim ersten Zugriff geladen.
- Privat: ein Kalender pro User. Gruppe: ein gemeinsamer Kalender pro Gruppe;
  alle erlaubten Mitglieder lesen und schreiben, Owner-Label je Termin.
- Gruppen: Mention, Reply und Befehle bleiben erlaubt. Aussagen werden mit ✅
  quittiert; Fragen/Befehle erhalten Text. Keine automatischen Gruppenposts.
- Lokale Spracheingabe optional über Parakeet; bei `PARAKEET_PRELOAD=1` beim
  Dienststart geladen, sonst on-demand. Transkript geht als
  möglicherweise fehlerhafte Eingabe an Gemma und wird dort im Dialog
  zusammengefasst/korrigiert. Keine TTS, keine Cloud, keine dauerhafte Audioablage.
- Thinking und 8192 sind mit dem aktuellen Modell nicht verfügbar; Default
  bleibt 4096 und Thinking aus.
- Noch keine Erinnerungen und keine weitere Automatik.

## Datenschutz
- Fail-closed bei fehlendem Token, leerer Nutzerliste oder ungültigen IDs.
- Unbekannte, Bots, Kanäle und anonyme Absender ohne Antwort verwerfen.
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen.
- Gruppenantworten sind öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
