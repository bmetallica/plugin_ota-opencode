"""Markdown aus Dokumenten — in einem eigenen Prozess.

`python -m gedaechtnis.auslesen <typ>` liest die Datei von stdin und
schreibt JSON nach stdout: `{"seiten": [{"quelle": "S. 3", "text": "…"}]}`
oder `{"fehler": "…"}`. Der Aufrufer (dokumente.py) setzt Grenzen für Zeit
und Speicher: Eine Datei aus dem Netz ist fremder Code für die Bibliotheken,
die sie lesen, und eine kaputte oder böswillige soll höchstens diesen
Prozess umwerfen, nicht den Dienst.

Die Umwandlung macht Xberg (MIT), dieselbe Bibliothek wie bei docs-mcp-server:
Überschriften, Listen und Tabellen bleiben als Markdown erhalten, gescannte
PDF-Seiten gehen durch die Texterkennung (Tesseract, Deutsch und Englisch,
Sprachdaten aus dem Image — nichts wird nachgeladen).

Eine **Seite** ist, was `document_read` am Stück liest: bei PDF die Seite,
bei Tabellen das Blatt, bei Folien die Folie, sonst ein Kapitel.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import sys
import zipfile
from typing import Any

from . import markdown

TEXT = ("txt", "csv", "tsv", "json", "xml", "yaml", "yml", "log", "rst", "ini", "toml")
MARKDOWN = ("md", "markdown")
ZIP = ("docx", "xlsx", "pptx", "odt", "ods", "odp", "epub")
ALT = ("doc", "xls", "ppt", "rtf")
TYPEN = ("pdf", "html", "htm", "ipynb", *MARKDOWN, *TEXT, *ZIP, *ALT)
# Wo Xberg selbst Seiten liefert.
BLAETTER = ("xlsx", "xls", "ods")
FOLIEN = ("pptx", "ppt", "odp")
# Entpackt höchstens so viel: Schutz vor ZIP-Bomben.
ZIP_GRENZE = 300 * 1024 * 1024
ZEILEN_JE_BLATT = 20000
TESSDATA = os.environ.get("GEDAECHTNIS_TESSDATA", "/usr/share/tesseract-ocr/5/tessdata")


class Fehler(Exception):
    pass


def _zip_pruefen(daten: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(daten)) as z:
            gesamt = sum(i.file_size for i in z.infolist())
    except zipfile.BadZipFile as exc:
        raise Fehler("Die Datei ist beschädigt oder kein Office-Dokument.") from exc
    if gesamt > ZIP_GRENZE:
        raise Fehler(f"Entpackt über {ZIP_GRENZE // 1048576} MB — zu groß zum Auslesen.")


def _dekodieren(daten: bytes) -> str:
    for kod in ("utf-8-sig", "cp1252"):
        try:
            return daten.decode(kod)
        except UnicodeDecodeError:
            continue
    return daten.decode("latin-1")


def _csv(text: str, typ: str) -> str:
    trenner = "\t"
    if typ == "csv":
        try:
            trenner = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
        except csv.Error:
            trenner = ","
    zeilen = [z for z in csv.reader(io.StringIO(text), delimiter=trenner) if any(f.strip() for f in z)]
    return markdown.tabelle(zeilen[:ZEILEN_JE_BLATT])


def _xberg(daten: bytes, typ: str):
    import xberg

    ocr = xberg.OcrConfig(
        language=["deu", "eng"], tessdata_path=TESSDATA,
        # Die Tabellenerkennung macht aus schlichtem Fließtext Tabellen.
        tesseract_config=xberg.TesseractConfig(language=["deu", "eng"], enable_table_detection=False))
    konf = xberg.ExtractionConfig(
        output_format="markdown", escape_markdown=False, use_cache=False, ocr=ocr,
        pages=xberg.PageConfig(extract_pages=True), extraction_timeout_secs=None,
        security_limits=xberg.SecurityLimits(max_archive_size=ZIP_GRENZE))

    async def lesen():
        return await xberg.extract(
            xberg.ExtractInput(kind="bytes", bytes=daten, filename=f"dokument.{typ}"), konf)

    try:
        erg = asyncio.run(lesen())
    except Exception as exc:  # noqa: BLE001 — jede Art von Fehler heißt: nicht lesbar
        text = str(exc)
        if "password" in text.lower() or "encrypt" in text.lower():
            raise Fehler("Die Datei ist mit einem Passwort geschützt.") from exc
        print(f"{type(exc).__name__}: {text[:400]}", file=sys.stderr)
        if "panic" in f"{type(exc).__name__} {text}".lower():  # die Bibliothek, nicht die Datei
            raise Fehler("Das Auslesen ist abgestürzt. Die Ursache steht im Log des Dienstes.") from exc
        raise Fehler("Die Datei ist beschädigt oder hat ein unbekanntes Format.") from exc
    if not erg.results:
        text = " ".join(str(getattr(e, "message", e)) for e in erg.errors)
        if "password" in text.lower() or "encrypt" in text.lower():
            raise Fehler("Die Datei ist mit einem Passwort geschützt.")
        print(text[:400], file=sys.stderr)
        raise Fehler("Die Datei ist beschädigt oder hat ein unbekanntes Format.")
    return erg.results[0]


def _saeubern(text: str) -> str:
    # Bilder ohne Beschreibung sagen dem Modell nichts.
    text = re.sub(r"!\[\]\([^)]*\)", "", text.replace("\x00", ""))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _seiten(daten: bytes, typ: str) -> list[dict[str, Any]]:
    if typ in MARKDOWN:
        return markdown.kapitel(_dekodieren(daten))
    if typ in ("csv", "tsv"):
        return [{"quelle": "", "text": _csv(_dekodieren(daten), typ)}]
    if typ in TEXT:
        return markdown.teile(_dekodieren(daten))
    d = _xberg(daten, typ)
    seiten = d.pages or []
    if typ == "pdf":
        return [{"nr": s.page_number, "quelle": f"S. {s.page_number}", "text": s.content} for s in seiten] \
            or markdown.kapitel(d.content)
    if typ in BLAETTER:
        if seiten:
            return [{"quelle": f"Blatt {s.sheet_name or s.page_number}", "text": s.content} for s in seiten]
        return [{"quelle": f"Blatt {k['quelle']}" if k["quelle"] else "", "text": k["text"]}
                for k in markdown.kapitel(d.content)]
    if typ in FOLIEN:
        texte = [s.content for s in seiten] if len(seiten) > 1 else \
            re.split(r"^\s*-{3,}\s*$", d.content, flags=re.M)
        return [{"quelle": f"Folie {i}", "text": t}
                for i, t in enumerate((t for t in texte if t.strip()), 1)]
    return markdown.kapitel(d.content)


def auslesen(daten: bytes, typ: str) -> list[dict[str, Any]]:
    """Die Seiten eines Dokuments als Markdown, mit ihrer Nummer `nr`. Leere
    fallen weg; bei PDF bleibt `nr` trotzdem die Seitenzahl der Datei."""
    if typ not in TYPEN:
        raise Fehler(f"Dateien vom Typ .{typ} werden nicht unterstützt.")
    if typ in ZIP:
        _zip_pruefen(daten)
    seiten = [{**s, "text": _saeubern(s["text"])} for s in _seiten(daten, typ)]
    seiten = [s for s in seiten if s["text"]]
    for i, s in enumerate(seiten, 1):
        s.setdefault("nr", i)
    if not seiten:
        raise Fehler("Kein Text gefunden, auch nicht mit der Texterkennung." if typ == "pdf"
                     else "Im Dokument steht kein Text.")
    return seiten


def main() -> None:
    try:
        erg: dict = {"seiten": auslesen(sys.stdin.buffer.read(), sys.argv[1])}
    except Fehler as exc:
        erg = {"fehler": str(exc)}
    except MemoryError:
        erg = {"fehler": "Das Dokument braucht beim Auslesen zu viel Speicher."}
    except Exception as exc:  # noqa: BLE001 — der Mensch soll eine Meldung sehen
        erg = {"fehler": f"Nicht lesbar ({type(exc).__name__})."}
    # Xberg schreibt gelegentlich selbst nach stdout; das Ergebnis steht
    # deshalb in der letzten Zeile.
    sys.stdout.write("\n" + json.dumps(erg))


if __name__ == "__main__":
    main()
