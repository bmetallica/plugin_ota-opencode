"""Dokumente je Mensch: hochladen, im Hintergrund auslesen, freigeben.

Ein Dokument ist eine Datei, einmal gespeichert und verarbeitet. Es steht
**einzeln** in der Liste und wird je Sitzung (`dokument_freigabe`), je
Arbeitsplatz (`dokument_platz`) oder für alle (`fuer_alle`) freigegeben —
oder es gehört zu Versionen von Bibliotheken (bibliothek.py), oder beides.
Was eine Sitzung davon sieht, sagt bibliothek.sicht; gesucht wird in suche.py.

Das Auslesen läuft in einem eigenen Prozess (auslesen.py) mit Grenzen für
Zeit und Speicher. Zugangsdaten im Text werden geschwärzt statt das
Dokument abzulehnen: Ein Handbuch mit einem Beispiel-Token soll trotzdem
nutzbar sein. Fehlen Embeddings (Server aus), sucht die Wortsuche, und die
Pflege holt das Einbetten nach.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import resource
import subprocess
import sys
import threading
import uuid
from typing import Any

from . import auslesen, einbettung, einstellungen, filter, markdown, speicher
from .db import verbindung
from .speicher import Abgelehnt

log = logging.getLogger("gedaechtnis.dokumente")

# Wie ausgelesen und zerlegt wird. Erhöhen, wenn sich daran etwas ändert:
# Dann liest der Dienst vorhandene Dokumente im Hintergrund neu.
FASSUNG = 1
# Texterkennung braucht etwa eine Sekunde je gescannter Seite.
ZEITLIMIT = 900
SPEICHER_GRENZE = 2048 * 1024 * 1024
# Die Bibliothek startet sonst je Prozessorkern mehrere Threads, und jeder
# reserviert 64 MB Adressraum: Ab etwa 32 Kernen sprengt das die Grenze, und
# kein PDF ist mehr lesbar.
LESE_UMGEBUNG = {"TOKIO_WORKER_THREADS": "4", "RAYON_NUM_THREADS": "4", "OMP_THREAD_LIMIT": "4",
                 "MALLOC_ARENA_MAX": "2"}

_wecker = threading.Event()


def typ_von(name: str) -> str:
    endung = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if endung not in auslesen.TYPEN:
        raise Abgelehnt(f"Dateien vom Typ .{endung or '?'} werden nicht unterstützt. Möglich: "
                        "PDF, Word, Excel, PowerPoint, ODT, ODS, ODP, RTF, EPUB, HTML, TXT, MD, CSV "
                        "und andere Textdateien.")
    return endung


def _belegt(conn, mensch: str) -> int:
    z = conn.execute("SELECT coalesce(sum(groesse), 0) + coalesce(sum(zeichen), 0) AS n "
                     "FROM dokument WHERE mensch = %s", (mensch,)).fetchone()
    return int(z["n"])


def stand(mensch: str) -> dict[str, int]:
    w = einstellungen.werte()
    with verbindung(mensch) as conn:
        return {"belegt": _belegt(conn, mensch), "grenze": int(w["dokument_kontingent_mb"]) * 1048576,
                "datei_grenze": int(w["dokument_mb"]) * 1048576}


def hochladen(mensch: str, name: str, daten: bytes, version: str | None = None,
              allein: bool = False) -> dict[str, Any]:
    """Eine Datei einzeln oder in eine Version einer Bibliothek. Dort ersetzt
    sie eine gleichen Namens, mit `allein` alles, was darin stand (so lädt die
    Ansicht hoch: ein Dokument, je Version eine Datei). Gleicher Inhalt liegt nur einmal in der Datenbank."""
    name = re.sub(r"[\x00-\x1f/\\]", "_", (name or "").strip())[-200:] or "Dokument"
    typ = typ_von(name)
    w = einstellungen.werte()
    if not daten:
        raise Abgelehnt("Die Datei ist leer.")
    if len(daten) > int(w["dokument_mb"]) * 1048576:
        raise Abgelehnt(f"Zu groß: höchstens {w['dokument_mb']} MB je Datei.")
    pruefsumme = hashlib.sha256(daten).digest()
    with verbindung(mensch) as conn:
        conn.execute("INSERT INTO mensch (id) VALUES (%s) ON CONFLICT DO NOTHING", (mensch,))
        if version and not conn.execute("SELECT 1 FROM bibliothek_version WHERE mensch = %s AND id = %s",
                                        (mensch, version)).fetchone():
            raise Abgelehnt("Diese Version gibt es nicht (mehr).")
        da = conn.execute("SELECT id, name, einzeln FROM dokument WHERE mensch = %s AND hash = %s",
                          (mensch, pruefsumme)).fetchone()
        if da and not version and da["einzeln"]:
            raise Abgelehnt(f"Dieses Dokument ist schon da: „{da['name']}“.")
        if da:
            kennung = da["id"]
            if not version:
                conn.execute("UPDATE dokument SET einzeln = true, name = %s WHERE id = %s", (name, kennung))
        else:
            if _belegt(conn, mensch) + len(daten) > int(w["dokument_kontingent_mb"]) * 1048576:
                raise Abgelehnt(f"Die Dokumente belegen schon fast {w['dokument_kontingent_mb']} MB. "
                                "Erst Altes löschen.")
            kennung = uuid.uuid4()
            conn.execute("INSERT INTO dokument (id, mensch, name, typ, groesse, hash, original, einzeln, fassung) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (kennung, mensch, name, typ, len(daten), pruefsumme, daten, not version, FASSUNG))
            conn.execute("INSERT INTO protokoll (mensch, aktion, anzahl) VALUES (%s, 'dokument_neu', %s)",
                         (mensch, len(daten)))
        if version:
            conn.execute("DELETE FROM version_dokument WHERE mensch = %s AND version = %s "
                         "AND (%s OR lower(name) = lower(%s))", (mensch, version, allein, name))
            conn.execute("INSERT INTO version_dokument (mensch, version, dokument, name) VALUES (%s, %s, %s, %s) "
                         "ON CONFLICT (version, dokument) DO UPDATE SET name = EXCLUDED.name",
                         (mensch, version, kennung, name))
            verwaiste_loeschen(conn, mensch)
    _wecker.set()
    return {"id": str(kennung), "name": name}


def umbenennen(mensch: str, dok: str, name: str) -> None:
    """Ein einzelnes Dokument. Die Endung bleibt, sie sagt beim Herunterladen,
    was die Datei ist."""
    name = re.sub(r"[\x00-\x1f/\\]", "_", (name or "").strip())[:190]
    if not name:
        raise Abgelehnt("Der Name fehlt.")
    with verbindung(mensch) as conn:
        z = conn.execute("SELECT typ FROM dokument WHERE mensch = %s AND id = %s AND einzeln", (mensch, dok)).fetchone()
        if not z:
            raise Abgelehnt("Dieses Dokument gibt es nicht (mehr).")
        if not name.lower().endswith("." + z["typ"]):
            name += "." + z["typ"]
        conn.execute("UPDATE dokument SET name = %s WHERE id = %s", (name, dok))


def bald_veroeffentlichen(mensch: str) -> None:
    """Versionen, die auf ihre Dateien warten und sie jetzt alle haben. Ist
    eine nicht lesbar, wartet die Version weiter: Der Mensch entscheidet."""
    with verbindung(mensch) as conn:
        conn.execute("UPDATE bibliothek_version v SET entwurf = false, sobald_fertig = false "
                     "WHERE v.mensch = %s AND v.sobald_fertig AND NOT EXISTS (SELECT 1 FROM version_dokument x "
                     "JOIN dokument d ON d.id = x.dokument WHERE x.version = v.id AND d.status <> 'fertig')", (mensch,))


def verwaiste_loeschen(conn, mensch: str) -> None:
    """Dateien, die weder einzeln noch in einer Version stehen."""
    conn.execute("DELETE FROM dokument d WHERE d.mensch = %s AND NOT d.einzeln AND NOT EXISTS "
                 "(SELECT 1 FROM version_dokument v WHERE v.dokument = d.id)", (mensch,))


SPALTEN = ("d.id, d.typ, d.groesse, d.status, d.fehler, d.zeichen, d.geschwaerzt, d.angelegt, "
           "(SELECT count(*) FROM dokument_seite s WHERE s.dokument = d.id) AS seiten")


def liste(mensch: str) -> list[dict[str, Any]]:
    """Die einzelnen Dokumente, ohne die aus Bibliotheken."""
    with verbindung(mensch) as conn:
        return conn.execute(
            f"SELECT {SPALTEN}, d.name, d.fuer_alle, "
            "(SELECT count(*) FROM dokument_freigabe f WHERE f.dokument = d.id) AS freigaben, "
            "(SELECT coalesce(array_agg(p.ziel), '{}') FROM dokument_platz p WHERE p.dokument = d.id) AS plaetze "
            "FROM dokument d WHERE d.mensch = %s AND d.einzeln ORDER BY d.angelegt DESC", (mensch,)).fetchall()


def original(mensch: str, dok: str) -> dict[str, Any] | None:
    with verbindung(mensch) as conn:
        return conn.execute("SELECT name, typ, original FROM dokument WHERE mensch = %s AND id = %s",
                            (mensch, dok)).fetchone()


def loeschen(mensch: str, dok: str) -> None:
    """Aus der Liste der einzelnen. Steht die Datei auch in einer Bibliothek,
    bleibt sie dort."""
    with verbindung(mensch) as conn:
        conn.execute("UPDATE dokument SET einzeln = false, fuer_alle = false WHERE mensch = %s AND id = %s",
                     (mensch, dok))
        conn.execute("DELETE FROM dokument_freigabe WHERE mensch = %s AND dokument = %s", (mensch, dok))
        conn.execute("DELETE FROM dokument_platz WHERE mensch = %s AND dokument = %s", (mensch, dok))
        verwaiste_loeschen(conn, mensch)
        conn.execute("INSERT INTO protokoll (mensch, aktion) VALUES (%s, 'dokument_geloescht')", (mensch,))


def alle_loeschen(mensch: str) -> int:
    with verbindung(mensch) as conn:
        conn.execute("DELETE FROM bibliothek WHERE mensch = %s", (mensch,))
        return conn.execute("DELETE FROM dokument WHERE mensch = %s", (mensch,)).rowcount


def fuer_alle(mensch: str, dok: str, wert: bool) -> None:
    with verbindung(mensch) as conn:
        conn.execute("UPDATE dokument SET fuer_alle = %s WHERE mensch = %s AND id = %s",
                     (bool(wert), mensch, dok))


def freigeben(mensch: str, sitzung: str, dok: str, wert: bool) -> None:
    if sitzung == speicher.HAUPT:
        raise Abgelehnt("Für das Hauptgedächtnis gibt es „für alle Sitzungen“.")
    with verbindung(mensch) as conn:
        if not conn.execute("SELECT 1 FROM dokument WHERE mensch = %s AND id = %s", (mensch, dok)).fetchone() \
                or not conn.execute("SELECT 1 FROM sitzung WHERE mensch = %s AND kennung = %s",
                                    (mensch, sitzung)).fetchone():
            raise Abgelehnt("Dieses Dokument oder diese Sitzung gibt es nicht.")
        if wert:
            conn.execute("INSERT INTO dokument_freigabe (mensch, sitzung, dokument) VALUES (%s, %s, %s) "
                         "ON CONFLICT DO NOTHING", (mensch, sitzung, dok))
        else:
            conn.execute("DELETE FROM dokument_freigabe WHERE mensch = %s AND sitzung = %s AND dokument = %s",
                         (mensch, sitzung, dok))


def freigeben_platz(mensch: str, ziel: str, dok: str, wert: bool) -> None:
    with verbindung(mensch) as conn:
        if not wert:
            conn.execute("DELETE FROM dokument_platz WHERE mensch = %s AND ziel = %s AND dokument = %s",
                         (mensch, ziel, dok))
            return
        n = conn.execute("INSERT INTO dokument_platz (mensch, dokument, ziel) "
                         "SELECT d.mensch, d.id, p.ziel FROM dokument d JOIN platz p ON p.mensch = d.mensch "
                         "WHERE d.mensch = %s AND d.id = %s AND d.einzeln AND p.ziel = %s "
                         "ON CONFLICT DO NOTHING RETURNING 1", (mensch, dok, ziel)).fetchone()
        if not n and not conn.execute("SELECT 1 FROM dokument_platz WHERE mensch = %s AND dokument = %s "
                                      "AND ziel = %s", (mensch, dok, ziel)).fetchone():
            raise Abgelehnt("Dieses Dokument oder diesen Arbeitsplatz gibt es nicht.")


def freigegeben(mensch: str, sitzung: str) -> set[str]:
    with verbindung(mensch) as conn:
        return {str(z["dokument"]) for z in conn.execute(
            "SELECT dokument FROM dokument_freigabe WHERE mensch = %s AND sitzung = %s",
            (mensch, sitzung)).fetchall()}


# --------------------------------------------------------------------------
# Verarbeitung im Hintergrund
# --------------------------------------------------------------------------

def _grenzen() -> None:  # im Kindprozess, vor dem Start
    resource.setrlimit(resource.RLIMIT_AS, (SPEICHER_GRENZE, SPEICHER_GRENZE))
    resource.setrlimit(resource.RLIMIT_CPU, (ZEITLIMIT, ZEITLIMIT))


def _auslesen(daten: bytes, typ: str) -> list[dict[str, Any]]:
    try:
        p = subprocess.run([sys.executable, "-m", "gedaechtnis.auslesen", typ], input=daten,
                           capture_output=True, timeout=ZEITLIMIT + 20, preexec_fn=_grenzen,
                           env={**os.environ, **LESE_UMGEBUNG})
    except subprocess.TimeoutExpired as exc:
        raise Abgelehnt("Das Auslesen dauerte zu lange.") from exc
    try:
        erg = json.loads((p.stdout or b"{}").rsplit(b"\n", 1)[-1])
    except ValueError:
        erg = {}
    if "seiten" not in erg:
        # Was der Mensch liest, ist allgemein; hier steht die Ursache.
        log.warning("Auslesen gescheitert (%s, Ende %s): %s", typ, p.returncode,
                    " ".join(p.stderr.decode("utf-8", "replace").split())[-600:] or "ohne Meldung")
        raise Abgelehnt(erg.get("fehler") or "Das Auslesen ist abgebrochen. Die Ursache steht im Log des Dienstes.")
    return erg["seiten"]


def fuer_einbettung(titel: str, pfad: str, inhalt: str) -> str:
    """Name und Kapitel gehen mit: Ein Absatz „Alle 500 Stunden wechseln“ sagt
    erst unter „Wartung > Öl“, worum es geht."""
    return "\n".join(t for t in (titel, pfad, inhalt) if t)


def verarbeiten(dok: dict[str, Any]) -> None:
    """Ein Dokument: nach Markdown, schwärzen, zerlegen, einbetten, speichern."""
    mensch, dok_id = str(dok["mensch"]), dok["id"]
    try:
        seiten = _auslesen(bytes(dok["original"]), dok["typ"])
        geschwaerzt = 0
        for s in seiten:
            s["text"], n = filter.schwaerzen(s["text"])
            geschwaerzt += n
        abschnitte = markdown.abschnitte(seiten)
        if not abschnitte:
            raise Abgelehnt("Im Dokument steht kein Text.")
        titel = dok["name"].rsplit(".", 1)[0]
        pfade = [" > ".join(a.pfad)[:400] for a in abschnitte]
        vektoren: list[list[float] | None] = [None] * len(abschnitte)
        modell = einbettung.modell()
        if modell:
            texte = [fuer_einbettung(titel, p, a.text) for a, p in zip(abschnitte, pfade)]
            for i in range(0, len(texte), 32):
                v = einbettung.einbetten(texte[i:i + 32], zeitlimit=120.0)
                if not v:
                    break
                vektoren[i:i + len(v)] = v
        ueberschrift: dict[int, str] = {}
        for a in abschnitte:
            if a.pfad:
                ueberschrift.setdefault(a.seite, a.pfad[-1])
        with verbindung(mensch) as conn:
            conn.execute("DELETE FROM dokument_abschnitt WHERE dokument = %s", (dok_id,))
            conn.execute("DELETE FROM dokument_seite WHERE dokument = %s", (dok_id,))
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO dokument_seite (mensch, dokument, nummer, quelle, titel, inhalt) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    [(mensch, dok_id, s["nr"], s["quelle"][:200], ueberschrift.get(s["nr"], "")[:200], s["text"])
                     for s in seiten])
                cur.executemany(
                    "INSERT INTO dokument_abschnitt (mensch, dokument, nummer, seite, quelle, titel, pfad, "
                    "inhalt, einbettung, modell) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)",
                    [(mensch, dok_id, i, a.seite, a.quelle[:200], titel, p, a.text,
                      einbettung.als_text(v) if v else None, modell if v else None)
                     for i, (a, p, v) in enumerate(zip(abschnitte, pfade, vektoren))])
            conn.execute("UPDATE dokument SET status = 'fertig', fehler = NULL, zeichen = %s, "
                         "geschwaerzt = %s, fassung = %s WHERE id = %s",
                         (sum(len(s["text"]) for s in seiten), geschwaerzt, FASSUNG, dok_id))
        log.info("Dokument verarbeitet: %d Seiten, %d Abschnitte (%s)", len(seiten), len(abschnitte), dok["typ"])
    except Abgelehnt as exc:
        with verbindung(mensch) as conn:
            # War es schon durchsuchbar (Neulesen nach einem Update), bleibt es das.
            conn.execute("UPDATE dokument SET status = CASE WHEN EXISTS (SELECT 1 FROM dokument_abschnitt a "
                         "WHERE a.dokument = dokument.id) THEN 'fertig' ELSE 'fehler' END, "
                         "fehler = CASE WHEN EXISTS (SELECT 1 FROM dokument_abschnitt a "
                         "WHERE a.dokument = dokument.id) THEN NULL ELSE %s END, fassung = %s WHERE id = %s",
                         (str(exc)[:500], FASSUNG, dok_id))
        log.info("Dokument nicht lesbar (%s): %s", dok["typ"], str(exc)[:120])


def einmal() -> int:
    """Das nächste wartende Dokument verarbeiten, danach eines mit alter
    Fassung. 1, wenn eines da war."""
    with verbindung(system=True) as conn:
        dok = conn.execute(
            "UPDATE dokument SET status = 'liest' WHERE id = (SELECT id FROM dokument "
            "WHERE status = 'wartet' ORDER BY angelegt LIMIT 1 FOR UPDATE SKIP LOCKED) "
            "RETURNING id, mensch, name, typ, original").fetchone()
        # Beim Neulesen bleibt der Status, wie er ist: durchsuchbar.
        dok = dok or conn.execute(
            "SELECT id, mensch, name, typ, original FROM dokument WHERE fassung < %s "
            "AND status IN ('fertig', 'fehler') ORDER BY angelegt LIMIT 1", (FASSUNG,)).fetchone()
    if not dok:
        return 0
    try:
        verarbeiten(dok)
    except Exception as exc:  # noqa: BLE001 — sonst käme dasselbe Dokument ewig wieder
        log.exception("Dokument nicht verarbeitet")
        with verbindung(system=True) as conn:
            conn.execute("UPDATE dokument SET status = CASE WHEN status = 'fertig' THEN status ELSE 'fehler' END, "
                         "fehler = %s, fassung = %s WHERE id = %s",
                         (f"Nicht verarbeitet ({type(exc).__name__}).", FASSUNG, dok["id"]))
    bald_veroeffentlichen(str(dok["mensch"]))
    return 1


def neu_starten() -> None:
    """Nach einem Neustart: Was mitten im Lesen war, noch einmal."""
    with verbindung(system=True) as conn:
        conn.execute("UPDATE dokument SET status = 'wartet' WHERE status = 'liest'")


def schleife() -> None:
    """Im eigenen Thread (haupt.py): wartet auf neue Dokumente."""
    neu_starten()
    while True:
        try:
            while einmal():
                pass
        except Exception as exc:  # noqa: BLE001 — die Schleife darf nie sterben
            log.warning("Verarbeitung fehlgeschlagen: %s", exc)
        _wecker.wait(30)
        _wecker.clear()


def nachholen_einbettung(modell: str, menge: int = 64) -> int:
    """Für die Pflege: Abschnitte ohne (aktuelle) Einbettung."""
    with verbindung(system=True) as conn:
        offen = conn.execute("SELECT id, titel, pfad, inhalt FROM dokument_abschnitt WHERE modell IS DISTINCT FROM %s "
                             "LIMIT %s", (modell, menge)).fetchall()
    if not offen:
        return 0
    vektoren = einbettung.einbetten([fuer_einbettung(a["titel"], a["pfad"], a["inhalt"]) for a in offen],
                                    zeitlimit=120.0)
    if not vektoren:
        return 0
    with verbindung(system=True) as conn:
        for a, v in zip(offen, vektoren):
            conn.execute("UPDATE dokument_abschnitt SET einbettung = %s::vector, modell = %s WHERE id = %s",
                         (einbettung.als_text(v), modell, a["id"]))
    return len(offen)
