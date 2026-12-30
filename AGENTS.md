# AGENTS.md — g4c-ctx runtime base

Minimaler lokaler Telegram-Chat mit Gemma 4 E2B IT und optionaler lokaler
Spracherkennung über Parakeet. Produktsprache Deutsch; Code und IDs englisch.

## Harte Regeln

- `.env`, `.env.*`, Override-Dateien und lokale Varianten niemals lesen, ausgeben,
  loggen, kopieren oder committen. Nur `.env.example` als Namensquelle verwenden.
- Keine rekursiven Suchen über den Repo-Root ohne Ausschluss von `.env` und
  `.env.*`. Kein `grep -R`, `rg`, `find -exec` oder Scan, der `.env` erfassen kann.
- Secrets nur über Prozessvariablen; keine `.env`-Autosuche, kein `load_dotenv`.
- Keine echten Nutzer-/Chat-IDs, Hostnames, IP-Adressen, privaten Pfade, Tokens
  oder Produktionsdaten in Code, Tests, Reports, Logs oder Commits. Platzhalter
  verwenden.
- Keine Produktionslogs, Chatverläufe oder Nutzdaten auslesen.
- Vor Commit/Push den Datenschutzcheck ausführen:
  `python3 scripts/check_privacy.py --staged` bzw. `--all`.
- Kein Push, Merge, Training, Download, Benchmark oder Systemd-Eingriff ohne
  ausdrückliche Freigabe.

## Architektur

- Einzige Betriebsart ist der natürliche Gemma-Chat ohne Fachlogik.
- `app.py` lädt Konfiguration, initialisiert Engine, Kontextmanager und Parakeet
  einmalig und startet `modules/telegram_bot.py`.
- `modules/prompts.py` enthält den einzigen Systemprompt. Keine zusätzlichen
  fachlichen Instruktionen, Datumsinformationen oder Ausgabevorgaben.
- `modules/context.py` verwaltet native LiteRT-Konversationen im RAM, getrennt
  nach privatem Nutzer und Gruppe. Bei Überlauf werden älteste vollständige
  Gesprächszüge entfernt und die Konversation sauber rekonstruiert.
- `modules/gemma.py` ist die unveränderte LiteRT-LM-Anbindung. Modell:
  Gemma 4 E2B IT, Runtime: LiteRT-LM 0.20.1, Backend: CPU/XNNPACK. Runtime-Werte:
  4.096 Kontext, 320 Ausgabetoken, Thinking aus, spekulatives Decoding aus,
  Constrained Decoding aus, kein Response-Format, kein Tool-Calling.
- `modules/telegram_bot.py` enthält Transport, Berechtigungen, Adressierung,
  Befehle und den gemeinsamen Text-/Sprachpfad. Keine Modellaufrufe für
  administrative Befehle.
- `modules/stt.py` und `scripts/parakeet_worker.py` liefern unveränderte lokale
  Transkripte. Kein Cloud-STT.
- Es gibt keine Timer-, Reminder-, Kalender-, Duckling-, SQLite-, Scheduler- oder
  Summary-Pfade.

## Entwicklung

- `main` ist der stabile, abgenommene Grundstand. `runtime-v1` ist der
  unveränderliche Ausgangspunkt und wird nicht nachträglich verändert.
- Die abgenommene Runtime-Basis, der Systemprompt und die dokumentierten
  Runtime-Werte bleiben unverändert.
- Jedes Experiment startet vom jeweils ausdrücklich freigegebenen Referenzstand.
- Pro Experiment eine klar formulierte Hypothese und möglichst nur eine
  veränderte Einflussgröße.
- Vergleiche nur unter identischen Testbedingungen und dokumentierten
  Referenzwerten (Median 2,511 s, p95 3,850 s, ca. 2,0 GB gemeinsam).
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
- Keine Nachrichteninhalte, IDs oder Token-URLs loggen. Gruppenantworten sind
  öffentlich sichtbar; niemals private Chat-Inhalte in Gruppen ausgeben.
- Telegram wird per Polling genutzt; kein Webhook. Sprache bleibt lokal.
- Pro Bot-Token darf nur ein Polling-Prozess laufen. Der Dienst wird manuell
  gestartet und nicht aktiviert.
