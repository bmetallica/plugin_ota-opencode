"""Versionen ordnen und auflösen — ohne Datenbank."""
from datetime import date, datetime, timedelta

from gedaechtnis.versionen import Version, aufloesen, neueste, ordnen


def _v(*namen, ab=date(2026, 1, 1)):
    return [Version(str(i), n, ab + timedelta(days=i), datetime(2026, 1, 1) + timedelta(days=i))
            for i, n in enumerate(namen)]


def _name(v):
    return v.bezeichnung if v else None


def test_ordnen():
    assert [v.bezeichnung for v in ordnen(_v("1.10", "1.9", "2.0-rc1", "2.0", "v1.2"))] == \
        ["2.0", "2.0-rc1", "1.10", "1.9", "v1.2"]
    # Eine freie Bezeichnung dabei: nach Datum.
    assert [v.bezeichnung for v in ordnen(_v("2.0", "Stand März", "1.0"))] == ["1.0", "Stand März", "2.0"]
    assert [v.bezeichnung for v in ordnen(_v("2026-03", "2025-11"))] == ["2025-11", "2026-03"]


def test_neueste():
    assert _name(neueste(_v("2.0", "3.0-beta"))) == "2.0"
    assert _name(neueste(_v("3.0-beta1", "3.0-beta10", "3.0-beta2"))) == "3.0-beta10"
    assert neueste([]) is None


def test_aufloesen():
    v = _v("17.0.2", "18.1", "18.2.0", "19.0", "20.0-rc1")
    for ziel, soll in {
        "": "19.0", "latest": "19.0", "18.1": "18.1", "v18.1": "18.1", "Version 18.1": "18.1", "18.2": "18.2.0",
        "18.x": "18.2.0", "18": "18.2.0", "18.5": "18.2.0", "^18.1": "18.2.0", "~18.1": "18.1", "^18.3": None,
        "99": "19.0", "1.0": None, "16.x": None, "20.0-rc1": "20.0-rc1", "Unsinn": None,
    }.items():
        assert _name(aufloesen(v, ziel)) == soll, ziel


def test_fest_weicht_nicht_aus():
    v = _v("1.8")
    assert _name(aufloesen(v, "", streng=True)) == "1.8"
    assert _name(aufloesen(v, "1.x", streng=True)) == "1.8"
    assert aufloesen(v, "2.1", streng=True) is None


def test_freie_bezeichnung():
    v = _v("Stand Januar 2026", "Stand März 2026")
    assert _name(aufloesen(v, "märz 2026")) == "Stand März 2026"
    assert aufloesen(v, "Stand") is None  # mehrdeutig
