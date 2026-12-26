# AGENTS.md — g4c-ctx

Testgetriebener Telegram-Chat mit Kalender-Summary und optionaler lokaler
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
- Gemma entscheidet bei Freitext über Absicht, Bezug und Bedeutung. Python
  validiert IDs, Rechte, Daten, Zeitfenster und führt Aktionen aus.
- Keine neuen Regexe, Wortlisten, Synonym- oder Zahlworttabellen zur Deutung
  freier Sprache. Bestehende sprachliche Sonderregeln werden entfernt.
- Zeitraumlisten: Das Modell liefert einen strukturierten Zeitraum, Python
  berechnet und formatiert den Zeitraum aus dem gespeicherten Kalender.
- Ein Modellaufruf pro normalem Dialogschritt. Die Summary bleibt ein separater
  Konsolidierungsschritt.
- Transkripte werden unverändert an Gemma gegeben; keine Zahlwort-Normalisierung
  in Python. Technische Formatprüfungen für IDs, Daten und Persistenz bleiben.
- Bei unklarer Bedeutung fragt der Bot nach, statt eine Regel zu erfinden.

## Einstieg
- Einstieg: `app.py` → `modules/telegram_bot.py` → `modules/context.py` →
  `modules/gemma.py`.
- Summary-Schema/Validierung: `modules/summary.py`; Prompts/Zeitformat:
  `modules/prompts.py`; Markdown-Persistenz: `modules/storage.py`.
- Konfiguration ausschließlich aus Prozessvariablen: `modules/config.py`.
- Lokale Tests: `python -m unittest discover -v`.

## Aktueller Stand
- Originales Gemma 4 E2B IT, ein warmer Prozess, Kontext 4096, Ausgabe 320.
  Thinking und 8192 werden vom Modell nicht unterstützt.
- Telegram-Textchat plus optionale lokale Spracheingabe über Parakeet; keine
  Cloud-STT, keine TTS, keine dauerhafte Audioablage, noch keine Erinnerungen.
- Gespräche getrennt pro Chat/Nutzer; Inferenz serialisiert.
- Chatverlauf und unkonsolidierte Beiträge liegen im RAM; Summary-Stand wird als
  Markdown pro User bzw. Gruppe unter `STATE_DIR/summaries/` gespeichert.
- Dateien: `summary_user_<id>.md`, `summary_group_<id>.md`, jeweils mit `.bak`.
  Atomar schreiben, bei defekter Hauptdatei Backup versuchen, sonst blockieren.
- `/reset` löscht nur RAM und lädt die Datei neu; `/deleteall` löscht Datei und
  Backup erst nach Warnung und `/deleteall confirm` innerhalb von 120 Sekunden.
- `/status`, `/summary preview`, `/summary`; täglich 00:05 und bei 70 % Kontext
  automatische Konsolidierung nur bei Pending; 00:05 ohne Telegram-Nachricht.
- Antworten über 9 Sekunden erhalten eine editierbare Statusnachricht, die durch
  die finale Antwort ersetzt wird; in Gruppen nur bei Fragen/Befehlen.
- Privat: ein Kalender pro User. Gruppe: ein gemeinsamer Kalender pro Gruppe;
  alle erlaubten Mitglieder lesen und schreiben, Owner-Label je Termin.
- Gruppen: Mention, Reply und Befehle bleiben erlaubt. Angesprochene Nachrichten
  erhalten die Antwort aus dem Modellergebnis; kein ✅ für verworfene Aufträge.
  Keine automatischen Gruppenposts.
- Voice: privat direkt; in Gruppen nur als Reply auf den Bot. Das Transkript wird
  als normale Textnachricht an Gemma gegeben, ohne Wrapper-Prompt.
- Parakeet-Worker: `scripts/parakeet_worker.py`; `PARAKEET_PRELOAD=1` lädt ihn
  beim Prozessstart, sonst on-demand.
- Reine Zeitraumlisten (`heute`, `diese Woche`, `nächsten Monat`, `dieses Jahr`,
  `letzte Woche`, ...) beantwortet die Anwendung deterministisch; Chat und
  Rückfragen gehen weiter über das Modell. Vergangene Termine bleiben gespeichert,
  werden aber nicht in Chat-/Summary-Prompts gegeben und in der normalen
  Summary-Anzeige ausgeblendet.
- Summary extrahiert nur Terminänderungen; Notiz/Offen werden nicht mehr vom
  Modell erzeugt. Sie prüft Quellen, Referenzen, Datum, Uhrzeit und Konflikte;
  die Anwendung vergibt Terminreferenzen. Vorschau ändert nichts.
- Inhaltliche Qualität des Originalmodells für Summary-JSON ist begrenzt; der
  erste echte Lauf war nicht zuverlässig. `/summary preview` prüfen.

## Sicherheit / Verhalten
- Jedes Update läuft durch `_is_allowed`; unbekannte Nutzer, Bots, Kanäle und
  anonyme Absender werden ohne Antwort verworfen.
- Gruppen benötigen gleichzeitig erlaubten Nutzer **und** erlaubte Gruppen-ID;
  leere Gruppenliste sperrt alle Gruppen.
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen. Gruppenantworten sind
  öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
- Telegram wird per Polling genutzt; kein Webhook. Sprache bleibt lokal.

## To-do
- Echten Telegram-Smoke-Test durchführen: Privat, Gruppe, Voice.
- Erinnerungen implementieren.
