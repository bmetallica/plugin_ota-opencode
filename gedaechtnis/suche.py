"""Die Relevanzsuche in Dokumenten, nach dem Vorbild von docs-mcp-server.

Zwei Ranglisten, zu einer verrechnet (Reciprocal Rank Fusion):

* **Wörter** mit BM25: Ein seltenes Wort zählt mehr als ein häufiges, kurze
  Abschnitte mehr als lange, Dokumentname und Kapitel mehr als der Text. Die
  ganze Frage und „Teile in Anführungszeichen“ zählen zusätzlich als Wortfolge.
* **Bedeutung** über Embeddings, wenn ein Server eingestellt ist.

Treffer nahe beieinander werden ein Ergebnis, mit den Abschnitten davor und
danach aus demselben Kapitel: Ein einzelner Abschnitt reicht oft nicht als
Antwort.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from . import einbettung
from .bibliothek import Eintrag
from .db import verbindung

K1, B = 1.2, 0.75
RRF = 60
GEWICHT_KOPF = 3.0      # Dokumentname und Kapitel gegenüber dem Text
GEWICHT_ANFANG = 0.4    # nur der Wortanfang stimmt: „Urlaub“ in „Urlaubsregelung“
KANDIDATEN = 60         # je Rangliste
VORAUSWAHL = 300
HAEUFIG = 0.2           # in mehr als so vielen Abschnitten: kein Auswahlkriterium
ABSTAND = 3             # so nah beieinander: ein Ergebnis
DAVOR, DANACH = 1, 2
ERGEBNIS_LAENGE = 4000
GESAMT_LAENGE = 14000


@dataclass
class _Begriff:
    lexeme: list[str]
    frage: str           # als tsquery
    folge: bool = False  # Wortfolge statt Wort
    wort: str = ""       # wie in der Anfrage
    verlangt: bool = True  # die ganze Frage als Wortfolge ist nur ein Pluspunkt
    df: int = 0
    idf: float = 0.0


@dataclass
class Ergebnis:
    eintrag: Eintrag
    seite: int
    quelle: str
    pfad: str
    text: str
    punkte: float
    rang_wort: int | None = None
    rang_bedeutung: int | None = None
    nummern: list[int] = field(default_factory=list)


def _begriffe(conn, anfrage: str) -> list[_Begriff]:
    folgen = [f for f in re.findall(r'["„“]([^"„“”]{3,200})["“”]', anfrage) if " " in f.strip()]
    worte = list(dict.fromkeys(re.findall(r"\w(?:[\w.\-/:]*\w)?", anfrage.lower())))[:24]
    if not worte:
        return []
    zeilen = conn.execute(
        "SELECT w, tsvector_to_array(to_tsvector('simple', w)) AS einfach, "
        "tsvector_to_array(to_tsvector('german', w)) AS deutsch, "
        "to_tsvector('english', w) = ''::tsvector AS en_leer "
        "FROM unnest(%s::text[]) WITH ORDINALITY u(w, n) ORDER BY n", (worte,)).fetchall()
    # Füllwörter nur, wenn es nichts anderes gibt.
    kern = [z for z in zeilen if z["deutsch"] and not z["en_leer"]] or zeilen
    raus = []
    for z in kern:
        lexeme = list(dict.fromkeys([*z["einfach"], *z["deutsch"]]))
        if not lexeme:
            continue
        teile = [_lexem(x) + (":*" if _anfang(x) else "") for x in lexeme]
        raus.append(_Begriff(lexeme, " | ".join(teile), wort=z["w"]))
    genannt = bool(folgen)
    if len(kern) >= 2 and not folgen:
        folgen = [anfrage]
    for f in folgen[:3]:
        q = conn.execute("SELECT phraseto_tsquery('simple', %s)::text AS q", (f,)).fetchone()["q"]
        if "<" in q:
            raus.append(_Begriff([], q, folge=True, wort=" ".join(f.split()), verlangt=genannt))
    return raus


def _anfang(x: str) -> bool:
    """Auch als Wortanfang suchen? Bei Wörtern immer („Öl“ in „Ölwechsel“),
    bei Zahlen und Kürzeln erst ab vier Zeichen („85“ ist nicht „850“)."""
    return len(x) >= 4 or (len(x) >= 2 and x.isalpha())


def _lexem(x: str) -> str:
    return "'" + x.replace("\\", "\\\\").replace("'", "''") + "'"


def _woerter(conn, mensch: str, dokumente: list[str], anfrage: str) -> list[tuple[int, float]]:
    """(Abschnitt, Punkte) nach BM25."""
    begriffe = _begriffe(conn, anfrage)
    if not begriffe:
        return []
    z = conn.execute("SELECT count(*) AS n, coalesce(avg(laenge), 1)::float AS laenge "
                     "FROM dokument_abschnitt WHERE mensch = %s AND dokument = ANY(%s::uuid[])",
                     (mensch, dokumente)).fetchone()
    n, mittel = z["n"], max(z["laenge"], 1.0)
    # Postgres unterschätzt, was das Lesen der ausgelagerten Suchspalte kostet,
    # und nähme bei häufigen Wörtern die ganze Tabelle statt des Index. Gilt nur
    # für diese Transaktion.
    conn.execute("SET LOCAL enable_seqscan = off")
    for b in begriffe:
        df = conn.execute("SELECT count(*) AS n FROM dokument_abschnitt WHERE mensch = %s "
                          "AND dokument = ANY(%s::uuid[]) AND such_text @@ %s::tsquery",
                          (mensch, dokumente, b.frage)).fetchone()["n"]
        b.df, b.idf = df, math.log(1 + (n - df + 0.5) / (df + 0.5)) if df else 0.0
    begriffe = [b for b in begriffe if b.idf > 0]
    if not begriffe:
        return []
    # Ein Wort, das fast überall steht, wählt nichts aus: Es zählt nur bei
    # den Abschnitten mit, die ein selteneres schon gefunden hat.
    selten = [b for b in begriffe if b.df <= n * HAEUFIG] or begriffe
    # Vorauswahl in der Datenbank, schon mit den Gewichten der Wörter; die
    # genaue Rechnung danach nur für diese.
    rang = " + ".join(["%s * ts_rank('{0.1, 0.2, 0.4, 1.0}', such_text, %s::tsquery)"] * len(begriffe))
    werte: list[Any] = [x for b in begriffe for x in (b.idf, b.frage)]
    folgen = [b for b in begriffe if b.folge]
    spalten = "".join(", such_text @@ %s::tsquery" for _ in folgen)
    vorn = conn.execute(
        f"SELECT id, laenge, ARRAY[false{spalten}] AS folgen FROM dokument_abschnitt "
        "WHERE mensch = %s AND dokument = ANY(%s::uuid[]) AND such_text @@ %s::tsquery "
        f"ORDER BY {rang} DESC, id LIMIT {VORAUSWAHL}",
        [*(b.frage for b in folgen), mensch, dokumente, " | ".join(f"({b.frage})" for b in selten),
         *werte]).fetchall()
    ids = [a["id"] for a in vorn]
    worte = [b for b in begriffe if not b.folge]
    genau = list({x for b in worte for x in b.lexeme})
    anfaenge = [x for x in genau if _anfang(x)]
    haeufig: dict[int, dict[str, float]] = {}
    for x in conn.execute(
            "SELECT a.id, u.lexeme, u.weights FROM dokument_abschnitt a, unnest(a.such_text) u "
            "WHERE a.id = ANY(%s) AND (u.lexeme = ANY(%s) OR EXISTS "
            "(SELECT 1 FROM unnest(%s::text[]) p WHERE starts_with(u.lexeme, p)))",
            (ids, genau, anfaenge)).fetchall():
        gewichte = x["weights"] if isinstance(x["weights"], list) else x["weights"].strip("{}").split(",")
        haeufig.setdefault(x["id"], {})[x["lexeme"]] = sum(
            GEWICHT_KOPF if g == "A" else 1.0 for g in gewichte)
    raus = []
    for a in vorn:
        tf_von = haeufig.get(a["id"], {})
        norm = K1 * (1 - B + B * a["laenge"] / mittel)
        punkte = 0.0
        for b in worte:
            # Grundform und genaues Wort stehen beide im Index: das Größere,
            # nicht die Summe.
            tf = max((tf_von.get(x, 0.0) for x in b.lexeme), default=0.0)
            tf += GEWICHT_ANFANG * max((g for lex, g in tf_von.items() if lex not in b.lexeme and any(
                _anfang(x) and lex.startswith(x) for x in b.lexeme)), default=0.0)
            if tf:
                punkte += b.idf * tf * (K1 + 1) / (tf + norm)
        for b, da in zip(folgen, a["folgen"][1:]):
            if da:
                punkte += b.idf
        raus.append((a["id"], punkte))
    raus.sort(key=lambda t: (-t[1], t[0]))
    return raus[:KANDIDATEN]


def _lesbar(eintraege: list[Eintrag]) -> dict[str, Eintrag]:
    """Dieselbe Datei in zwei Bibliotheken: einmal suchen, einmal nennen."""
    von: dict[str, Eintrag] = {}
    for e in eintraege:
        if e.seiten or e.status == "fertig":
            von.setdefault(e.dokument, e)
    return von


def suchen(mensch: str, eintraege: list[Eintrag], anfrage: str, grenze: int = 6,
           vektor: list[list[float]] | None | bool = True) -> list[Ergebnis]:
    """`vektor`: True bettet die Anfrage ein; wer mehrmals dasselbe sucht, gibt
    das Ergebnis mit."""
    anfrage = (anfrage or "").strip()[:2000]
    grenze = max(1, min(int(grenze or 6), 20))
    von = _lesbar(eintraege)
    if not re.search(r"\w", anfrage) or not von:
        return []
    dokumente = list(von)
    if vektor is True:
        vektor = einbettung.einbetten([anfrage], zeitlimit=5.0, suche=True)
    with verbindung(mensch) as conn:
        wort = {i: r for r, (i, _) in enumerate(_woerter(conn, mensch, dokumente, anfrage), 1)}
        bedeutung: dict[int, int] = {}
        if vektor:
            bedeutung = {a["id"]: r for r, a in enumerate(conn.execute(
                "SELECT id FROM dokument_abschnitt WHERE mensch = %s AND dokument = ANY(%s::uuid[]) "
                f"AND modell = %s AND einbettung IS NOT NULL ORDER BY einbettung <=> %s::vector, id LIMIT {KANDIDATEN}",
                (mensch, dokumente, einbettung.modell(), einbettung.als_text(vektor[0]))).fetchall(), 1)}
        punkte = {i: (1 / (RRF + wort[i]) if i in wort else 0) + (1 / (RRF + bedeutung[i]) if i in bedeutung else 0)
                  for i in {*wort, *bedeutung}}
        beste = sorted(punkte, key=lambda i: (-punkte[i], i))[:grenze]
        if not beste:
            return []
        treffer = conn.execute("SELECT id, dokument, nummer, seite, quelle, pfad FROM dokument_abschnitt "
                               "WHERE id = ANY(%s)", (beste,)).fetchall()
        gruppen = _gruppen(treffer)
        raus = []
        for g in gruppen:
            spitze = max(g, key=lambda a: punkte[a["id"]])
            raus.append(Ergebnis(
                von[str(spitze["dokument"])], spitze["seite"], spitze["quelle"], spitze["pfad"],
                _umgebung(conn, mensch, g, spitze), punkte[spitze["id"]], wort.get(spitze["id"]),
                bedeutung.get(spitze["id"]), [a["nummer"] for a in g]))
    raus.sort(key=lambda e: -e.punkte)
    laenge, knapp = 0, []
    for e in raus:
        if knapp and laenge + len(e.text) > GESAMT_LAENGE:
            break
        knapp.append(e)
        laenge += len(e.text)
    return knapp


@dataclass
class Fundstellen:
    """Wie oft alle Wörter der Anfrage zusammen vorkommen. `suchen` zeigt nur
    das Beste davon; ohne diese Zahl hielte man das für alles."""
    abschnitte: int = 0
    seiten: int = 0
    dokumente: int = 0
    wort: str = ""  # das seltenste, für document_pages
    liste: list[dict[str, Any]] = field(default_factory=list)


MARKE_AN, MARKE_AUS = "\x02", "\x03"  # um die Wörter im Ausschnitt; im Text kommen sie nicht vor


def fundstellen(mensch: str, eintraege: list[Eintrag], anfrage: str, ab: int = 0, grenze: int = 0) -> Fundstellen:
    """Zählt; mit `grenze` dazu die Seiten ab `ab` in der Reihenfolge der
    Dokumente, mit Ausschnitt."""
    anfrage, von = (anfrage or "").strip()[:2000], _lesbar(eintraege)
    if not re.search(r"\w", anfrage) or not von:
        return Fundstellen()
    dokumente = sorted(von, key=lambda d: (von[d].name.lower(), d))
    with verbindung(mensch) as conn:
        begriffe = [b for b in _begriffe(conn, anfrage) if b.verlangt]
        if not begriffe:
            return Fundstellen()
        conn.execute("SET LOCAL enable_seqscan = off")  # wie in _woerter
        wo = "mensch = %s AND dokument = ANY(%s::uuid[]) AND such_text @@ %s::tsquery"
        werte = (mensch, dokumente, " & ".join(f"({b.frage})" for b in begriffe))
        z = conn.execute("SELECT count(*) AS a, count(DISTINCT (dokument, seite)) AS s, "
                         f"count(DISTINCT dokument) AS d FROM dokument_abschnitt WHERE {wo}", werte).fetchone()
        raus = Fundstellen(z["a"], z["s"], z["d"], begriffe[-1].wort)
        if raus.abschnitte and not begriffe[-1].folge:
            raus.wort = min(begriffe, key=lambda b: conn.execute(
                f"SELECT count(*) AS n FROM dokument_abschnitt WHERE {wo}",
                (mensch, dokumente, b.frage)).fetchone()["n"]).wort
        if raus.abschnitte and grenze:
            oder = " | ".join(f"({b.frage})" for b in begriffe)
            raus.liste = [{**x, "eintrag": von[str(x["dokument"])]} for x in conn.execute(
                "SELECT t.dokument, t.seite, t.quelle, t.n, ts_headline('german', s.inhalt, %s::tsquery, %s) AS text "
                "FROM (SELECT dokument, seite, min(quelle) AS quelle, count(*) AS n FROM dokument_abschnitt "
                f"WHERE {wo} GROUP BY dokument, seite "
                "ORDER BY array_position(%s::uuid[], dokument), seite OFFSET %s LIMIT %s) t "
                "JOIN dokument_seite s ON s.dokument = t.dokument AND s.nummer = t.seite AND s.mensch = %s "
                "ORDER BY array_position(%s::uuid[], t.dokument), t.seite",
                (oder, f"StartSel={MARKE_AN}, StopSel={MARKE_AUS}, MaxFragments=3, MaxWords=30, MinWords=12, "
                       'FragmentDelimiter=" … "',
                 *werte, dokumente, max(0, ab), grenze, mensch, dokumente)).fetchall()]
    return raus


def _gruppen(treffer: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Treffer derselben Seite, die nahe beieinander liegen, zusammen."""
    raus: list[list[dict[str, Any]]] = []
    for a in sorted(treffer, key=lambda a: (str(a["dokument"]), a["nummer"])):
        v = raus[-1][-1] if raus else None
        if v and v["dokument"] == a["dokument"] and v["seite"] == a["seite"] and a["nummer"] - v["nummer"] <= ABSTAND:
            raus[-1].append(a)
        else:
            raus.append([a])
    return raus


def _umgebung(conn, mensch: str, gruppe: list[dict[str, Any]], spitze: dict[str, Any]) -> str:
    """Der Text der Treffer mit ihren Nachbarn aus demselben Kapitel, in der
    Reihenfolge des Dokuments. Wird es zu lang, bleibt, was dem besten
    Treffer am nächsten steht."""
    nachbarn = conn.execute(
        "SELECT nummer, pfad, inhalt FROM dokument_abschnitt WHERE mensch = %s AND dokument = %s AND seite = %s "
        "AND nummer BETWEEN %s AND %s ORDER BY nummer",
        (mensch, spitze["dokument"], spitze["seite"], gruppe[0]["nummer"] - DAVOR,
         gruppe[-1]["nummer"] + DANACH)).fetchall()
    treffer = {a["nummer"] for a in gruppe}
    pfade = {a["pfad"] for a in gruppe}
    passend = {a["nummer"]: a["inhalt"] for a in nachbarn if a["nummer"] in treffer or a["pfad"] in pfade}
    gewaehlt, laenge = [], 0
    for nr in sorted(passend, key=lambda nr: (nr not in treffer, abs(nr - spitze["nummer"]), nr)):
        if gewaehlt and laenge + len(passend[nr]) > ERGEBNIS_LAENGE:
            continue
        gewaehlt.append(nr)
        laenge += len(passend[nr])
    teile, vorher = [], None
    for nr in sorted(gewaehlt):
        if vorher is not None and nr != vorher + 1:
            teile.append("[…]")
        teile.append(passend[nr])
        vorher = nr
    return "\n\n".join(teile)


# --------------------------------------------------------------------------
# Lesen
# --------------------------------------------------------------------------

def seiten(mensch: str, dokument: str, enthaelt: str = "", ab: int = 0, grenze: int = 60) -> tuple[int, list[dict]]:
    """(Anzahl, Seiten ab `ab`), auf Wunsch nur die mit `enthaelt` im Titel
    oder im Text."""
    muster = "%" + re.sub(r"([\\%_])", r"\\\1", enthaelt.strip()) + "%"
    with verbindung(mensch) as conn:
        zeilen = conn.execute(
            "SELECT nummer, quelle, titel, length(inhalt) AS zeichen, count(*) OVER () AS n FROM dokument_seite "
            "WHERE mensch = %s AND dokument = %s AND (%s = '%%' OR quelle ILIKE %s OR titel ILIKE %s "
            "OR inhalt ILIKE %s) ORDER BY nummer OFFSET %s LIMIT %s",
            (mensch, dokument, muster, muster, muster, muster, max(0, ab), grenze)).fetchall()
    return (zeilen[0]["n"] if zeilen else 0), zeilen


def seite(mensch: str, dokument: str, nummer: int) -> dict[str, Any] | None:
    with verbindung(mensch) as conn:
        return conn.execute(
            "SELECT nummer, quelle, titel, inhalt, (SELECT count(*) FROM dokument_seite x "
            "WHERE x.dokument = s.dokument) AS anzahl FROM dokument_seite s "
            "WHERE mensch = %s AND dokument = %s AND nummer = %s", (mensch, dokument, nummer)).fetchone()


def _genau(text: str) -> re.Pattern:
    """Der Text als ganzes Wort: „4.2“ steckt weder in „14.2“ noch in „4.2.1“."""
    return re.compile(r"(?<![\w.])" + r"\s+".join(map(re.escape, text.split())) + r"(?!\w|[.]\w)", re.I)


def erwaehnungen(mensch: str, dokumente: list[str], text: str) -> dict[str, tuple[str, int, str]]:
    """Je Dokument die erste Seite, auf der `text` wörtlich steht: (gefunden,
    Seite, Ausschnitt). Steht er nirgends so, zählen Nummern daraus allein:
    „Softwareversion 4.2“ findet auch „Software 4.2“."""
    text = " ".join(text.split())[:200]
    nummern = [n for n in re.findall(r"[\w.\-]*\d[\w.\-]*", text) if len(n.strip(".-")) >= 3]
    raus: dict[str, tuple[str, int, str]] = {}
    with verbindung(mensch) as conn:
        for wort in dict.fromkeys((text, *(n.strip(".-") for n in nummern))):
            offen = [d for d in dokumente if d not in raus]
            if not wort or not offen:
                break
            kern = max(wort.split(), key=len)
            muster, genau = "%" + re.sub(r"([\\%_])", r"\\\1", kern) + "%", _genau(wort)
            for z in conn.execute("SELECT dokument, nummer, inhalt FROM dokument_seite WHERE mensch = %s "
                                  "AND dokument = ANY(%s::uuid[]) AND inhalt ILIKE %s ORDER BY dokument, nummer "
                                  "LIMIT 2000", (mensch, offen, muster)):
                d = str(z["dokument"])
                if d not in raus and (m := genau.search(z["inhalt"])):
                    ab, bis = max(0, m.start() - 120), m.end() + 120
                    raus[d] = (wort, z["nummer"], " ".join(z["inhalt"][ab:bis].split()))
    return raus


def ausschnitt(text: str, ab: int, laenge: int) -> tuple[str, int]:
    """Ab Zeichen `ab` höchstens `laenge`, am Zeilenende geschnitten; dazu
    die Stelle zum Weiterlesen (0: zu Ende)."""
    ab = max(0, ab)
    if len(text) - ab <= laenge:
        return text[ab:], 0
    ende = text.rfind("\n", ab + laenge // 2, ab + laenge)
    ende = ende + 1 if ende > 0 else ab + laenge
    return text[ab:ende].rstrip(), ende
