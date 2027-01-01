"""Der Kern: Aufträge abholen, prüfen, einreihen, gleichzeitig ausführen und berichten.

Aufteilung: Der Hauptfaden nimmt Aufträge an und verteilt sie. Jeder laufende Auftrag hat einen eigenen Faden.
Hochladen darf nur der Versand (post.py)."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .sprache import setzen, t
from .arbeitsordner import Arbeitsordner, ungespeichert
from .auftrag import Auftrag, AuftragFehler, fuer_claude, inhalts_hash, lesen, sichtbar
from .claude import FRAGEN, ClaudeCode
from .filter import env_werte, filtern, filtern_tief
from .git import GitFehler, git
from .konfig import Konfig, KonfigFehler, Projekt, schreibe_atomar
from . import post as post_modul
from .post import AUFGERAEUMT, Post, Versand
from .programm import Ergebnis, Lauf, Programm
from .zustand import ABGELEHNT, BEENDET, FEHLER, FERTIG, KONTINGENT, LAEUFT, SCHLANGE, UNTERBROCHEN, WARTET, Zustand, jetzt

OEFFENTLICH = ("id", "nr", "status", "grund", "hinweis", "projekt", "titel", "profil", "fortsetzung_von", "branch",
               "begonnen", "aktualisiert", "beendet", "kontingent_bis", "auftrag_hash")
WEITERMACHEN = "(Note from Werkbote: you were stopped because the quota ran out. Continue where you left off. The task again:)\n\n"
FRAGEN_TRENNER = re.compile(rf"^[ \t#*`]*(?:{FRAGEN}|Rückfragen)[ \t:*`]*$", re.M)  # Rückfragen: Sitzungen aus älteren Versionen


TEMP = "werkbote-"
PRUEFABSTAND = 3600.0  # So oft wird geprüft, ob der Briefkasten noch privat ist.


class Spaeter(Exception):
    """Der Vorgänger kommt in derselben Lieferung, ist aber noch nicht angenommen."""


def melde_desktop(titel: str, text: str) -> None:
    if programm := shutil.which("notify-send"):
        try:
            subprocess.run([programm, "-a", "Werkbote", "--", titel, sichtbar(text)[:300]], timeout=5, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _prozess_start(pid: int) -> str | None:
    """Startzeit laut /proc. Damit lässt sich nach einem Absturz sicher erkennen, ob es noch derselbe Prozess ist."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def status_text(status: str) -> str:
    return t(f"status_{status}")


def _temp_loeschen(z: dict) -> None:
    ort = Path(z.pop("temp", None) or "/")
    if ort.name.startswith(TEMP) and ort.parent == Path(tempfile.gettempdir()) and not ort.is_symlink():
        shutil.rmtree(ort, ignore_errors=True)


def ortszeit(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone().strftime(t("zeitformat"))


def projektpfad(z: dict, k: Konfig) -> Path | None:
    """Auch für Projekte, die nicht mehr eingetragen sind. Notfalls verrät es der Arbeitsordner selbst."""
    if z.get("projektpfad"):
        return Path(z["projektpfad"])
    if z.get("ordner") and Path(z["ordner"]).is_dir():
        try:
            return Arbeitsordner.haupt_git(Path(z["ordner"])).parent
        except GitFehler:
            pass
    return Path(k.projekte[z["projekt"]].pfad) if z.get("projekt") in k.projekte else None


def ungesichert(z: dict, wurzel: Path | None) -> str:
    """Leer, wenn alles im Projekt übernommen ist. Sonst ein Kennzeichen des Standes, der beim Löschen verloren ginge."""
    if not z.get("branch") or wurzel is None or not wurzel.is_dir():
        return "" if not z.get("ordner") or not Path(z["ordner"]).exists() else "unbekannt"
    ref = f"refs/heads/{z['branch']}"
    kopf = git("rev-parse", "-q", "--verify", ref, ordner=wurzel, pruefen=False).stdout.decode().strip()
    offen = ""
    if Path(z["ordner"]).is_dir():
        p = git("status", "--porcelain", "--ignore-submodules=all", ordner=Path(z["ordner"]), pruefen=False)
        offen = p.stdout.decode(errors="replace").strip() if p.returncode == 0 else "unbekannt"
    if kopf and git("diff", "--quiet", "--no-ext-diff", "--no-textconv", f"HEAD...{ref}", ordner=wurzel, pruefen=False).returncode == 0:
        kopf = ""
    return f"{kopf} {inhalts_hash(offen.encode())[:12] if offen else ''}".strip()


def _arbeitsordner_loeschen(z: dict, wurzel: Path | None) -> None:
    if wurzel is None or not wurzel.is_dir():
        if Path(z["ordner"]).exists():
            raise GitFehler(t("projekt_nicht_gefunden_bleibt", ordner=z["ordner"]))
        return
    if Path(z["ordner"]).exists():
        # --force, weil nicht übernommene Änderungen vorher einzeln bestätigt wurden.
        git("worktree", "remove", "--force", z["ordner"], ordner=wurzel)
    git("worktree", "prune", ordner=wurzel)
    if z["branch"].startswith("werkbote/") and git("rev-parse", "-q", "--verify", f"refs/heads/{z['branch']}", ordner=wurzel, pruefen=False).returncode == 0:
        git("branch", "-q", "-D", z["branch"], ordner=wurzel)


class Werkbote:
    def __init__(self, konfig: Konfig, daten: Path, zeige: Callable[[str], None] = print,
                 neu_laden: Callable[[], Konfig] | None = None, programm: Programm | None = None):
        self.k, self.daten, self.neu_laden = konfig, daten, neu_laden
        self._ausgabe = zeige
        self._ausgabe_schloss = threading.Lock()
        self._status_schloss = threading.RLock()
        self.programm = programm or ClaudeCode(konfig)
        self.post = Post(konfig, daten)
        self.zustand = Zustand(daten, merken=True)
        self.stopp = threading.Event()
        self.aktiv: dict[str, tuple[threading.Thread, dict]] = {}
        self.versand: Versand | None = None
        self._gemeldet: set[str] = set()
        self._mail: dict[str, list[str]] = {}

    def zeige(self, text: str, nr: int | None = None) -> None:
        if nr:
            text = "\n".join(f"[{nr}] {z}" for z in text.split("\n") if z.strip())
        if text:
            with self._ausgabe_schloss:
                self._ausgabe(text)

    # --- Veröffentlichen ---------------------------------------------------------------------------

    def _geheim(self, *ordner: str) -> list[str]:
        """Zu entfernende Texte: Werte aus .env-Dateien und die Ordner der Konten, weil darin deren Namen stehen."""
        konten = {x for konto in self.k.konten.values() for x in (konto.ordner, str(Path(konto.ordner).resolve()))}
        orte = [Path(o) for o in ordner if o]
        return sorted(konten, key=len, reverse=True) + self._mailadressen(orte) + env_werte(*orte)

    def _mailadressen(self, orte: list[Path]) -> list[str]:
        """E-Mail-Adressen aus der Git-Konfiguration, allgemein und je Projekt."""
        gefunden: set[str] = set()
        for ort in [Path.home(), *orte]:
            if str(ort) not in self._mail:
                try:
                    p = git("config", "--get-regexp", r"^(user|author|committer)\.email$", ordner=ort, pruefen=False)
                    self._mail[str(ort)] = [z.split(" ", 1)[1].strip() for z in p.stdout.decode(errors="replace").splitlines() if "@" in z]
                except GitFehler:
                    continue
            gefunden.update(self._mail[str(ort)])
        return sorted(gefunden, key=len, reverse=True)

    def _status(self, z: dict, geheim: list[str] = ()) -> None:
        with self._status_schloss:
            z["aktualisiert"] = jetzt()
            self.zustand.schreiben(z)
            self._status_ablegen(z, geheim)

    def _status_ablegen(self, z: dict, geheim: list[str] = ()) -> None:
        oeffentlich = filtern_tief({n: z[n] for n in OEFFENTLICH if z.get(n)}, [*geheim, *self._geheim()])
        self.post.ablegen(f"status/{z['id']}.json", json.dumps(oeffentlich, ensure_ascii=False, indent=2) + "\n")
        if self.versand:
            self.versand.anstossen()

    def _bericht(self, z: dict, text: str, geheim: list[str] = ()) -> None:
        text = filtern(text, [*geheim, *self._geheim()])
        schreibe_atomar(self.daten / "berichte" / f"{z['id']}.md", text)
        self.post.ablegen(f"berichte/{z['id']}.md", text)

    def projektliste_ablegen(self) -> None:
        liste = {n: {"beschreibung": p.beschreibung, "betrieb": p.betrieb, "automatische_profile": p.auto_profile,
                     "gleichzeitig": p.gleichzeitig} for n, p in self.k.projekte.items()}
        inhalt = {"projekte": liste, "profile": list(self.k.profile), "gleichzeitig_insgesamt": self.k.gleichzeitig}
        self.post.ablegen("projekte.json", json.dumps(filtern_tief(inhalt, self._geheim()), ensure_ascii=False, indent=2) + "\n")

    def _puls(self) -> None:
        """Erneuert den Zeitstempel aller laufenden Aufträge."""
        for kennung in list(self.aktiv):
            with self._status_schloss:  # sonst könnte ein alter Stand das Ergebnis überschreiben
                z = self.zustand.lesen(kennung)
                if z and z["status"] == LAEUFT:
                    self._status_ablegen(z | {"aktualisiert": jetzt()})

    @contextmanager
    def _versand(self):
        with Versand(self.post, self._puls, self.k.herzschlag_sekunden, lambda t: self.zeige(sichtbar(t))) as v:
            self.versand = v
            try:
                yield
            finally:
                self._auf_ende_warten()
                self.versand = None

    def _auf_ende_warten(self) -> None:
        for faden, _ in list(self.aktiv.values()):
            faden.join()
        self._aufsammeln()  # Klappt das Speichern auch jetzt nicht, gilt der Auftrag beim nächsten Start als unterbrochen.

    # --- Schleife ------------------------------------------------------------------------------------

    def nach_absturz(self) -> None:
        """Nach einem Absturz: Was noch auf 'laeuft' steht, wird unterbrochen und nie von allein neu gestartet."""
        for z in self.zustand.alle():
            if z["status"] == LAEUFT:
                pid, start = z.pop("prozess", None) or (0, None)
                if pid and start and _prozess_start(pid) == start:
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except OSError:
                        pass
                _temp_loeschen(z)
                self._beenden(z, t("werkbote_wurde_waehrend_des_auftrags"))
            elif z.get("projekt") and not (self.zustand.daten / "nummern_gemeldet").exists():
                self._status_ablegen(z)  # Aufträge aus Version 0.1.0 haben im Briefkasten noch keine Nummer
            if z.get("beschaedigt") and not z.get("gemeldet"):
                self._status(z | {"gemeldet": True})
        schreibe_atomar(self.zustand.daten / "nummern_gemeldet", "")
        self._beschaedigte_melden()

    def _beschaedigte_melden(self) -> None:
        if self.zustand.beschaedigt:
            text = t("dateien_beschaedigt", dateien=", ".join(self.zustand.beschaedigt), ordner=self.daten / "beschaedigt")
            self.zustand.beschaedigt.clear()
            self.zeige(text)
            melde_desktop("Werkbote", text)

    def runde(self) -> None:
        """Einmal abholen und alles abarbeiten, was jetzt laufen kann."""
        with self._versand():
            self.abholen()
            while True:
                gestartet = self.takt()
                if not self.aktiv and not gestartet:
                    return
                self.stopp.wait(0.05)
                if self.stopp.is_set():
                    return

    def schleife(self) -> None:
        naechste, warten, pausiert = 0.0, self.k.abfrage_sekunden, False
        naechste_pruefung = time.monotonic() + PRUEFABSTAND
        letzter_fehler = ""
        with self._versand():
            while not self.stopp.is_set():
                try:
                    if self.zustand.pausiert != pausiert:
                        pausiert, naechste = not pausiert, 0.0
                        self.zeige(t("angehalten_weiter_mit_werkbote_weiter") if pausiert else t("es_geht_weiter"))
                    if time.monotonic() >= naechste_pruefung:
                        self.privat_pruefen()
                        naechste_pruefung = time.monotonic() + (PRUEFABSTAND / 12 if self.post.gesperrt else PRUEFABSTAND)
                    if time.monotonic() >= naechste:
                        naechste = time.monotonic() + warten
                        try:
                            self.abholen()
                            warten = self.k.abfrage_sekunden
                        except KonfigFehler as e:
                            self.zeige(t("einstellungen_fehlerhaft_neue_auftraege_bleiben", fehler=sichtbar(str(e))))
                        except GitFehler as e:
                            warten = min(max(warten, 1) * 2, 600)
                            self.zeige(t("briefkasten_nicht_erreichbar_neuer_versuch", warten=warten, fehler=sichtbar(str(e))))
                        naechste = time.monotonic() + warten
                    self.takt()
                    letzter_fehler = ""
                except Exception as e:  # noqa: BLE001 – z. B. volle Festplatte. Der Dienst soll weiterlaufen und es wieder versuchen.
                    text = f"{type(e).__name__}: {e}"
                    if text != letzter_fehler:
                        letzter_fehler = text
                        self.zeige(t("unerwarteter_fehler_weiter", fehler=sichtbar(text)))
                    self.stopp.wait(5)
                self.stopp.wait(0.5)

    def privat_pruefen(self) -> None:
        """Ist der Briefkasten öffentlich geworden, wird nichts mehr hochgeladen und nichts mehr angenommen."""
        art = post_modul.sichtbarkeit(self.k.url)
        if art == "oeffentlich" and not self.post.gesperrt:
            self.post.gesperrt = True
            self.zeige(t("briefkasten_wurde_oeffentlich"))
            melde_desktop("Werkbote", t("briefkasten_wurde_oeffentlich"))
        elif art == "privat" and self.post.gesperrt:
            self.post.gesperrt = False
            self.zeige(t("briefkasten_wieder_privat"))
            if self.versand:
                self.versand.anstossen()

    def abholen(self) -> None:
        if self.zustand.pausiert or self.post.gesperrt:
            return
        if self.neu_laden:  # 'werkbote projekt add' soll ohne Neustart wirken
            frisch = self.neu_laden()
            setzen(frisch.sprache)
            for n in ("sprache", "projekte", "profile", "konten", "gleichzeitig", "max_fortsetzungen"):
                setattr(self.k, n, getattr(frisch, n))
        self.post.holen()
        auftraege = self.post.auftraege()
        for m in self.post.meldungen:
            if m not in self._gemeldet:
                self._gemeldet.add(m)
                self.zeige(sichtbar(m))
        self._annehmen(auftraege)

    def _annehmen(self, auftraege: dict[str, dict[str, bytes]]) -> None:
        offen = sorted(auftraege)
        while offen:
            spaeter = []
            for kennung in offen:
                try:
                    self._aufnehmen(kennung, auftraege[kennung], set(offen) - {kennung})
                except Spaeter:
                    spaeter.append(kennung)
            if len(spaeter) == len(offen):  # Die Vorgänger verweisen im Kreis aufeinander.
                for kennung in spaeter:
                    self._aufnehmen(kennung, auftraege[kennung], set())
                return
            offen = spaeter

    def takt(self) -> int:
        """Signale beachten, fertige Läufe abräumen, neue starten. Gibt die Zahl der Starts zurück."""
        self._aufsammeln()
        for kennung in self.zustand.signale("stopp"):
            if kennung in self.aktiv:
                continue  # Der Lauf sieht das Signal selbst.
            z = self.zustand.lesen(kennung)
            if z and z["status"] not in BEENDET:
                self._beenden(z, t("mit_werkbote_stopp_angehalten"))
            self.zustand.signal_weg("stopp", kennung)
        for kennung in self.zustand.signale("raeumen"):
            self._raeumsignal(kennung)
        if self.zustand.pausiert or self.post.gesperrt or self.stopp.is_set():
            return 0
        for kennung in self.zustand.signale("neu"):
            self.zustand.signal_weg("neu", kennung)
            z, roh = self.zustand.lesen(kennung), self.zustand.inhalt(kennung)
            if z and z["status"] == WARTET and roh is not None:
                self._aufnehmen(kennung, {"": roh}, set())
        return self._verteilen()

    def _aufsammeln(self) -> None:
        for kennung, (faden, _) in list(self.aktiv.items()):
            if not faden.is_alive():
                faden.join()
                z = self.zustand.lesen(kennung)
                if z and z["status"] == LAEUFT:  # Der Faden konnte seinen Schluss nicht speichern, z. B. bei voller Platte.
                    z.pop("prozess", None)
                    try:
                        self._schluss(z, FEHLER, t("ergebnis_nicht_gespeichert"))
                    except (OSError, GitFehler) as e:
                        if kennung not in self._gemeldet:
                            self._gemeldet.add(kennung)
                            self.zeige(t("unerwarteter_fehler_weiter", fehler=sichtbar(str(e))), z["nr"])
                        continue  # bleibt in der Liste, der nächste Takt versucht es wieder
                del self.aktiv[kennung]

    # --- Annehmen ----------------------------------------------------------------------------------------

    def _ablehnen(self, z: dict, grund: str) -> None:
        z |= {"status": ABGELEHNT, "grund": grund, "beendet": jetzt()}
        self.zustand.schreiben(z)
        self.zeige(t("abgelehnt", id=z['id'], grund=sichtbar(grund)), z["nr"])
        self._bericht(z, t("bericht_nummer_status_grund", id=z['id'], nr=z['nr'], abgelehnt=ABGELEHNT, grund=grund) + "\n")
        self._status(z)
        melde_desktop(t("auftrag_abgelehnt", nr=z['nr']), grund)

    def _aufnehmen(self, kennung: str, fassungen: dict[str, bytes], kommen_noch: set[str]) -> None:
        inhalte = {inhalts_hash(roh): roh for roh in fassungen.values()}
        z = self.zustand.lesen(kennung)
        if z and z["status"] not in (WARTET, SCHLANGE):
            self._konflikt_melden(z, set(inhalte))
            return
        if z is None and (fern := self.post.status(kennung)) is not None and fern.get("status") not in (WARTET, SCHLANGE):
            # Schon früher bearbeitet, z. B. vor einer Neuinstallation. Nie von allein wiederholen.
            alt = fern.get("status")
            self.zustand.schreiben({"id": kennung, "status": alt if alt in BEENDET else UNTERBROCHEN,
                                    "auftrag_hash": str(fern.get("auftrag_hash") or next(iter(inhalte))),
                                    "grund": t("wurde_schon_frueher_bearbeitet")})
            return
        nummer = {"nr": z["nr"]} if z else {}
        if len(inhalte) > 1:
            self._ablehnen({"id": kennung, "auftrag_hash": "", "konflikte": sorted(inhalte), **nummer},
                           t("diese_id_kommt_mit_verschiedenen"))
            return
        inhalt, roh = next(iter(inhalte.items()))
        if z and z["status"] == SCHLANGE and z["auftrag_hash"] == inhalt:
            return
        neu = {"id": kennung, "auftrag_hash": inhalt, **nummer}
        try:
            a = lesen(roh, kennung)
            neu |= {"projekt": a.projekt, "titel": a.titel, "profil": a.profil, "fortsetzung_von": a.fortsetzung_von}
            vorher = self._pruefen(a, kommen_noch)
        except AuftragFehler as e:
            self._ablehnen(neu, str(e))
            return
        neu["kette"] = vorher.get("kette", 0) + 1 if vorher else 0
        self.zustand.inhalt_merken(kennung, roh)
        if not self._darf_starten(a, neu, z):
            return
        neu |= {"status": SCHLANGE, "grund": ""}
        self._status(neu)
        self.zeige(t("angenommen", projekt=a.projekt, titel=a.titel), neu["nr"])

    def _konflikt_melden(self, z: dict, inhalte: set[str]) -> None:
        fremd = inhalte - {z.get("auftrag_hash")} - set(z.get("konflikte", []))
        if z.get("geloescht") or z.get("beschaedigt"):
            return
        if not fremd or z["id"] in self.aktiv:  # Bei laufenden Aufträgen schreibt nur deren Faden. Wird danach gemeldet.
            return
        z["konflikte"] = sorted(set(z.get("konflikte", [])) | fremd)
        z["hinweis"] = t("diese_id_kam_noch_einmal")
        self.zeige(t("achtung_kam_noch_einmal_mit", id=z['id']), z["nr"])
        self._status(z)
        melde_desktop(t("doppelte_auftrags_id"), z["id"])

    def _pruefen(self, a: Auftrag, kommen_noch: set[str]) -> dict | None:
        """Prüft die Namen gegen die lokale Liste und gibt den Vorgänger zurück."""
        if a.projekt not in self.k.projekte:
            raise AuftragFehler(t("das_projekt_ist_nicht_freigegeben"))
        if a.profil not in self.k.profile:
            raise AuftragFehler(t("unbekanntes_profil_moeglich", profile=', '.join(self.k.profile)))
        if not Path(self.k.projekte[a.projekt].pfad).is_dir():
            raise AuftragFehler(t("der_projektordner_ist_auf_diesem"))
        if not a.fortsetzung_von:
            return None
        v = self.zustand.lesen(a.fortsetzung_von)
        if not v and a.fortsetzung_von in kommen_noch:
            raise Spaeter
        if not v or (v["status"] in BEENDET and not v.get("branch")):
            raise AuftragFehler(t("der_auftrag_in_fortsetzung_von"))
        if v.get("projekt") != a.projekt:
            raise AuftragFehler(t("der_auftrag_in_fortsetzung_von_2"))
        return v

    def _warum_nachfragen(self, a: Auftrag, z: dict) -> str:
        p = self.k.projekte[a.projekt]
        if p.betrieb != "automatisch":
            return t("fuer_dieses_projekt_ist_nachfragen")
        if a.profil not in p.auto_profile:
            return t("das_profil_ist_in_diesem", profil=a.profil)
        if z["kette"] > self.k.max_fortsetzungen:
            return t("mehr_als_fortsetzungen_in_folge", max_fortsetzungen=self.k.max_fortsetzungen)
        if self.zustand.laeufe_heute(a.projekt) >= p.tageslimit:
            return t("das_tageslimit_von_auftraegen_ist", tageslimit=p.tageslimit)
        return ""

    def _darf_starten(self, a: Auftrag, z: dict, alt: dict | None) -> bool:
        """Freigabe und Sandbox. Gilt beim Annehmen und noch einmal direkt vor dem Start."""
        freigabe = self.zustand.freigabe(a.id)
        entschieden = freigabe.get("hash") == z["auftrag_hash"]
        if freigabe.get("unlesbar"):
            self._warten_lassen(z, t("freigabe_unlesbar"), alt)
            return False
        if entschieden and not freigabe["ja"]:
            self._ablehnen(z, t("die_freigabe_wurde_lokal_verweigert"))
            return False
        if not entschieden and (grund := self._warum_nachfragen(a, z)):
            self._warten_lassen(z, grund, alt)
            return False
        if fehlt := self.programm.sperrgrund(self.k.profile[a.profil]):
            self._warten_lassen(z, t("die_sandbox_steht_nicht_zur", fehlt=fehlt, profil=a.profil), alt, gesperrt=True)
            return False
        return True

    def _warten_lassen(self, z: dict, grund: str, alt: dict | None, gesperrt: bool = False) -> None:
        if alt and alt["status"] == WARTET and alt.get("auftrag_hash") == z["auftrag_hash"] and alt.get("grund") == grund:
            return
        z |= {"status": WARTET, "grund": grund, "gesperrt": gesperrt}
        self._status(z)
        hilfe = t("pruefen_mit_werkbote_doctor") if gesperrt else t("ansehen_und_entscheiden_werkbote_ja", nr=z['nr'])
        self.zeige(t("wartet_auf_dich", projekt=z['projekt'], titel=z['titel'], grund=grund, hilfe=hilfe), z["nr"])
        melde_desktop(t("auftrag_wartet_auf_dich", nr=z['nr']), f"{z['projekt']}: {z['titel']}")

    # --- Verteilen -----------------------------------------------------------------------------------------

    def _verteilen(self) -> int:
        gestartet = 0
        for z in self.zustand.alle():  # nach Nummer, also in der Reihenfolge der Ankunft
            if z["status"] in (SCHLANGE, KONTINGENT) and z["id"] not in self.aktiv and self._starten(z):
                gestartet += 1
        return gestartet

    def _konto_blockiert(self, konto: str) -> bool:
        return any(z["status"] == KONTINGENT and z.get("konto", "") == konto and not self._kontingent_frei(z) for z in self.zustand.alle())

    def _kontingent_frei(self, z: dict) -> bool:
        if self.zustand.hat_signal("weiter", z["id"]):
            return True
        bis = z.get("kontingent_bis")
        return bool(bis) and datetime.now(timezone.utc) >= datetime.fromisoformat(bis)

    def _starten(self, z: dict) -> bool:
        weiter = z["status"] == KONTINGENT
        if weiter and not self._kontingent_frei(z):
            return False
        try:
            roh = self.zustand.inhalt(z["id"])
            if roh is None or inhalts_hash(roh) != z["auftrag_hash"]:
                raise AuftragFehler(t("der_gespeicherte_auftragstext_fehlt_oder"))
            a = lesen(roh, z["id"])
            v = self._pruefen(a, set())
            konto = z["konto"] if weiter else v.get("konto", "") if v else self.k.projekte[a.projekt].konto
            if v and v["status"] not in BEENDET:
                return False
            if konto and konto not in self.k.konten:
                raise AuftragFehler(t("das_claude_konto_dieses_auftrags"))
        except AuftragFehler as e:
            if weiter:
                self._schluss(z, FEHLER, str(e))
            else:
                self._ablehnen(z, str(e))
            return False
        if weiter:
            if self.programm.sperrgrund(self.k.profile[a.profil]):
                return False
        elif not self._darf_starten(a, z, None):
            return False
        elif self._konto_blockiert(konto):
            return False
        if len(self.aktiv) >= self.k.gleichzeitig:
            return False
        if sum(x["projekt"] == a.projekt for _, x in self.aktiv.values()) >= self.k.projekte[a.projekt].gleichzeitig:
            return False
        quelle = z if weiter else v
        branch = quelle["branch"] if quelle else f"werkbote/{a.id}"
        belegt = [x["branch"] for x in self.zustand.alle() if x["status"] == KONTINGENT and x["id"] != z["id"] and x["projekt"] == a.projekt]
        sperre = None if branch in belegt else self.zustand.ordner_sperren(branch, a.projekt)
        if not sperre:
            return False
        try:
            return self._losschicken(a, z, v, weiter, quelle, konto, branch, sperre)
        except BaseException:
            sperre.close()
            raise

    def _losschicken(self, a: Auftrag, z: dict, v: dict | None, weiter: bool, quelle: dict | None, konto: str, branch: str, sperre) -> bool:
        # Ab hier zählt der Start. Das passiert nur in diesem Faden, deshalb kann Gleichzeitigkeit kein Limit umgehen.
        z |= {"status": LAEUFT, "grund": "", "konto": konto, "branch": branch, "aktualisiert": jetzt(),
              "projektpfad": self.k.projekte[a.projekt].pfad,
              "ordner": quelle["ordner"] if quelle else str(self.daten / "worktrees" / a.projekt / a.id)}
        z.pop("kontingent_bis", None)
        if not weiter:
            z |= {"begonnen": jetzt(), "tag": datetime.now().date().isoformat(), "session_id": v.get("session_id", "") if v else ""}
        self.zustand.schreiben(z)
        self.zustand.signal_weg("weiter", z["id"])
        faden = threading.Thread(target=self._lauf, args=(a, z, quelle is None, weiter, sperre), daemon=True)
        self.aktiv[z["id"]] = (faden, {"projekt": a.projekt})
        faden.start()
        return True

    # --- Ausführen, je Auftrag ein Faden ------------------------------------------------------------------

    def _stoppgrund(self, kennung: str) -> str | None:
        if self.stopp.is_set():
            return t("werkbote_wurde_beendet")
        if self.zustand.pausiert or self.zustand.hat_signal("stopp", kennung):
            return t("mit_werkbote_stopp_angehalten")
        return None

    def _lauf(self, a: Auftrag, z: dict, neu: bool, weiter: bool, sperre) -> None:
        try:
            self._ausfuehren(a, z, neu, weiter)
        except Exception as e:  # noqa: BLE001 – ein Fehler hier darf den Auftrag nie auf 'laeuft' stehen lassen
            try:
                self._schluss(z, FEHLER, t("unerwarteter_fehler", art=type(e).__name__, fehler=e))
            except Exception as e2:  # noqa: BLE001 – z. B. volle Platte: _aufsammeln versucht es weiter
                self.zeige(sichtbar(f"{type(e2).__name__}: {e2}"), z["nr"])
        finally:
            sperre.close()
            self.zustand.signal_weg("stopp", z["id"])

    def _ausfuehren(self, a: Auftrag, z: dict, neu: bool, weiter: bool) -> None:
        projekt, profil = self.k.projekte[a.projekt], self.k.profile[a.profil]
        wurzel, nr = Path(projekt.pfad), z["nr"]
        self.zeige(f"=== {a.projekt} | {a.profil} | {a.titel}" + (" " + t("geht_weiter") if weiter else ""), nr)
        ordner = Arbeitsordner(wurzel, Path(z["ordner"]), z["branch"])
        hinweise = []
        if "ANTHROPIC_API_KEY" in projekt.umgebung and os.environ.get("ANTHROPIC_API_KEY"):
            hinweise.append(t("anthropic_api_key_ist_gesetzt"))
            self.zeige(t("warnung") + " " + hinweise[-1], nr)
            melde_desktop(t("moegliche_api_kosten"), hinweise[-1])
        start = time.monotonic()
        try:
            if ungespeichert(wurzel):
                hinweise.append(t("im_projektordner_gibt_es_aenderungen"))
                self.zeige(t("hinweis") + " " + hinweise[-1], nr)
            ordner.vorbereiten(neu=neu)
            basis = z.setdefault("basis", ordner.stand())
            haupt_git = ordner.haupt_git(wurzel)
        except (GitFehler, OSError) as e:
            self._schluss(z, FEHLER, str(e), hinweise=hinweise)
            return
        self._status(z)

        z["temp"] = tempfile.mkdtemp(prefix=TEMP)

        def gestartet(pid: int) -> None:
            z["prozess"] = [pid, _prozess_start(pid)]
            self.zustand.schreiben(z)

        text = (WEITERMACHEN if weiter else "") + fuer_claude(a)
        konto_ordner = self.k.konten[z["konto"]].ordner if z["konto"] else None
        lang = re.compile("|".join(re.escape(f"{o}/") for o in (ordner.pfad.resolve(), ordner.pfad)))  # /var/home vor /home
        try:
            erg = self.programm.ausfuehren(
                Lauf(profil, projekt, ordner.pfad, haupt_git, text, z["session_id"], konto_ordner,
                     self.daten / "protokolle" / f"{a.id}{'-' + str(int(time.time())) if weiter else ''}.jsonl",
                     Path(z["temp"]), self.k.zeitlimit_minuten * 60),
                lambda: self._stoppgrund(a.id), lambda t: self.zeige(lang.sub("", t), nr), gestartet)
        finally:
            _temp_loeschen(z)
        z.pop("prozess", None)
        z["session_id"] = erg.session_id or z["session_id"]
        status = FERTIG if erg.ok else UNTERBROCHEN if erg.abgebrochen else KONTINGENT if erg.limit else FEHLER
        grund, dateien, diff = erg.grund, "", ""
        if status == KONTINGENT:
            if erg.limit_bis:
                z["kontingent_bis"] = datetime.fromtimestamp(erg.limit_bis + 30, timezone.utc).isoformat(timespec="seconds")
                grund = t("das_claude_kontingent_ist_aufgebraucht", kontingent_bis=z['kontingent_bis'], kontingent_bis2=ortszeit(z['kontingent_bis']))
            else:
                grund = t("das_claude_kontingent_ist_aufgebraucht_2", nr=nr)
        try:
            ordner.committen(f"Werkbote: {a.titel}\n\nid: {a.id}\n")
            dateien, diff = ordner.aenderungen(basis)
        except GitFehler as e:
            status, grund = (FEHLER if status in (FERTIG, KONTINGENT) else status), f"{grund} {e}".strip()
        z["dauer"] = z.get("dauer", 0) + time.monotonic() - start
        self._schluss(z, status, grund, erg, dateien, diff, hinweise)

    # --- Aufräumen -------------------------------------------------------------------------------------------

    def _raeumsignal(self, kennung: str) -> None:
        try:
            wunsch = json.loads(self.zustand.signal_inhalt("raeumen", kennung))
            fehler = self.wegraeumen(wunsch["ids"], wunsch["stand"], wunsch["briefkasten"])
        except (ValueError, KeyError, TypeError) as e:
            fehler = str(e)
        if fehler:
            self.zeige(t("nicht_aufgeraeumt", id=kennung, grund=sichtbar(fehler)))
        self.zustand.signal_weg("raeumen", kennung)

    def wegraeumen(self, ids: list[str], stand: str, briefkasten: bool) -> str | None:
        """Löscht Arbeitsordner, Branch, Protokolle und Berichte einer beendeten Auftragskette. Gibt an, warum es nicht ging.

        stand beschreibt die nicht übernommenen Änderungen, deren Löschen bestätigt wurde. Hat sich seitdem etwas geändert,
        passiert nichts. Übrig bleibt je Auftrag ein kleiner Eintrag, damit er nie wieder startet und seine Nummer behält."""
        kette = [z for z in map(self.zustand.lesen, ids) if z and not z.get("geloescht")]
        if not kette:
            return None
        branch, projekt = kette[0].get("branch"), kette[0].get("projekt", "")
        verwandt = [z for z in self.zustand.alle() if branch and z.get("branch") == branch and z.get("projekt") == projekt]
        folge = [z for z in self.zustand.alle() if z.get("fortsetzung_von") in ids and z["status"] not in BEENDET]
        if folge or any(z["status"] not in BEENDET or (z["id"] not in ids and not z.get("geloescht")) for z in [*kette, *verwandt]):
            return t("auftrag_wird_noch_gebraucht")
        sperre = self.zustand.ordner_sperren(branch, projekt) if branch else None
        if branch and not sperre:
            return t("der_arbeitsordner_wird_gerade_benutzt")
        try:
            if branch:
                wurzel = projektpfad(kette[0], self.k)
                if ungesichert(kette[0], wurzel) != stand:
                    return t("aenderungen_seit_bestaetigung")
                _arbeitsordner_loeschen(kette[0], wurzel)
            for z in kette:
                self._dateien_loeschen(z["id"], {x["id"] for x in self.zustand.alle()})
                self.zustand.schreiben({n: z[n] for n in ("id", "nr", "status", "auftrag_hash", "projekt", "tag", "beendet", "konflikte") if n in z}
                                       | {"geloescht": True, "briefkasten_geloescht": briefkasten})
                if briefkasten:
                    for name in (f"auftraege/{z['id']}.md", f"berichte/{z['id']}.md", f"status/{z['id']}.json"):
                        self.post.zum_loeschen(name)
            if briefkasten:
                weg = {z["id"]: z.get("auftrag_hash", "") for z in self.zustand.alle() if z.get("briefkasten_geloescht")}
                self.post.ablegen(AUFGERAEUMT, json.dumps(self.post.aufgeraeumt() | weg, indent=1, sort_keys=True) + "\n")
                if self.versand:
                    self.versand.anstossen()
        except (GitFehler, OSError) as e:
            return str(e)
        finally:
            if sperre:
                sperre.close()
        return None

    def _dateien_loeschen(self, kennung: str, alle: set[str]) -> None:
        protokolle = [p for p in (self.daten / "protokolle").glob(f"{kennung}*.jsonl")
                      if p.stem == kennung or (re.fullmatch(re.escape(kennung) + r"-\d+", p.stem) and p.stem not in alle)]
        for p in [*protokolle, self.daten / "berichte" / f"{kennung}.md", self.daten / "eingang" / f"{kennung}.md",
                  self.daten / "freigaben" / f"{kennung}.json", self.daten / "ausgeblendet" / kennung]:
            p.unlink(missing_ok=True)

    def _beenden(self, z: dict, grund: str) -> None:
        """Unterbricht einen Auftrag, der gerade keinen Faden hat, und sichert, was er schon geändert hat."""
        dateien, diff = "", ""
        projekt = self.k.projekte.get(z.get("projekt", ""))
        if projekt and z.get("basis"):
            ordner = Arbeitsordner(Path(projekt.pfad), Path(z["ordner"]), z["branch"])
            try:
                ordner.vorbereiten(neu=False)
                ordner.committen(f"Werkbote: {z['titel']}\n\nid: {z['id']}\n")
                dateien, diff = ordner.aenderungen(z["basis"])
            except (GitFehler, OSError) as e:
                grund = f"{grund} {e}"
        self._schluss(z, UNTERBROCHEN, grund, dateien=dateien, diff=diff)

    def _schluss(self, z: dict, status: str, grund: str, erg: Ergebnis | None = None, dateien: str = "",
                 diff: str = "", hinweise: list[str] = ()) -> None:
        projekt: Projekt | None = self.k.projekte.get(z.get("projekt", ""))
        geheim = self._geheim(projekt.pfad if projekt else "", z.get("ordner", ""))
        erg = erg or Ergebnis()
        z |= {"status": status, "grund": grund}
        if status in BEENDET:
            z["beendet"] = jetzt()
            z.pop("kontingent_bis", None)
        dauer = z.get("dauer", 0)
        text, rueckfragen = (*FRAGEN_TRENNER.split(erg.text, 1), "")[:2]
        text = re.sub(r"\A\s*#+ (?:Zusammenfassung|Summary)[^\n]*\n", "", text)  # die Überschrift setzt der Bericht selbst
        diff = filtern(diff, geheim)
        if len(diff) > self.k.diff_zeichen:
            diff = diff[: self.k.diff_zeichen] + "\n… " + t("gekuerzt")
        zaun = "`" * max(3, *(len(t) + 1 for t in re.findall(r"`+", diff)), 3)
        keine = t("keine")
        teile = [t("bericht", id=z.get('titel', z['id'])) + "\n",
                 t("nummer_auftrag_status_projekt_profil", nr=z.get('nr'), id=z['id'], status=status, projekt=z.get('projekt'), profil=z.get('profil'), dauer=int(dauer // 60), dauer2=int(dauer % 60), branch=z.get('branch', '')) + "\n"]
        if grund:
            teile.append("## " + t("grund") + f"\n\n{grund}\n")
        if hinweise:
            teile.append("## " + t("hinweise") + "\n\n" + "".join(f"- {h}\n" for h in hinweise))
        teile.append("## " + t("zusammenfassung_von_claude_code") + f"\n\n{text.strip() or keine}\n")
        teile.append("## " + t("rueckfragen") + f"\n\n{rueckfragen.strip() or keine}\n")
        teile.append("## " + t("verweigerte_aktionen") + "\n\n" + ("".join(f"- {v}\n" for v in erg.verweigert) or f"{keine}\n"))
        teile.append("## " + t("geaenderte_dateien") + f"\n\n{zaun}\n{dateien or keine}\n{zaun}\n")
        if diff:
            teile.append(f"## Diff\n\n{zaun}diff\n{diff}\n{zaun}\n")
        self._bericht(z, "\n".join(teile), geheim)
        self._status(z, geheim)
        self.zeige(f"=== {status_text(status)}" + (f"\n{sichtbar(grund)}" if grund else "")
                   + ("\n" + t("aenderungen_ansehen_und_uebernehmen_werkbote", nr=z.get('nr')) if status == FERTIG and dateien else ""), z.get("nr"))
        melde_desktop(t("auftrag_status", nr=z.get("nr"), status=status_text(status)), z.get("titel", z["id"]))
