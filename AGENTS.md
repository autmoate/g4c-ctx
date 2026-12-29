# AGENTS.md — g4c-ctx Timer

Telegram-Timer mit lokaler SQLite-Persistenz und optionaler lokaler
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

- Einzige Betriebsart ist der Timer mit SQLite-Persistenz.
- `app.py` lädt die Konfiguration aus Prozessvariablen und startet
  `modules/timer_bot.py`.
- Persistenz: `modules/timers_store.py`, SQLite unter `STATE_DIR/timers.sqlite3`.
- Jede adressierte Text- oder Sprachnachricht erzeugt einen Entwurf. Der
  vollständige Nachrichtentext beziehungsweise das Parakeet-Transkript bleibt
  der Timerinhalt. Gemma liefert höchstens einen optionalen Zeitvorschlag.
  Keine Freitext-Regexe, Wortlisten, Synonyme oder Zahlworttabellen.
- Ungültige, fehlende oder abgeschnittene Modellantworten führen zu einer
  offenen Zeitauswahl. Die manuelle Bedienung funktioniert ohne Modell.
- Schreibende Aktionen werden erst nach ausdrücklicher Bestätigung gespeichert.
  Entwürfe sind an Chat, Ersteller und Ablauf gebunden; Ändern und Löschen
  gespeicherter Timer ist nur für den Ersteller möglich.
- Der Scheduler im Bot-Prozess versendet fällige Timer ohne Modellaufruf.
  Die Zustellung ist at-least-once; gelöschte oder verschobene Timer werden vor
  dem Versand erneut geprüft.
- Parakeet liefert unveränderte Transkripte. Kein allgemeiner Chat und keine
  Intent-Klassifikation.
- Tests mit synthetischen Daten über `python -m unittest discover -v`.

## Sicherheit / Verhalten

- Jedes Update läuft durch `_is_allowed`; unbekannte Nutzer, Bots, Kanäle und
  anonyme Absender werden ohne Antwort verworfen.
- Gruppen benötigen gleichzeitig erlaubten Nutzer **und** erlaubte Gruppen-ID;
  leere Gruppenliste sperrt alle Gruppen.
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen. Gruppenantworten sind
  öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
- Telegram wird per Polling genutzt; kein Webhook. Sprache bleibt lokal.
- Pro Bot-Token darf nur ein Polling-Prozess laufen. Der Timerdienst wird
  manuell gestartet und nicht aktiviert.
