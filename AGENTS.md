# AGENTS.md — g4c-ctx

Telegram-Kalender mit lokaler SQLite-Persistenz und optionaler lokaler
Spracheingabe. Produktsprache Deutsch; Code und IDs englisch.

## Harte Regeln

- `.env`, `.env.*`, Override-Dateien und lokale Varianten niemals lesen, ausgeben,
  loggen, kopieren oder committen. Nur `.env.example` als Namensquelle verwenden.
- **Keine rekursiven Suchen über den Repo-Root ohne Ausschluss von `.env` und
  `.env.*`.** Kein `grep -R`, `rg`, `find -exec` oder Scan, der `.env` erfassen
  kann. Explizite Pfade oder Ausschlüsse verwenden.
- Secrets nur über Prozessvariablen; keine `.env`-Autosuche, kein `load_dotenv`.
- Keine echten Nutzer-/Chat-IDs, Hostnames, IP-Adressen, privaten Pfade, Tokens
  oder Produktionsdaten in Code, Tests, Reports, Logs oder Commits. Platzhalter
  verwenden.
- Keine Produktionslogs, Chatverläufe oder Nutzdaten auslesen.
- Kein Commit, Push, Training, Download, Benchmark, Deployment, Systemd-Eingriff
  oder Merge nach `main` ohne ausdrückliche Freigabe.
- Vor Commit/Push den Datenschutzcheck ausführen:
  `python3 scripts/check_privacy.py --staged` bzw. `--all`.

## Architektur

- Einzige Betriebsart ist der Kalender mit SQLite-Persistenz. Der frühere
  Dienstschalter `--calendar-intent` bleibt kompatibel. Keine Summary.
- `app.py` lädt die Konfiguration aus Prozessvariablen und startet
  `modules/calendar_intent.py`. Alle Updates durchlaufen `modules/telegram_bot.py`.
- Persistenz: `modules/calendar_store.py`, SQLite unter `STATE_DIR/calendar.sqlite3`.
  Schreibaktionen werden vor der Bestätigung atomar gespeichert.
- `/reset` löscht nur den Gesprächsverlauf; Termine bleiben erhalten.
- Gemma interpretiert Sprache, Bezug und Absicht in genau einem Aufruf.
  Keine Freitext-Regexe, Wortlisten, Synonyme oder Zahlworttabellen.
  Parakeet liefert unveränderte Transkripte. Bei Unklarheit kurz nachfragen.
- Python prüft strukturierte Daten, führt Aktionen atomar aus und zeigt
  den echten Kalenderstand einschließlich überlappender Termine an.
  Vergangene abgeschlossene Termine bleiben gespeichert, sind aber nicht
  standardmäßig im Modellkontext.
- Änderungen und Absagen sind nur für IDs erlaubt, die im tatsächlich
  übergebenen Kalenderauszug standen. Sonst wird die gesamte Auswahl verworfen.
- Die Aktion `antworten` darf niemals eine ausgeführte oder gespeicherte
  Kalenderänderung behaupten; Bestätigungen kommen nur aus Python.
- Pro Nutzer ein privater Kalender, pro Gruppe ein gemeinsamer Kalender.
  Erlaubte Mitglieder lesen und bearbeiten gemeinsam. Absender getrennt halten.
- Gruppen nur per Mention, Reply oder Befehl. Voice dort nur per Reply auf den Bot.
- Tests mit synthetischen Daten über `python -m unittest discover -v`.
- Alte Kalenderdateien und Backups nie automatisch öffnen, ändern oder löschen.

## Sicherheit / Verhalten

- Jedes Update läuft durch `_is_allowed`; unbekannte Nutzer, Bots, Kanäle und
  anonyme Absender werden ohne Antwort verworfen.
- Gruppen benötigen gleichzeitig erlaubten Nutzer **und** erlaubte Gruppen-ID;
  leere Gruppenliste sperrt alle Gruppen.
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen. Gruppenantworten sind
  öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
- Telegram wird per Polling genutzt; kein Webhook. Sprache bleibt lokal.
