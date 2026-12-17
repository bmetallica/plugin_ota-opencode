"""Bibliotheken: Versionen, Freigabe je Arbeitsplatz, feste Version — und
dass niemand anderes etwas davon sieht, auch wenn der Code es vergäße."""
from __future__ import annotations

import re
import time
import uuid

import pytest

from gedaechtnis import bibliothek, dokumente, pflege
from gedaechtnis.db import verbindung

from conftest import _ansicht, _dienst, _mcp, _platz

TEXT = "# Wartung\n\nÖl alle {std} Stunden wechseln.\n\n# Reinigung\n\nFilter {f} ausblasen.\n"


def _platz2(c, mensch, name, vorlage, root=False, platz=None):
    platz = platz or str(uuid.uuid4())
    r = c.post("/ota/v1/arbeitsplatz", headers=_dienst(), json={
        "arbeitsplatz_id": platz, "arbeitsplatz_name": vorlage.upper(), "vorlage": vorlage, "root": root,
        "nutzer": {"id": mensch, "name": name}})
    return platz, r.json()["token"]


def _fertig(mensch):
    for _ in range(150):
        with verbindung(mensch) as conn:
            if not conn.execute("SELECT 1 FROM dokument WHERE mensch = %s AND status IN ('wartet', 'liest')",
                                (mensch,)).fetchone():
                return
        time.sleep(0.1)
    pytest.fail("nicht verarbeitet")


class _Mensch:
    def __init__(self, c, name):
        self.c, self.name, self.id = c, name, str(uuid.uuid4())
        self.kopf = {**_ansicht(self.id, name, []), "X-OTA-Ansicht": "1"}

    def tun(self, was, ok=True, **kw):
        r = self.c.post("/ansicht/aktion", headers=self.kopf, json={"was": was, **kw})
        assert r.json().get("ok") is ok, r.text
        return r.json()

    def hoch(self, version, name, text):
        r = self.c.post(f"/ansicht/dokument?version={version}", headers={**self.kopf, "X-Dateiname": name},
                        content=text.encode())
        assert r.json()["ok"], r.text
        _fertig(self.id)

    def bib(self, name, version):
        j = self.tun("bib_anlegen", name=name, bezeichnung=version)
        return j["s"].removeprefix("_bib:"), j["v"]


@pytest.fixture(scope="module")
def welt(c):
    """Ein Handbuch in 1.8 und 2.1, zwei Arbeitsplätze."""
    m = _Mensch(c, "ida")
    _, t1 = _platz2(c, m.id, "ida", "python")
    root, t2 = _platz2(c, m.id, "ida", "root-platz", root=True)
    bib, v18 = m.bib("Maschinenhandbuch", "1.8")
    m.hoch(v18, "Handbuch.md", TEXT.format(std=500, f="monatlich"))
    m.hoch(v18, "Anhang.md", "# Teile\n\nDichtung 4711\n")
    v21 = m.tun("version_anlegen", bib=bib, bezeichnung="2.1")["v"]
    m.hoch(v21, "Handbuch.md", TEXT.format(std=800, f="wöchentlich"))
    return m, bib, v18, v21, t1, t2, root


def test_entwurf_ist_unsichtbar_und_teilt_dateien(c, welt):
    m, bib, v18, v21, t1, _, _ = welt
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version="neueste")
    r = _mcp(c, t1, "document_search", query="Öl wechseln", ota_sitzung="s1")
    assert "500 Stunden" in r and "version 1.8" in r and "800" not in r
    # Ein Entwurf lässt sich nicht fest einstellen.
    m.tun("bib_freigabe", ok=False, bib=bib, ziel="v:python", version=v21)
    # Drei Dateien, nicht vier: Der Anhang gehört beiden Versionen.
    with verbindung(m.id) as conn:
        assert conn.execute("SELECT count(*) AS n FROM dokument WHERE mensch = %s", (m.id,)).fetchone()["n"] == 3
    m.tun("version_veroeffentlichen", version=v21)
    r = _mcp(c, t1, "document_search", query="Öl wechseln", ota_sitzung="s1")
    assert "800 Stunden" in r and "version 2.1" in r and "500" not in r


def test_versionen_gezielt(c, welt):
    _, _, _, _, t1, _, _ = welt
    assert "500 Stunden" in _mcp(c, t1, "document_search", query="Öl wechseln", version="1.x", ota_sitzung="s1")
    r = _mcp(c, t1, "document_search", query="Öl wechseln", version="2.0", ota_sitzung="s1")
    assert "used 1.8" in r and "500 Stunden" in r
    r = _mcp(c, t1, "document_read", document="Handbuch", version="1.8", page=2, ota_sitzung="s1")
    assert "monatlich" in r and "Stunden" not in r
    r = _mcp(c, t1, "document_search", query="Öl", version="0.5", ota_sitzung="s1")
    assert "not available" in r and "2.1, 1.8" in r
    r = _mcp(c, t1, "document_list", ota_sitzung="s1")
    assert "versions: 2.1, 1.8; default 2.1" in r and "Handbuch.md (2 pages)" in r
    assert 'No library "Kochbuch"' in _mcp(c, t1, "document_search", query="x", library="Kochbuch", ota_sitzung="s1")


def test_fest_gewaehlt(c, welt):
    m, bib, v18, _, t1, t2, root = welt
    assert "No documents" in _mcp(c, t2, "document_search", query="Öl", ota_sitzung="s2")
    m.tun("bib_freigabe", bib=bib, ziel=f"p:{root}", version=v18)
    r = _mcp(c, t2, "document_search", query="Öl wechseln", ota_sitzung="s2")
    assert "500 Stunden" in r and "800" not in r
    for version in ("2.1", "2.x", "2"):
        r = _mcp(c, t2, "document_search", query="Öl wechseln", version=version, ota_sitzung="s2")
        assert "fixed by the user" in r and "800" not in r and "2.1" not in r.split("Available")[1]
    assert "fixed by the user" in _mcp(c, t2, "document_list", ota_sitzung="s2")
    # Der andere Arbeitsplatz merkt davon nichts.
    assert "800" in _mcp(c, t1, "document_search", query="Öl wechseln", ota_sitzung="s1")
    # Fest eingestellt heißt: nicht löschbar.
    assert "ROOT-PLATZ" in m.tun("version_loeschen", ok=False, version=v18)["meldung"]


def test_alle_versionen(c, welt):
    m, bib, v18, _, t1, _, _ = welt
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version="alle")
    r = _mcp(c, t1, "document_search", query="Öl wechseln", ota_sitzung="s1")
    assert "500 Stunden" in r and "800 Stunden" in r and "version 1.8)" in r and "version 2.1)" in r
    # Der unveränderte Anhang kommt einmal und nennt beide Versionen.
    r = _mcp(c, t1, "document_search", query="Dichtung 4711", ota_sitzung="s1")
    assert r.count("Dichtung 4711") == 1 and "version 2.1, 1.8" in r
    r = _mcp(c, t1, "document_list", ota_sitzung="s1")
    assert "all are searched by default" in r and r.count("Handbuch.md") == 2
    # Gezielt geht weiterhin, und Lesen nimmt ohne Angabe die neueste.
    assert "800" not in _mcp(c, t1, "document_search", query="Öl wechseln", version="1.8", ota_sitzung="s1")
    r = _mcp(c, t1, "document_read", document="Handbuch.md", ota_sitzung="s1")
    assert "800 Stunden" in r and "Others: 1.8" in r
    assert 'value="alle" selected' in c.get(f"/ansicht/konto?s=_bib:{bib}", headers=m.kopf).text
    # Für alle Arbeitsplätze; was am einzelnen eingestellt ist, geht vor.
    _, t3 = _platz2(c, m.id, "ida", "go")
    m.tun("bib_fuer_alle", bib=bib, version="alle")
    m.tun("bib_fuer_alle", ok=False, bib=bib, version=v18)
    assert "500" in _mcp(c, t3, "document_search", query="Öl wechseln", ota_sitzung="s9")
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version="neueste")
    assert "500" not in _mcp(c, t1, "document_search", query="Öl wechseln", ota_sitzung="s1")
    m.tun("bib_fuer_alle", bib=bib, version="")
    # Das Modell kann alle verlangen — außer der Mensch hat eine festgelegt.
    assert "500" in _mcp(c, t1, "document_search", query="Öl wechseln", version="all", ota_sitzung="s1")
    t2 = welt[5]
    assert "800" not in _mcp(c, t2, "document_search", query="Öl wechseln", version="all", ota_sitzung="s2")


def test_versionen_eines_dokuments(c):
    """„Welche Versionen gibt es?“ — „Welche gilt für Software 4.2?“ — „Infos aus Version 2.“"""
    m = _Mensch(c, "vera")
    _, t = _platz2(c, m.id, "vera", "python")
    bib, v1 = m.bib("Anlage", "1")
    text = "# Geltung\n\nGilt für Softwareversion {s}.\n\n# Druck\n\nPrüfdruck {p} bar.\n"
    m.hoch(v1, "xyz.md", text.format(s="4.1", p=10))
    m.hoch(v1, "Plan.md", "# Plan\n\nUnverändert.\n")
    for nr, s, p in (("2", "**4.2**", 20), ("3", "4.2.1", 30)):
        v = m.tun("version_anlegen", bib=bib, bezeichnung=nr, notiz=f"Ausgabe {nr}")["v"]
        m.hoch(v, "xyz.md", text.format(s=s, p=p))
        m.tun("version_veroeffentlichen", version=v)
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version="neueste")

    def frage(werkzeug, **kw):
        return _mcp(c, t, werkzeug, ota_sitzung="v1", **kw)

    r = frage("document_versions", document="xyz")
    assert [z.split(",")[0] for z in r.splitlines() if z.startswith("- ")] == \
        ["- version 3 (newest)", "- version 2", "- version 1"] and "Ausgabe 2" in r
    for was in ("Softwareversion 4.2", "Firmware 4.2"):
        r = frage("document_versions", document="xyz.md", about=was)
        assert r.count("  mentions") == 1 and r.count("no mention") == 2, r
        assert r.index("- version 2") < r.index("  mentions") < r.index("- version 1")
    r = frage("document_search", query="Prüfdruck", document="xyz", version="2")
    assert "20 bar" in r and "10 bar" not in r and "30 bar" not in r
    assert "20 bar" in frage("document_read", document="xyz", version="Version 2", page=2)
    # Nichts Wörtliches: Das wird gesagt, nicht geraten.
    assert "No version mentions" in frage("document_versions", document="xyz", about="Prüfdruck Pumpe")
    assert "unchanged in 3" in frage("document_versions", document="Plan")
    assert "No document" in frage("document_versions", document="gibtesnicht")
    # Fest: Die anderen Versionen gibt es dort nicht.
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version=v1)
    r = frage("document_versions", document="xyz", about="Softwareversion 4.2")
    assert "version 1" in r and "version 2" not in r and "fixed by the user" in r
    assert "not available" in frage("document_search", query="Prüfdruck", version="2")


def test_versionsangabe_nachtraeglich(c):
    m = _Mensch(c, "nora")
    _, t = _platz2(c, m.id, "nora", "python")
    r = c.post("/ansicht/dokument", headers={**m.kopf, "X-Dateiname": "Norm.md"}, content=b"# Norm\n\nMoment 12 Nm\n")
    assert r.json()["ok"]
    _fertig(m.id)
    dok = str(dokumente.liste(m.id)[0]["id"])
    dokumente.fuer_alle(m.id, dok, True)

    def suche(**kw):
        return _mcp(c, t, "document_search", query="Moment", ota_sitzung="n1", **kw)

    assert "12 Nm" in suche()
    # Einzeln → mit Version. Es bleibt dasselbe Dokument, also freigegeben.
    m.tun("dokument_zuordnen", ok=False, dokument=dok, name="Normen", bezeichnung="latest")
    j = m.tun("dokument_zuordnen", dokument=dok, name="Normen", bezeichnung="1.0")
    bib, v1 = j["s"].removeprefix("_bib:"), j["v"]
    assert dokumente.liste(m.id) == [] and "version 1.0" in suche()
    m.tun("bib_fuer_alle", bib=bib, version="")
    assert "12 Nm" not in suche()
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version="neueste")
    assert "version 1.0" in suche()
    # Die Angabe umbenennen: gilt sofort, auch für eine feste Freigabe.
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version=v1)
    m.tun("version_aendern", version=v1, bezeichnung="2024-A", stand="2024-05-01", notiz="Ausgabe Mai")
    assert "version 2024-A" in suche()
    m.tun("version_aendern", version=v1, bezeichnung="1.0", stand="2024-05-01", notiz="")
    # Nur ein Dokument in eine andere Version: Sie entsteht als Entwurf.
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version="neueste")
    m.hoch(v1, "Rest.md", "# Rest\n\nBleibt\n")
    m.tun("dokument_zuordnen", ok=False, dokument=dok, version=v1, bezeichnung="1.0")
    j = m.tun("dokument_zuordnen", dokument=dok, version=v1, bezeichnung="1.1")
    assert "noch nicht aktiv" in j["meldung"] and "12 Nm" not in suche()
    m.tun("version_veroeffentlichen", version=j["v"])
    assert "version 1.1" in suche() and "12 Nm" not in suche(version="1.0")
    # Gleicher Name am Ziel: nichts überschreiben.
    m.hoch(v1, "Norm.md", "# Norm\n\nMoment 10 Nm\n")
    m.tun("dokument_zuordnen", ok=False, dokument=dok, version=j["v"], bezeichnung="1.0")
    assert "12 Nm" in suche()
    # Die letzte Datei geht: Das wird gesagt.
    m.tun("version_dokument_weg", version=v1, dokument=next(
        str(d["id"]) for d in bibliothek.holen(m.id, bib, v1)["dokumente"] if d["name"] == "Norm.md"))
    assert "1.1 ist jetzt leer" in m.tun("dokument_zuordnen", dokument=dok, version=j["v"], bezeichnung="1.0")["meldung"]
    # Fremdes lässt sich nicht greifen.
    f = _Mensch(c, "olaf")
    f.tun("dokument_zuordnen", ok=False, dokument=dok, name="Meins", bezeichnung="1")
    f.tun("dokument_zuordnen", ok=False, dokument=dok, version=v1, bezeichnung="9")
    assert bibliothek.liste(f.id) == []


def test_freigabe_ueberlebt_den_neustart(c, welt):
    m, _, _, _, _, _, root = welt
    _, neu = _platz2(c, m.id, "ida", "python")  # neue Kennung, gleiche Vorlage
    assert "800" in _mcp(c, neu, "document_search", query="Öl wechseln", ota_sitzung="s3")
    _, anders = _platz2(c, m.id, "ida", "java")
    assert "No documents" in _mcp(c, anders, "document_search", query="Öl", ota_sitzung="s4")


def test_einzelnes_dokument_je_arbeitsplatz(c, welt):
    m, _, _, _, t1, t2, _ = welt
    r = c.post("/ansicht/dokument", headers={**m.kopf, "X-Dateiname": "Notiz.txt"}, content="Kaffee um zehn".encode())
    assert r.json()["ok"]
    _fertig(m.id)
    dok = str(dokumente.liste(m.id)[0]["id"])
    m.tun("dokument_platz", id=dok, ziel="v:python", wert=True)
    assert "Kaffee" in _mcp(c, t1, "document_search", query="Kaffee", ota_sitzung="s1")
    assert "Kaffee" not in _mcp(c, t2, "document_search", query="Kaffee", ota_sitzung="s2")
    m.tun("dokument_platz", id=dok, ziel="v:python", wert=False)
    assert "Kaffee" not in _mcp(c, t1, "document_search", query="Kaffee", ota_sitzung="s1")
    m.tun("dokument_platz", ok=False, id=dok, ziel="v:gibtsnicht", wert=True)


def test_ansicht(c, welt):
    m, bib, v18, v21, _, _, root = welt
    seite = c.get("/ansicht/konto?s=_dokumente", headers=m.kopf).text
    assert "Maschinenhandbuch" in seite and "Notiz.txt" in seite and "nicht freigegeben" in seite
    seite = c.get(f"/ansicht/konto?s=_bib:{bib}&v={v18}", headers=m.kopf).text
    assert "Anhang.md" in seite and f"p:{root}" in seite and "fest: 1.8" in seite
    satz = re.sub(r"<[^>]+>", "", seite[seite.index('class="satz'):seite.index("data-dialog=\"freigabe")])
    assert "die neueste Version in PYTHON" in satz and "fest Version 1.8 in ROOT-PLATZ" in satz
    dok = dokumente.liste(m.id)[0]["id"]
    assert "Version angeben" in c.get(f"/ansicht/konto?s=_dok:{dok}", headers=m.kopf).text
    assert "Test the search" in c.get("/ansicht/konto?s=_dokumente&sprache=en", headers=m.kopf).text
    # Der Reiter „Erinnerungen“ zeigt keine Dokumente, der Platz keine Reiter.
    assert "haupt-reiter" in c.get("/ansicht/konto", headers=m.kopf).text
    seite = c.get("/ansicht/konto", headers=m.kopf, params={"s": "_suche", "q": "Öl wechseln", "als": "v:python"}).text
    assert "800 Stunden" in seite and "Rang Wörter 1" in seite
    seite = c.get("/ansicht/konto", headers=m.kopf, params={"s": "_suche", "q": "Öl", "als": f"p:{root}"}).text
    assert "500 Stunden" in seite and "800" not in seite
    seite = c.get("/ansicht/konto", headers=m.kopf, params={"s": "_suche", "q": "Öl", "als": "s:s2"}).text
    assert "500 Stunden" in seite and "800" not in seite
    for s in ("_bib:unsinn", f"_bib:{uuid.uuid4()}"):  # gelöscht oder falsch: die Übersicht
        assert "data-suche=" in c.get("/ansicht/konto", headers=m.kopf, params={"s": s}).text
    r = c.post("/ansicht/aktion", headers=m.kopf, json={"was": "dokument_platz", "id": "unsinn", "ziel": "v:python",
                                                         "wert": True})
    assert r.status_code == 400


def test_fremde_kommen_nicht_heran(c, welt):
    m, bib, v18, v21, _, _, _ = welt
    f = _Mensch(c, "fremder")
    _, tf = _platz2(c, f.id, "fremder", "python")  # gleiche Vorlage, anderer Mensch
    assert "No documents" in _mcp(c, tf, "document_search", query="Öl", ota_sitzung="s1")
    assert "Maschinenhandbuch" not in c.get(f"/ansicht/konto?s=_bib:{bib}", headers=f.kopf).text
    for was, kw in (("bib_freigabe", {"bib": bib, "ziel": "v:python", "version": "neueste"}),
                    ("bib_loeschen", {"bib": bib}), ("version_loeschen", {"version": v21}),
                    ("version_veroeffentlichen", {"version": v21}), ("version_anlegen", {"bib": bib, "bezeichnung": "9"}),
                    ("bib_fuer_alle", {"bib": bib, "version": "neueste"}),
                    ("freigabe_setzen", {"id": f"b:{bib}", "alle": "alle"}),
                    ("vorbereiten", {"ziel": f"b:{bib}", "bezeichnung": "1.8"}),
                    ("vorbereiten", {"ziel": f"b:{bib}", "bezeichnung": "7"})):
        f.tun(was, ok=False, **kw)
    assert not c.post(f"/ansicht/dokument?version={v18}", headers={**f.kopf, "X-Dateiname": "x.txt"},
                      content=b"untergeschoben").json()["ok"]


def test_datenbank_trennt_selbst(c, welt):
    """Ohne WHERE im Code: Die Row Level Security muss greifen. Tat sie bis
    2026-12 nicht, weil das Konto des Dienstes Superuser ist."""
    m, *_ = welt
    tabellen = ("sitzung", "eintrag", "zugriff", "token", "dokument", "dokument_abschnitt", "dokument_seite",
                "dokument_freigabe", "dokument_platz", "platz", "bibliothek", "bibliothek_version",
                "version_dokument", "bibliothek_platz")
    with verbindung(system=True) as conn:
        mit_mensch = {z["table_name"] for z in conn.execute(
            "SELECT table_name FROM information_schema.columns WHERE column_name = 'mensch' "
            "AND table_schema = 'public'").fetchall()}
    assert mit_mensch - {"protokoll"} == set(tabellen)  # eine neue Tabelle gehört hier hinein
    with verbindung(str(uuid.uuid4())) as conn:
        for t in tabellen:
            assert conn.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"] == 0, t
    with verbindung(m.id) as conn:
        assert conn.execute("SELECT count(DISTINCT mensch) AS n FROM bibliothek").fetchone()["n"] == 1
    with pytest.raises(Exception, match="permission denied|keine Berechtigung"):
        with verbindung(m.id) as conn:
            conn.execute("SELECT * FROM einstellung")


def test_neulesen_nach_update(c, welt):
    """Ein Dokument mit alter Fassung wird neu gelesen und bleibt dabei durchsuchbar."""
    m, _, _, _, t1, _, _ = welt
    with verbindung(system=True) as conn:
        conn.execute("UPDATE dokument SET fassung = 0 WHERE mensch = %s", (m.id,))
        conn.execute("DELETE FROM dokument_seite WHERE mensch = %s", (m.id,))
    assert "800" in _mcp(c, t1, "document_search", query="Öl wechseln", ota_sitzung="s1")
    while dokumente.einmal():
        pass
    _fertig(m.id)
    for _ in range(50):
        with verbindung(m.id) as conn:
            if conn.execute("SELECT count(DISTINCT dokument) AS n FROM dokument_seite").fetchone()["n"] >= 4:
                break
        time.sleep(0.1)
    assert "wöchentlich" in _mcp(c, t1, "document_read", document="Handbuch", page=2, ota_sitzung="s1")


def test_pflege_raeumt_alte_plaetze(c, welt):
    m, _, _, _, t1, _, _ = welt
    with verbindung(system=True) as conn:
        conn.execute("INSERT INTO platz (mensch, ziel, name, zuletzt) VALUES (%s, 'p:alt', 'Alt', now() - interval '400 days')",
                     (m.id,))
        conn.execute("UPDATE platz SET zuletzt = now() - interval '400 days' WHERE mensch = %s AND ziel = 'v:python'", (m.id,))
    pflege.einmal()
    ziele = {p["ziel"] for p in bibliothek.plaetze(m.id)}
    assert "p:alt" not in ziele and "v:python" in ziele  # der eine hat noch ein gültiges Token


def test_loeschen(c):
    m = _Mensch(c, "jan")
    _platz2(c, m.id, "jan", "python")
    bib, v1 = m.bib("Regeln", "1")
    m.tun("bib_anlegen", ok=False, name="regeln", bezeichnung="1")  # gibt es schon
    m.hoch(v1, "a.txt", "Eins")
    v2 = m.tun("version_anlegen", bib=bib, bezeichnung="2")["v"]
    m.tun("version_anlegen", ok=False, bib=bib, bezeichnung="latest")
    m.hoch(v2, "A.txt", "Zwei")  # ersetzt a.txt in Version 2
    assert [d["name"] for d in bibliothek.holen(m.id, bib, v2)["dokumente"]] == ["A.txt"]
    assert [d["name"] for d in bibliothek.holen(m.id, bib, v1)["dokumente"]] == ["a.txt"]
    m.tun("version_loeschen", version=v1)
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version="neueste")
    m.tun("version_veroeffentlichen", version=v2)
    m.tun("bib_freigabe", bib=bib, ziel="v:python", version=v2)
    m.tun("bib_loeschen", bib=bib)  # auch mit fester Version: alles weg
    with verbindung(m.id) as conn:
        assert conn.execute("SELECT count(*) AS n FROM dokument").fetchone()["n"] == 0
    # Und mit dem Konto.
    _, v = m.bib("Noch eine", "1")
    m.hoch(v, "b.txt", "Drei")
    assert c.post(f"/ota/v1/nutzer/{m.id}/loeschen", headers=_dienst()).status_code == 200
    with verbindung(system=True) as conn:
        for t in ("bibliothek", "bibliothek_version", "version_dokument", "dokument", "dokument_seite", "platz"):
            assert conn.execute(f"SELECT count(*) AS n FROM {t} WHERE mensch = %s", (m.id,)).fetchone()["n"] == 0, t


def test_hochladen_gefuehrt(c):
    """Der Weg des Fensters: vorbereiten, hochladen, aktiv werden lassen."""
    m = _Mensch(c, "paula")
    _, t = _platz2(c, m.id, "paula", "python")

    def hoch(name, text, version=""):
        j = c.post("/ansicht/dokument" + (f"?version={version}" if version else ""),
                   headers={**m.kopf, "X-Dateiname": name}, content=text.encode()).json()
        assert j["ok"], j
        return j["id"]

    def suche(**kw):
        return _mcp(c, t, "document_search", query="Drehzahl", ota_sitzung="p1", **kw)

    # Ein Dokument ohne Version, freigegeben, umbenannt.
    dok = hoch("Pumpe_v1.0.md", "# Pumpe\n\nDrehzahl 1000\n")
    _fertig(m.id)
    m.tun("freigabe_setzen", id=f"d:{dok}", alle="", plaetze={"v:python": "neueste"})
    m.tun("dokument_umbenennen", id=dok, name="Pumpe alt")
    assert dokumente.liste(m.id)[0]["name"] == "Pumpe alt.md" and "1000" in suche()
    # Neue Version davon: Die alte Datei wird zu 1.0, die Freigabe bleibt.
    m.tun("vorbereiten", ok=False, ziel=f"d:{dok}", name="Pumpe", bezeichnung="1.0", alt="1.0")
    m.tun("vorbereiten", ok=False, ziel=f"d:{dok}", name="Pumpe", bezeichnung="2.0", alt="")
    assert len(dokumente.liste(m.id)) == 1  # nichts halb umgebaut
    dokumente.freigeben(m.id, "p1", dok, True)
    v = m.tun("vorbereiten", ziel=f"d:{dok}", name="Pumpe", bezeichnung="2.0", alt="1.0", notiz="für Software 5")
    assert "einzelne Sitzungen (1)" in v["hinweis"]
    assert v["neu"] == "version" and v["entwurf"]
    hoch("Pumpe_v2.0.md", "# Pumpe\n\nDrehzahl 2000\n", v["version"])
    m.tun("version_veroeffentlichen", version=v["version"], bald=True)
    _fertig(m.id)
    for _ in range(50):
        if "2000" in suche():
            break
        time.sleep(0.1)
    r = suche()
    assert "2000" in r and "1000" not in r and "version 2.0" in r
    assert "1000" in suche(version="1.0")
    # Eine neue Version ist eine neue Datei: nichts aus der vorigen darin.
    n = m.tun("vorbereiten", ziel=f"b:{v['bib']}", bezeichnung="3.0")
    assert bibliothek.holen(m.id, v["bib"], n["version"])["dokumente"] == []
    # Vorhandene Version: Ihre Datei wird ersetzt, auch bei anderem Namen.
    assert m.tun("vorbereiten", ziel=f"b:{v['bib']}", bezeichnung="3.0")["neu"] == ""
    hoch("Falsch.md", "# Pumpe\n\nDrehzahl 1\n", n["version"])
    hoch("Pumpe_v3.0.md", "# Pumpe\n\nDrehzahl 3000\n", n["version"] + "&allein=1")
    assert [d["name"] for d in bibliothek.holen(m.id, v["bib"], n["version"])["dokumente"]] == ["Pumpe_v3.0.md"]
    # Eine unlesbare Datei: wird nicht von selbst aktiv — bis sie weg ist.
    leer = hoch("Leer.md", "   ", n["version"])
    m.tun("version_veroeffentlichen", version=n["version"], bald=True)
    _fertig(m.id)
    time.sleep(0.3)
    assert "version 2.0" in suche()
    m.tun("version_dokument_weg", version=n["version"], dokument=leer)
    assert "version 3.0" in suche()
    # Freigabe in einem Zug, samt fester Version.
    m.tun("freigabe_setzen", id=f"b:{v['bib']}", alle="alle", plaetze={"v:python": v["version"]})
    assert "version 2.0" in suche() and "version 3.0" not in suche()
