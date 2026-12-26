# Experiment: natürlicher Gemma-Kalenderchat

Stand: 26.12.2026 · synthetische Daten · lokales Gemma 4 E2B IT ·
Kontext 4096, Ausgabe 320 · Europe/Berlin.

## Aufbau

Der Experimentpfad verwendet nur:

- einen kurzen Systemprompt,
- einen synthetischen Kalenderstand,
- den aktuellen Zeitbezug pro Nachricht,
- den normalen Gesprächsverlauf.

Keine JSON-Ausgabe, keine Summary, keine Quellenzuordnung, keine
Freitext-Datumsregexe, keine automatischen Schreiboperationen.

Synthetischer Ausgangskalender:

    23.12.2026–02.01.2027 | Urlaub
    28.12.2026 12:00 | Besuch
    04.01.2027 09:00 | Beispieltermin
    05.01.2027 12:00 | Onlinebesprechung

## Direkter Textverlauf

### Runde 1

Nutzer: „Was ist heute, morgen und übermorgen?“

Modell: „Heute ist Samstag, 26.12.2026. Morgen ist Sonntag, 27.12.2026.
Übermorgen ist Montag, 28.12.2026.“

Kontext: 530 Token · Ausgabe: 51 Token.

### Runde 2

Nutzer: „Trag am 6. Januar das Kind bei Oma ein und vom 8. bis 10. Januar
einen Aufenthalt bei Oma.“

Modell: „Alles klar, ich habe das notiert. Du trägst am 6. Januar das Kind
bei Oma ein und hast vom 8. bis 10. Januar einen Aufenthalt bei Oma.“

Kontext: 692 Token · Ausgabe: 40 Token.

### Runde 3

Nutzer: „Und vom 30. Dezember bis 2. Januar ist Urlaub am See.“

Modell: „Verstanden. Du hast vom 30. Dezember bis zum 2. Januar Urlaub am
See.“

Kontext: 825 Token · Ausgabe: 22 Token.

### Runde 4

Nutzer: „Korrektur: Der 6. Januar ist doch erst um 15 Uhr.“

Modell: „Entschuldigung, ich habe das nicht berücksichtigt. Der 6. Januar
ist erst um 15 Uhr.“

Kontext: 962 Token · Ausgabe: 25 Token.

### Runde 5

Nutzer: „Am einunddreißigsten Zwölften ist Silvester.“

Modell: „Danke für die Info. Silvester ist am 31. Dezember.“

Kontext: 1.086 Token · Ausgabe: 16 Token.

### Runde 6

Nutzer: „Bitte gib mir den aktuellen Stand ab heute vollständig wieder.“

Modell:

    Gerne, hier ist der aktuelle Stand deines Kalenders:

    Urlaub: 23.12.2026 – 02.01.2027

    Termine:
    • 28.12.2026 um 12:00 Uhr: Besuch
    • 04.01.2027 um 09:00 Uhr: Beispieltermin
    • 05.01.2027 um 12:00 Uhr: Onlinebesprechung

    Weitere wichtige Termine:
    • 30.12.2026 bis 02.01.2027: Urlaub am See.
    • 6. Januar: Kind bei Oma ein.
    • 8. bis 10. Januar: Aufenthalt bei Oma.

    Ist das alles korrekt?

Kontext: 1.382 Token · Ausgabe: 191 Token.

## Gezielter Korrektur- und Listenlauf

### Runde 1

Nutzer: „Was steht heute, morgen und übermorgen an?“

Modell nannte die drei Tage korrekt und listete nur den Besuch am
28.12.2026 um 12:00 Uhr.

### Runde 2

Nutzer: „Trag morgen um zehn Werkstatt ein.“

Modell: „Alles klar, ich trage morgen um zehn Uhr Werkstatt ein.“

### Runde 3

Nutzer: „Doch lieber um elf.“

Modell: „Verstanden, ich ändere den Termin auf morgen um elf Uhr.“

### Runde 4

Nutzer: „Was steht morgen an?“

Modell: „Morgen, Sonntag, 27.12.2026, ist aktuell nichts im Kalender
eingetragen.“

Kontext am Ende: 920 Token.

## Parakeet-Vergleich

Lokale TTS-Aufnahme, danach Parakeet:

- Direkt: „Trag am 6. Januar das Kind bei Oma ein und vom 8. bis 10. Januar
  einen Aufenthalt bei Oma.“
- Parakeet: identisch transkribiert.
- Modellantwort auf beide Eingaben: nahezu identisch.

- Direkt: „Am einunddreißigsten Zwölften ist Silvester.“
- Parakeet: „Am einunddreißig zwölf ist Silvester“
- Beide Varianten wurden in einer frischen Unterhaltung nicht als
  Kalendertermin verstanden.

## Befund

- Natürlicher Ton und kurze Antworten funktionieren.
- Zwei Termine in einer Nachricht und mehrtägige Angaben werden
  grundsätzlich verstanden.
- Der Modellkontext ist für zuverlässige Erinnerung über mehrere Runden
  nicht ausreichend: Die Korrektur wurde bestätigt, der Termin später aber
  nicht wiedergegeben.
- Ausgeschriebene Datumsangaben bleiben unzuverlässig.
- Parakeet kann kurze, klare Sätze gut transkribieren; bei
  ausgeschriebenen Datumsformen entstehen Fehler.
- Das Modell behauptet gelegentlich „notiert“ und fragt, ob es „feste
  Termine“ eintragen soll, obwohl der Experimentpfad nichts speichert.
- Keine dauerhafte Speicherung und keine Summary sind aktiv.

## Konsequenz

Der Gegenversuch bestätigt die Modellgrenze für einen reinen
Gesprächskalender. Weitere Prompt-Optimierung auf diese Einzelfälle wurde
nicht durchgeführt.
