"""Git-Aufrufe: immer Argumentlisten, nie eine Shell, nie Rückfragen, nie Hooks aus dem Repo."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .sprache import t

# Ein Auftrag könnte Hooks oder fsmonitor-Programme unterschieben. Werkbotes eigene Git-Aufrufe starten so etwas nie.
SICHER = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "commit.gpgSign=false",
          "-c", "core.quotePath=false", "-c", "protocol.ext.allow=never"]


class GitFehler(Exception):
    pass


class GitLangsam(GitFehler):
    pass


def git(*args: str, ordner: Path | None = None, eingabe: bytes | None = None, env: dict | None = None,
        pruefen: bool = True, zeit: int = 120) -> subprocess.CompletedProcess:
    umgebung = {k: w for k, w in os.environ.items() if not k.startswith("GIT_")}
    umgebung |= {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C.UTF-8", **(env or {})}
    umgebung.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    try:
        p = subprocess.run(["git", *SICHER, *args], cwd=ordner, input=eingabe, env=umgebung, capture_output=True,
                           timeout=zeit, start_new_session=True,
                           **({} if eingabe is not None else {"stdin": subprocess.DEVNULL}))
    except subprocess.TimeoutExpired:
        raise GitLangsam(t("git_hat_nach_sekunden_nicht", wert=args[0], zeit=zeit)) from None
    except OSError as e:
        raise GitFehler(t("git_liess_sich_nicht_starten", wert=args[0], fehler=e)) from None
    if pruefen and p.returncode:
        meldung = p.stderr.decode(errors="replace").strip() or t("fehler", returncode=p.returncode)
        raise GitFehler(f"git {args[0]}: {meldung}")
    return p


def git_text(*args: str, **kw) -> str:
    return git(*args, **kw).stdout.decode("utf-8", errors="replace").strip()
