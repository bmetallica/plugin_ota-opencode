"""Bibliotheken: Sammlungen von Dokumenten in Versionen, und was eine Sitzung
davon sieht.

Eine Bibliothek („Maschinenhandbuch“) hat Versionen („1.8“, „2.1“), jede zeigt
auf ihre Dokumente. Freigegeben wird die Bibliothek: für alle Arbeitsplätze
oder je Arbeitsplatz, mit **immer der neuesten**, mit **allen Versionen** oder
**fest** mit einer bestimmten. Die ersten beiden unterscheiden sich darin, was
ohne Angabe einer Version durchsucht wird; gezielt fragen lässt sich jede.
Fest heißt: genau diese, ohne Ausweichen — opencode kommt an keine andere heran.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from . import versionen
from .db import verbindung
from .dokumente import SPALTEN, bald_veroeffentlichen, freigeben_platz, verwaiste_loeschen
from .dokumente import fuer_alle as dokument_fuer_alle
from .speicher import Abgelehnt
from .versionen import Version

FEHLT = "Diese Bibliothek oder Version gibt es nicht (mehr)."


def _text(wert: Any, laenge: int) -> str:
    return " ".join(str(wert or "").split())[:laenge]


def _kennung(wert: Any) -> str:
    try:
        return str(uuid.UUID(str(wert)))
    except ValueError as exc:
        raise Abgelehnt(FEHLT) from exc


def _datum(wert: Any) -> date:
    if not wert:
        return date.today()
    try:
        return date.fromisoformat(str(wert))
    except ValueError as exc:
        raise Abgelehnt("Das Datum ist ungültig.") from exc


def _eigene(conn, mensch: str, bib: str) -> dict[str, Any]:
    z = conn.execute("SELECT * FROM bibliothek WHERE mensch = %s AND id = %s", (mensch, _kennung(bib))).fetchone()
    if not z:
        raise Abgelehnt(FEHLT)
    return z


def _versionen(conn, mensch: str, bib: Any) -> list[dict[str, Any]]:
    """Alle Versionen, neueste zuerst, Entwürfe davor."""
    zeilen = {str(z["id"]): z for z in conn.execute(
        "SELECT v.*, (SELECT count(*) FROM version_dokument d WHERE d.version = v.id) AS dokumente, "
        "(SELECT count(*) FROM bibliothek_platz p WHERE p.version = v.id) AS fest "
        "FROM bibliothek_version v WHERE v.mensch = %s AND v.bibliothek = %s", (mensch, bib)).fetchall()}
    reihe = versionen.ordnen([_als_version(z) for z in zeilen.values()])
    sortiert = [zeilen[v.id] for v in reihe]
    return [z for z in sortiert if z["entwurf"]] + [z for z in sortiert if not z["entwurf"]]


def _als_version(z: dict[str, Any]) -> Version:
    return Version(str(z["id"]), z["bezeichnung"], z["stand"], z["angelegt"])


# --------------------------------------------------------------------------
# Verwalten (Ansicht in OTA)
# --------------------------------------------------------------------------

def liste(mensch: str) -> list[dict[str, Any]]:
    with verbindung(mensch) as conn:
        raus = []
        for b in conn.execute("SELECT b.*, (SELECT count(*) FROM bibliothek_platz p WHERE p.bibliothek = b.id) "
                              "AS plaetze FROM bibliothek b WHERE b.mensch = %s ORDER BY lower(b.name)",
                              (mensch,)).fetchall():
            alle = _versionen(conn, mensch, b["id"])
            n = versionen.neueste([_als_version(v) for v in alle if not v["entwurf"]])
            raus.append({**b, "versionen": len(alle), "neueste": n.bezeichnung if n else ""})
        return raus


def holen(mensch: str, bib: str, version: str | None = None) -> dict[str, Any]:
    """Eine Bibliothek mit allem für ihre Seite; `version` wählt, wessen
    Dokumente gezeigt werden (sonst die oberste)."""
    with verbindung(mensch) as conn:
        b = _eigene(conn, mensch, bib)
        alle = _versionen(conn, mensch, b["id"])
        n = versionen.neueste([_als_version(v) for v in alle if not v["entwurf"]])
        gewaehlt = next((v for v in alle if str(v["id"]) == version), None) or (alle[0] if alle else None)
        je: dict[str, list[dict[str, Any]]] = {str(v["id"]): [] for v in alle}
        for z in conn.execute(
                f"SELECT {SPALTEN}, v.name, v.version FROM version_dokument v JOIN dokument d ON d.id = v.dokument "
                "WHERE v.mensch = %s AND v.version = ANY(%s::uuid[]) ORDER BY lower(v.name)", (mensch, list(je))):
            je[str(z["version"])].append(z)
        dok = je[str(gewaehlt["id"])] if gewaehlt else []
        fest = {z["ziel"]: str(z["version"] or ("alle" if z["alle_versionen"] else "neueste"))
                for z in conn.execute("SELECT ziel, version, alle_versionen FROM bibliothek_platz "
                                      "WHERE mensch = %s AND bibliothek = %s", (mensch, b["id"])).fetchall()}
    return {**b, "versionen": alle, "neueste": n.id if n else "", "version": gewaehlt, "dokumente": dok, "je_version": je,
            "plaetze": fest}


def plaetze(mensch: str) -> list[dict[str, Any]]:
    """Wohin dieser Mensch freigeben kann. Arbeitsplätze gleichen Namens
    bekommen ihre Kennung dazu."""
    with verbindung(mensch) as conn:
        zeilen = conn.execute("SELECT ziel, name, zuletzt FROM platz WHERE mensch = %s ORDER BY lower(name), ziel",
                              (mensch,)).fetchall()
    for z in zeilen:
        doppelt = sum(a["name"] == z["name"] for a in zeilen) > 1
        z["zusatz"] = z["ziel"][2:10] if doppelt and z["ziel"].startswith("p:") else ""
        z["einer"] = z["ziel"].startswith("p:")
    return zeilen


def ziel_der_sitzung(mensch: str, sitzung: str) -> str:
    """Das Freigabeziel des Arbeitsplatzes, in dem eine Sitzung zuletzt lief."""
    with verbindung(mensch) as conn:
        z = conn.execute("SELECT t.ziel FROM sitzung s JOIN token t ON t.mensch = s.mensch "
                         "AND t.arbeitsplatz = s.arbeitsplatz WHERE s.mensch = %s AND s.kennung = %s "
                         "ORDER BY t.ausgestellt DESC LIMIT 1", (mensch, sitzung)).fetchone()
    return z["ziel"] if z else ""


def anlegen(mensch: str, name: str, bezeichnung: str) -> tuple[str, str]:
    """Eine Bibliothek mit ihrer ersten Version. Die ist gleich sichtbar —
    es gibt noch nichts, was sie ersetzen würde."""
    name, bezeichnung = _text(name, 200), _text(bezeichnung, 80)
    if not name or not bezeichnung or bezeichnung.lower() in versionen.VERGEBEN:
        raise Abgelehnt("Name oder Version fehlt oder ist nicht erlaubt.")
    bib, ver = str(uuid.uuid4()), str(uuid.uuid4())
    with verbindung(mensch) as conn:
        conn.execute("INSERT INTO mensch (id) VALUES (%s) ON CONFLICT DO NOTHING", (mensch,))
        if conn.execute("SELECT 1 FROM bibliothek WHERE mensch = %s AND lower(name) = lower(%s)",
                        (mensch, name)).fetchone():
            raise Abgelehnt(f"Eine Bibliothek „{name}“ gibt es schon.")
        conn.execute("INSERT INTO bibliothek (id, mensch, name) VALUES (%s, %s, %s)", (bib, mensch, name))
        conn.execute("INSERT INTO bibliothek_version (id, mensch, bibliothek, bezeichnung) VALUES (%s, %s, %s, %s)",
                     (ver, mensch, bib, bezeichnung))
    return bib, ver


def aendern(mensch: str, bib: str, name: str, beschreibung: str) -> None:
    name = _text(name, 200)
    if not name:
        raise Abgelehnt("Der Name fehlt.")
    with verbindung(mensch) as conn:
        b = _eigene(conn, mensch, bib)
        if conn.execute("SELECT 1 FROM bibliothek WHERE mensch = %s AND lower(name) = lower(%s) AND id <> %s",
                        (mensch, name, b["id"])).fetchone():
            raise Abgelehnt(f"Eine Bibliothek „{name}“ gibt es schon.")
        conn.execute("UPDATE bibliothek SET name = %s, beschreibung = %s WHERE id = %s",
                     (name, _text(beschreibung, 500), b["id"]))


def loeschen(mensch: str, bib: str) -> None:
    with verbindung(mensch) as conn:
        conn.execute("DELETE FROM bibliothek WHERE id = %s", (_eigene(conn, mensch, bib)["id"],))
        verwaiste_loeschen(conn, mensch)


def version_anlegen(mensch: str, bib: str, bezeichnung: str, stand: Any = None, notiz: str = "",
                    von: str | None = None) -> str:
    """Eine neue Version als Entwurf, mit den Dokumenten von `von` (Vorgabe:
    der obersten). Danach tauscht man nur, was sich geändert hat."""
    bezeichnung = _text(bezeichnung, 80)
    if not bezeichnung:
        raise Abgelehnt("Die Bezeichnung der Version fehlt.")
    if bezeichnung.lower() in versionen.VERGEBEN:
        raise Abgelehnt(f"„{bezeichnung}“ hat schon eine Bedeutung. Bitte anders nennen.")
    neu = str(uuid.uuid4())
    with verbindung(mensch) as conn:
        b = _eigene(conn, mensch, bib)
        alle = _versionen(conn, mensch, b["id"])
        if any(v["bezeichnung"].lower() == bezeichnung.lower() for v in alle):
            raise Abgelehnt(f"Die Version „{bezeichnung}“ gibt es schon.")
        quelle = next((v for v in alle if str(v["id"]) == von), alle[0] if alle else None)
        conn.execute("INSERT INTO bibliothek_version (id, mensch, bibliothek, bezeichnung, stand, notiz, entwurf) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (neu, mensch, b["id"], bezeichnung, _datum(stand), _text(notiz, 500), bool(alle)))
        if quelle:
            conn.execute("INSERT INTO version_dokument (mensch, version, dokument, name) "
                         "SELECT mensch, %s, dokument, name FROM version_dokument WHERE mensch = %s AND version = %s",
                         (neu, mensch, quelle["id"]))
    return neu


def _version(conn, mensch: str, version: str) -> dict[str, Any]:
    z = conn.execute("SELECT * FROM bibliothek_version WHERE mensch = %s AND id = %s",
                     (mensch, _kennung(version))).fetchone()
    if not z:
        raise Abgelehnt(FEHLT)
    return z


def version_aendern(mensch: str, version: str, bezeichnung: str, stand: Any, notiz: str) -> None:
    bezeichnung = _text(bezeichnung, 80)
    if not bezeichnung or bezeichnung.lower() in versionen.VERGEBEN:
        raise Abgelehnt("Die Bezeichnung der Version fehlt oder ist nicht erlaubt.")
    with verbindung(mensch) as conn:
        v = _version(conn, mensch, version)
        if conn.execute("SELECT 1 FROM bibliothek_version WHERE bibliothek = %s AND lower(bezeichnung) = lower(%s) "
                        "AND id <> %s", (v["bibliothek"], bezeichnung, v["id"])).fetchone():
            raise Abgelehnt(f"Die Version „{bezeichnung}“ gibt es schon.")
        conn.execute("UPDATE bibliothek_version SET bezeichnung = %s, stand = %s, notiz = %s WHERE id = %s",
                     (bezeichnung, _datum(stand or v["stand"]), _text(notiz, 500), v["id"]))


def veroeffentlichen(mensch: str, version: str, bald: bool = False) -> bool:
    """True: gilt jetzt. `bald`: sonst von selbst, sobald alles ausgelesen ist."""
    if bald:
        # Erst festschreiben, dann nachsehen: Wird gerade das letzte Dokument
        # fertig, sieht es entweder diese Zeile oder die nächste Abfrage es.
        with verbindung(mensch) as conn:
            v = _version(conn, mensch, version)
            conn.execute("UPDATE bibliothek_version SET sobald_fertig = true WHERE id = %s AND entwurf", (v["id"],))
        bald_veroeffentlichen(mensch)
        with verbindung(mensch) as conn:
            return not _version(conn, mensch, version)["entwurf"]
    with verbindung(mensch) as conn:
        v = _version(conn, mensch, version)
        if conn.execute("SELECT 1 FROM version_dokument x JOIN dokument d ON d.id = x.dokument "
                        "WHERE x.version = %s AND d.status IN ('wartet', 'liest')", (v["id"],)).fetchone():
            raise Abgelehnt("Einige Dokumente werden noch ausgelesen. Bitte kurz warten.")
        conn.execute("UPDATE bibliothek_version SET entwurf = false, sobald_fertig = false WHERE id = %s", (v["id"],))
    return True


def version_loeschen(mensch: str, version: str) -> None:
    with verbindung(mensch) as conn:
        v = _version(conn, mensch, version)
        fest = conn.execute("SELECT p.name FROM bibliothek_platz b JOIN platz p ON p.mensch = b.mensch "
                            "AND p.ziel = b.ziel WHERE b.version = %s", (v["id"],)).fetchall()
        if fest:
            raise Abgelehnt("Auf diese Version fest eingestellt: " + ", ".join(z["name"] for z in fest)
                            + ". Dort erst eine andere wählen.")
        conn.execute("DELETE FROM bibliothek_version WHERE id = %s", (v["id"],))
        verwaiste_loeschen(conn, mensch)


def zuordnen(mensch: str, dok: str, bezeichnung: str, von: str = "", name: str = "") -> dict[str, Any]:
    """Die Versionsangabe eines Dokuments nachträglich setzen: aus der Version
    `von` in eine andere derselben Bibliothek, oder ein einzelnes Dokument in
    die Bibliothek `name`. Was es noch nicht gibt, entsteht dabei — eine neue
    Version neben vorhandenen als Entwurf, damit sie nicht unbemerkt zur
    neuesten wird."""
    bezeichnung, name = _text(bezeichnung, 80), _text(name, 200)
    if not bezeichnung or bezeichnung.lower() in versionen.VERGEBEN:
        raise Abgelehnt("Die Bezeichnung der Version fehlt oder ist nicht erlaubt.")
    with verbindung(mensch) as conn:
        if von:
            quelle = _version(conn, mensch, von)
            bib = quelle["bibliothek"]
            d = conn.execute("SELECT dokument AS id, name FROM version_dokument WHERE mensch = %s AND version = %s "
                             "AND dokument = %s", (mensch, quelle["id"], _kennung(dok))).fetchone()
        else:
            if not name:
                raise Abgelehnt("Der Name der Bibliothek fehlt.")
            d = conn.execute("SELECT id, name FROM dokument WHERE mensch = %s AND id = %s AND einzeln",
                             (mensch, _kennung(dok))).fetchone()
            b = conn.execute("SELECT id FROM bibliothek WHERE mensch = %s AND lower(name) = lower(%s)",
                             (mensch, name)).fetchone()
            bib = b["id"] if b else None
        if not d:
            raise Abgelehnt("Dieses Dokument gibt es nicht (mehr).")
        if bib is None:
            # Aus dem einzelnen Dokument wird eines mit Versionen. Es bleibt
            # dasselbe, also bleibt es auch freigegeben, wo es das war.
            bib = str(uuid.uuid4())
            conn.execute("INSERT INTO bibliothek (id, mensch, name, fuer_alle) "
                         "SELECT %s, mensch, %s, fuer_alle FROM dokument WHERE id = %s", (bib, name, d["id"]))
            conn.execute("INSERT INTO bibliothek_platz (mensch, bibliothek, ziel) "
                         "SELECT mensch, %s, ziel FROM dokument_platz WHERE mensch = %s AND dokument = %s",
                         (bib, mensch, d["id"]))
        alle = _versionen(conn, mensch, bib)
        ziel = next((v for v in alle if v["bezeichnung"].lower() == bezeichnung.lower()), None)
        if ziel and von and ziel["id"] == quelle["id"]:
            raise Abgelehnt(f"Das Dokument steht schon in „{ziel['bezeichnung']}“.")
        if ziel and conn.execute("SELECT 1 FROM version_dokument WHERE version = %s AND (dokument = %s "
                                 "OR lower(name) = lower(%s))", (ziel["id"], d["id"], d["name"])).fetchone():
            raise Abgelehnt(f"In „{ziel['bezeichnung']}“ steht schon „{d['name']}“. Dort erst entfernen.")
        if not ziel:
            ziel = {"id": str(uuid.uuid4()), "bezeichnung": bezeichnung, "entwurf": bool(alle)}
            conn.execute("INSERT INTO bibliothek_version (id, mensch, bibliothek, bezeichnung, entwurf) "
                         "VALUES (%s, %s, %s, %s, %s)", (ziel["id"], mensch, bib, bezeichnung, bool(alle)))
        conn.execute("INSERT INTO version_dokument (mensch, version, dokument, name) VALUES (%s, %s, %s, %s)",
                     (mensch, ziel["id"], d["id"], d["name"]))
        leer, sitzungen = "", 0
        if von:
            conn.execute("DELETE FROM version_dokument WHERE version = %s AND dokument = %s", (quelle["id"], d["id"]))
            if not conn.execute("SELECT 1 FROM version_dokument WHERE version = %s", (quelle["id"],)).fetchone():
                leer = quelle["bezeichnung"]
        else:
            conn.execute("UPDATE dokument SET einzeln = false, fuer_alle = false WHERE id = %s", (d["id"],))
            # Je Sitzung gibt es die Freigabe nur für Dokumente ohne Version.
            sitzungen = conn.execute("DELETE FROM dokument_freigabe WHERE mensch = %s AND dokument = %s",
                                     (mensch, d["id"])).rowcount
            conn.execute("DELETE FROM dokument_platz WHERE mensch = %s AND dokument = %s", (mensch, d["id"]))
    return {"bib": str(bib), "version": str(ziel["id"]), "bezeichnung": ziel["bezeichnung"],
            "entwurf": ziel["entwurf"], "leer": leer, "sitzungen": sitzungen}


def dokument_entfernen(mensch: str, version: str, dok: str) -> None:
    with verbindung(mensch) as conn:
        v = _version(conn, mensch, version)
        conn.execute("DELETE FROM version_dokument WHERE version = %s AND dokument = %s", (v["id"], _kennung(dok)))
        verwaiste_loeschen(conn, mensch)
    bald_veroeffentlichen(mensch)  # vielleicht war es die eine, die nicht lesbar ist


def vorbereiten(mensch: str, ziel: str, name: str, bezeichnung: str, notiz: str = "", alt: str = "") -> dict[str, Any]:
    """Wohin gleich hochgeladen wird. `ziel`: leer = neues Dokument `name`,
    `b:<id>` eine Bibliothek, `d:<id>` ein einzelnes Dokument — dessen
    vorhandene Datei wird dann zur Version `alt`. `neu` sagt, was dabei entstand:
    Schlägt das Hochladen fehl, räumt die Ansicht es wieder weg."""
    bezeichnung, alt, name = _text(bezeichnung, 80), _text(alt, 80), _text(name, 200)
    sitzungen = 0
    for b in (bezeichnung, alt) if ziel.startswith("d:") else (bezeichnung,):
        if not b or b.lower() in versionen.VERGEBEN:
            raise Abgelehnt("Die Version fehlt oder ist nicht erlaubt.")
    if not ziel:
        bib, v = anlegen(mensch, name, bezeichnung)
        with verbindung(mensch) as conn:
            conn.execute("UPDATE bibliothek_version SET notiz = %s WHERE id = %s", (_text(notiz, 500), v))
        return {"bib": bib, "version": v, "neu": "bib", "entwurf": False}
    if ziel.startswith("d:"):
        if bezeichnung.lower() == alt.lower():
            raise Abgelehnt("Die neue und die bisherige Version brauchen verschiedene Bezeichnungen.")
        with verbindung(mensch) as conn:
            if conn.execute("SELECT 1 FROM bibliothek WHERE mensch = %s AND lower(name) = lower(%s)",
                            (mensch, name)).fetchone():
                raise Abgelehnt(f"Ein Dokument „{name}“ mit Versionen gibt es schon.")
        z = zuordnen(mensch, ziel[2:], alt, name=name)
        bib, sitzungen = z["bib"], z["sitzungen"]
    else:
        bib = _kennung(ziel[2:])
    da = next((v for v in holen(mensch, bib)["versionen"] if v["bezeichnung"].lower() == bezeichnung.lower()), None)
    if da:
        return {"bib": bib, "version": str(da["id"]), "neu": "", "entwurf": da["entwurf"]}
    v = version_anlegen(mensch, bib, bezeichnung, None, notiz)
    with verbindung(mensch) as conn:
        # Die Kopie der vorigen braucht es nicht: Gleich kommt die neue Datei.
        conn.execute("DELETE FROM version_dokument WHERE mensch = %s AND version = %s", (mensch, v))
        entwurf = _version(conn, mensch, v)["entwurf"]
    return {"bib": bib, "version": v, "neu": "version", "entwurf": entwurf, "sitzungen": sitzungen}


def freigabe_setzen(mensch: str, kennung: str, alle: str, plaetze: dict[str, str]) -> None:
    """Die Freigabe eines Dokuments in einem Zug. `kennung`: `b:<id>` oder
    `d:<id>`; beim einzelnen Dokument zählt nur, ob etwas gewählt ist."""
    art, id_ = kennung[:2], _kennung(kennung[2:])
    if art == "b:":
        fuer_alle(mensch, id_, alle)
    else:
        dokument_fuer_alle(mensch, id_, bool(alle))
    for ziel, version in plaetze.items():
        if art == "b:":
            freigeben(mensch, id_, ziel, version)
        else:
            freigeben_platz(mensch, ziel, id_, bool(version))


def fuer_alle(mensch: str, bib: str, version: str) -> None:
    """`version`: leer = nicht für alle, „neueste“ oder „alle“."""
    if version not in ("", "neueste", "alle"):
        raise Abgelehnt("Für alle Arbeitsplätze geht nur die neueste oder alle Versionen.")
    with verbindung(mensch) as conn:
        conn.execute("UPDATE bibliothek SET fuer_alle = %s, alle_versionen = %s WHERE id = %s",
                     (bool(version), version == "alle", _eigene(conn, mensch, bib)["id"]))


def freigeben(mensch: str, bib: str, ziel: str, version: str) -> None:
    """`version`: leer = nicht (mehr) freigegeben, „neueste“, „alle“ oder eine Kennung."""
    with verbindung(mensch) as conn:
        b = _eigene(conn, mensch, bib)
        if not version:
            conn.execute("DELETE FROM bibliothek_platz WHERE mensch = %s AND bibliothek = %s AND ziel = %s",
                         (mensch, b["id"], ziel))
            return
        if not conn.execute("SELECT 1 FROM platz WHERE mensch = %s AND ziel = %s", (mensch, ziel)).fetchone():
            raise Abgelehnt("Diesen Arbeitsplatz gibt es nicht.")
        fest = None
        if version not in ("neueste", "alle"):
            v = _version(conn, mensch, version)
            if v["bibliothek"] != b["id"] or v["entwurf"]:
                raise Abgelehnt("Ein Entwurf lässt sich nicht fest einstellen. Erst veröffentlichen.")
            fest = v["id"]
        conn.execute("INSERT INTO bibliothek_platz (mensch, bibliothek, ziel, version, alle_versionen) "
                     "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (mensch, bibliothek, ziel) DO UPDATE SET "
                     "version = EXCLUDED.version, alle_versionen = EXCLUDED.alle_versionen",
                     (mensch, b["id"], ziel, fest, version == "alle"))


# --------------------------------------------------------------------------
# Was eine Sitzung sieht
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Eintrag:
    """Ein Dokument, wie es eine Sitzung sieht."""
    dokument: str
    name: str
    status: str
    seiten: int
    bibliothek: str = ""
    version: str = ""

    @property
    def herkunft(self) -> str:
        return f"{self.bibliothek}, version {self.version}" if self.bibliothek else ""


@dataclass
class Bib:
    id: str
    name: str
    beschreibung: str
    versionen: list[Version]  # sichtbare, neueste zuerst
    fest: bool
    alle: bool = False  # ohne Angabe jede Version, nicht nur die neueste
    dokumente: dict[str, list[Eintrag]] = field(default_factory=dict)


@dataclass
class Sicht:
    einzelne: list[Eintrag]
    bibliotheken: list[Bib]

    @property
    def leer(self) -> bool:
        return not self.einzelne and not self.bibliotheken


class NichtGefunden(Exception):
    """Die Meldung geht an das Modell, deshalb englisch."""


def sicht(mensch: str, sitzung: str, ziel: str) -> Sicht:
    with verbindung(mensch) as conn:
        einzelne = [Eintrag(str(z["id"]), z["name"], z["status"], z["seiten"]) for z in conn.execute(
            f"SELECT {SPALTEN}, d.name FROM dokument d WHERE d.mensch = %s AND d.einzeln AND (d.fuer_alle "
            "OR EXISTS (SELECT 1 FROM dokument_freigabe f WHERE f.mensch = d.mensch AND f.dokument = d.id "
            "           AND f.sitzung = %s) "
            "OR EXISTS (SELECT 1 FROM dokument_platz p WHERE p.mensch = d.mensch AND p.dokument = d.id "
            "           AND p.ziel = %s)) ORDER BY lower(d.name)", (mensch, sitzung, ziel)).fetchall()]
        bibs: dict[str, Bib] = {}
        for z in conn.execute(
                "SELECT b.id, b.name, b.beschreibung, p.version AS fest, "
                # Was für den Arbeitsplatz eingestellt ist, geht vor „für alle“.
                "CASE WHEN p.ziel IS NULL THEN b.alle_versionen ELSE p.alle_versionen END AS alle, "
                "v.id AS v_id, v.bezeichnung, v.stand, "
                "v.angelegt, v.notiz FROM bibliothek b "
                "LEFT JOIN bibliothek_platz p ON p.mensch = b.mensch AND p.bibliothek = b.id AND p.ziel = %s "
                "JOIN bibliothek_version v ON v.bibliothek = b.id AND NOT v.entwurf "
                "AND (p.version IS NULL OR p.version = v.id) "
                "WHERE b.mensch = %s AND (b.fuer_alle OR p.ziel IS NOT NULL) ORDER BY lower(b.name)",
                (ziel, mensch)).fetchall():
            b = bibs.setdefault(str(z["id"]), Bib(str(z["id"]), z["name"], z["beschreibung"], [],
                                                  z["fest"] is not None, z["alle"]))
            b.versionen.append(Version(str(z["v_id"]), z["bezeichnung"], z["stand"], z["angelegt"], z["notiz"]))
        von = {}
        for b in bibs.values():
            b.versionen = versionen.ordnen(b.versionen)
            for v in b.versionen:
                b.dokumente[v.id] = []
                von[v.id] = (b, v)
        if von:
            for z in conn.execute(
                    f"SELECT {SPALTEN}, v.name, v.version FROM version_dokument v "
                    "JOIN dokument d ON d.id = v.dokument WHERE v.mensch = %s AND v.version = ANY(%s::uuid[]) "
                    "ORDER BY lower(v.name)", (mensch, list(von))).fetchall():
                b, v = von[str(z["version"])]
                b.dokumente[v.id].append(Eintrag(str(z["id"]), z["name"], z["status"], z["seiten"],
                                                 b.name, v.bezeichnung))
    return Sicht(einzelne, list(bibs.values()))


def _treffer(namen: list[str], gesucht: str) -> list[int]:
    """Stellen in `namen`: genau, sonst ohne Endung, sonst als Teil."""
    g = gesucht.strip().strip('"„“').lower()
    for passt in (lambda n: n == g, lambda n: n.rsplit(".", 1)[0] == g.rsplit(".", 1)[0] or n.rsplit(".", 1)[0] == g,
                  lambda n: g in n):
        if (t := [i for i, n in enumerate(namen) if passt(n.lower())]):
            return t
    return []


def _aufzaehlung(namen: list[str]) -> str:
    return ", ".join(f'"{n}"' for n in namen[:15]) + (" …" if len(namen) > 15 else "")


ALLE = ("all", "alle", "*")


def zusammen(b: Bib) -> list[Eintrag]:
    """Die Dokumente aller Versionen, neueste zuerst. Eine Datei, die in
    mehreren unverändert steht, kommt einmal und nennt sie alle."""
    raus: dict[str, Eintrag] = {}
    for v in b.versionen:
        for e in b.dokumente[v.id]:
            da = raus.get(e.dokument)
            raus[e.dokument] = replace(da, version=f"{da.version}, {e.version}") if da else e
    return list(raus.values())


def fassungen(s: Sicht, dokument: str = "", bibliothek: str = "") -> list[tuple[Bib, list[tuple[Version, list[Eintrag]]]]]:
    """Je Bibliothek die Versionen, in denen das Dokument steht, neueste zuerst.
    Ein Teil des Namens genügt: „Handbuch“ trifft Handbuch-1.8.pdf und
    Handbuch-2.1.pdf. Ohne Dokument alle Versionen."""
    bibs = s.bibliotheken
    if bibliothek.strip():
        bibs = [bibs[i] for i in _treffer([b.name for b in bibs], bibliothek)]
    namen = sorted({e.name for b in bibs for l in b.dokumente.values() for e in l})
    passend = {namen[i] for i in _treffer(namen, dokument)} if dokument.strip() else set(namen)
    raus = []
    for b in bibs:
        vs = [(v, [e for e in b.dokumente[v.id] if e.name in passend]) for v in b.versionen]
        vs = [(v, l) for v, l in vs if l or not dokument.strip()]
        if vs:
            raus.append((b, vs))
    return raus


def waehlen(s: Sicht, bibliothek: str = "", version: str = "", dokument: str = "") -> tuple[list[Eintrag], list[str]]:
    """Die Dokumente zu den Angaben des Modells und Hinweise dazu, etwa welche
    Version benutzt wurde. Ohne Version je Bibliothek die feste oder neueste — oder jede, wenn der
    Mensch „alle Versionen“ eingestellt hat. `version="all"` verlangt das eigens."""
    bibliothek, version, dokument = bibliothek.strip(), version.strip(), dokument.strip()
    bibs, einzelne, hinweise = s.bibliotheken, s.einzelne, []
    if bibliothek:
        t = _treffer([b.name for b in bibs], bibliothek)
        if not t:
            raise NichtGefunden(f'No library "{bibliothek}" here. Available: '
                                + (_aufzaehlung([b.name for b in bibs]) or "none") + ".")
        if len(t) > 1:
            raise NichtGefunden(f'"{bibliothek}" matches several libraries: '
                                + _aufzaehlung([bibs[i].name for i in t]) + ". Use the full name.")
        bibs, einzelne = [bibs[t[0]]], []
    if version:
        einzelne = []  # einzelne Dokumente haben keine Version
    raus = list(einzelne)
    gefunden = False
    for b in bibs:
        if version.lower() in ALLE or (not version and b.alle):
            gefunden = True
            raus += zusammen(b)
            continue
        v = versionen.aufloesen(b.versionen, version, streng=b.fest)
        if v is None:
            continue
        gefunden = True
        if version and version.lower() not in versionen.NEUESTE and v.bezeichnung.lower() != version.lower():
            hinweise.append(f'Asked for version {version} of "{b.name}", used {v.bezeichnung}.')
        raus += b.dokumente[v.id]
    if version and not gefunden:
        da = "; ".join(f'"{b.name}": ' + ", ".join(v.bezeichnung for v in b.versionen[:15])
                       + (" (fixed by the user for this workspace)" if b.fest else "") for b in bibs)
        raise NichtGefunden(f"Version {version} is not available here. " + (f"Available: {da}." if da else
                                                                         "No libraries are shared here."))
    if dokument:
        t = _treffer([e.name for e in raus], dokument)
        if not t:
            # Gibt es das Dokument nur in anderen Versionen, hilft das mehr als
            # die Liste dessen, was in dieser steht.
            if (woanders := [(b, vs) for b, vs in fassungen(Sicht([], bibs), dokument) if vs]):
                raise NichtGefunden(f'"{dokument}" is not in that version. It exists in ' + "; ".join(
                    f'"{b.name}": version ' + ", ".join(v.bezeichnung for v, _ in vs) for b, vs in woanders) + ".")
            raise NichtGefunden(f'No document "{dokument}" here. Available: '
                                + (_aufzaehlung([e.name for e in raus]) or "none") + ".")
        raus = [raus[i] for i in t]
    return raus, hinweise


def eines(s: Sicht, dokument: str, bibliothek: str = "", version: str = "") -> tuple[Eintrag, list[str]]:
    """Genau ein Dokument — zum Lesen."""
    if not dokument.strip():
        raise NichtGefunden("Name the document, as shown by document_search or document_list.")
    treffer, hinweise = waehlen(s, bibliothek, version, dokument)
    if len(treffer) > 1 and len({(e.bibliothek, e.name.lower()) for e in treffer}) == 1 and treffer[0].bibliothek:
        # Dasselbe Dokument in mehreren Versionen: das neueste, und sagen, dass
        # es andere gibt.
        hinweise.append(f'"{treffer[0].name}" exists in several versions, this is {treffer[0].version}. Others: '
                        + "; ".join(e.version for e in treffer[1:]) + " (use the version parameter).")
        treffer = treffer[:1]
    if len(treffer) > 1:
        raise NichtGefunden(f'"{dokument}" matches several documents: ' + "; ".join(
            f'"{e.name}"' + (f" (library {e.herkunft})" if e.bibliothek else "") for e in treffer[:15])
            + ". Give the full name, and the library if needed.")
    if treffer[0].status != "fertig":
        raise NichtGefunden(f'"{treffer[0].name}" is not readable yet.')
    return treffer[0], hinweise
