"""Schnittstelle zwischen Werkbote und dem Programm, das die Arbeit macht. Bisher gibt es nur Claude Code (claude.py).

Alles, was ein bestimmtes Programm betrifft (Optionen, Ausgabeformat, Anmeldung, Sandbox), gehört hinter diese Schnittstelle."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from .konfig import Profil, Projekt


@dataclass
class Ergebnis:
    ok: bool = False
    text: str = ""
    grund: str = ""
    session_id: str = ""
    abgebrochen: bool = False
    verweigert: list[str] = field(default_factory=list)
    limit: bool = False  # Das Kontingent des Kontos ist aufgebraucht.
    limit_bis: float | None = None  # Unix-Zeit, falls das Programm sie nennt


@dataclass
class Lauf:
    profil: Profil
    projekt: Projekt
    arbeitsordner: Path
    haupt_git: Path
    text: str
    sitzung: str
    konto_ordner: str | None  # None = Standardkonto
    protokoll: Path
    temp: Path  # eigener Ordner für Zwischendateien, wird danach gelöscht
    zeitlimit: float


class Programm(Protocol):
    def sperrgrund(self, profil: Profil) -> str | None:
        """Warum dieses Profil hier gerade nicht sicher laufen kann, sonst None."""

    def ausfuehren(self, lauf: Lauf, stopp: Callable[[], str | None], zeige: Callable[[str], None],
                   gestartet: Callable[[int], None]) -> Ergebnis: ...

    def sitzung_oeffnen(self, ordner: Path, sitzung: str, konto_ordner: str | None, modell: str, zusaetzlich: list[str] = ()) -> int:
        """Öffnet eine frühere Sitzung zum Mitreden im Terminal."""

    def angemeldet(self, konto_ordner: str | None) -> bool: ...

    def anmelden(self, konto_ordner: str | None) -> bool: ...
