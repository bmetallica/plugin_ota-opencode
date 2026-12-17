"""Markdown gliedern: in Kapitel (zum Lesen) und in Abschnitte (zum Suchen).

Abschnitte richten sich nach dem Aufbau des Textes: Eine Überschrift erster
oder zweiter Ordnung beginnt einen neuen, Codeblöcke und Tabellen bleiben
möglichst ganz. Muss eine Tabelle geteilt werden, steht ihr Kopf über jedem
Teil. Jeder Abschnitt kennt seinen **Pfad** („Wartung > Ölwechsel“); der geht
in die Suche und in die Einbettung ein.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Zeichen je Abschnitt: ab KLEIN darf eine neue Überschrift trennen, ZIEL ist
# die gewünschte Länge, GROSS die Grenze.
KLEIN = 400
ZIEL = 1500
GROSS = 3000
# Ein Kapitel ohne Überschriften wird in Teile dieser Länge zerlegt.
TEIL = 6000

_KOPF = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_ZAUN = re.compile(r"^\s*(```+|~~~+)")


def _einzeilig(text: str) -> str:
    """Überschrift ohne Auszeichnung, für Quelle und Pfad."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\s+", " ", re.sub(r"[*_`]{1,3}(\S(?:.*?\S)?)[*_`]{1,3}", r"\1", text)).strip()[:120]


def tabelle(zeilen: list[list[str]]) -> str:
    if not zeilen:
        return ""
    breite = max(len(z) for z in zeilen)

    def zeile(z: list[str]) -> str:
        felder = [re.sub(r"\s+", " ", str(f)).replace("|", "\\|").strip() for f in z]
        return "| " + " | ".join(felder + [""] * (breite - len(felder))) + " |"

    return "\n".join([zeile(zeilen[0]), "|" + " --- |" * breite, *(zeile(z) for z in zeilen[1:])])


def teile(text: str) -> list[dict[str, str]]:
    """Text ohne Überschriften: in nummerierte Teile, an Zeilenenden getrennt."""
    text = text.strip()
    if len(text) <= TEIL:
        return [{"quelle": "", "text": text}]
    raus, puffer, n = [], [], 0
    for zeile in text.splitlines():
        while len(zeile) > TEIL:  # eine Riesenzeile (minimiertes JSON)
            puffer.append(zeile[:TEIL])
            raus.append("\n".join(puffer))
            puffer, n, zeile = [], 0, zeile[TEIL:]
        if puffer and n + len(zeile) > TEIL:
            raus.append("\n".join(puffer))
            puffer, n = [], 0
        puffer.append(zeile)
        n += len(zeile) + 1
    if puffer:
        raus.append("\n".join(puffer))
    raus = [r for r in raus if r.strip()]
    return [{"quelle": f"Teil {i}", "text": r} for i, r in enumerate(raus, 1)]


def kapitel(text: str) -> list[dict[str, str]]:
    """An Überschriften erster und zweiter Ordnung getrennt. Ohne solche:
    nummerierte Teile."""
    stuecke: list[tuple[str, list[str]]] = [("", [])]
    zaun = ""
    for zeile in text.splitlines():
        m = _ZAUN.match(zeile)
        if m:
            zaun = "" if zaun and m.group(1).startswith(zaun) else (zaun or m.group(1)[:3])
        k = None if zaun else _KOPF.match(zeile)
        if k and len(k.group(1)) <= 2:
            stuecke.append((_einzeilig(k.group(2)), [zeile]))
        else:
            stuecke[-1][1].append(zeile)
    fertig = [(q, "\n".join(z)) for q, z in stuecke if "\n".join(z).strip()]
    if not any(q for q, _ in fertig):
        return teile(text)
    return [{"quelle": q, "text": t} for q, t in fertig]


@dataclass
class Abschnitt:
    seite: int
    quelle: str
    pfad: list[str]
    text: str


@dataclass
class _Block:
    text: str
    art: str  # kopf | text | code | tabelle
    ebene: int = 0
    pfad: list[str] = field(default_factory=list)


def _bloecke(text: str, stapel: list[tuple[int, str]]) -> list[_Block]:
    """Zeilen zu Blöcken. `stapel` sind die offenen Überschriften; er gilt
    über Seiten hinweg (ein Kapitel eines PDFs geht auf der nächsten weiter)."""
    raus: list[_Block] = []
    puffer: list[str] = []
    art = "text"
    zaun = ""

    def ab() -> None:
        nonlocal puffer, art
        if "\n".join(puffer).strip():
            raus.append(_Block("\n".join(puffer).strip("\n"), art, pfad=[t for _, t in stapel]))
        puffer, art = [], "text"

    for zeile in text.splitlines():
        m = _ZAUN.match(zeile)
        if zaun:
            puffer.append(zeile)
            if m and m.group(1).startswith(zaun):
                zaun = ""
                ab()
            continue
        if m:
            ab()
            zaun, art = m.group(1)[:3], "code"
            puffer.append(zeile)
            continue
        k = _KOPF.match(zeile)
        if k:
            ab()
            ebene = len(k.group(1))
            while stapel and stapel[-1][0] >= ebene:
                stapel.pop()
            stapel.append((ebene, _einzeilig(k.group(2))))
            raus.append(_Block(zeile.strip(), "kopf", ebene, [t for _, t in stapel]))
            continue
        if zeile.lstrip().startswith("|"):
            if art != "tabelle":
                ab()
                art = "tabelle"
            puffer.append(zeile.strip())
            continue
        if art == "tabelle":
            ab()
        if not zeile.strip():
            ab()
        else:
            puffer.append(zeile)
    ab()
    return raus


def _teilen(b: _Block) -> list[str]:
    """Einen Block über GROSS zerlegen."""
    if len(b.text) <= GROSS:
        return [b.text]
    zeilen = b.text.split("\n")
    vor, nach = [], ""
    if b.art == "tabelle" and len(zeilen) > 2 and re.fullmatch(r"[|:\-\s]+", zeilen[1]) \
            and len(zeilen[0]) < ZIEL // 2:
        vor, zeilen = zeilen[:2], zeilen[2:]
    elif b.art == "code":
        vor, nach, zeilen = zeilen[:1], zeilen[0].strip()[:3], zeilen[1:]
        if zeilen and _ZAUN.match(zeilen[-1]):
            zeilen = zeilen[:-1]
    fein: list[str] = []
    for z in zeilen:
        while len(z) > ZIEL:  # lange Zeile: möglichst am Satzende, sonst am Wort
            i = max(z.rfind(". ", 0, ZIEL) + 1, 0)
            i = i if i > ZIEL // 2 else z.rfind(" ", 0, ZIEL)
            i = i if i > ZIEL // 2 else ZIEL
            fein.append(z[:i].rstrip())
            z = z[i:].lstrip()
        fein.append(z)
    raus, puffer, n = [], [], 0
    for z in fein:
        if puffer and n + len(z) > ZIEL:
            raus.append("\n".join([*vor, *puffer, *([nach] if nach else [])]))
            puffer, n = [], 0
        puffer.append(z)
        n += len(z) + 1
    if puffer:
        raus.append("\n".join([*vor, *puffer, *([nach] if nach else [])]))
    return raus


def _gemeinsam(a: list[str], b: list[str]) -> list[str]:
    """Der Pfad eines zusammengelegten Abschnitts: der tiefere, wenn einer den
    anderen enthält, sonst der gemeinsame Anfang."""
    if a[:len(b)] == b:
        return a
    if b[:len(a)] == a:
        return b
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


def abschnitte(seiten: list[dict[str, Any]]) -> list[Abschnitt]:
    """Alle Seiten eines Dokuments in Abschnitte; keiner geht über eine
    Seitengrenze, damit die Quelle stimmt."""
    raus: list[Abschnitt] = []
    stapel: list[tuple[int, str]] = []
    for i, seite in enumerate(seiten, 1):
        nr = seite.get("nr", i)
        puffer: list[str] = []
        pfad: list[str] | None = None
        n = 0

        def ab() -> None:
            nonlocal puffer, pfad, n
            if puffer:
                raus.append(Abschnitt(nr, seite["quelle"], pfad or [], "\n\n".join(puffer)))
            puffer, pfad, n = [], None, 0

        for b in _bloecke(seite["text"], stapel):
            # Eine Überschrift trennt, sobald genug da ist — sie gehört zum
            # Text nach ihr, nicht zu dem davor.
            if b.art == "kopf" and n >= (KLEIN if b.ebene <= 2 else ZIEL // 2):
                ab()
            for stueck in _teilen(b):
                if puffer and n + len(stueck) > ZIEL and n >= KLEIN:
                    ab()
                elif puffer and n + len(stueck) > GROSS:
                    ab()
                pfad = b.pfad if pfad is None else _gemeinsam(pfad, b.pfad)
                puffer.append(stueck)
                n += len(stueck) + 2
        ab()
    return raus
