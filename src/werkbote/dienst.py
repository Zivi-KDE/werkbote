"""systemd-Benutzerdienst, ohne sudo."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .sprache import VARIABLEN, t

NAME = "werkbote.service"


def datei() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user" / NAME


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    if not shutil.which("systemctl"):
        return subprocess.CompletedProcess(args, 1, "", t("systemctl_fehlt"))
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)


def laeuft() -> bool:
    return _systemctl("is-active", NAME).stdout.strip() in ("active", "activating", "reloading")


def _zitat(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def inhalt() -> str:
    pfad = os.environ.get("PATH", "/usr/bin").replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    # Der Dienst soll dieselbe Sprache erkennen wie dieses Terminal.
    sprache = "".join(f"Environment={_zitat(f'{v}={os.environ[v]}')}\n" for v in VARIABLEN if os.environ.get(v))
    beschreibung = t("werkbote_holt_auftraege_ab_und")
    return f"""[Unit]
Description={beschreibung}
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
ExecStart={_zitat(sys.executable).replace('$', '$$')} -m werkbote start --dienst
Environment=PYTHONUNBUFFERED=1
Environment="PATH={pfad}"
{sprache}Restart=on-failure
RestartSec=20
KillMode=mixed
TimeoutStopSec=90

[Install]
WantedBy=default.target
"""


def an() -> str | None:
    datei().parent.mkdir(parents=True, exist_ok=True)
    datei().write_text(inhalt(), encoding="utf-8")
    for schritt in (["daemon-reload"], ["enable", "--now", NAME]):
        if (p := _systemctl(*schritt)).returncode:
            return p.stderr.strip() or t("systemctl_meldet_einen_fehler")
    return None


def aus() -> str | None:
    if not datei().exists():
        return None
    p = _systemctl("disable", "--now", NAME)
    if p.returncode:
        return p.stderr.strip() or t("systemctl_meldet_einen_fehler")
    datei().unlink()
    _systemctl("daemon-reload")
    return None
