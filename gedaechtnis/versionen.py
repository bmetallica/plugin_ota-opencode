"""Versionen einer Bibliothek ordnen und auflösen — ohne Datenbank.

Nach dem Vorbild von docs-mcp-server: Eine Angabe trifft die genaue Version,
einen Bereich (`18.x`, `18`, `^18.2`, `~18.2`) oder die nächstältere. Freie
Bezeichnungen („Stand März 2026“) gehen auch; sie ordnet das Datum.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence

_NUMMER = re.compile(r"v?(\d{1,9}(?:\.\d{1,9}){0,4})(?:[-+]?([A-Za-z][0-9A-Za-z.\-]*))?", re.I)
_BEREICH = re.compile(r"v?(\d+(?:\.\d+)*)\.[x*]", re.I)
NEUESTE = ("", "latest", "newest", "neueste", "aktuell", "current")
# Nicht als Bezeichnung erlaubt: Diese Wörter wählen schon etwas aus.
VERGEBEN = (*NEUESTE, "all", "alle", "*")


@dataclass(frozen=True)
class Version:
    id: str
    bezeichnung: str
    stand: date
    angelegt: datetime
    notiz: str = ""


def nummer(text: str) -> tuple[tuple[int, ...], str] | None:
    """„v2.1-rc1“ → ((2, 1), "rc1"); None, wenn es keine Versionsnummer ist."""
    m = _NUMMER.fullmatch(text.strip())
    if not m:
        return None
    return tuple(int(t) for t in m.group(1).split(".")), (m.group(2) or "").lower()


def _schluessel(n: tuple[tuple[int, ...], str]) -> tuple:
    zahlen, zusatz = n
    while len(zahlen) > 1 and zahlen[-1] == 0:  # 2.0 = 2
        zahlen = zahlen[:-1]
    # Eine Vorabversion liegt vor der fertigen; Zahlen darin zählen als Zahl.
    teile = tuple((0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.findall(r"\d+|\D+", zusatz))
    return zahlen, (1, ()) if not zusatz else (0, teile)


def ordnen(versionen: Sequence[Version]) -> list[Version]:
    """Neueste zuerst: nach Nummer, wenn alle eine haben, sonst nach Datum."""
    nummern = {v.id: nummer(v.bezeichnung) for v in versionen}
    if all(nummern.values()):
        return sorted(versionen, key=lambda v: (_schluessel(nummern[v.id]), v.angelegt), reverse=True)
    return sorted(versionen, key=lambda v: (v.stand, v.angelegt), reverse=True)


def neueste(versionen: Sequence[Version]) -> Version | None:
    """Die Vorgabe. Eine Vorabversion (2.0-rc1) nur, wenn es nichts anderes gibt."""
    reihe = ordnen(versionen)
    fertige = [v for v in reihe if not (nummer(v.bezeichnung) or ((), ""))[1]]
    return (fertige or reihe or [None])[0]


def aufloesen(versionen: Sequence[Version], ziel: str, streng: bool = False) -> Version | None:
    """Die Version zu einer Angabe. `streng` (fest gewählt): nur genau oder im
    Bereich, nie die nächstältere."""
    ziel = (ziel or "").strip()
    if ziel.lower() in NEUESTE:
        return neueste(versionen)
    reihe = ordnen(versionen)
    for v in reihe:
        if v.bezeichnung.strip().lower() == ziel.lower():
            return v
    gesucht = nummer(re.sub(r"^version\s+", "", ziel, flags=re.I))
    nummern = [(v, n) for v in reihe if (n := nummer(v.bezeichnung))]
    if gesucht:
        for v, n in nummern:
            if _schluessel(n) == _schluessel(gesucht):
                return v
    fertige = [(v, n) for v, n in nummern if not n[1]]

    def mit_anfang(anfang: tuple[int, ...], ab: tuple[int, ...] = ()) -> Version | None:
        return next((v for v, n in fertige
                     if (n[0] + (0,) * len(anfang))[:len(anfang)] == anfang and n[0] >= ab), None)

    if (m := _BEREICH.fullmatch(ziel)):
        return mit_anfang(tuple(int(t) for t in m.group(1).split(".")))
    if ziel[:1] in "^~" and (g := nummer(ziel[1:])):
        return mit_anfang(g[0][:1] if ziel[0] == "^" else g[0][:2], g[0])
    if gesucht:
        # „18“ ohne eigene Version 18: die neueste 18.x.
        if not gesucht[1] and (v := mit_anfang(gesucht[0])):
            return v
        if streng:
            return None
        return next((v for v, n in fertige if _schluessel(n) < _schluessel(gesucht)), None)
    # Freie Bezeichnung: ein eindeutiger Teil davon genügt („März 2026“).
    teil = [v for v in reihe if ziel.lower() in v.bezeichnung.lower()]
    return teil[0] if len(teil) == 1 else None
