"""Filtert Geheimnisse und private Pfade aus allem, was hochgeladen wird. Findet nicht alles."""

from __future__ import annotations

import os
import re
from pathlib import Path

WEG = "[ENTFERNT]"
MUSTER = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----|\Z)", re.S),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bglpat-[\w-]{16,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bAIza[\w-]{30,}"),
    re.compile(r"\bxox[a-z]-[\w-]{10,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\bpypi-[\w-]{30,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{20,}"),
    re.compile(r"\bya29\.[\w-]{20,}"),
    re.compile(r"\b1//0[\w-]{20,}"),
    re.compile(r"\bGOCSPX-[\w-]{20,}"),
    re.compile(r"\bgl(?:sa|c)_[A-Za-z0-9+/=_-]{20,}"),
    re.compile(r"\bgl(?:rt|dt|ptt|cbt|ft|soat|agent|oas)-[\w-]{16,}"),
    re.compile(r"\bhooks\.slack\.com/(?:services|workflows)/[\w/-]{20,}"),
    re.compile(r"\b(?:discord|discordapp)\.com/api/webhooks/\d+/[\w-]{20,}"),
    re.compile(r"\b\d{8,10}:AA[\w-]{32,}"),
    re.compile(r"\bSG\.[\w-]{16,}\.[\w-]{16,}"),
    re.compile(r"\b(?:SK|AC)[0-9a-f]{32}\b"),
    re.compile(r"\bkey-[0-9a-f]{32}\b"),
    re.compile(r"\bdo[opr]_v1_[0-9a-f]{40,}"),
    re.compile(r"\bdapi[0-9a-f]{32}"),
    re.compile(r"\bshp(?:at|ca|pa|ss)_[0-9a-fA-F]{32}"),
    re.compile(r"\b(?:lin_api|ntn|sbp|gsk|r8|whsec|rubygems|dckr_pat|dop|figd)_[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b(?:xai|pplx|tvly|fw)-[A-Za-z0-9]{20,}"),
    re.compile(r"\bhv[sbr]\.[\w-]{20,}"),
    re.compile(r"\bATATT[\w=-]{20,}"),
    re.compile(r"\bPMAK-[0-9a-f]{20,}-[0-9a-f]{20,}"),
    re.compile(r"\bAGE-SECRET-KEY-1[A-Z0-9]{40,}"),
    re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"),
]
MIT_VORSPANN = [
    re.compile(r"(\bBearer\s+)[\w.~+/=-]{12,}", re.I),
    re.compile(r"(://[^\s/:@]*:)[^\s/@]+(?=@)"),
    re.compile(
        r"""(\b[\w-]*(?:passwor[dt]|passwd|secret|token|api[_-]?key|access[_-]?key|account[_-]?key|private[_-]?key)["']?\s*[=:]\s*["']?)[^\s"',;(){}]{8,}""",
        re.I,
    ),
]
HARMLOS = (".example", ".sample", ".template", ".dist")


def ist_env_datei(name: str) -> bool:
    return name == ".env" or name.startswith(".env.")


def env_werte(*ordner: Path) -> list[str]:
    """Werte aus .env-Dateien, damit sie auch dann verschwinden, wenn Claude sie zitiert."""
    werte: set[str] = set()
    for wurzel in ordner:
        for pfad, unter, dateien in os.walk(wurzel):
            unter[:] = [u for u in unter if u not in (".git", "node_modules", ".venv", "venv", "target")]
            for d in dateien:
                if not ist_env_datei(d) or d.endswith(HARMLOS):
                    continue
                try:
                    zeilen = (Path(pfad) / d).read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                for z in zeilen:
                    if "=" in z and not z.lstrip().startswith("#"):
                        wert = z.split("=", 1)[1].strip().strip("\"'")
                        if len(wert) >= 6:
                            werte.add(wert)
    return sorted(werte, key=len, reverse=True)


def filtern(text: str, geheim: list[str] = ()) -> str:
    for wert in geheim:
        text = re.sub(re.escape(wert).replace("@", r"(?:@|\[@ \])"), WEG, text, flags=re.I) if "@" in wert else text.replace(wert, WEG)
    for m in MUSTER:
        text = m.sub(WEG, text)
    for m in MIT_VORSPANN:
        text = m.sub(lambda t: t[1] + WEG, text)
    heim = {str(Path.home()), str(Path.home().resolve())}
    if str(Path.home()).startswith("/home/"):
        heim.add("/var" + str(Path.home()))
    for h in sorted(heim, key=len, reverse=True):
        text = re.sub(re.escape(h) + r"(?![\w.-])", "~", text)
        # Claude Code benennt Ordner nach dem Pfad mit Bindestrichen.
        text = text.replace(h.replace("/", "-"), "~")
    return text


def filtern_tief(wert, geheim: list[str] = ()):
    if isinstance(wert, str):
        return filtern(wert, geheim)
    if isinstance(wert, dict):
        return {k: filtern_tief(w, geheim) for k, w in wert.items()}
    if isinstance(wert, list):
        return [filtern_tief(w, geheim) for w in wert]
    return wert
