# Experiment: unmittelbare Kalender-Interpretation

Historischer Lauf vor der Bereinigung, 26.12.2026 · synthetische Daten · lokales Gemma 4 E2B IT ·
Kontext 4096, Ausgabe 320 · Europe/Berlin.

Dieser Bericht beschreibt den RAM-Vergleich. Der bereinigte Hauptstand
verwendet SQLite-Persistenz unter `STATE_DIR/calendar.sqlite3`.

## Aufbau

Ein Modellaufruf pro Nachricht. Das Modell erhält:

- den aktuellen synthetischen Kalender,
- Nachrichtenzeit und aufgelöste Tagesdaten,
- den Absender,
- die letzten drei Gesprächsrunden,
- ein kleines JSON-Schema mit den Aktionen eintragen, aendern, absagen,
  anzeigen und antworten.

Python validiert IDs, Datumsbereich, Uhrzeit, Zeiträume und führt die
Operation aus. Es gibt keine Summary, keine Quellennummern und keine
dauerhafte Speicherung.

Synthetischer Ausgangskalender:

    T1 | 23.12.2026–02.01.2027 | Urlaub | Anna
    T2 | 28.12.2026 | 12:00 | Besuch | Oli
    T3 | 04.01.2027 | 09:00 | Beispieltermin | Anna
    T4 | 05.01.2027 | 12:00 | Onlinebesprechung | Oli

## Direkter Verlauf

### Runde 1

Nutzer: „Was steht heute, morgen und übermorgen an?“

Modell/Python: Termine für 26.12.2026–28.12.2026, darunter der laufende
Urlaub und der Besuch am 28.12. um 12:00 Uhr.

Kontext: 1.163 Token.

### Runde 2

Nutzer: „Trag morgen um zehn Werkstatt ein.“

Modell/Python: T5 | 27.12.2026 | 10:00 | Werkstatt | Oli.

Kontext: 1.263 Token.

### Runde 3

Nutzer: „Doch lieber um elf.“

Modell/Python: T5 wird auf 27.12.2026, 11:00 Uhr geändert.

Kontext: 1.334 Token.

### Runde 4

Nutzer: „Was steht morgen an?“

Modell/Python: Termine für 27.12.2026; der geänderte Werkstatt-Termin
erscheint mit 11:00 Uhr. Der laufende Urlaub wird ebenfalls angezeigt.

Kontext: 1.378 Token.

### Runde 5

Nutzer: „Trag am 6. Januar das Kind bei Oma ein und vom 8. bis 10. Januar
einen Aufenthalt bei Oma.“

Modell/Python: zwei neue Termine:

    T6 | 06.01.2027 | Kind bei Oma
    T7 | 08.01.2027–10.01.2027 | Aufenthalt bei Oma

Kontext: 1.490 Token.

### Runde 6

Nutzer: „Am einunddreißigsten Zwölften ist Silvester.“

Modell/Python: T8 | 31.12.2026 | Silvester.

Kontext: 1.631 Token.

### Runde 7

Nutzer: „Lösch den Beispieltermin.“

Modell/Python: T3 (04.01.2027, 09:00 Uhr, Beispieltermin) wird abgesagt.

Kontext: 1.693 Token.

### Runde 8

Nutzer: „Was steht heute an?“

Modell/Python: Termine für 26.12.2026; der laufende Urlaub wird angezeigt.

Kontext: 1.604 Token.

## Gezielte Prüfungen

### Gruppe, zwei Teilnehmer

Anna: „Trag für mich am 2026-12-28 um 09:00 Arzt ein.“
→ T5 | 28.12.2026 | 09:00 | Arzt | Anna.

Oli: „Was steht am 2026-12-28 an?“
→ 28.12.2026: Urlaub (Anna), Arzt (Anna, 09:00), Besuch (Oli, 12:00).

Absender und Besitzer werden getrennt übergeben und gespeichert.

### Reine Frage

„Ist am 2026-12-27 etwas geplant?“
→ Anzeige für 27.12.2026 mit Urlaub; keine Änderung.

### Laufender Zeitraum

„Zeige 2026-12-26 bis 2026-12-26.“
→ Urlaub wird als laufender mehrtägiger Termin angezeigt.

### IDs

„Ändere T5 auf 11:00.“ und „Sag T5 ab.“ ändern bzw. löschen genau T5.

## Parakeet

Lokale TTS-Aufnahmen, danach Parakeet:

- „Trag morgen um zehn Werkstatt ein.“ → identisch; korrekt eingetragen.
- „Doch lieber um elf.“ → identisch; T5 auf 11:00 geändert.
- „Was steht morgen an?“ → identisch; Werkstatt mit 11:00 angezeigt.
- „Trag am sechsten Januar … vom achten bis zehnten Januar …“ →
  Parakeet lieferte „Am 6. Januar … vom 8. bis 10. Januar …“; beide
  Termine wurden korrekt eingetragen.
- „Am einunddreißigsten Zwölften ist Silvester.“ → Parakeet lieferte
  „Am 31.12. ist Silvester“. Das Modell erzeugte daraus zunächst den
  unplausiblen 31.12.3120. Python verwarf die Änderung.

## Fehlgeschlagene Versuche

- Ohne die kompakten Beispiele im Prompt wurden Fragen teilweise als
  „eintragen“ interpretiert und absolute Datumsangaben falsch aufgeteilt.
  Nach den Beispielen funktionierten die hier dokumentierten Kernfälle.
- Die ausgeschriebene Datumsform blieb nicht stabil: In einem Lauf wurde
  „einunddreißigsten Zwölften“ als 31.12.2026 übernommen, in einem anderen
  als 31.01.2027.
- Bei Parakeet-Transkript „Am 31.12.“ erzeugte das Modell 3120-12-31.
  Python lehnte das Datum ab; der Kalender blieb unverändert.
- Eine Ablehnung erzeugt keine Erfolgsmeldung und keinen Termin.

## Befund

- Die sofortige Aktualisierung des kleinen Kalenderstands funktioniert
  für die Kernfälle: Eintragen, Ändern, Absagen, Anzeigen.
- Korrekturen bleiben sichtbar, weil der aktualisierte Kalender bei der
  nächsten Nachricht erneut als Tatsache vorliegt.
- Der Kontext blieb mit 1.163–1.693 von 4.096 Token deutlich unter dem
  Limit; der beobachtete Erinnerungsfehler des reinen Natural-Chat-Pfads
  tritt hier nicht auf.
- Gruppenabsender und Besitzer werden korrekt getrennt.
- Die verbleibende Schwachstelle ist die sprachliche Datumsauflösung des
  E2B, besonders bei ausgeschriebenen oder per Parakeet verkürzten Daten.
  Die technische Validierung verwirft ungültige Daten. Ein formal gültiges,
  aber falsch verstandenes Datum kann übernommen werden.
