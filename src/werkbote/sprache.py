"""Texte in mehreren Sprachen. Jede Datei sprachen/<code>.toml ist eine Sprache. Fehlt ein Text, erscheint Englisch."""

from __future__ import annotations

import os
import re
import tomllib
from functools import lru_cache
from pathlib import Path

ORDNER = Path(__file__).with_name("sprachen")
ERSATZ = "en"
VARIABLEN = ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG")
_aktiv = ERSATZ


@lru_cache
def texte(code: str) -> dict[str, str]:
    return tomllib.loads((ORDNER / f"{code}.toml").read_text(encoding="utf-8"))


def verfuegbar() -> list[str]:
    return sorted(p.stem for p in ORDNER.glob("*.toml"))


def erkennen() -> str:
    """Die erste gesetzte Variable entscheidet. LANGUAGE darf mehrere Sprachen nennen, z. B. 'de:en'."""
    wert = next((os.environ[v] for v in VARIABLEN if os.environ.get(v)), "")
    for teil in wert.split(":"):
        code = re.split(r"[_.@-]", teil)[0].lower()
        if code in verfuegbar():
            return code
    return ERSATZ


def setzen(einstellung: str) -> None:
    global _aktiv
    _aktiv = einstellung if einstellung in verfuegbar() else erkennen()


def aktiv() -> str:
    return _aktiv


def t(schluessel: str, **werte) -> str:
    text = texte(_aktiv).get(schluessel) or texte(ERSATZ).get(schluessel) or schluessel
    return text.format(**werte)
