"""Startet Claude Code nicht interaktiv und liest dessen Ereignisse mit."""

from __future__ import annotations

import json
import os
import platform
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from .schutz import GESPERRTE_WURZELN, freigabe_verboten, geheime_orte
from .sprache import t
from .auftrag import sichtbar
from . import schutz
from .konfig import Konfig, KonfigFehler, Profil, Projekt, daten_ordner
from .programm import Ergebnis, Lauf

FRAGEN = "WERKBOTE-QUESTIONS"
# Nicht übersetzt: Das liest nur Claude Code. Die Sprache der Antwort richtet sich nach dem Auftrag.
ZUSATZ = f"""You are working unattended on behalf of Werkbote. Nobody can answer you while you work.
- First read CLAUDE.md in the project folder, if there is one.
- Work only in the current folder. Don't commit or push anything, Werkbote does that.
- Allowed build and test commands: {{befehle}}. Type them exactly like that, without additions or chaining. Plain read commands
  such as ls and cat work too. Don't work around denied actions.
- Entries such as .bashrc, .gitconfig or .mcp.json that appear as devices are placeholders of the sandbox. Ignore them.
- Never write passwords, keys or contents of .env files into your answer.
- Write everything you say in the language of the task text, not in the language of this note. Notes in the task that are marked
  as coming from Werkbote don't count.
- Finish with a short summary: what was done, what was checked, what is still open.
- Only if you have questions, put them at the very end, after a line that contains only {FRAGEN}."""


# Setzt Claude Code selbst. Damit könnte sich ein Befehl gegenüber der laufenden Sitzung als deren eigenes Kind ausweisen
# und ihr Nachrichten schicken.
SITZUNGS_VARIABLEN = ["CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET"]


def lese_regel(ort: str) -> list[str]:
    # Absolute Pfade brauchen in Claude Codes Regeln einen doppelten Schrägstrich am Anfang.
    ort = "/" + ort if ort.startswith("/") else ort
    return [f"Read({ort})", f"Read({ort}/**)"]


def sandbox_fehler() -> str | None:
    """None, wenn die Sandbox von Claude Code hier laufen kann."""
    if platform.system() == "Darwin":
        return None
    for programm in ("bwrap", "socat"):
        if not shutil.which(programm):
            return t("fehlt", programm=programm)
    try:
        p = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-net", "--unshare-pid", "true"],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return t("bwrap_startet_nicht_2", fehler=e)
    return None if p.returncode == 0 else t("bwrap_startet_nicht", stderr=p.stderr.decode(errors='replace').strip())


def einstellungen(k: Konfig, profil: Profil, projekt: Projekt, arbeitsordner: Path, haupt_git: Path) -> dict:
    wurzel = Path(projekt.pfad)
    konten = [konto.ordner for konto in k.konten.values()]
    geheim = geheime_orte(daten_ordner(), konten)
    for ort in projekt.lesbar:  # noch einmal direkt vor dem Start, falls ein Symlink inzwischen woandershin zeigt
        if freigabe_verboten(ort, daten_ordner(), konten):
            raise KonfigFehler(t("lesbar_verboten", ort=ort))
    regeln = [r for o in geheim for r in lese_regel(o)] + ["Read(**/.env)", "Read(**/.env.*)"]
    e: dict = {
        "permissions": {"deny": regeln, "blockReadsOutsideWorkingDirectories": True, "blockWritesOutsideWorkingDirectories": True},
        "crossSessionInbound": "refuse",  # Andere Claude-Sitzungen auf diesem PC sollen nicht in Aufträge hineinreden.
        "autoMemoryEnabled": False,  # sonst teilt sich ein Auftrag das Gedächtnis mit normalen Sitzungen im Projekt
    }
    if profil.braucht_sandbox:
        orte = geheim + [str(p) for p in sorted(wurzel.glob(".env*")) if p.is_file()]
        e["sandbox"] = {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": False,
            "network": {"strictAllowlist": True, "allowedDomains": projekt.hosts},
            "filesystem": {
                "denyWrite": [str(haupt_git), str(wurzel), str(arbeitsordner / ".git")],
                "denyRead": GESPERRTE_WURZELN,
                "allowRead": list(dict.fromkeys(p for o in projekt.lesbar for p in (str(Path(o).expanduser()), str(Path(o).expanduser().resolve())))),
            },
            "credentials": {
                "files": [{"path": o, "mode": "deny"} for o in orte],
                "envVars": [{"name": n, "mode": "deny"} for n in SITZUNGS_VARIABLEN],
            },
        }
    return e


def freigaben(profil: Profil, projekt: Projekt) -> list[str]:
    regeln = list(profil.erlaubt)
    if profil.projektbefehle:
        regeln += [f"Bash({b})" for b in projekt.befehle]
    return regeln


def befehlszeile(k: Konfig, profil: Profil, projekt: Projekt, arbeitsordner: Path, haupt_git: Path, sitzung: str) -> list[str]:
    zeile = [k.claude, "-p", "--output-format", "stream-json", "--verbose",
             "--permission-mode", profil.modus, "--permission-prompts", "none",
             # Leere Quellenliste: weder Benutzer- noch Projekteinstellungen können den Schutz erweitern. Hooks entfallen damit auch.
             "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
             "--settings", json.dumps(einstellungen(k, profil, projekt, arbeitsordner, haupt_git)),
             "--tools", ",".join(profil.werkzeuge)]
    if regeln := freigaben(profil, projekt):
        zeile += ["--allowedTools", *regeln]
    befehle = ", ".join(f"`{b}`" for b in projekt.befehle) if profil.projektbefehle and projekt.befehle else "none"
    zeile += ["--append-system-prompt", ZUSATZ.format(befehle=befehle)]
    if projekt.modell:
        zeile += ["--model", projekt.modell]
    if sitzung:
        zeile += ["--resume", sitzung]
    return zeile


def umgebung(konto_ordner: str | None, zusaetzlich: list[str] = ()) -> dict[str, str]:
    """Für Aufträge. Das Konto steckt allein in CLAUDE_CONFIG_DIR. Werkbote fasst die Anmeldedaten darin nie an."""
    env = schutz.umgebung(zusaetzlich)
    env.pop("CLAUDE_CONFIG_DIR", None)
    if konto_ordner:
        env["CLAUDE_CONFIG_DIR"] = konto_ordner
    return env


def umgebung_terminal(konto_ordner: str | None, zusaetzlich: list[str] = ()) -> dict[str, str]:
    """Für Anmeldung und 'werkbote rein': die normale Umgebung, aber ohne API-Key und ohne Reste einer anderen Sitzung."""
    env = {n: w for n, w in os.environ.items() if n in zusaetzlich or not (n.startswith(("CLAUDE_CODE_", "ANTHROPIC_")) or n in ("CLAUDECODE", "CLAUDE_CONFIG_DIR"))}
    if konto_ordner:
        env["CLAUDE_CONFIG_DIR"] = konto_ordner
    return env


def _kurz(wert, laenge: int = 200) -> str:
    text = " ".join(str(wert).split())
    return text if len(text) <= laenge else text[: laenge - 1] + "…"


def aktion(name: str, eingabe) -> str:
    eingabe = eingabe if isinstance(eingabe, dict) else {}
    was = next((eingabe[n] for n in ("command", "file_path", "pattern", "path", "url") if eingabe.get(n)), "")
    return _kurz(f"{name}: {was}" if was else name)


def _anzeigen(e: dict, zeige: Callable[[str], None]) -> None:
    art = e.get("type")
    inhalt = (e.get("message") or {}).get("content") if isinstance(e.get("message"), dict) else None
    teile = [t for t in inhalt if isinstance(t, dict)] if isinstance(inhalt, list) else []
    if art == "assistant":
        for teil in teile:
            if teil.get("type") == "text" and str(teil.get("text") or "").strip():
                zeige(f"\n{teil['text'].strip()}\n")
            elif teil.get("type") == "tool_use":
                zeige("  ▸ " + aktion(str(teil.get("name")), teil.get("input")))
    elif art == "user":
        for teil in teile:
            if teil.get("type") == "tool_result" and teil.get("is_error"):
                zeige("  ✗ " + _kurz(teil.get("content")))
    elif art == "system" and e.get("subtype") == "api_retry":
        zeige("  " + t("claude_ist_gerade_nicht_erreichbar"))


def _gruppe(prozess: subprocess.Popen, zeichen: int) -> None:
    try:
        os.killpg(prozess.pid, zeichen)
    except ProcessLookupError:
        pass


def beenden(prozess: subprocess.Popen, frist: float = 10) -> None:
    if prozess.poll() is None:
        _gruppe(prozess, signal.SIGTERM)
        try:
            prozess.wait(frist)
        except subprocess.TimeoutExpired:
            pass
    _gruppe(prozess, signal.SIGKILL)
    prozess.wait()


NICHT_ANGEMELDET = re.compile(r"\A\s*(?:not logged in|invalid api key|please run /login)", re.I)
LIMIT_TEXT = re.compile(r"you've (?:hit|reached) your [\w' -]*limit|usage limit reached", re.I)


def ausfuehren(zeile: list[str], ordner: Path, auftragstext: str, protokoll: Path, zeitlimit: float,
               stopp: Callable[[], str | None], zeige: Callable[[str], None], env: dict[str, str],
               gestartet: Callable[[int], None] = lambda pid: None) -> Ergebnis:
    protokoll.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    erg = Ergebnis()
    ende: dict | None = None
    rate: dict = {}
    with tempfile.TemporaryFile() as ein, tempfile.TemporaryFile() as fehler, \
            open(os.open(protokoll, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as log:
        ein.write(auftragstext.encode())
        ein.seek(0)
        try:
            p = subprocess.Popen(zeile, cwd=ordner, stdin=ein, stdout=subprocess.PIPE, stderr=fehler, env=env, start_new_session=True)
        except OSError as e:
            erg.grund = t("claude_code_liess_sich_nicht", fehler=e)
            return erg
        gestartet(p.pid)
        zeilen: queue.Queue[bytes | None] = queue.Queue()

        def lesen() -> None:
            for z in p.stdout:
                zeilen.put(z)
            zeilen.put(None)

        leser = threading.Thread(target=lesen, daemon=True)
        leser.start()
        schluss = time.monotonic() + zeitlimit
        try:
            while True:
                if grund := stopp():
                    erg.abgebrochen, erg.grund = True, grund
                    break
                if time.monotonic() > schluss:
                    erg.grund = t("zeitlimit_von_minuten_erreicht", zeitlimit=format(zeitlimit / 60, 'g'))
                    break
                try:
                    z = zeilen.get(timeout=0.3)
                except queue.Empty:
                    continue
                if z is None:
                    break
                log.write(z)
                try:
                    e = json.loads(z)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                if isinstance(e.get("session_id"), str):
                    erg.session_id = e["session_id"]
                if e.get("type") == "result":
                    ende = e
                if e.get("type") == "rate_limit_event" and isinstance(e.get("rate_limit_info"), dict):
                    rate = e["rate_limit_info"]
                _anzeigen(e, lambda t: zeige(sichtbar(t)))
            if not erg.grund:
                try:
                    p.wait(30)
                except subprocess.TimeoutExpired:
                    erg.grund = t("claude_code_hat_sich_nach")
        finally:
            beenden(p)
            leser.join(5)
            if not leser.is_alive():
                p.stdout.close()
        fehler.seek(0)
        stderr = fehler.read().decode("utf-8", errors="replace").strip()
    if ende:
        frueher = ende.get("earlier_results")
        texte = [str(t) for t in frueher] if isinstance(frueher, list) else []
        erg.text = "\n\n".join([*texte, str(ende.get("result") or "")]).strip()
        for d in ende.get("permission_denials") or []:
            if isinstance(d, dict):
                erg.verweigert.append(aktion(str(d.get("tool_name")), d.get("tool_input")))
    if erg.grund:
        return erg
    # 'subtype' ist auch bei API-Fehlern "success". Es zählen is_error und der Exit-Code.
    if ende is None:
        erg.grund = t("claude_code_endete_ohne_ergebnis", returncode=p.returncode, stderr=stderr[-1500:]).strip()
    elif ende.get("is_error") is not False or p.returncode:
        erg.grund = t("claude_code_meldet_einen_fehler", returncode=p.returncode, stderr=erg.text[:500] or stderr[-1500:]).strip()
    else:
        erg.ok = True
    if not erg.ok and NICHT_ANGEMELDET.search(erg.text):
        erg.grund = t("lauf_nicht_angemeldet")
    if not erg.ok and (rate.get("status") == "rejected" or LIMIT_TEXT.search(erg.text)):
        erg.limit = True
        bis = rate.get("resetsAt") if rate.get("status") == "rejected" and not rate.get("errorCode") else None
        if isinstance(bis, (int, float)) and not isinstance(bis, bool) and bis > time.time():
            erg.limit_bis = float(bis)
    return erg


class ClaudeCode:
    """Umsetzung der Schnittstelle aus programm.py."""

    def __init__(self, konfig: Konfig):
        self.k = konfig
        self._geprueft: tuple[float, str | None] | None = None

    def sperrgrund(self, profil: Profil) -> str | None:
        if not profil.braucht_sandbox:
            return None
        if self._geprueft is None or time.monotonic() - self._geprueft[0] > 20:
            self._geprueft = (time.monotonic(), sandbox_fehler())
        return self._geprueft[1]

    def ausfuehren(self, lauf: Lauf, stopp: Callable[[], str | None], zeige: Callable[[str], None],
                   gestartet: Callable[[int], None]) -> Ergebnis:
        zeile = befehlszeile(self.k, lauf.profil, lauf.projekt, lauf.arbeitsordner, lauf.haupt_git, lauf.sitzung)
        env = umgebung(lauf.konto_ordner, lauf.projekt.umgebung)
        # Claude Code teilt sonst einen Temp-Ordner zwischen allen Sitzungen, und Befehle dürfen ihn lesen.
        env["CLAUDE_CODE_TMPDIR"] = str(lauf.temp)
        return ausfuehren(zeile, lauf.arbeitsordner, lauf.text, lauf.protokoll, lauf.zeitlimit, stopp, zeige, env, gestartet)

    def sitzung_oeffnen(self, ordner: Path, sitzung: str, konto_ordner: str | None, modell: str, zusaetzlich: list[str] = ()) -> int:
        zeile = [self.k.claude, "--resume", sitzung, *(["--model", modell] if modell else [])]
        alt = signal.signal(signal.SIGINT, signal.SIG_IGN)  # Strg+C gehört in der Sitzung Claude Code
        try:
            return subprocess.Popen(zeile, cwd=ordner, env=umgebung_terminal(konto_ordner, zusaetzlich), preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)).wait()
        finally:
            signal.signal(signal.SIGINT, alt)

    def angemeldet(self, konto_ordner: str | None) -> bool:
        try:
            return subprocess.run([self.k.claude, "auth", "status"], env=umgebung_terminal(konto_ordner), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def anmelden(self, konto_ordner: str | None) -> bool:
        subprocess.run([self.k.claude, "auth", "login"], env=umgebung_terminal(konto_ordner))
        return self.angemeldet(konto_ordner)
