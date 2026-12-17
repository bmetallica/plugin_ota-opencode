"""Der Reiter „Dokumente“: eine Liste für alles, eine Seite je Dokument.

Für den Menschen gibt es nur **Dokumente**: eine Datei, manche in mehreren
Versionen, jede Version wieder eine Datei. In der Datenbank sind das zwei
Dinge — Bibliotheken mit Versionen (die dort auch mehrere Dateien halten
könnten) und einzelne Dateien. Hier werden sie zu einer Form:
Kennung `b:<id>` oder `d:<id>`.
"""
from __future__ import annotations

from typing import Any

from . import bibliothek, dokumente
from .speicher import Abgelehnt

DOKUMENTE = "_dokumente"
BIBLIOTHEK = "_bib:"  # mit der Kennung dahinter
EINZELN = "_dok:"


def _orte(namen: list[str], und: str) -> str:
    return namen[0] if len(namen) == 1 else ", ".join(namen[:-1]) + f" {und} " + namen[-1]


def _freigabe(t: dict[str, str], d: dict[str, Any], plaetze: list[dict[str, Any]]) -> None:
    """Die Freigabe als Satz (Teile: Text, hervorgehoben) und kurz für die Liste."""
    namen = {p["ziel"]: p["name"] + (f" {p['zusatz']}" if p["zusatz"] else "") for p in plaetze}
    version = {"neueste": t["satz_neueste"], "alle": t["satz_alle"], "an": t["satz_es"]}
    version |= {str(v["id"]): t["satz_fest"].format(v=v["bezeichnung"]) for v in d["versionen"]}
    gruppen: dict[str, list[str]] = {}
    if d["alle"]:
        gruppen[d["alle"]] = [t["satz_ueberall"]]
    for ziel, wert in d["plaetze"].items():
        if ziel in namen and wert != d["alle"]:
            gruppen.setdefault(wert, []).append(namen[ziel])
    teile: list[tuple[str, bool]] = []
    for wert, orte in gruppen.items():
        teile += [("; " if teile else t["satz_anfang"] + " ", False), (version.get(wert, wert), wert != "an"),
                  (f" {t['satz_in']} ", False), (_orte(orte, t["und"]), True)]
    d["satz"] = [*teile, (".", False)] if teile else [(t["satz_nichts"], False)]
    einzeln = [namen[z] for z in d["plaetze"] if z in namen]
    d["frei"] = t["frei_alle"] if d["alle"] else ", ".join(einzeln[:2]) + (
        f" +{len(einzeln) - 2}" if len(einzeln) > 2 else "")


def _zustand(d: dict[str, Any]) -> None:
    dateien = [x for v in d["versionen"] for x in v["dateien"]]
    d["liest"] = any(x["status"] in ("wartet", "liest") for x in dateien)
    d["fehler"] = any(x["status"] == "fehler" for x in dateien)
    d["schluessel"] = [x["name"] for x in dateien]


def _aus_bibliothek(mensch: str, bib: str, version: str | None = None) -> dict[str, Any]:
    b = bibliothek.holen(mensch, bib, version)
    vs = [{**v, "dateien": b["je_version"][str(v["id"])], "neueste": str(v["id"]) == b["neueste"]}
          for v in b["versionen"]]
    d = {"kennung": f"b:{b['id']}", "id": b["id"], "seite": BIBLIOTHEK + str(b["id"]), "name": b["name"],
         "beschreibung": b["beschreibung"], "versionen": vs, "offen": b["version"]["id"] if b["version"] else None,
         "neueste": next((v["bezeichnung"] for v in vs if v["neueste"]), ""), "sitzungen": 0,
         "alle": ("alle" if b["alle_versionen"] else "neueste") if b["fuer_alle"] else "", "plaetze": b["plaetze"]}
    _zustand(d)
    return d


def _aus_einzelnem(z: dict[str, Any]) -> dict[str, Any]:
    v = {"id": "", "bezeichnung": "", "stand": z["angelegt"].date(), "notiz": "", "entwurf": False,
         "sobald_fertig": False, "fest": 0, "neueste": True, "dateien": [z]}
    d = {"kennung": f"d:{z['id']}", "id": z["id"], "seite": EINZELN + str(z["id"]), "name": z["name"],
         "beschreibung": "", "versionen": [v], "offen": "", "neueste": "", "sitzungen": z["freigaben"],
         "alle": "an" if z["fuer_alle"] else "", "plaetze": {p: "an" for p in z["plaetze"]}}
    _zustand(d)
    return d


def _ziele(alle: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Was das Fenster zum Hochladen über die vorhandenen Dokumente wissen muss."""
    raus = []
    for d in alle:
        von = next((v for v in d["versionen"] if v["neueste"]), d["versionen"][0] if d["versionen"] else None)
        raus.append({"id": d["kennung"], "name": d["name"],
                     "bezeichnung": von["bezeichnung"] if von else "",
                     "dateien": d["schluessel"],
                     "versionen": [{"name": v["bezeichnung"], "entwurf": v["entwurf"]} for v in d["versionen"]
                                   if v["bezeichnung"]]})
    return raus


def seite(mensch: str, t: dict[str, str], gewaehlt: str, version: str | None) -> dict[str, Any]:
    """Die Werte für die Vorlage: ein Dokument, oder die Liste."""
    plaetze = bibliothek.plaetze(mensch)
    alle = [_aus_bibliothek(mensch, str(b["id"]), version if gewaehlt == BIBLIOTHEK + str(b["id"]) else None)
            for b in bibliothek.liste(mensch)]
    alle += [_aus_einzelnem(z) for z in dokumente.liste(mensch)]
    alle.sort(key=lambda d: d["name"].lower())
    for d in alle:
        _freigabe(t, d, plaetze)
    werte = {"plaetze": plaetze, "dok_stand": dokumente.stand(mensch), "ziele": _ziele(alle),
             "bibliotheken": [d["name"] for d in alle if d["kennung"].startswith("b:")]}
    # Gelöscht oder falsche Kennung: die Liste.
    d = next((d for d in alle if d["seite"] == gewaehlt), None)
    return {**werte, "seite": "dokument.html", "d": d} if d else {**werte, "seite": "dokumente.html", "alle_dok": alle}


def aktion(mensch: str, was: str, body: dict[str, Any], t: dict[str, str]) -> dict[str, Any] | None:
    """Alles um Bibliotheken. None: keine solche Aktion. `s` und `v` sagen
    der Ansicht, welche Seite sie danach zeigt."""
    def w(name: str) -> str:
        return str(body.get(name) or "")

    bib, version = w("bib"), w("version")
    if was == "bib_anlegen":
        neu, v = bibliothek.anlegen(mensch, w("name"), w("bezeichnung"))
        return {"s": BIBLIOTHEK + neu, "v": v, "meldung": t["bib_angelegt"]}
    if was == "bib_aendern":
        bibliothek.aendern(mensch, bib, w("name"), w("beschreibung"))
        return {"meldung": t["geaendert"]}
    if was == "bib_loeschen":
        bibliothek.loeschen(mensch, bib)
        return {"s": DOKUMENTE, "meldung": t["bib_geloescht"]}
    if was == "bib_fuer_alle":
        bibliothek.fuer_alle(mensch, bib, version)
        return {}
    if was == "bib_freigabe":
        bibliothek.freigeben(mensch, bib, w("ziel"), version)
        return {}
    if was == "version_anlegen":
        v = bibliothek.version_anlegen(mensch, bib, w("bezeichnung"), w("stand"), w("notiz"), w("von"))
        return {"s": BIBLIOTHEK + bib, "v": v, "meldung": t["version_angelegt"]}
    if was == "version_aendern":
        bibliothek.version_aendern(mensch, version, w("bezeichnung"), w("stand"), w("notiz"))
        return {"meldung": t["geaendert"]}
    if was == "version_veroeffentlichen":
        jetzt = bibliothek.veroeffentlichen(mensch, version, bool(body.get("bald")))
        return {"meldung": t["veroeffentlicht"] if jetzt else t["wird_aktiv"]}
    if was == "vorbereiten":
        z = bibliothek.vorbereiten(mensch, w("ziel"), w("name"), w("bezeichnung"), w("notiz"), w("alt"))
        return {**z, "hinweis": t["sitzungen_weg"].format(n=z["sitzungen"]) if z.get("sitzungen") else ""}
    if was == "freigabe_setzen":
        plaetze = body.get("plaetze")
        bibliothek.freigabe_setzen(mensch, w("id"), w("alle"), {
            str(k): str(x or "") for k, x in plaetze.items()} if isinstance(plaetze, dict) else {})
        return {"meldung": t["freigabe_gespeichert"]}
    if was == "dokument_umbenennen":
        dokumente.umbenennen(mensch, w("id"), w("name"))
        return {"meldung": t["geaendert"]}
    if was == "version_loeschen":
        bibliothek.version_loeschen(mensch, version)
        return {"v": "", "meldung": t["version_geloescht"]}
    if was == "dokument_zuordnen":
        z = bibliothek.zuordnen(mensch, w("dokument"), w("bezeichnung"), version, w("name"))
        return {"s": BIBLIOTHEK + z["bib"], "v": z["version"], "meldung": " ".join(filter(None, (
            t["zugeordnet"].format(v=z["bezeichnung"]), t["zugeordnet_entwurf"] if z["entwurf"] else "",
            t["zugeordnet_leer"].format(v=z["leer"]) if z["leer"] else "",
            t["sitzungen_weg"].format(n=z["sitzungen"]) if z["sitzungen"] else "")))}
    if was == "version_dokument_weg":
        bibliothek.dokument_entfernen(mensch, version, w("dokument"))
        return {"meldung": t["dokument_entfernt"]}
    return None
