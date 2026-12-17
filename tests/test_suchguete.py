"""Findet die Suche das Richtige? Ein fester Satz Fragen an einen kleinen
Bestand. Wer an suche.py oder markdown.py dreht, sieht hier, ob es hilft.

Im Test ohne echtes Embedding-Modell: Bewertet wird die Wortsuche. Mit einem
echten Server zum Vergleich:
    SUCHGUETE_URL=http://…/v1 SUCHGUETE_MODELL=nomic-embed-text
"""
from __future__ import annotations

import os
import uuid

import pytest

from gedaechtnis import bibliothek, einstellungen, suche

from test_bibliothek import _Mensch, _fertig

BESTAND = {
    "Maschine.md": """# Aufstellung
Die Maschine steht auf ebenem, tragfähigem Boden. Rundum bleiben 80 Zentimeter frei.

# Inbetriebnahme
Vor dem ersten Start den Ölstand prüfen und den Not-Aus testen. Die Maschine läuft zehn Minuten ohne Last.

# Wartung
## Ölwechsel
Alle 500 Stunden wechseln. Nur Hydrauliköl HLP 46 verwenden, die Füllmenge beträgt 12 Liter.
## Filter
Den Luftfilter wöchentlich ausblasen und nach 1000 Stunden ersetzen.

# Störungen
| Code | Bedeutung | Abhilfe |
|---|---|---|
| E17 | Überdruck | Ventil V3 öffnen |
| E42 | Übertemperatur | Kühler reinigen |
| E77 | Türkontakt offen | Schutztür schließen |
""",
    "Personal.md": """# Urlaub
Urlaubsanträge gehen spätestens vier Wochen vorher über das Portal an die Teamleitung.

# Krankheit
Eine Krankmeldung kommt am ersten Tag bis neun Uhr. Ab dem dritten Tag ist ein Attest nötig.

# Dienstreisen
Reisekosten werden innerhalb von sechs Wochen abgerechnet. Die Bahn hat Vorrang vor dem Flugzeug.

# Arbeitszeit
Die Kernzeit liegt zwischen 9:30 und 15:00 Uhr. Überstunden werden ausgeglichen, nicht ausgezahlt.
""",
    "Server.md": """# Überblick
Die Maschine app-01 trägt die Anwendungen, db-01 die Datenbank.

# Adressen
| Name | Adresse | Zweck |
|---|---|---|
| app-01 | 10.20.30.40 | Anwendungen |
| db-01 | 10.20.30.41 | PostgreSQL |

# Sicherung
Die Datenbank wird jede Nacht um 02:15 Uhr gesichert. Aufbewahrt werden 30 Tage.

# Neustart
Vor einem Neustart die Nutzer informieren. Danach prüft `systemctl status` die Dienste.
""",
}
# Frage, erwartetes Dokument, ein Stück der richtigen Stelle
FRAGEN = [
    ("Wie oft muss das Öl gewechselt werden?", "Maschine.md", "Alle 500 Stunden"),
    ("Welches Hydrauliköl darf ich nehmen", "Maschine.md", "HLP 46"),
    ("Was bedeutet der Fehler E42?", "Maschine.md", "Kühler reinigen"),
    ("E77", "Maschine.md", "Schutztür"),
    ("Wie viel Platz braucht die Maschine rundum?", "Maschine.md", "80 Zentimeter"),
    ("Urlaub beantragen", "Personal.md", "vier Wochen"),
    ("Ab wann brauche ich ein Attest?", "Personal.md", "dritten Tag"),
    ("Reisekosten abrechnen Frist", "Personal.md", "sechs Wochen"),
    ("Kernzeit", "Personal.md", "9:30"),
    ("10.20.30.41", "Server.md", "db-01"),
    ("Wann läuft die Sicherung der Datenbank", "Server.md", "02:15"),
    ("Wartung Filter", "Maschine.md", "Luftfilter"),
    ("\"ohne Last\" Start", "Maschine.md", "zehn Minuten"),
]


def test_suchguete(c, embed_url):
    if (url := os.environ.get("SUCHGUETE_URL")):
        einstellungen.setzen({"einbettung_url": url, "einbettung_modell": os.environ["SUCHGUETE_MODELL"],
                              "praefix_eintrag": "search_document: ", "praefix_suche": "search_query: "})
    else:
        einstellungen.setzen({"einbettung_url": ""})
    try:
        m = _Mensch(c, f"guete-{uuid.uuid4().hex[:6]}")
        bib, v = m.bib("Bestand", "1")
        for name, text in BESTAND.items():
            m.hoch(v, name, text)
        m.tun("bib_fuer_alle", bib=bib, version="neueste")
        eintraege, _ = bibliothek.waehlen(bibliothek.sicht(m.id, "", ""))
        erster = vorn = 0
        for frage, dok, stelle in FRAGEN:
            t = suche.suchen(m.id, eintraege, frage, 5)
            platz = next((i for i, e in enumerate(t, 1) if e.eintrag.name == dok and stelle in e.text), 0)
            erster += platz == 1
            vorn += 1 <= platz <= 3
            print(f"{platz or '–'}  {frage}")
        print(f"auf Platz 1: {erster}/{len(FRAGEN)}, unter den ersten drei: {vorn}/{len(FRAGEN)}")
        assert vorn == len(FRAGEN) and erster >= len(FRAGEN) - 2
        assert suche.suchen(m.id, eintraege, "", 5) == [] and suche.suchen(m.id, eintraege, "?!", 5) == []
        # Sonderzeichen der Suchsprache dürfen nichts anrichten.
        suche.suchen(m.id, eintraege, "a' | & !(b:* \\ \"offen <-> 'x''", 5)
    finally:
        einstellungen.setzen({"einbettung_url": embed_url, "einbettung_modell": "test-modell",
                              "praefix_eintrag": "", "praefix_suche": ""})
