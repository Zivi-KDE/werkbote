"""Lokaler Zustand: eine JSON-Datei pro Auftrag, dazu Nummern, Freigaben, Signale und Sperren.

Aufträge schreibt nur das laufende Werkbote. Andere Befehle legen Freigaben und Signale ab, die es dann abholt."""

from __future__ import annotations

import copy
import fcntl
import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .konfig import schreibe_atomar
from .sprache import t

WARTET, SCHLANGE, LAEUFT, KONTINGENT, FERTIG, FEHLER, ABGELEHNT, UNTERBROCHEN = (
    "wartet_auf_freigabe", "in_warteschlange", "laeuft", "wartet_auf_kontingent", "fertig", "fehler", "abgelehnt", "unterbrochen")
BEENDET = (FERTIG, FEHLER, ABGELEHNT, UNTERBROCHEN)


def jetzt() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(pfad: Path) -> dict | None:
    """None, wenn die Datei fehlt. ValueError, wenn sie beschädigt ist."""
    try:
        wert = json.loads(pfad.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(wert, dict):
        raise ValueError(f"{pfad.name}: kein Objekt")
    return wert


class Zustand:
    def __init__(self, daten: Path, merken: bool = False):
        """merken: Zustände im Speicher halten. Nur für das laufende Werkbote, das als einziges schreibt."""
        self.daten = daten
        self.pausendatei = daten / "pause"
        self._merken = merken
        self._speicher: dict[str, dict] | None = None
        self._schloss = threading.RLock()
        self._sperre = None
        self.beschaedigt: list[str] = []  # Namen beiseitegelegter Dateien

    def _beiseite(self, pfad: Path) -> None:
        """Legt eine beschädigte Datei zur Seite, statt sie zu löschen. Nur das laufende Werkbote räumt auf."""
        if pfad.name not in self.beschaedigt:
            self.beschaedigt.append(pfad.name)
        if self._merken:
            ziel = self.daten / "beschaedigt"
            ziel.mkdir(exist_ok=True, mode=0o700)
            pfad.replace(ziel / f"{int(time.time())}_{pfad.name}")

    def _auftrag_laden(self, pfad: Path) -> dict | None:
        try:
            z = _json(pfad)
            if z is None or (z.get("id") == pfad.stem and isinstance(z.get("status"), str)):
                return z
        except (ValueError, UnicodeDecodeError):
            pass
        self._beiseite(pfad)
        # Der Platzhalter verhindert, dass der Auftrag noch einmal startet.
        z = {"id": pfad.stem, "status": UNTERBROCHEN, "auftrag_hash": "", "beschaedigt": True, "grund": t("zustand_beschaedigt")}
        if self._merken:
            schreibe_atomar(pfad, json.dumps(z, ensure_ascii=False))
        return z

    # --- Aufträge ------------------------------------------------------------------------------------

    def _laden(self) -> dict[str, dict]:
        with self._schloss:
            if self._speicher is not None:
                return self._speicher
            alle = {p.stem: self._auftrag_laden(p) for p in (self.daten / "auftraege").glob("[!.]*.json")}
            alle = {n: z for n, z in alle.items() if z}
            nummern = self._nummerieren(alle)
            for n, z in alle.items():
                z["nr"] = nummern[n]
            if self._merken:
                self._speicher = alle
            return alle

    def lesen(self, kennung: str) -> dict | None:
        with self._schloss:
            z = self._laden().get(kennung)
            return copy.deepcopy(z)

    def schreiben(self, z: dict) -> None:
        with self._schloss:
            if not z.get("nr"):
                z["nr"] = self._nummerieren({z["id"]: z})[z["id"]]
            # Erst auf die Platte, dann in den Speicher: Bei voller Platte bleibt beides beim alten Stand.
            schreibe_atomar(self.daten / "auftraege" / f"{z['id']}.json", json.dumps(z, ensure_ascii=False, indent=1))
            if self._merken:
                self._laden()[z["id"]] = copy.deepcopy(z)

    def alle(self) -> list[dict]:
        with self._schloss:
            return sorted(copy.deepcopy(list(self._laden().values())), key=lambda z: z["nr"])

    def laeufe_heute(self, projekt: str) -> int:
        heute = datetime.now().date().isoformat()
        with self._schloss:
            return sum(z.get("projekt") == projekt and z.get("tag") == heute for z in self._laden().values())

    # --- Kurze Nummern -------------------------------------------------------------------------------

    def _nummernstand(self, datei: Path) -> dict:
        try:
            stand = _json(datei) or {"naechste": 1, "nummern": {}}
            if isinstance(stand.get("naechste"), int) and isinstance(stand.get("nummern"), dict):
                return stand
        except (ValueError, UnicodeDecodeError):
            pass
        self._beiseite(datei)
        return {"naechste": 1, "nummern": {}}  # Die Nummern stehen auch in jedem Auftrag und werden daraus ergänzt.

    @contextmanager
    def _datei_sperre(self, name: str):
        self.daten.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.daten / name, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def _nummerieren(self, auftraege: dict[str, dict]) -> dict[str, int]:
        """Vergibt fehlende Nummern in der Reihenfolge des Beginns. Eine Nummer wird nie zweimal vergeben."""
        datei = self.daten / "nummern.json"
        stand = self._nummernstand(datei)
        if all(n in stand["nummern"] for n in auftraege):
            return stand["nummern"]
        with self._datei_sperre("nummern.sperre"):
            stand = self._nummernstand(datei)
            nummern = stand["nummern"]
            for n, z in auftraege.items():  # falls nummern.json verloren ging
                if n not in nummern and z.get("nr") and z["nr"] not in nummern.values():
                    nummern[n] = z["nr"]
            naechste = max([stand["naechste"], *(x + 1 for x in nummern.values())])
            for n in sorted((n for n in auftraege if n not in nummern),
                            key=lambda n: (auftraege[n].get("begonnen") or auftraege[n].get("aktualisiert") or "9", n)):
                nummern[n] = naechste
                naechste += 1
            schreibe_atomar(datei, json.dumps({"naechste": naechste, "nummern": nummern}))
            return nummern

    # --- Inhalt, Freigaben, Signale ----------------------------------------------------------------

    def inhalt(self, kennung: str) -> bytes | None:
        try:
            return (self.daten / "eingang" / f"{kennung}.md").read_bytes()
        except FileNotFoundError:
            return None

    def inhalt_merken(self, kennung: str, roh: bytes) -> None:
        if self.inhalt(kennung) != roh:
            schreibe_atomar(self.daten / "eingang" / f"{kennung}.md", roh)

    def freigabe(self, kennung: str) -> dict:
        pfad = self.daten / "freigaben" / f"{kennung}.json"
        try:
            f = _json(pfad) or {}
            if not f or (isinstance(f.get("hash"), str) and isinstance(f.get("ja"), bool)):
                return f
        except (ValueError, UnicodeDecodeError):
            pass
        return {"unlesbar": True}  # Vielleicht stand dort ein Nein. Deshalb wird neu gefragt.

    def entscheiden(self, kennung: str, inhalt: str, ja: bool) -> None:
        schreibe_atomar(self.daten / "freigaben" / f"{kennung}.json", json.dumps({"hash": inhalt, "ja": ja}))
        self.signal("neu", kennung)

    def signal(self, art: str, kennung: str, inhalt: str = "") -> None:
        schreibe_atomar(self.daten / "signale" / f"{art}_{kennung}", inhalt)

    def signal_inhalt(self, art: str, kennung: str) -> str:
        return (self.daten / "signale" / f"{art}_{kennung}").read_text(encoding="utf-8")

    def hat_signal(self, art: str, kennung: str) -> bool:
        return (self.daten / "signale" / f"{art}_{kennung}").exists()

    def signal_weg(self, art: str, kennung: str) -> None:
        (self.daten / "signale" / f"{art}_{kennung}").unlink(missing_ok=True)

    def signale(self, art: str) -> list[str]:
        return sorted(p.name.removeprefix(f"{art}_") for p in (self.daten / "signale").glob(f"{art}_*"))

    @property
    def pausiert(self) -> bool:
        return self.pausendatei.exists()

    # --- Sperren ---------------------------------------------------------------------------------------

    def _versuche_sperre(self, pfad: Path):
        pfad.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        f = open(pfad, "w")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return None
        return f

    def ordner_sperren(self, branch: str, projekt: str):
        """Im selben Arbeitsordner arbeitet immer nur einer: ein Auftrag, 'rein' oder 'nimm'. Schließen gibt frei."""
        return self._versuche_sperre(self.daten / "belegt" / f"{projekt}_{branch.replace('/', '_')}")

    def sperren(self) -> bool:
        for _ in range(4):  # 'laeuft' probiert die Sperre kurz aus
            if f := self._versuche_sperre(self.daten / "sperre"):
                self._sperre = f
                return True
            time.sleep(0.1)
        return False

    def entsperren(self) -> None:
        if self._sperre:
            self._sperre.close()
            self._sperre = None

    def laeuft(self) -> bool:
        """Läuft Werkbote gerade, egal ob im Terminal oder als Dienst?"""
        if self._sperre:
            return True
        if not (self.daten / "sperre").exists():
            return False
        f = self._versuche_sperre(self.daten / "sperre")
        if f:
            f.close()
        return f is None
