"""Befehle im Terminal."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, claude, dienst
from .ablauf import Werkbote, ortszeit, projektpfad, status_text, ungesichert
from .arbeitsordner import Arbeitsordner, ungespeichert
from .auftrag import Auftrag, AuftragFehler, lesen, sichtbar
from .git import GitFehler, GitLangsam, git, git_text
from .konfig import (MODELL, NAME, STANDARD, STANDARDNAMEN, Konfig, KonfigFehler, Konto, Projekt, daten_ordner, konfig_datei, laden, pruefe_befehl,
                     speichern)
from .post import Post, sichtbarkeit
from .schutz import freigabe_verboten
from .sprache import aktiv, setzen, t, verfuegbar
from .texte import anleitungen
from .zustand import BEENDET, FERTIG, KONTINGENT, LAEUFT, SCHLANGE, WARTET, Zustand


class Abbruch(Exception):
    pass


def frage(text: str, vorgabe: str = "") -> str:
    try:
        return input(f"{text}{f' [{vorgabe}]' if vorgabe else ''}: ").strip() or vorgabe
    except EOFError:
        return vorgabe


def ist_ja(antwort: str) -> bool:
    """Beide Sprachen gelten immer, egal welche eingestellt ist."""
    return antwort.lower() in ("ja", "j", "yes", "y")


def ja(text: str) -> bool:
    return ist_ja(frage(f"{text} ({t('ja')}/{t('nein')})", t("nein")))


def einfach(e: Exception) -> str:
    """Übersetzt häufige Git-Meldungen in einfaches Deutsch mit einem nächsten Schritt."""
    text = str(e)
    if isinstance(e, GitLangsam):
        text +=  " (timed out)"
    for muster, erklaerung in (
        (r"could not resolve host|unable to access|timed out|network|connection", t("github_ist_gerade_nicht_erreichbar")),
        (r"authentication|could not read username|permission denied|403|invalid credentials", t("die_anmeldung_bei_github_klappt")),
        (r"repository .*not found|does not appear to be a git repository", t("das_repo_wurde_nicht_gefunden")),
        (r"please tell me who you are|empty ident", t("git_kennt_deinen_namen_noch")),
        (r"not a git repository", t("dieser_ordner_ist_kein_git")),
    ):
        if isinstance(e, GitFehler) and re.search(muster, text, re.I):
            return t("genaue_meldung", erklaerung=erklaerung, text=text[:300])
    return text if "werkbote " in text or not isinstance(e, GitFehler) else t("hilft_das_nicht_weiter_werkbote", text=text)


# --- Einrichtung ---------------------------------------------------------------------------------------


def nicht_oeffentlich(url: str) -> None:
    if sichtbarkeit(url) == "oeffentlich":
        raise Abbruch(t("der_briefkasten_ist_oeffentlich_jeder"))


def _abschicken(w: Werkbote) -> None:
    """Läuft Werkbote schon, lädt nur dieses hoch. Sonst übernehmen wir das selbst."""
    if not w.zustand.laeuft():
        w.post.hochladen()


def cmd_init(_args) -> int:
    print(t("willkommen_bei_werkbote_die_einrichtung") + "\n")
    k = laden() if konfig_datei().exists() else Konfig()
    print(t("schritt_von_der_briefkasten_ein"))
    url = frage(t("adresse_z_b_https_github"), k.url)
    if not url or url.startswith("-"):
        raise Abbruch(t("ohne_adresse_geht_es_nicht"))
    if re.match(r"https?://[^/]*:[^/]*@", url):
        raise Abbruch(t("in_der_adresse_steht_ein"))
    art = sichtbarkeit(url)
    if art == "oeffentlich":
        nicht_oeffentlich(url)
    if art == "privat":
        print(t("geprueft_das_repo_ist_privat"))
    elif not ja(t("ich_kann_nicht_pruefen_ob")):
        raise Abbruch(t("bitte_erst_sicherstellen_dass_das"))
    k.url = url

    print("\n" + t("schritt_von_claude_code"))
    k.claude = shutil.which(k.claude) or shutil.which("claude") or ""
    if not k.claude:
        raise Abbruch(t("claude_code_wurde_nicht_gefunden"))
    print(t("gefunden", claude=k.claude))
    if not claude.ClaudeCode(k).angemeldet(None):
        print(t("claude_code_ist_nicht_angemeldet"))

    print("\n" + t("schritt_von_verbindung_testen_und"))
    daten = daten_ordner()
    w = Werkbote(k, daten)
    if w.post.repo.exists() and git_text("config", "remote.origin.url", ordner=w.post.repo) != url:
        if any(w.post.ausgang.rglob("*.*")):
            raise Abbruch(t("im_postausgang_liegen_noch_dateien", ausgang=w.post.ausgang))
    w.post.einrichten()
    w.post.holen()
    speichern(k)
    for name, text in anleitungen(k.branch, k.muster, k.max_fortsetzungen).items():
        w.post.ablegen(name, text)
    w.projektliste_ablegen()
    _abschicken(w)
    print(t("fertig_einstellungen", konfig_datei=konfig_datei()) + "\n")
    print(t("so_geht_es_weiter_in"))
    return 0


def _git_wurzel(pfad: Path) -> Path:
    p = git("rev-parse", "--show-toplevel", ordner=pfad, pruefen=False)
    if p.returncode:
        if not ja(t("ist_noch_kein_git_repo", pfad=pfad)):
            raise Abbruch(t("ohne_git_repo_kann_werkbote"))
        git("init", "-q", "-b", "main", ordner=pfad)
        wurzel = pfad
    else:
        wurzel = Path(p.stdout.decode().strip())
        if wurzel != pfad and not ja(t("das_git_repo_beginnt_in", wurzel=wurzel)):
            raise Abbruch(t("nichts_geaendert"))
    if git("rev-parse", "-q", "--verify", "HEAD", ordner=wurzel, pruefen=False).returncode:
        dateien = git_text("ls-files", "-o", "-c", "--exclude-standard", ordner=wurzel).splitlines()
        print(t("das_repo_hat_noch_keinen", dateien=len(dateien)))
        print("".join(f"  {sichtbar(d)}\n" for d in dateien[:20]) + ("  …" if len(dateien) > 20 else ""))
        if not ja(t("diesen_ersten_commit_anlegen_pruefe")):
            raise Abbruch(t("lege_erst_selbst_einen_commit"))
        if not git("config", "user.email", ordner=wurzel, pruefen=False).stdout.strip():
            raise Abbruch(t("git_kennt_deinen_namen_noch"))
        git("add", "-A", ordner=wurzel)
        git("commit", "-q", "--allow-empty", "-m", t("erster_stand"), ordner=wurzel)
    return wurzel


def _beschreibung(wurzel: Path) -> str:
    try:
        zeilen = (wurzel / "README.md").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return next((z.lstrip("# ").strip()[:150] for z in zeilen if z.strip("# \t")), "")


def befehle_vorschlagen(wurzel: Path) -> list[str]:
    def text(name: str) -> str:
        try:
            return (wurzel / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    gefunden = []
    try:
        skripte = json.loads(text("package.json") or "{}").get("scripts", {})
        gefunden += [b for n, b in (("test", "npm test"), ("build", "npm run build")) if n in skripte]
    except (ValueError, AttributeError):
        pass
    if (wurzel / "Cargo.toml").exists():
        gefunden.append("cargo test")
    if (wurzel / "go.mod").exists():
        gefunden.append("go test ./...")
    if re.search(r"^test\s*:", text("Makefile"), re.M):
        gefunden.append("make test")
    if "pytest" in text("pyproject.toml") + text("requirements-dev.txt") or (wurzel / "pytest.ini").exists():
        gefunden.append("pytest")
    elif list(wurzel.glob("test_*.py")) + list(wurzel.glob("tests/test_*.py")):
        gefunden.append("python3 -m unittest" if list(wurzel.glob("test_*.py")) else "python3 -m unittest discover -s tests")
    return gefunden


def _lesbar_vorschlagen(k: Konfig, befehle: list[str], alt: Projekt | None) -> list[str]:
    """In der Sandbox ist das Home-Verzeichnis gesperrt. Liegt ein Programm dort, funktioniert der Befehl nur mit Freigabe."""
    lesbar = list(alt.lesbar) if alt else []
    abgelehnt: list[str] = []
    for b in befehle:
        name = next((w for w in b.split() if "=" not in w), "")
        programm = shutil.which(name) if "/" not in name or name.startswith("/") else None
        if not programm:
            continue
        for ort in (Path(programm), Path(programm).resolve()):
            if not any(ort.is_relative_to(w) for w in ("/home", "/var/home", Path.home())):
                continue
            brew = next((p for p in ort.parents if p.name == ".linuxbrew"), None)
            # Bei .../werkzeug/bin/programm braucht das Programm meist auch die Ordner neben bin.
            ziel = str(brew or (ort.parent.parent if ort.parent.name == "bin" else ort.parent))
            konten = [c.ordner for c in k.konten.values()]
            if freigabe_verboten(ziel, daten_ordner(), konten):
                ziel = str(ort.parent)
            # Auflösen, weil /home auf Fedora Atomic nur auf /var/home zeigt. Sonst käme dieselbe Frage zweimal.
            schon = [Path(o).expanduser().resolve() for o in [*lesbar, *abgelehnt]]
            if any(Path(ziel).resolve().is_relative_to(o) for o in schon) or freigabe_verboten(ziel, daten_ordner(), konten):
                continue
            (lesbar if ja(t("lesbar_freigeben", programm=name, ort=ziel)) else abgelehnt).append(ziel)
    return lesbar


def cmd_projekt_add(args) -> int:
    k = laden()
    if args.pfad == "?" and not (args_pfad := frage(t("welcher_projektordner"))):
        raise Abbruch(t("nichts_geaendert"))
    pfad = Path(args_pfad if args.pfad == "?" else args.pfad).expanduser().resolve()
    if not pfad.is_dir():
        raise Abbruch(t("ist_kein_ordner", pfad=pfad))
    if pfad in (Path.home().resolve(), Path("/")):
        raise Abbruch(t("bitte_einen_einzelnen_projektordner_angeben"))
    wurzel = _git_wurzel(pfad)
    vorschlag = re.sub(r"[^a-z0-9]+", "-", wurzel.name.lower()).strip("-")[:50]
    name = frage(t("kurzer_name_fuer_dieses_projekt"), vorschlag)
    if not NAME.fullmatch(name):
        raise Abbruch(t("der_name_darf_nur_kleinbuchstaben"))
    alt = k.projekte.get(name)
    if alt and not ja(t("gibt_es_schon_ueberschreiben", name=name, pfad=alt.pfad)):
        raise Abbruch(t("nichts_geaendert"))
    beschreibung = frage(t("beschreibung_in_einem_satz_sieht"), alt.beschreibung if alt else _beschreibung(wurzel))
    vorschlaege = alt.befehle if alt else befehle_vorschlagen(wurzel)
    print("\n" + t("welche_test_und_build_befehle"))
    befehle: list[str] = []
    while (b := frage(t("befehl", befehle=len(befehle) + 1), vorschlaege[len(befehle)] if len(befehle) < len(vorschlaege) else "")) not in ("", "-"):
        try:
            pruefe_befehl(b)
            befehle.append(b)
        except KonfigFehler as e:
            print(e)
    print("\n" + t("wie_sollen_auftraege_fuer_dieses"))
    antwort = frage(f"{t('automatisch')} / {t('nachfragen')}", t("nachfragen")).lower()
    betrieb = "automatisch" if antwort in ("automatisch", "automatic") else "nachfragen"
    auto: list[str] = []
    if betrieb == "automatisch":
        moeglich = list(k.profile)
        gewaehlt = re.split(r"[\s,]+", frage(t("welche_profile_duerfen_automatisch_laufen"), ", ".join(moeglich)))
        auto = [p for p in moeglich if p in gewaehlt]
        if not auto:
            print(t("kein_gueltiges_profil_genannt_deshalb"))
            betrieb = "nachfragen"
    konto = alt.konto if alt else ""
    if k.konten:
        print("\n" + t("mit_welchem_claude_konto_soll"))
        konto = _konto_name(k, frage(t("konto", konten=', '.join([t('standard'), *k.konten])), konto or t("standard")))
    k.projekte[name] = Projekt(str(wurzel), beschreibung, betrieb, auto, alt.tageslimit if alt else 20, befehle, alt.hosts if alt else [],
                               alt.gleichzeitig if alt else 1, konto, _lesbar_vorschlagen(k, befehle, alt), alt.umgebung if alt else [],
                               alt.modell if alt else "")
    speichern(k)
    art = t(betrieb) + (": " + ", ".join(auto) if auto else "")
    print("\n" + t("gespeichert_hoechstens_auftraege_pro_tag", name=name, art=art, tageslimit=k.projekte[name].tageslimit))
    _liste_senden(k)
    return 0


def _liste_senden(k: Konfig) -> None:
    w = Werkbote(k, daten_ordner())
    w.projektliste_ablegen()
    try:
        _abschicken(w)
    except GitFehler as e:
        print(t("die_projektliste_ist_noch_nicht", einfach=einfach(e)))


def cmd_projekt_liste(_args) -> int:
    k = laden()
    if not k.projekte:
        print(t("noch_keine_projekte_in_den"))
    for name, p in k.projekte.items():
        print(f"{name}: {t(p.betrieb)}{' (' + ', '.join(p.auto_profile) + ')' if p.auto_profile else ''}\n  {p.pfad}")
        if p.befehle:
            print("  " + t("befehle", befehle=', '.join(p.befehle)))
        print("  " + t("konto_modell_gleichzeitig_pro_tag", standard=p.konto or t("standard"), standard2=p.modell or t("standard"), gleichzeitig=p.gleichzeitig, tageslimit=p.tageslimit))
    return 0


def _projekt(k: Konfig, name: str) -> Projekt:
    if name not in k.projekte:
        raise Abbruch(t("das_projekt_gibt_es_nicht", name=name))
    return k.projekte[name]


def cmd_projekt_lesbar(args) -> int:
    k = laden()
    p = _projekt(k, args.name)
    if args.wert:
        ort = str(Path(args.wert).expanduser().absolute())
        if ort in p.lesbar:
            p.lesbar.remove(ort)
        else:
            if freigabe_verboten(ort, daten_ordner(), [c.ordner for c in k.konten.values()]):
                raise Abbruch(t("lesbar_verboten", ort=ort))
            if not Path(ort).exists():
                raise Abbruch(t("den_ordner_gibt_es_nicht", ordner=ort))
            p.lesbar.append(ort)
        speichern(k)
    print(t("projekt_lesbar", name=args.name, orte=", ".join(p.lesbar) or t("keine_2")))
    return 0


def cmd_projekt_weg(args) -> int:
    k, z = laden(), Zustand(daten_ordner())
    p = _projekt(k, args.name)
    eigene = [x for x in z.alle() if x.get("projekt") == args.name and not x.get("geloescht")]
    if offen := [x for x in eigene if x["status"] not in BEENDET]:
        raise Abbruch(t("projekt_noch_auftraege", name=args.name) + "\n" + "\n".join(f"  {kurz(x)} – {status_text(x['status'])}" for x in offen))
    rest = [kette[-1] for kette in _ketten(eigene) if ungesichert(kette[0], Path(p.pfad))]
    if rest:
        print(t("projekt_nicht_uebernommen", name=args.name) + "\n" + "\n".join(f"  {kurz(x)}" for x in rest))
        if not ja(t("projekt_trotzdem_weg")):
            print(t("nichts_geaendert"))
            return 0
    del k.projekte[args.name]
    speichern(k)
    _liste_senden(k)
    print(t("projekt_ist_weg", name=args.name, pfad=p.pfad))
    return 0


def cmd_konto_weg(args) -> int:
    k = laden()
    if args.name not in k.konten:
        raise Abbruch(t("konto_unbekannt", name=args.name))
    if projekte := [n for n, p in k.projekte.items() if p.konto == args.name]:
        raise Abbruch(t("konto_noch_benutzt", name=args.name, projekte=", ".join(projekte)))
    if offen := [x for x in Zustand(daten_ordner()).alle() if x.get("konto") == args.name and x["status"] not in BEENDET]:
        raise Abbruch(t("konto_noch_auftraege", name=args.name) + "\n" + "\n".join(f"  {kurz(x)}" for x in offen))
    ordner = k.konten.pop(args.name).ordner
    speichern(k)
    print(t("konto_ist_weg", name=args.name, ordner=ordner))
    return 0


# --- Aufräumen -------------------------------------------------------------------------------------------


def _ketten(auftraege: list[dict]) -> list[list[dict]]:
    """Fortsetzungen teilen sich Branch und Arbeitsordner und gehören deshalb zusammen."""
    gruppen: dict[tuple, list[dict]] = {}
    for x in auftraege:
        gruppen.setdefault((x.get("projekt"), x["branch"]) if x.get("branch") else (x["id"],), []).append(x)
    return list(gruppen.values())


def aufraeumbar(z: Zustand, tage: int = 0) -> list[list[dict]]:
    alle = [x for x in z.alle() if not x.get("geloescht")]
    gebraucht = {x.get("fortsetzung_von") for x in alle if x["status"] not in BEENDET}
    grenze = datetime.now(timezone.utc).timestamp() - tage * 86400

    def alt(x: dict) -> bool:
        return not tage or not x.get("beendet") or datetime.fromisoformat(x["beendet"]).timestamp() < grenze
    return [kette for kette in _ketten(alle) if all(x["status"] in BEENDET and x["id"] not in gebraucht and alt(x) for x in kette)]


def cmd_aufraeumen(args) -> int:
    k, z = laden(), Zustand(daten_ordner())
    if args.tage is not None and not args.tage.isdigit():
        raise Abbruch(t("tage_ungueltig"))
    ketten = aufraeumbar(z, int(args.tage or 0))
    if not ketten:
        print(t("nichts_aufzuraeumen"))
        return 0
    staende = {kette[0]["id"]: ungesichert(kette[0], projektpfad(kette[0], k)) for kette in ketten}
    sauber = [kette for kette in ketten if not staende[kette[0]["id"]]]
    offen = [kette for kette in ketten if staende[kette[0]["id"]]]

    def zeigen(titel: str, gruppe: list[list[dict]]) -> None:
        if gruppe:
            print("\n" + titel)
            for kette in gruppe:
                for x in kette:
                    print(f"  {kurz(x)} – {status_text(x['status'])}")
    zeigen(t("aufraeumen_sauber"), sauber)
    zeigen(t("aufraeumen_offen"), offen)
    print("\n" + t("aufraeumen_was"))
    weg: list[list[dict]] = []
    if sauber and ja("\n" + t("aufraeumen_frage", anzahl=sum(map(len, sauber)))):
        weg += sauber
    for kette in offen:  # Jede Kette mit nicht übernommenen Änderungen braucht ihre eigene Antwort.
        if ja("\n" + t("aufraeumen_frage_offen", auftrag=", ".join(kurz(x) for x in kette))):
            weg.append(kette)
    if not weg:
        print(t("nichts_geaendert"))
        return 0
    briefkasten = ja("\n" + t("aufraeumen_frage_briefkasten"))
    wuensche = [([x["id"] for x in kette], staende[kette[0]["id"]], briefkasten) for kette in weg]
    fehler: list[str] = []
    w = Werkbote(k, daten_ordner())
    if w.zustand.sperren():  # Werkbote läuft gerade nicht, also räumen wir selbst auf.
        try:
            w.post.einrichten()
            for ids, stand, _ in wuensche:
                if grund := w.wegraeumen(ids, stand, briefkasten):
                    fehler.append(f"{ids[0]}: {grund}")
            if briefkasten:
                try:
                    w.post.hochladen()
                except GitFehler as e:
                    print(einfach(e))
        finally:
            w.zustand.entsperren()
    else:
        for ids, stand, _ in wuensche:
            z.signal("raeumen", ids[0], json.dumps({"ids": ids, "stand": stand, "briefkasten": briefkasten}))
        schluss = time.monotonic() + 30
        while (rest := z.signale("raeumen")) and time.monotonic() < schluss:
            time.sleep(0.2)
        neu = Zustand(daten_ordner())
        fehler = [ids[0] for ids, _, _ in wuensche if ids[0] in rest or not (neu.lesen(ids[0]) or {}).get("geloescht")]
    print(t("aufgeraeumt", anzahl=sum(map(len, weg)) - sum(len(ids) for ids, _, _ in wuensche if any(f.startswith(ids[0]) for f in fehler))))
    if fehler:
        print(t("nicht_alles_aufgeraeumt") + "\n" + "\n".join(f"  {sichtbar(f)}" for f in fehler))
        return 1
    return 0


def cmd_projekt_modell(args) -> int:
    k = laden()
    p = _projekt(k, args.name)
    if args.wert is None:
        print(t("aendern_mit_werkbote_projekt_modell", name=args.name, standard=p.modell or t("standard"), standard2=t('standard')))
        return 0
    if args.wert not in STANDARDNAMEN and not MODELL.fullmatch(args.wert):
        raise Abbruch(t("so_heisst_kein_modell_beispiele"))
    p.modell = "" if args.wert in STANDARDNAMEN else args.wert
    speichern(k)
    print(t("nutzt_ab_dem_naechsten_auftrag", name=args.name, standardmodell=p.modell or t("standardmodell")))
    return 0


def _konto_name(k: Konfig, wert: str) -> str:
    if wert in STANDARDNAMEN:
        return ""
    if wert not in k.konten:
        raise Abbruch(t("das_konto_gibt_es_nicht", wert=wert))
    return wert


def cmd_projekt_konto(args) -> int:
    k = laden()
    p = _projekt(k, args.name)
    if args.wert is None:
        print(t("aendern_mit_werkbote_projekt_konto", name=args.name, standard=p.konto or t("standard")))
        return 0
    p.konto = _konto_name(k, args.wert)
    speichern(k)
    print(t("nutzt_fuer_neue_auftraege_das", name=args.name, standard=p.konto or t("standard")))
    return 0


def cmd_projekt_gleichzeitig(args) -> int:
    k = laden()
    p = _projekt(k, args.name)
    if args.wert is not None:
        if not args.wert.isdigit() or not 1 <= int(args.wert) <= 10:
            raise Abbruch(t("bitte_eine_zahl_von_bis"))
        p.gleichzeitig = int(args.wert)
        speichern(k)
        _liste_senden(k)
    print(t("gleichzeitig_insgesamt_hoechstens_gleichzeitig_in", name=args.name, gleichzeitig=p.gleichzeitig, gleichzeitig2=k.gleichzeitig, konfig_datei=konfig_datei()))
    return 0


# --- Konten ----------------------------------------------------------------------------------------------


def cmd_konto_add(args) -> int:
    k = laden()
    name = args.name
    if not NAME.fullmatch(name) or name in STANDARDNAMEN:
        raise Abbruch(t("der_name_darf_nur_kleinbuchstaben_2", standard=t("standard")))
    if name in k.konten:
        raise Abbruch(t("das_konto_gibt_es_schon", name=name, ordner=k.konten[name].ordner))
    vergeben = {Path(c.ordner).resolve() for c in k.konten.values()} | {(Path.home() / ".claude").resolve()}
    if args.ordner:
        ordner = Path(args.ordner).expanduser().resolve()
        if not ordner.is_dir():
            raise Abbruch(t("den_ordner_gibt_es_nicht", ordner=ordner))
        if ordner in vergeben:
            raise Abbruch(t("dieser_ordner_gehoert_schon_zu"))
    else:
        ordner = daten_ordner() / "konten" / name
        for da in sorted(p for p in Path.home().glob(".claude-*") if (p / ".credentials.json").exists() and p.resolve() not in vergeben):
            if ja(t("in_gibt_es_schon_ein", da=da, name=name)):
                ordner = da.resolve()
                break
    ordner.mkdir(parents=True, exist_ok=True, mode=0o700)
    programm = claude.ClaudeCode(k)
    if programm.angemeldet(str(ordner)):
        print(t("dieses_konto_ist_schon_angemeldet"))
    else:
        print(t("jetzt_startet_die_normale_anmeldung") + "\n")
        if not programm.anmelden(str(ordner)):
            raise Abbruch(t("die_anmeldung_wurde_nicht_abgeschlossen", name=name))
    k.konten[name] = Konto(str(ordner))
    speichern(k)
    print(t("konto_ist_eingerichtet_einem_projekt", name=name))
    return 0


def cmd_konto_liste(_args) -> int:
    k = laden()
    programm = claude.ClaudeCode(k)
    for name, ordner in [(STANDARD, None), *((n, c.ordner) for n, c in k.konten.items())]:
        projekte = [n for n, p in k.projekte.items() if (p.konto or STANDARD) == name]
        lage = t("angemeldet") if programm.angemeldet(ordner) else t("nicht_angemeldet")
        liste = ", ".join(projekte) or t("keine_2")
        print(t("ordner_projekte", name=t('standard') if ordner is None else name, lage=lage, claude=ordner or '~/.claude', liste=liste))
    return 0


# --- Aufträge auswählen ----------------------------------------------------------------------------------


def kurz(z: dict) -> str:
    return f"[{z['nr']}] {z.get('projekt', '?')}: {sichtbar(z.get('titel') or z['id'])}"


def finde(z: Zustand, angabe: str) -> dict:
    treffer = {x["id"]: x for x in z.alle() if angabe in (str(x["nr"]), x["id"])}
    if not treffer:
        raise Abbruch(t("den_auftrag_gibt_es_hier", angabe=angabe))
    if all(x.get("geloescht") for x in treffer.values()):
        raise Abbruch(t("auftrag_aufgeraeumt", angabe=angabe))
    return auswahl(list(treffer.values()), t("das_passt_auf_mehrere_auftraege"))


def auswahl(passend: list[dict], text: str) -> dict:
    """Nimmt den einzigen Treffer oder fragt. Rät nie."""
    if len(passend) == 1:
        return passend[0]
    print(text)
    for x in passend:
        print(f"  {kurz(x)}")
    if not sys.stdin.isatty():
        raise Abbruch(t("bitte_die_nummer_mit_angeben"))
    antwort = frage(t("welche_nummer_enter_bricht_ab"))
    for x in passend:
        if antwort in (str(x["nr"]), x["id"]):
            return x
    raise Abbruch(t("nichts_geaendert"))


def waehle(z: Zustand, angabe: str | None, passend: list[dict], was: str) -> dict:
    if angabe:
        return finde(z, angabe)
    if not passend:
        raise Abbruch(t("gerade_gibt_es_keinen_auftrag", was=was))
    return auswahl(passend, t("mehrere_auftraege", was=was))


def wartende(z: Zustand) -> list[dict]:
    """Aufträge, bei denen eine Antwort hilft."""
    return [x for x in z.alle() if (x["status"] == WARTET and not x.get("gesperrt") and z.freigabe(x["id"]).get("hash") != x["auftrag_hash"])
            or (x["status"] == KONTINGENT and not x.get("kontingent_bis") and not z.hat_signal("weiter", x["id"]))]


def uebernehmbar(z: Zustand, k: Konfig) -> list[dict]:
    """Je Branch der letzte Auftrag, wenn er fertig ist und seine Änderungen im Projekt noch fehlen."""
    letzte: dict[tuple, dict] = {}
    for x in z.alle():
        if x.get("branch") and not x.get("geloescht"):
            letzte[(x["projekt"], x["branch"])] = x
    passend = []
    for (projekt, branch), x in letzte.items():
        if x["status"] != FERTIG or projekt not in k.projekte or (z.daten / "ausgeblendet" / x["id"]).exists():
            continue
        try:
            p = git("diff", "--quiet", f"HEAD...refs/heads/{branch}", ordner=Path(k.projekte[projekt].pfad), pruefen=False)
        except GitFehler:
            continue
        if p.returncode == 1:
            passend.append(x)
    return passend


# --- Übersicht -------------------------------------------------------------------------------------------


def _seit(iso: str) -> str:
    minuten = int((datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() // 60)
    return t("gerade_eben") if minuten < 1 else t("seit_min", minuten=minuten) if minuten < 120 else t("seit_stunden", minuten=minuten // 60)


def uebersicht(z: Zustand, k: Konfig, nehmbar: list[dict]) -> None:
    laeuft = z.laeuft()
    lage = t("ist_angehalten") if z.pausiert else t("laeuft") if laeuft else t("laeuft_nicht")
    print(f"\nWerkbote {lage}" + (" " + t("als_dienst") if laeuft and dienst.laeuft() else ""))
    alle = [x for x in z.alle() if not x.get("geloescht")]

    def block(titel: str, zeilen: list[str]) -> None:
        if zeilen:
            print(f"\n{titel}\n" + "\n".join(f"  {t}" for t in zeilen))

    block(t("laeuft_gerade"), [f"{kurz(x)} ({_seit(x['begonnen'])})" for x in alle if x["status"] == LAEUFT])
    block(t("wartet_auf_dich_2"), [f"{kurz(x)}\n      {sichtbar(x.get('grund', ''))}" for x in alle if x["status"] == WARTET])
    block(t("wartet_auf_kontingent"), [f"{kurz(x)} – " + (t("weiter_ab", kontingent_bis=ortszeit(x['kontingent_bis'])) if x.get("kontingent_bis") else t("weiter_mit_werkbote_ja", nr=x['nr']))
                                    for x in alle if x["status"] == KONTINGENT])
    block(t("in_der_warteschlange"), [kurz(x) for x in alle if x["status"] == SCHLANGE])
    block(t("fertig_aenderungen_noch_nicht_uebernommen"), [kurz(x) for x in nehmbar])
    nummern = {x["nr"] for x in nehmbar}
    rest = sorted((x for x in alle if x["status"] in BEENDET and x["nr"] not in nummern), key=lambda x: x.get("beendet") or "")[-5:]
    block(t("zuletzt_beendet"), [f"{kurz(x)} – {status_text(x['status'])}" for x in reversed(rest)])
    if not alle:
        print("\n" + t("noch_keine_auftraege") + ("" if k.projekte else " " + t("gib_zuerst_ein_projekt_frei")))


def cmd_uebersicht(_args=None) -> int:
    if not konfig_datei().exists():
        if not sys.stdin.isatty():
            raise Abbruch(t("werkbote_ist_noch_nicht_eingerichtet_2"))
        cmd_init(None)
    while True:
        k, z = laden(), Zustand(daten_ordner())
        nehmbar = uebernehmbar(z, k)
        uebersicht(z, k, nehmbar)
        alle, laeuft = [x for x in z.alle() if not x.get("geloescht")], z.laeuft()
        menue: list[tuple[str, list[str] | None]] = []
        if wartende(z):
            menue += [(t("auftrag_ansehen_und_freigeben"), ["ja"]), (t("auftrag_ablehnen"), ["nein"])]
        if nehmbar:
            menue.append((t("aenderungen_uebernehmen"), ["nimm"]))
        if z.pausiert:
            menue.append((t("wieder_auftraege_annehmen"), ["weiter"]))
        if not laeuft:
            menue += [(t("werkbote_jetzt_in_diesem_fenster"), ["start"]), (t("werkbote_dauerhaft_als_dienst_einschalten"), ["dienst", "an"])]
        else:
            menue.append((t("live_zusehen"), ["start"]))
        if any(x["status"] in (LAEUFT, SCHLANGE, KONTINGENT) for x in alle):
            menue.append((t("einen_auftrag_stoppen"), ["stopp", "?"]))
        if laeuft and not z.pausiert:
            menue.append((t("alles_anhalten"), ["stopp"]))
        if any(x["status"] in BEENDET for x in alle):
            menue.append((t("bericht_lesen"), ["zeig"]))
        if sum(map(len, aufraeumbar(z))) >= 10:
            menue.append((t("aufraeumen"), ["aufraeumen"]))
        if not k.projekte:
            im_heim = Path.cwd() == Path.home().resolve()
            menue.insert(0, (t("projektordner_freigeben") if im_heim else t("diesen_ordner_als_projekt_freigeben"), ["projekt", "add", *(["?"] if im_heim else [])]))
        if not sys.stdin.isatty():
            print("\n" + t("alle_befehle_werkbote_hilfe"))
            return 0
        print()
        for n, (text, _) in enumerate(menue, 1):
            print(f"  {n}  {text}")
        antwort = frage("\n" + t("ziffer_eingeben_enter_beendet"))
        if not antwort or antwort.lower() == "x":
            return 0
        if not antwort.isdigit() or not 1 <= int(antwort) <= len(menue):
            print(t("diese_ziffer_gibt_es_nicht"))
            continue
        haupt(menue[int(antwort) - 1][1])
        if frage("\n" + t("enter_uebersicht")).lower() == "x":
            return 0


# --- Betrieb ---------------------------------------------------------------------------------------------


def zeige_auftrag(a: Auftrag, roh: bytes, k: Konfig, z: dict) -> None:
    p = k.projekte[a.projekt]
    print("\n" + t("auftrag_projekt_profil_titel_id", wert='=' * 70, nr=z['nr'], projekt=a.projekt, pfad=p.pfad, profil=a.profil, titel=a.titel, id=a.id))
    if a.fortsetzung_von:
        print(t("setzt_fort", fortsetzung_von=a.fortsetzung_von))
    if z.get("grund"):
        print(t("freigabe_noetig", grund=z['grund']))
    try:
        if ungespeichert(Path(p.pfad)):
            print(t("hinweis_im_projektordner_gibt_es"))
    except GitFehler as e:
        print(t("hinweis_gross"), e)
    print(f"{'-' * 70}\n{sichtbar(roh.decode('utf-8'))}\n{'=' * 70}")


LIVE = "live.log"
LIVE_MAX = 5_000_000


def _mitlesen(z: Zustand) -> int:
    """Zeigt die Ausgabe des schon laufenden Werkbote, egal ob Dienst oder anderes Fenster."""
    print(t("werkbote_laeuft_schon_ausgabe") + "\n", flush=True)
    pfad = z.daten / LIVE
    try:
        f = open(pfad, encoding="utf-8", errors="replace")
        print("".join(f.readlines()[-40:]), end="", flush=True)
        while z.laeuft():
            if text := f.read():
                print(text, end="", flush=True)
            elif pfad.stat().st_size < f.tell():
                f.seek(0)
            time.sleep(0.5)
        print("\n" + t("werkbote_wurde_beendet"))
    except FileNotFoundError:
        print(t("es_gibt_noch_keine_ausgabe"))
    except KeyboardInterrupt:
        print()
    return 0


def _starten(args, dauernd: bool) -> int:
    k = laden()
    daten = daten_ordner()
    live = open(os.open(daten / LIVE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") if daten.is_dir() else None

    def ausgabe(text: str) -> None:
        try:
            print(text, flush=True)
        except OSError:
            pass  # Fenster geschlossen, das Signal dazu beendet uns gleich
        if live:
            try:
                if live.tell() > LIVE_MAX:
                    live.truncate(0)
                live.write(text + "\n")
                live.flush()
            except OSError:
                pass  # z. B. volle Festplatte. Die Anzeige ist nicht wichtig genug, um deshalb aufzuhören.

    w = Werkbote(k, daten, ausgabe, neu_laden=laden)
    if not w.zustand.sperren():
        if dauernd and not args.dienst:
            return _mitlesen(w.zustand)
        raise Abbruch(t("werkbote_laeuft_schon_zusehen_mit"))
    if live:
        live.truncate(0)
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, lambda *_: w.stopp.set())
    try:
        nicht_oeffentlich(k.url)
        w.post.einrichten()
        w.nach_absturz()
        if dauernd:
            ausgabe(t("werkbote_wartet_auf_auftraege", gleichzeitig=k.gleichzeitig))
            w.schleife()
        else:
            if w.zustand.pausiert:
                ausgabe(t("werkbote_ist_angehalten_weiter_mit"))
            w.runde()
        ausgabe(t("werkbote_beendet"))
    finally:
        w.zustand.entsperren()
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.default_int_handler if s == signal.SIGINT else signal.SIG_DFL)
    return 0


def cmd_start(args) -> int:
    return _starten(args, True)


def cmd_einmal(args) -> int:
    return _starten(args, False)


def _wann(z: Zustand) -> str:
    return "" if z.laeuft() else " " + t("werkbote_laeuft_gerade_nicht_starten")


def cmd_stopp(args) -> int:
    z = Zustand(daten_ordner())
    if not args.nr:
        z.daten.mkdir(parents=True, exist_ok=True, mode=0o700)
        z.pausendatei.touch()
        print(t("alles_angehalten_laufende_auftraege_werden"))
        return 0
    passend = [x for x in z.alle() if x["status"] not in BEENDET]
    x = waehle(z, None if args.nr == "?" else args.nr, passend, t("der_sich_stoppen_laesst"))
    if x["status"] in BEENDET:
        raise Abbruch(t("auftrag_schon_beendet", nr=x["nr"], status=status_text(x["status"])))
    z.signal("stopp", x["id"])
    print(t("auftrag_wird_gestoppt_die_anderen", nr=x['nr'], wann=_wann(z)))
    return 0


def cmd_weiter(_args) -> int:
    z = Zustand(daten_ordner())
    z.pausendatei.unlink(missing_ok=True)
    print(t("werkbote_nimmt_wieder_auftraege_an", wann=_wann(z)))
    return 0


def cmd_dienst(args) -> int:
    if args.schalter in AN:
        laden()
        if not dienst.laeuft() and Zustand(daten_ordner()).laeuft():
            raise Abbruch(t("werkbote_laeuft_gerade_in_einem"))
    if fehler := dienst.an() if args.schalter in AN else dienst.aus():
        raise Abbruch(t("der_dienst_liess_sich_nicht", fehler=fehler))
    print(t("der_dienst_laeuft_und_startet") if args.schalter in AN
          else t("der_dienst_ist_aus"))
    return 0


def cmd_status(_args) -> int:
    laden()
    z = Zustand(daten_ordner())
    print("Werkbote " + (t("laeuft") if z.laeuft() else t("laeuft_nicht")) + (" | " + t("angehalten") if z.pausiert else ""))
    alle = [x for x in z.alle() if not x.get("geloescht")][-30:]
    for x in alle:
        print(f"{x['nr']:>4}  {status_text(x['status']):24} {x['id']}  {sichtbar(x.get('titel', ''))}")
        if x.get("grund"):
            print(f"{'':28} {sichtbar(x['grund'])[:300]}")
    if not alle:
        print(t("noch_keine_auftraege"))
    return 0


def cmd_zeig(args) -> int:
    z = Zustand(daten_ordner())
    x = waehle(z, args.nr, [x for x in z.alle() if x["status"] in BEENDET and not x.get("geloescht")][-10:], t("der_einen_bericht_hat"))
    bericht = daten_ordner() / "berichte" / f"{x['id']}.md"
    if bericht.exists():
        print(sichtbar(bericht.read_text(encoding="utf-8")))
    else:
        print(sichtbar(json.dumps(x, ensure_ascii=False, indent=2)))
    return 0


def _wartender(args, was: str) -> tuple[Konfig, Zustand, dict]:
    k, z = laden(), Zustand(daten_ordner())
    x = waehle(z, args.nr, wartende(z), was)
    if x["status"] not in (WARTET, KONTINGENT):
        raise Abbruch(t("auftrag_wartet_nicht", nr=x["nr"], status=status_text(x["status"])))
    return k, z, x


def cmd_ja(args) -> int:
    k, z, x = _wartender(args, t("der_auf_dich_wartet"))
    if x["status"] == KONTINGENT:
        # Alle Aufträge desselben Kontos warten auf dasselbe Kontingent.
        for y in z.alle():
            if y["status"] == KONTINGENT and y.get("konto") == x.get("konto") and (y["id"] == x["id"] or not y.get("kontingent_bis")):
                z.signal("weiter", y["id"])
        print(t("auftrag_macht_weiter_mit_demselben", nr=x['nr'], wann=_wann(z)))
        return 0
    if x.get("gesperrt"):
        raise Abbruch(t("eine_freigabe_hilft_hier_nicht", grund=x['grund']))
    roh = z.inhalt(x["id"])
    if roh is None:
        raise Abbruch(t("der_auftragstext_ist_noch_nicht"))
    if x["projekt"] not in k.projekte:
        raise Abbruch(t("das_projekt_ist_nicht_mehr"))
    zeige_auftrag(lesen(roh, x["id"]), roh, k, x)
    if not ja(t("diesen_auftrag_ausfuehren")):
        print(t("nichts_entschieden_ablehnen_mit_werkbote", nr=x['nr']))
        return 0
    z.entscheiden(x["id"], x["auftrag_hash"], True)
    print(t("auftrag_ist_freigegeben", nr=x['nr'], wann=_wann(z)))
    return 0


def cmd_nein(args) -> int:
    _, z, x = _wartender(args, t("der_auf_dich_wartet"))
    if x["status"] == KONTINGENT:
        z.signal("stopp", x["id"])
    else:
        z.entscheiden(x["id"], x["auftrag_hash"], False)
    print(t("auftrag_wird_nicht_ausgefuehrt", nr=x['nr'], wann=_wann(z)))
    return 0


AN, AUS = ("an", "on"), ("aus", "off")
HEIKEL = re.compile(r"(^|/)(\.claude|\.github|\.vscode|\.idea|\.husky|\.githooks)/|(^|/)(\.mcp\.json|\.envrc|\.gitmodules|\.gitattributes)$")


def konflikte(wurzel: Path, stand: str) -> list[str]:
    """Führt im Speicher zusammen, ohne das Projekt anzufassen, und nennt die Dateien, die nicht zusammenpassen."""
    p = git("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", "HEAD", stand, ordner=wurzel, pruefen=False)
    return [d for d in p.stdout.decode(errors="replace").split("\0")[1:] if d] if p.returncode == 1 else []


def _arbeitsordner_sperren(z: Zustand, x: dict):
    if any(y["status"] in (LAEUFT, KONTINGENT) and y.get("branch") == x["branch"] and y["projekt"] == x["projekt"] for y in z.alle()):
        raise Abbruch(t("auf_diesem_branch_arbeitet_gerade"))
    sperre = z.ordner_sperren(x["branch"], x["projekt"])
    if not sperre:
        raise Abbruch(t("der_arbeitsordner_wird_gerade_benutzt"))
    return sperre


def cmd_nimm(args) -> int:
    k, z = laden(), Zustand(daten_ordner())
    x = waehle(z, args.nr, uebernehmbar(z, k), t("der_neue_aenderungen_hat"))
    if x["status"] not in BEENDET or not x.get("branch"):
        raise Abbruch(t("auftrag_nichts_zu_uebernehmen", nr=x["nr"], status=status_text(x["status"])))
    if x["projekt"] not in k.projekte:
        raise Abbruch(t("das_projekt_ist_nicht_mehr_2"))
    with _arbeitsordner_sperren(z, x):
        return _nimm(k, z, x)


def _nimm(k: Konfig, z: Zustand, x: dict) -> int:
    wurzel = Path(k.projekte[x["projekt"]].pfad)
    stand = git_text("rev-parse", "--verify", f"refs/heads/{x['branch']}", ordner=wurzel)
    ziel = git("symbolic-ref", "--short", "-q", "HEAD", ordner=wurzel, pruefen=False).stdout.decode().strip()
    if not ziel:
        raise Abbruch(t("im_projekt_ist_kein_branch"))
    diff = ["diff", "--no-ext-diff", "--no-textconv", f"HEAD...{stand}"]
    dateien = git_text(*diff, "--name-only", "-z", ordner=wurzel).strip("\0").split("\0")
    if dateien == [""]:
        print(t("keine_aenderungen_die_nicht_schon"))
        return 0
    if fehler := konflikte(wurzel, stand):
        raise Abbruch(t("die_aenderungen_von_auftrag_passen", nr=x['nr']) + "\n" + "".join(f"  {sichtbar(d)}\n" for d in fehler)
                      + t("tipp_bitte_claude_im_web", nr=x['nr']))
    print(sichtbar(git_text(*diff, ordner=wurzel)))
    unfertig = "" if x["status"] == FERTIG else t("nimm_unfertig", nr=x["nr"], status=status_text(x["status"]).upper())
    print("\n" + sichtbar(git_text(*diff, "--stat", ordner=wurzel)))
    if heikel := [d for d in dateien if HEIKEL.search(d)]:
        print("\n" + t("achtung_diese_dateien_koennen_spaeter") + "  " + "\n  ".join(map(sichtbar, heikel)))
    if unfertig:
        print("\n" + unfertig)
    antwort = frage("\n" + t("auftrag_in_uebernehmen", nr=x['nr'], ziel=ziel, ja=t('ja'), nein=t('nein'), ausblenden=t('ausblenden')), t("nein")).lower()
    if antwort in ("ausblenden", "hide"):
        marke = z.daten / "ausgeblendet" / x["id"]
        marke.parent.mkdir(exist_ok=True)
        marke.touch()
        print(t("wird_nicht_mehr_angeboten_uebernehmen", nr=x['nr']))
        return 0
    if not ist_ja(antwort):
        print(t("nichts_geaendert"))
        return 0
    p = git("merge", "--no-ff", "-m", f"Werkbote: {x['titel']}", stand, ordner=wurzel, pruefen=False)
    if p.returncode:
        meldung = (p.stdout + p.stderr).decode(errors="replace")
        if git("rev-parse", "-q", "--verify", "MERGE_HEAD", ordner=wurzel, pruefen=False).returncode == 0:
            git("merge", "--abort", ordner=wurzel, pruefen=False)
        im_weg = [t.strip() for t in meldung.splitlines() if t.startswith("\t")]
        if im_weg:
            raise Abbruch(t("du_hast_in_denselben_dateien") + "\n"
                          + "".join(f"  {sichtbar(d)}\n" for d in im_weg) + t("speichere_sie_zuerst_mit_einem", nr=x['nr']))
        raise Abbruch(t("das_uebernehmen_ging_nicht_dein") + "\n" + einfach(GitFehler(meldung.strip())))
    print(t("uebernommen"))
    if Path(x["ordner"]).exists():
        p = git("worktree", "remove", x["ordner"], ordner=wurzel, pruefen=False)  # ohne --force: löscht nichts Ungesichertes
        if p.returncode:
            print(t("der_arbeitsordner_bleibt_liegen", ordner=x['ordner']))
    return 0


def cmd_rein(args) -> int:
    k, z = laden(), Zustand(daten_ordner())
    x = waehle(z, args.nr, [x for x in z.alle() if x["status"] in BEENDET and x.get("session_id") and x.get("branch")][-10:],
               t("der_sich_als_sitzung_oeffnen"))
    if x["status"] not in BEENDET:
        raise Abbruch(t("auftrag_noch_nicht_beendet", nr=x["nr"], status=status_text(x["status"])))
    if not x.get("session_id") or not x.get("branch"):
        raise Abbruch(t("zu_auftrag_gibt_es_keine", nr=x['nr']))
    if x["projekt"] not in k.projekte:
        raise Abbruch(t("das_projekt_ist_nicht_mehr_2"))
    konto = x.get("konto", "")
    if konto and konto not in k.konten:
        raise Abbruch(t("das_konto_dieses_auftrags_ist", konto=konto))
    with _arbeitsordner_sperren(z, x):
        p = k.projekte[x["projekt"]]
        ordner = Arbeitsordner(Path(p.pfad), Path(x["ordner"]), x["branch"])
        ordner.vorbereiten(neu=False)
        print("\n" + t("du_oeffnest_auftrag_als_normale", nr=x['nr'], ordner=x['ordner'], standard=konto or t("standard")) + "\n")
        if not ja(t("sitzung_oeffnen")):
            return 0
        claude.ClaudeCode(k).sitzung_oeffnen(ordner.pfad, x["session_id"], k.konten[konto].ordner if konto else None, p.modell, p.umgebung)
        ordner.vorbereiten(neu=False)
        if ordner.offen():
            if ja(t("es_gibt_neue_aenderungen_fuer")):
                ordner.committen(f"Werkbote: {x['titel']} ({t('von_hand')})\n\nid: {x['id']}\n")
                print(t("gesichert_uebernehmen_mit_werkbote_nimm", nr=x['nr']))
            else:
                print(t("die_aenderungen_liegen_weiter_in", ordner=x['ordner']))
    return 0


def cmd_sprache(args) -> int:
    moeglich = ["auto", *verfuegbar()]
    if args.wert is None:
        eingestellt = _sprache_eingestellt()
        print(t("sprache_eingestellt_aendern_mit_werkbote", aktiv=aktiv(), eingestellt=eingestellt, moeglich='|'.join(moeglich)))
        return 0
    if args.wert not in moeglich:
        raise Abbruch(t("die_sprache_gibt_es_nicht_2", wert=args.wert, moeglich=', '.join(moeglich)))
    k = laden()
    k.sprache = args.wert
    setzen(k.sprache)
    speichern(k)
    print(t("sprache", aktiv=aktiv()))
    return 0


def _sprache_eingestellt() -> str:
    """Muss auch ohne oder mit fehlerhafter Einstellungsdatei gehen, damit Fehlermeldungen lesbar sind."""
    try:
        return str(tomllib.loads(konfig_datei().read_text(encoding="utf-8")).get("sprache", "auto"))
    except (OSError, ValueError):
        return "auto"


def cmd_hilfe(args) -> int:
    print(t("hilfe") + ("\n\n" + t("hilfe_alles") if args.was in ("alles", "all") else ""))
    return 0


def cmd_doctor(_args) -> int:
    gut = True

    def zeile(ok: bool | None, text: str) -> None:
        nonlocal gut
        gut = gut and ok is not False
        print(f"{'✓' if ok else '!' if ok is None else '✗'} {text}")

    def lauf(*befehl: str) -> tuple[int, str]:
        try:
            p = subprocess.run(befehl, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
            return p.returncode, p.stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, str(e)

    zeile(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}")
    code, text = lauf("git", "--version")
    zeile(code == 0, text or t("git_fehlt"))
    try:
        k = laden()
        zeile(True, t("einstellungen", konfig_datei=konfig_datei()))
    except KonfigFehler as e:
        zeile(False, str(e))
        return 1
    code, text = lauf(k.claude, "--version")
    version = tuple(map(int, teile.groups())) if (teile := re.match(r"(\d+)\.(\d+)\.(\d+)", text)) else (0, 0, 0)
    zeile(code == 0 and version >= (2, 1, 259), t("claude_code_noetig_oder_neuer", text=text))
    code, text = lauf(k.claude, "auth", "status")
    zeile(code == 0, t("claude_code_ist_angemeldet") if code == 0 else t("claude_code_ist_nicht_angemeldet"))
    mit_key = [n for n, p in k.projekte.items() if "ANTHROPIC_API_KEY" in p.umgebung]
    zeile(None if mit_key else True, t("api_key_freigegeben", projekte=", ".join(mit_key)) if mit_key else t("kein_api_key_gesetzt_es"))
    fehlt = claude.sandbox_fehler()
    zeile(not fehlt, t("sandbox_profile_mit_befehlen_sind", fehlt=fehlt) if fehlt else t("sandbox_startet"))
    art = sichtbarkeit(k.url)
    zeile({"privat": True, "oeffentlich": False}.get(art), {"privat": t("briefkasten_ist_privat"), "oeffentlich": t("briefkasten_ist_oeffentlich")}
          .get(art, t("ob_der_briefkasten_privat_ist")))
    try:
        post = Post(k, daten_ordner())
        post.einrichten()
        post.holen()
        stand = git_text("rev-parse", "--verify", post._main, ordner=post.repo)
        git("push", "-q", "--dry-run", "origin", f"{stand}:refs/heads/{k.branch}", ordner=post.repo)
        zeile(True, t("briefkasten_ist_lesbar_und_der"))
    except GitFehler as e:
        zeile(False, t("briefkasten", fehler=e))
    programm = claude.ClaudeCode(k)
    for name, konto in k.konten.items():
        ok = programm.angemeldet(konto.ordner)
        zeile(ok, t("konto_ist_angemeldet", name=name) if ok else t("konto_ist_nicht_angemeldet_anmelden", name=name, ordner=konto.ordner))
    for name, p in k.projekte.items():
        try:
            Arbeitsordner.haupt_git(Path(p.pfad))
            zeile(True, t("projekt", name=name, betrieb=p.betrieb))
        except (GitFehler, OSError) as e:
            zeile(False, t("projekt_2", name=name, fehler=e))
    if not k.projekte:
        zeile(None, t("noch_kein_projekt_freigegeben_werkbote"))
    print("\n" + t("alles_in_ordnung") if gut else "\n" + t("bitte_die_punkte_mit_beheben"))
    return 0 if gut else 1


class Leser(argparse.ArgumentParser):
    def error(self, message: str):
        print("\n" + t("das_habe_ich_nicht_verstanden", argv=' '.join(sys.argv[1:])), file=sys.stderr)
        raise SystemExit(2)


def parser() -> argparse.ArgumentParser:
    p = Leser(prog="werkbote", add_help=False)
    p.add_argument("--version", action="version", version=f"werkbote {__version__}")
    p.add_argument("-h", "--help", action="store_true", dest="kurzhilfe")
    p.set_defaults(funktion=cmd_uebersicht)
    s = p.add_subparsers(dest="befehl")

    def neu(name: str, funktion, *zweitnamen: str, wohin=s) -> argparse.ArgumentParser:
        u = wohin.add_parser(name, aliases=zweitnamen, add_help=False)
        u.add_argument("-h", "--help", action="store_true", dest="kurzhilfe")
        u.set_defaults(funktion=funktion)
        return u

    for name, funktion, zweit in (("ja", cmd_ja, ["yes", "freigeben"]), ("nein", cmd_nein, ["no"]), ("nimm", cmd_nimm, ["take", "uebernehmen"]),
                                  ("stopp", cmd_stopp, ["stop", "pause"]), ("rein", cmd_rein, ["open"]), ("zeig", cmd_zeig, ["show"])):
        neu(name, funktion, *zweit).add_argument("nr", nargs="?")
    neu("weiter", cmd_weiter, "resume")
    neu("hilfe", cmd_hilfe, "help").add_argument("was", nargs="?")
    neu("sprache", cmd_sprache, "language").add_argument("wert", nargs="?")
    neu("init", cmd_init)
    neu("start", cmd_start).add_argument("--dienst", action="store_true")
    neu("einmal", cmd_einmal, "once")
    neu("dienst", cmd_dienst, "service").add_argument("schalter", choices=[*AN, *AUS])
    neu("status", cmd_status)
    neu("doctor", cmd_doctor)
    neu("aufraeumen", cmd_aufraeumen, "aufräumen", "cleanup").add_argument("tage", nargs="?")
    projekt = s.add_parser("projekt", aliases=["project"], add_help=False).add_subparsers(dest="unterbefehl", required=True)
    neu("add", cmd_projekt_add, wohin=projekt).add_argument("pfad", nargs="?", default=".")
    neu("liste", cmd_projekt_liste, "list", wohin=projekt)
    for name, funktion, zweit in (("modell", cmd_projekt_modell, "model"), ("konto", cmd_projekt_konto, "account"),
                                  ("gleichzeitig", cmd_projekt_gleichzeitig, "parallel"), ("lesbar", cmd_projekt_lesbar, "readable")):
        u = neu(name, funktion, zweit, wohin=projekt)
        u.add_argument("name")
        u.add_argument("wert", nargs="?")
    neu("weg", cmd_projekt_weg, "remove", wohin=projekt).add_argument("name")
    konto = s.add_parser("konto", aliases=["account"], add_help=False).add_subparsers(dest="unterbefehl", required=True)
    u = neu("add", cmd_konto_add, wohin=konto)
    u.add_argument("name")
    u.add_argument("--ordner", "--folder")
    neu("liste", cmd_konto_liste, "list", wohin=konto)
    neu("weg", cmd_konto_weg, "remove", wohin=konto).add_argument("name")
    return p


def haupt(argv: list[str] | None = None) -> int:
    setzen(_sprache_eingestellt())
    try:
        args = parser().parse_args(argv)
        if args.kurzhilfe:
            print(t("hilfe") + ("\n\n" + t("hilfe_alles") if args.befehl else ""))
            return 0
        return args.funktion(args)
    except (Abbruch, AuftragFehler, KonfigFehler, GitFehler, OSError) as e:
        print(f"\n{sichtbar(einfach(e))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n" + t("abgebrochen"), file=sys.stderr)
        return 130
