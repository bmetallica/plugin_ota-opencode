"""Dokumente: auslesen, schwärzen, freigeben, durchsuchen — und was nicht geht.

Die Dateien entstehen hier mit denselben Bibliotheken, die sie lesen; ein
PDF von Hand, mit und ohne Textschicht.
"""
from __future__ import annotations

import functools
import io
import time
import uuid
import zipfile

import pytest

from gedaechtnis import auslesen, bibliothek, dokumente, filter, markdown, mcp_dienst, suche

from conftest import _ansicht, _dienst, _mcp, _platz


def _pdf(text: str | None) -> bytes:
    """Ein PDF mit einer Seite; ohne Text wie ein Scan."""
    inhalt = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objekte = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(inhalt)).encode() + b" >>\nstream\n" + inhalt + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    aus = io.BytesIO()
    aus.write(b"%PDF-1.4\n")
    stellen = []
    for i, o in enumerate(objekte, 1):
        stellen.append(aus.tell())
        aus.write(f"{i} 0 obj\n".encode() + o + b"\nendobj\n")
    xref = aus.tell()
    aus.write(f"xref\n0 {len(objekte) + 1}\n0000000000 65535 f \n".encode())
    for s in stellen:
        aus.write(f"{s:010d} 00000 n \n".encode())
    aus.write(f"trailer\n<< /Size {len(objekte) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return aus.getvalue()


@functools.lru_cache  # im ZIP stecken Zeitstempel: zweimal gebaut wäre nicht derselbe Inhalt
def _docx() -> bytes:
    import docx
    d = docx.Document()
    d.add_heading("Urlaubsregelung", level=1)
    d.add_paragraph("Urlaub wird spätestens vier Wochen vorher im Portal beantragt.")
    d.add_heading("Zugang", level=1)
    d.add_paragraph("Testzugang: password=Sommer2026Geheim!")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Team", "Ansprechpartner"
    t.cell(1, 0).text, t.cell(1, 1).text = "Kartografie", "Frau Lindqvist"
    aus = io.BytesIO()
    d.save(aus)
    return aus.getvalue()


def _xlsx() -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Server"
    ws.append(["Name", "Adresse", "Zweck"])
    ws.append(["geoserver", "10.20.30.40", "WMS-Dienste der Landesvermessung"])
    aus = io.BytesIO()
    wb.save(aus)
    return aus.getvalue()


def _odt() -> bytes:
    from odf.opendocument import OpenDocumentText
    from odf.text import H, P
    d = OpenDocumentText()
    d.text.addElement(H(outlinelevel=1, text="Namenskonvention"))
    d.text.addElement(P(text="Layer heißen immer klein mit Unterstrich, etwa flurstuecke_alt."))
    aus = io.BytesIO()
    d.save(aus)
    return aus.getvalue()


def _pptx() -> bytes:
    from pptx import Presentation
    p = Presentation()
    folie = p.slides.add_slide(p.slide_layouts[1])
    folie.shapes.title.text = "Roadmap"
    folie.placeholders[1].text = "Im dritten Quartal kommt die Vektorkachel-Auslieferung."
    aus = io.BytesIO()
    p.save(aus)
    return aus.getvalue()


def _hoch(c, kopf, name: str, daten: bytes):
    return c.post("/ansicht/dokument", headers={**kopf, "X-Dateiname": name}, content=daten)


def _warten(c, kopf, n: int) -> list[dict]:
    """Bis n Dokumente fertig oder gescheitert sind."""
    m = kopf["X-OTA-Nutzer"]
    for _ in range(150):
        liste = dokumente.liste(m)
        if sum(d["status"] in ("fertig", "fehler") for d in liste) >= n:
            return liste
        time.sleep(0.2)
    pytest.fail(f"nicht verarbeitet: {[(d['name'], d['status']) for d in dokumente.liste(m)]}")


def _scan() -> bytes:
    """Ein Bild von Text als PDF, wie vom Scanner."""
    from PIL import Image, ImageDraw, ImageFont
    bild = Image.new("RGB", (1654, 2339), "white")
    ImageDraw.Draw(bild).text((150, 200), "Die Ölstände sind wöchentlich zu prüfen.\n"
                              "Der Grenzwert beträgt 85 Grad.", fill="black",
                              font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 34))
    aus = io.BytesIO()
    bild.save(aus, "PDF", resolution=200)
    return aus.getvalue()


def test_auslesen_formate():
    seiten = auslesen.auslesen(_docx(), "docx")
    assert [s["quelle"] for s in seiten] == ["Urlaubsregelung", "Zugang"]
    assert "vier Wochen" in seiten[0]["text"] and seiten[0]["text"].startswith("# Urlaubsregelung")
    assert "| Kartografie | Frau Lindqvist |" in seiten[1]["text"]  # Tabellen bleiben Tabellen
    blatt = auslesen.auslesen(_xlsx(), "xlsx")[0]
    assert blatt["quelle"] == "Blatt Server" and "| geoserver | 10.20.30.40 |" in blatt["text"]
    assert "flurstuecke_alt" in auslesen.auslesen(_odt(), "odt")[0]["text"]
    folie = auslesen.auslesen(_pptx(), "pptx")[0]
    assert folie["quelle"] == "Folie 1" and "Vektorkachel" in folie["text"]
    assert auslesen.auslesen(_pdf("Hallo aus dem PDF mit genug Text darin"), "pdf")[0]["quelle"] == "S. 1"
    with pytest.raises(auslesen.Fehler, match="Kein Text"):
        auslesen.auslesen(_pdf(None), "pdf")
    md = auslesen.auslesen(b"# Eins\nerster\n## Zwei\nzweiter\n### Drei\n```\n# kein Kapitel\n```", "md")
    assert [s["quelle"] for s in md] == ["Eins", "Zwei"] and "# kein Kapitel" in md[1]["text"]
    html = auslesen.auslesen(b"<html><script>x()</script><h1>Kopf</h1><p>Inhalt</p></html>", "html")[0]
    assert "Inhalt" in html["text"] and "x()" not in html["text"]
    assert "| a | b |" in auslesen.auslesen(b"a;b\n1;2\n3;4", "csv")[0]["text"]
    with pytest.raises(auslesen.Fehler):
        auslesen.auslesen(b"kein PDF", "pdf")


def test_texterkennung():
    s = auslesen.auslesen(_scan(), "pdf")[0]
    assert s["quelle"] == "S. 1" and "Ölstände" in s["text"] and "85" in s["text"] and "|" not in s["text"]


def test_leere_pdf_seiten_behalten_ihre_nummer():
    seiten = [{"nr": 1, "quelle": "S. 1", "text": "# Wartung\n\nerstens"}, {"nr": 3, "quelle": "S. 3", "text": "drittens"}]
    a = markdown.abschnitte(seiten)
    # Das Kapitel geht über die Seitengrenze weiter.
    assert [(x.seite, x.pfad) for x in a] == [(1, ["Wartung"]), (3, ["Wartung"])]


def test_zip_bombe_wird_abgewiesen():
    aus = io.BytesIO()
    with zipfile.ZipFile(aus, "w", zipfile.ZIP_DEFLATED) as z:
        with z.open("word/document.xml", "w") as f:
            null = b"\0" * (1 << 20)
            for _ in range(auslesen.ZIP_GRENZE // len(null) + 2):
                f.write(null)
    with pytest.raises(auslesen.Fehler, match="zu groß"):
        auslesen.auslesen(aus.getvalue(), "docx")


def test_schwaerzen():
    text, n = filter.schwaerzen("Login mit password=Sommer2026Geheim! und ghp_" + "a1" * 15)
    assert n == 2 and "Sommer2026" not in text and "ghp_" not in text


def test_abschnitte():
    text = "# Buch\n\n## Eins\n\n" + "Satz eins. " * 120 + "\n\n## Zwei\n\n" + "Satz zwei. " * 20
    a = markdown.abschnitte([{"quelle": "", "text": text}])
    assert a[-1].pfad == ["Buch", "Zwei"] and a[-1].text.startswith("## Zwei")
    assert all(len(x.text) <= markdown.GROSS + 50 for x in a)
    # Eine lange Tabelle: der Kopf steht über jedem Teil.
    t = markdown.tabelle([["Name", "Wert"]] + [[f"Zeile {i}", "x" * 40] for i in range(300)])
    a = markdown.abschnitte([{"quelle": "", "text": t}])
    assert len(a) > 5 and all(x.text.startswith("| Name | Wert |") for x in a)
    # Code bleibt eingezäunt, auch geteilt.
    a = markdown.abschnitte([{"quelle": "", "text": "```py\n" + "zeile = 1\n" * 600 + "```"}])
    assert len(a) > 1 and all(x.text.startswith("```py") and x.text.endswith("```") for x in a)
    # Nichts geht verloren, auch nicht aus einer Riesenzeile.
    a = markdown.abschnitte([{"quelle": "", "text": "wort " * 4000}])
    assert sum(x.text.count("wort") for x in a) == 4000


def test_bibliothek_freigabe_und_suche(c):
    m = str(uuid.uuid4())
    platz, token = _platz(c, m, "greta")
    _mcp(c, token, "memory_recall", ota_sitzung="ses_D1")
    _mcp(c, token, "memory_recall", ota_sitzung="ses_D2")
    kopf = {**_ansicht(m, "greta", [platz]), "X-OTA-Ansicht": "1"}
    # Ohne die Kopfzeile der Ansicht: abgewiesen.
    assert c.post("/ansicht/dokument", headers={**_ansicht(m, "greta", [platz]), "X-Dateiname": "a.txt"},
                  content=b"x").status_code == 403
    for name, daten in (("Regeln.docx", _docx()), ("Server.xlsx", _xlsx()), ("Konvention.odt", _odt()),
                        ("Scan.pdf", _pdf(None))):
        assert _hoch(c, kopf, name, daten).json()["ok"], name
    assert not _hoch(c, kopf, "nochmal.docx", _docx()).json()["ok"]  # gleicher Inhalt
    assert "nicht unterstützt" in _hoch(c, kopf, "alt.exe", b"x").json()["meldung"]
    liste = {d["name"]: d for d in _warten(c, kopf, 4)}
    assert liste["Scan.pdf"]["status"] == "fehler" and "Kein Text" in liste["Scan.pdf"]["fehler"]
    assert liste["Regeln.docx"]["status"] == "fertig" and liste["Regeln.docx"]["geschwaerzt"] == 1
    # Noch nichts freigegeben: opencode findet nichts.
    assert "No documents" in _mcp(c, token, "document_search", query="Urlaub", ota_sitzung="ses_D1")
    seite = c.get("/ansicht/konto?s=_dokumente", headers=kopf).text
    assert "Regeln.docx" in seite and "nicht lesbar" in seite
    regeln = str(liste["Regeln.docx"]["id"])
    assert c.post("/ansicht/aktion", headers=kopf, json={"was": "dokument_freigabe", "sitzung": "ses_D1",
                                                          "id": regeln, "wert": True}).json()["ok"]
    r = _mcp(c, token, "document_search", query="Wie beantrage ich Urlaub", ota_sitzung="ses_D1")
    assert "vier Wochen" in r and '["Regeln.docx", page 1 (Urlaubsregelung)]' in r
    assert "Sommer2026" not in _mcp(c, token, "document_search", query="Testzugang password", ota_sitzung="ses_D1")
    assert "Regeln.docx" in _mcp(c, token, "document_list", ota_sitzung="ses_D1")
    # Die andere Sitzung sieht es nicht — bis „für alle Sitzungen“.
    assert "No documents" in _mcp(c, token, "document_search", query="Urlaub", ota_sitzung="ses_D2")
    server = str(liste["Server.xlsx"]["id"])
    assert c.post("/ansicht/aktion", headers=kopf, json={"was": "dokument_fuer_alle", "id": server,
                                                          "wert": True}).json()["ok"]
    assert "10.20.30.40" in _mcp(c, token, "document_search", query="geoserver Adresse", ota_sitzung="ses_D2")
    assert "10.20.30.40" in _mcp(c, token, "document_search", query="geoserver", ota_sitzung="ses_ganz_neu")
    assert "Urlaub" not in _mcp(c, token, "document_search", query="Urlaub vier Wochen", ota_sitzung="ses_D2")
    # Auf der Seite einer Sitzung: angehakt, was sie lesen darf.
    assert 'data-freigabe="' + regeln + '"' in c.get("/ansicht/konto?s=ses_D1", headers=kopf).text
    # Ganz lesen, und die Kapitel auflisten.
    r = _mcp(c, token, "document_read", document="Regeln", page=2, ota_sitzung="ses_D1")
    assert "Lindqvist" in r and "Sommer2026" not in r
    assert "2: Zugang" in _mcp(c, token, "document_pages", document="Regeln.docx", ota_sitzung="ses_D1")
    r = _mcp(c, token, "document_pages", document="Regeln.docx", contains="Wochen", ota_sitzung="ses_D1")
    assert "1: Urlaubsregelung" in r and "Zugang" not in r
    assert "No document" in _mcp(c, token, "document_read", document="Regeln.docx", ota_sitzung="ses_D2")
    # Herunterladen: das Original.
    assert c.get(f"/ansicht/dokument/{regeln}", headers=kopf).content == bytes(dokumente.original(m, regeln)["original"])
    # Ein anderer Mensch sieht nichts davon, auch nicht über die Kennung.
    fremd = str(uuid.uuid4())
    pf, tf = _platz(c, fremd, "fremd4")
    assert "No documents" in _mcp(c, tf, "document_search", query="geoserver", ota_sitzung="ses_D2")
    assert c.get(f"/ansicht/dokument/{regeln}", headers=_ansicht(fremd, "fremd4", [pf])).status_code == 404
    # Löschen.
    assert c.post("/ansicht/aktion", headers=kopf, json={"was": "dokument_loeschen", "id": server}).json()["ok"]
    assert "geoserver" not in _mcp(c, token, "document_search", query="geoserver", ota_sitzung="ses_D2")


def test_grenzen(c):
    m = str(uuid.uuid4())
    platz, _ = _platz(c, m, "hanna")
    kopf = {**_ansicht(m, "hanna", [platz]), "X-OTA-Ansicht": "1"}
    assert c.put("/ota/v1/konfiguration", headers=_dienst(), json={"dokument_mb": 1}).status_code == 200
    try:
        r = _hoch(c, kopf, "gross.txt", b"x" * (1024 * 1024 + 10))
        assert r.status_code == 413
        assert _hoch(c, kopf, "klein.txt", "Kurzer Text über Tests".encode()).json()["ok"]
    finally:
        c.put("/ota/v1/konfiguration", headers=_dienst(), json={"dokument_mb": 25})


def test_auslesen_unabhaengig_von_der_zahl_der_kerne(monkeypatch):
    """Je Kern startete die Bibliothek Threads mit je 64 MB Adressraum; mit 32
    Kernen war kein PDF mehr lesbar. Ohne LESE_UMGEBUNG reichen diese 600 MB
    schon mit vier Kernen nicht."""
    monkeypatch.setattr(dokumente, "SPEICHER_GRENZE", 600 * 1024 * 1024)
    assert "Pumpe" in dokumente._auslesen(_pdf("Pumpe 2100"), "pdf")[0]["text"]


def test_absturz_heisst_nicht_beschaedigt(monkeypatch, caplog):
    monkeypatch.setattr(dokumente, "SPEICHER_GRENZE", 250 * 1024 * 1024)
    monkeypatch.setattr(dokumente, "ZEITLIMIT", 20)
    with pytest.raises(dokumente.Abgelehnt) as e:
        dokumente._auslesen(_pdf("Pumpe 2100"), "pdf")
    assert "beschädigt" not in str(e.value)
    assert "Auslesen gescheitert (pdf" in caplog.text


def test_fundstellen_alle_statt_nur_die_besten(c):
    m = str(uuid.uuid4())
    platz, token = _platz(c, m, "rosa")
    kopf = {**_ansicht(m, "rosa", [platz]), "X-OTA-Ansicht": "1"}
    buch = "\n\n".join(f"# Kapitel {i}\n\n" + ("Rolf geht <b>an Bord</b>." if i % 2 else "Das Meer ist ruhig.")
                       for i in range(1, 121))
    assert _hoch(c, kopf, "Roman.md", buch.encode()).json()["ok"]
    dok = str(_warten(c, kopf, 1)[0]["id"])
    dokumente.fuer_alle(m, dok, True)
    sicht = bibliothek.sicht(m, "", "p:" + platz)
    eintraege, _ = bibliothek.waehlen(sicht)
    f = suche.fundstellen(m, eintraege, "Rolf", 0, 50)
    assert (f.abschnitte, f.seiten, f.dokumente, f.wort, len(f.liste)) == (60, 60, 1, "rolf", 50)
    assert [x["seite"] for x in f.liste[:3]] == [1, 3, 5] and "\x02Rolf\x03" in f.liste[0]["text"]
    assert len(suche.fundstellen(m, eintraege, "Rolf", 50, 50).liste) == 10
    # Alle Wörter zusammen; das seltenste für document_pages. Fremde sehen nichts.
    assert suche.fundstellen(m, eintraege, "Rolf Meer").abschnitte == 0
    assert suche.fundstellen(m, eintraege, "Kapitel Rolf").wort == "rolf"
    assert suche.fundstellen(str(uuid.uuid4()), eintraege, "Rolf", 0, 50).abschnitte == 0
    # Das Modell erfährt, dass es mehr gibt — aber nur, wenn es mehr gibt.
    text = mcp_dienst.treffer_text(suche.suchen(m, eintraege, "Rolf"), [], f)
    assert "60 passages on 60 pages" in text and 'contains="rolf"' in text
    eins = suche.suchen(m, eintraege, "Kapitel 120")
    assert "Only the best" not in mcp_dienst.treffer_text(eins, [], suche.Fundstellen(1, 1, 1, "120"))
    antwort = _mcp(c, token, "document_search", query="Rolf", ota_sitzung="ses_F")
    assert "60 passages on 60 pages" in antwort
    assert "60 pages containing" in _mcp(c, token, "document_pages", document="Roman", contains="rolf",
                                         ota_sitzung="ses_F")
    # Die Ansicht: Hinweis, dann alle; der Text bleibt Text.
    seite = f"/ansicht/konto?s=_suche&q=Rolf&als=p:{platz}"
    r = c.get(seite, headers=kopf).text
    assert "in 60 Abschnitten auf 60 Seiten" in r and 'name="alle" value="0"' in r
    r = c.get(seite + "&alle=0", headers=kopf).text
    assert "<mark>Rolf</mark>" in r and "<b>an Bord" not in r and 'value="50"' in r
    assert "51 bis 60 von 60" in c.get(seite + "&alle=50", headers=kopf).text
