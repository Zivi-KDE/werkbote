"""Der Briefkasten. Arbeitet nur auf Git-Objekten in einem Bare-Klon: Es wird nie etwas ausgecheckt,
deshalb können Symlinks und Pfadtricks aus dem Briefkasten nichts auf der Platte erreichen."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable

from .sprache import t
from .auftrag import ID, MAX_BYTES
from .git import GitFehler, git, git_text
from .konfig import Konfig, schreibe_atomar

AUFGERAEUMT = "aufgeraeumt.json"
IDENT = {"GIT_AUTHOR_NAME": "Werkbote", "GIT_AUTHOR_EMAIL": "werkbote@localhost",
         "GIT_COMMITTER_NAME": "Werkbote", "GIT_COMMITTER_EMAIL": "werkbote@localhost"}


def github_name(url: str) -> str | None:
    treffer = re.fullmatch(r"(?:https://(?:[^/@]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?", url)
    return treffer[1] if treffer else None


def sichtbarkeit(url: str) -> str:
    """'privat', 'oeffentlich' oder 'unbekannt'."""
    name = github_name(url)
    if not name:
        return "unbekannt"
    if gh := shutil.which("gh"):
        try:
            p = subprocess.run([gh, "api", f"repos/{name}", "--jq", ".private"], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=30)
            if p.returncode == 0 and p.stdout.strip() in ("true", "false"):
                return "privat" if p.stdout.strip() == "true" else "oeffentlich"
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        anfrage = urllib.request.Request(f"https://api.github.com/repos/{name}", headers={"User-Agent": "werkbote"})
        with urllib.request.urlopen(anfrage, timeout=20):
            return "oeffentlich"  # ohne Anmeldung sichtbar
    except (urllib.error.URLError, OSError):
        return "unbekannt"


class Versand:
    """Die einzige Stelle, die im laufenden Werkbote in den Briefkasten schreibt. Alle anderen legen nur in den Postausgang."""

    def __init__(self, post: Post, puls: Callable[[], None], abstand: float, melde: Callable[[str], None]):
        self.post, self.puls, self.abstand, self.melde = post, puls, abstand, melde
        self._neu, self._ende = threading.Event(), False
        self._faden = threading.Thread(target=self._laufen, daemon=True)

    def __enter__(self) -> Versand:
        self._faden.start()
        return self

    def __exit__(self, *_) -> None:
        self._ende = True
        self._neu.set()
        self._faden.join()

    def anstossen(self) -> None:
        self._neu.set()

    def _laufen(self) -> None:
        naechster_puls = time.monotonic() + self.abstand
        pause, frei_ab, gemeldet = 2.0, 0.0, False
        while True:
            self._neu.wait(2)
            self._neu.clear()
            ende = self._ende
            if not ende and time.monotonic() < frei_ab:
                continue
            try:
                if time.monotonic() >= naechster_puls:
                    naechster_puls = time.monotonic() + self.abstand
                    self.puls()
                self.post.hochladen(5 if ende else 2)
                pause, gemeldet = 2.0, False
            except (GitFehler, OSError) as e:
                pause = min(pause * 2, 300)
                frei_ab = time.monotonic() + pause
                if not gemeldet:
                    gemeldet = True
                    self.melde(t("hochladen_klappt_gerade_nicht_ich", fehler=e))
            if ende:
                return


class Post:
    pause = 1.0  # Grundwartezeit nach einem abgelehnten Push

    def __init__(self, konfig: Konfig, daten: Path):
        self.k = konfig
        self.repo = daten / "post.git"
        self.ausgang = daten / "ausgang"
        self.loeschen = daten / "ausgang_loeschen"
        self.sperre = threading.Lock()
        self.ausgang_schloss = threading.Lock()
        self.meldungen: list[str] = []
        self.gesperrt = False  # Der Briefkasten ist öffentlich: nichts mehr hochladen.
        self._stand = ""
        self._bekannt: dict[str, dict[str, bytes]] = {}
        self._blobs: dict[str, bytes] = {}

    def einrichten(self) -> None:
        if not self.repo.exists():
            self.repo.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            git("init", "-q", "--bare", str(self.repo))
        for name, wert in (("remote.origin.url", self.k.url), ("remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")):
            git("config", "--replace-all", name, wert, ordner=self.repo)
        gh = shutil.which("gh")
        if gh and self.k.url.startswith("https://github.com/"):
            # Nur für diesen Klon: vorhandene gh-Anmeldung nutzen. Es wird kein Token gespeichert.
            git("config", "--replace-all", "credential.https://github.com.helper", f"!'{gh}' auth git-credential", ordner=self.repo)

    def holen(self) -> None:
        with self.sperre:
            self._holen()

    def _holen(self) -> None:
        git("fetch", "-q", "--prune", "--no-tags", "origin", ordner=self.repo)

    @property
    def _main(self) -> str:
        return f"refs/remotes/origin/{self.k.branch}"

    def _refs(self) -> list[str]:
        alle = git_text("for-each-ref", "--format=%(refname)", "refs/remotes/origin/", ordner=self.repo).splitlines()
        return [r for r in alle if r == self._main
                or any(fnmatchcase(r.removeprefix("refs/remotes/origin/"), m) for m in self.k.muster)]

    def auftraege(self) -> dict[str, dict[str, bytes]]:
        """id -> {Git-Blob: Inhalt}. Mehr als ein Eintrag heißt: gleiche id, verschiedener Inhalt."""
        refs = self._refs()
        # Inhalt der Ordner statt Commits vergleichen: Der Herzschlag ändert main jede Minute, die Aufträge aber nicht.
        stand = "\n".join(refs) + git("cat-file", "--batch-check", ordner=self.repo,
                                      eingabe="".join(f"{r}:auftraege\n" for r in refs).encode()).stdout.decode()
        if stand == self._stand:
            return self._bekannt
        gefunden: dict[str, dict[str, bytes]] = defaultdict(dict)
        self.meldungen = []
        for ref in refs:
            for zeile in git("ls-tree", "-r", "-l", "-z", ref, "--", "auftraege", ordner=self.repo).stdout.split(b"\0"):
                if not zeile:
                    continue
                kopf, pfad = zeile.split(b"\t", 1)
                modus, art, blob, groesse = kopf.decode().split()
                name = pfad.decode("utf-8", errors="replace")
                kennung = name.removeprefix("auftraege/").removesuffix(".md")
                if name == "auftraege/.gitkeep":
                    continue
                if art != "blob" or modus not in ("100644", "100755") or name != f"auftraege/{kennung}.md" or not ID.fullmatch(kennung):
                    self.meldungen.append(t("ignoriert_weil_name_oder_dateiart", name=name))
                elif int(groesse) > MAX_BYTES:
                    gefunden[kennung][blob] = b"\0" * (MAX_BYTES + 1)
                elif blob not in gefunden[kennung]:
                    gefunden[kennung][blob] = self._blobs.get(blob, b"")
        self._nachladen({b for f in gefunden.values() for b in f if b not in self._blobs})
        self._bekannt = {n: {b: self._blobs.get(b, roh) for b, roh in f.items()} for n, f in gefunden.items()}
        self._stand = stand
        return self._bekannt

    def _nachladen(self, blobs: set[str]) -> None:
        """Holt alle neuen Inhalte mit einem einzigen Git-Aufruf."""
        if not blobs:
            return
        aus, stelle = git("cat-file", "--batch", ordner=self.repo, eingabe="".join(f"{b}\n" for b in sorted(blobs)).encode()).stdout, 0
        while stelle < len(aus):
            ende = aus.index(b"\n", stelle)
            blob, _, groesse = aus[stelle:ende].decode().split()
            if int(groesse) <= MAX_BYTES:
                self._blobs[blob] = aus[ende + 1 : ende + 1 + int(groesse)]
            stelle = ende + 1 + int(groesse) + 1

    def aufgeraeumt(self) -> dict[str, str]:
        """Aufträge, deren Dateien aus dem Briefkasten gelöscht wurden. Sie dürfen nie wieder starten."""
        try:
            wert = json.loads(self.datei(AUFGERAEUMT) or b"{}")
        except ValueError:
            return {}
        return wert if isinstance(wert, dict) else {}

    def datei(self, name: str) -> bytes | None:
        p = git("cat-file", "blob", f"{self._main}:{name}", ordner=self.repo, pruefen=False)
        return None if p.returncode else p.stdout

    def status(self, kennung: str) -> dict | None:
        try:
            wert = json.loads(self.datei(f"status/{kennung}.json") or b"null")
        except ValueError:
            return {}
        if wert is None and kennung in self.aufgeraeumt():
            return {"status": "unterbrochen", "auftrag_hash": self.aufgeraeumt()[kennung]}
        return wert if isinstance(wert, dict) or wert is None else {}

    # --- Hochladen -------------------------------------------------------------------------------

    def ablegen(self, name: str, text: str) -> None:
        """Legt eine Datei in den Postausgang. Der Inhalt muss schon gefiltert sein."""
        with self.ausgang_schloss:
            schreibe_atomar(self.ausgang / name, text)

    def zum_loeschen(self, name: str) -> None:
        """Merkt eine Datei zum Löschen im Briefkasten vor. Ein noch nicht hochgeladener Stand davon entfällt."""
        with self.ausgang_schloss:
            (self.ausgang / name).unlink(missing_ok=True)
            schreibe_atomar(self.loeschen / name, "")

    def hochladen(self, versuche: int = 5) -> None:
        if self.gesperrt:
            return
        with self.sperre:
            for n in range(versuche):
                dateien = {str(p.relative_to(self.ausgang)): p.read_bytes()
                           for p in self.ausgang.rglob("*") if p.is_file() and not p.name.endswith(".neu")}
                weg = [str(p.relative_to(self.loeschen)) for p in self.loeschen.rglob("*") if p.is_file() and not p.name.endswith(".neu")]
                if not dateien and not weg:
                    return
                try:
                    self._schieben(dateien, weg)
                except GitFehler:
                    if n == versuche - 1:
                        raise
                    time.sleep(self.pause * 2**n)
                    continue
                for name in weg:
                    (self.loeschen / name).unlink(missing_ok=True)
                for name, inhalt in dateien.items():
                    p = self.ausgang / name
                    with self.ausgang_schloss:
                        if p.read_bytes() == inhalt:
                            p.unlink()
                return

    def _schieben(self, dateien: dict[str, bytes], weg: list[str]) -> None:
        self._holen()
        alt = git("rev-parse", "-q", "--verify", self._main, ordner=self.repo, pruefen=False).stdout.decode().strip()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            if alt:
                git("read-tree", alt, ordner=self.repo, env=env)
            for name, inhalt in dateien.items():
                blob = git("hash-object", "-w", "--stdin", ordner=self.repo, eingabe=inhalt).stdout.decode().strip()
                git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", ordner=self.repo, env=env)
            if weg:  # Modus 0 heißt löschen. '--force-remove' bräuchte einen Arbeitsordner, den es hier nicht gibt.
                git("update-index", "-z", "--index-info", ordner=self.repo, env=env, eingabe="".join(f"0 {'0' * 40}\t{n}\0" for n in weg).encode())
            baum = git_text("write-tree", ordner=self.repo, env=env)
        if alt and baum == git_text("rev-parse", f"{alt}^{{tree}}", ordner=self.repo):
            return
        text = "Werkbote: " + (next(iter(dateien)) if len(dateien) == 1 and not weg else f"{len(dateien) + len(weg)} files")
        neu = git_text("commit-tree", baum, *(["-p", alt] if alt else []), "-m", text, ordner=self.repo, env=IDENT)
        git("push", "-q", "origin", f"{neu}:refs/heads/{self.k.branch}", ordner=self.repo)
