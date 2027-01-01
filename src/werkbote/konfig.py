"""Pfade und Einstellungen. Alles hier ist rein lokal und nie über den Briefkasten änderbar."""

from __future__ import annotations

import json
import os
import re
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .schutz import freigabe_verboten
from .sprache import t, verfuegbar

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
MODELL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,99}")
STANDARD = "standard"
STANDARDNAMEN = (STANDARD, "default")
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MODI = ("dontAsk", "acceptEdits", "plan")


class KonfigFehler(Exception):
    pass


def konfig_ordner() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "werkbote"


def daten_ordner() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "werkbote"


def schreibe_atomar(pfad: Path, inhalt: str | bytes) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    neu = pfad.with_name(f".{pfad.name}.{os.getpid()}-{threading.get_ident()}.neu")
    with open(os.open(neu, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(inhalt.encode() if isinstance(inhalt, str) else inhalt)
    os.replace(neu, pfad)


@dataclass
class Profil:
    modus: str
    werkzeuge: list[str]
    erlaubt: list[str] = field(default_factory=list)
    projektbefehle: bool = False

    @property
    def braucht_sandbox(self) -> bool:
        return "Bash" in self.werkzeuge


@dataclass
class Projekt:
    pfad: str
    beschreibung: str = ""
    betrieb: str = "nachfragen"
    auto_profile: list[str] = field(default_factory=list)
    tageslimit: int = 20
    befehle: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    gleichzeitig: int = 1
    konto: str = ""  # leer = Standardkonto (~/.claude)
    lesbar: list[str] = field(default_factory=list)  # zusätzlich lesbare Orte im Home-Verzeichnis, z. B. Werkzeuge
    umgebung: list[str] = field(default_factory=list)  # Namen zusätzlicher Umgebungsvariablen
    modell: str = ""  # leer = Standardmodell von Claude Code


@dataclass
class Konto:
    ordner: str


def startprofile() -> dict[str, Profil]:
    return {
        "lesen": Profil("dontAsk", ["Read", "Grep", "Glob"]),
        "bauen": Profil("acceptEdits", ["Read", "Grep", "Glob", "Edit", "Write", "Bash"], projektbefehle=True),
    }


@dataclass
class Konfig:
    url: str = ""
    branch: str = "main"
    muster: list[str] = field(default_factory=lambda: ["claude/*"])
    abfrage_sekunden: int = 20
    herzschlag_sekunden: int = 60
    zeitlimit_minuten: float = 60
    max_fortsetzungen: int = 5
    diff_zeichen: int = 40000
    gleichzeitig: int = 2
    claude: str = "claude"
    sprache: str = "auto"
    profile: dict[str, Profil] = field(default_factory=startprofile)
    konten: dict[str, Konto] = field(default_factory=dict)
    projekte: dict[str, Projekt] = field(default_factory=dict)

    def pruefen(self) -> None:
        if self.gleichzeitig < 1:
            raise KonfigFehler(t("gleichzeitig_muss_mindestens_sein"))
        if self.sprache != "auto" and self.sprache not in verfuegbar():
            raise KonfigFehler(t("die_sprache_gibt_es_nicht", sprache=self.sprache, verfuegbar=', '.join(['auto', *verfuegbar()])))
        for name, konto in self.konten.items():
            if not NAME.fullmatch(name) or name in STANDARDNAMEN:
                raise KonfigFehler(t("ungueltiger_kontoname", name=repr(name)))
            if not Path(konto.ordner).is_absolute():
                raise KonfigFehler(t("konto_der_ordner_muss_ein", name=name))
        for name, p in self.profile.items():
            if not NAME.fullmatch(name):
                raise KonfigFehler(t("ungueltiger_profilname", name=repr(name)))
            if p.modus not in MODI:
                raise KonfigFehler(t("profil_modus_wird_nicht_unterstuetzt", name=name, modus=repr(p.modus), modi=', '.join(MODI)))
            for regel in p.erlaubt:
                if re.fullmatch(r"\s*Bash\s*(\(\s*[*:]*\s*\))?\s*", regel):
                    raise KonfigFehler(t("profil_eine_freigabe_fuer_alle", name=name, regel=regel))
        for name, p in self.projekte.items():
            if not NAME.fullmatch(name):
                raise KonfigFehler(t("ungueltiger_projektname", name=repr(name)))
            if p.betrieb not in ("automatisch", "nachfragen"):
                raise KonfigFehler(t("projekt_betrieb_muss_automatisch_oder", name=name))
            if p.gleichzeitig < 1:
                raise KonfigFehler(t("projekt_gleichzeitig_muss_mindestens_sein", name=name))
            if p.konto and p.konto not in self.konten:
                raise KonfigFehler(t("projekt_das_konto_ist_nicht", name=name, konto=p.konto))
            if p.modell and not MODELL.fullmatch(p.modell):
                raise KonfigFehler(t("projekt_ungueltiger_modellname", name=name, modell=repr(p.modell)))
            for ort in p.lesbar:
                if freigabe_verboten(ort, daten_ordner(), [c.ordner for c in self.konten.values()]):
                    raise KonfigFehler(t("projekt_lesbar_verboten", name=name, ort=ort))
            for v in p.umgebung:
                if not VARIABLE.fullmatch(v) or v.startswith(("CLAUDE_CONFIG", "CLAUDE_CODE_TMPDIR", "LD_")):
                    raise KonfigFehler(t("projekt_variable_verboten", name=name, variable=v))
            for b in p.befehle:
                pruefe_befehl(b)


def pruefe_befehl(befehl: str) -> None:
    if not befehl.strip() or not befehl.isprintable() or re.search(r"[(),;&|<>`$]", befehl) or befehl.strip().startswith("*"):
        raise KonfigFehler(
            t("befehl_geht_nicht_bitte_einen", befehl=repr(befehl))
        )


def konfig_datei() -> Path:
    return konfig_ordner() / "config.toml"


def _baue(klasse, werte: dict, wo: str):
    felder = klasse.__dataclass_fields__
    for schluessel, wert in werte.items():
        if schluessel not in felder:
            raise KonfigFehler(t("unbekannte_einstellung", wo=wo, schluessel=schluessel))
        art = str(felder[schluessel].type)
        passt = {
            "str": lambda: isinstance(wert, str),
            "bool": lambda: isinstance(wert, bool),
            "int": lambda: isinstance(wert, int) and not isinstance(wert, bool) and wert >= 0,
            "float": lambda: isinstance(wert, (int, float)) and not isinstance(wert, bool) and wert > 0,
            "list[str]": lambda: isinstance(wert, list) and all(isinstance(x, str) for x in wert),
        }[art]
        if not passt():
            raise KonfigFehler(t("einstellung_hat_einen_ungueltigen_wert", wo=wo, schluessel=schluessel, wert=repr(wert)))
    try:
        return klasse(**werte)
    except TypeError as e:
        raise KonfigFehler(t("in_fehlt_eine_angabe", wo=wo, fehler=e)) from None


def laden() -> Konfig:
    try:
        roh = tomllib.loads(konfig_datei().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise KonfigFehler(t("werkbote_ist_noch_nicht_eingerichtet")) from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise KonfigFehler(t("ist_fehlerhaft", konfig_datei=konfig_datei(), fehler=e)) from None
    profile = roh.pop("profile", None)
    projekte = roh.pop("projekte", {})
    konten = roh.pop("konten", {})
    k = _baue(Konfig, roh, "config")
    if profile is not None:
        k.profile = {n: _baue(Profil, w, f"profile.{n}") for n, w in profile.items()}
    k.projekte = {n: _baue(Projekt, w, f"projekte.{n}") for n, w in projekte.items()}
    k.konten = {n: _baue(Konto, w, f"konten.{n}") for n, w in konten.items()}
    k.pruefen()
    return k


GRUPPEN = ("profile", "konten", "projekte")


def _toml(wert) -> str:
    return json.dumps(wert, ensure_ascii=False).replace("\x7f", "\\u007f")


def speichern(k: Konfig) -> None:
    k.pruefen()
    zeilen = [f"{n} = {_toml(getattr(k, n))}" for n in Konfig.__dataclass_fields__ if n not in GRUPPEN]
    for gruppe in GRUPPEN:
        for name, eintrag in getattr(k, gruppe).items():
            zeilen += ["", f"[{gruppe}.{name}]"]
            zeilen += [f"{n} = {_toml(w)}" for n, w in vars(eintrag).items()]
    schreibe_atomar(konfig_datei(), "# " + t("einstellungen_von_werkbote_von_hand") + "\n\n" + "\n".join(zeilen) + "\n")
