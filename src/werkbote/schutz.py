"""Was ein Auftrag nie lesen darf, und welche Umgebungsvariablen er bekommt."""

from __future__ import annotations

import os
from pathlib import Path

# Bekannte Orte mit Zugangsdaten. Gesperrt ist ohnehin das ganze Home-Verzeichnis; diese Liste gilt zusätzlich,
# und nichts davon lässt sich mit 'lesbar' freigeben.
GEHEIME_ORTE = [
    "~/.ssh", "~/.gnupg", "~/.aws", "~/.azure", "~/.kube", "~/.docker", "~/.netrc", "~/.npmrc", "~/.pypirc", "~/.git-credentials",
    "~/.cargo/credentials.toml", "~/.gem/credentials", "~/.vault-token", "~/.password-store", "~/.pki", "~/.bash_history",
    "~/.zsh_history", "~/.codex", "~/.gemini", "~/.mozilla", "~/.thunderbird", "~/.var/app", "~/.config/gh", "~/.config/git/credentials",
    "~/.config/gcloud", "~/.config/op", "~/.config/google-chrome", "~/.config/chromium", "~/.config/BraveSoftware", "~/.config/vivaldi",
    "~/.config/microsoft-edge", "~/.config/kwalletrc", "~/.local/share/keyrings", "~/.local/share/kwalletd", "~/.config/werkbote",
    "~/.local/share/werkbote",
]
KONTO_DATEIEN = [".credentials.json", ".claude.json", "backups"]
# Wurzeln, unter denen Dateien von Menschen liegen. /var/home ist das echte /home auf Fedora Atomic.
GESPERRTE_WURZELN = ["~/", "/home", "/var/home", "/root", "/tmp", "/var/tmp", "/run/user", "/mnt", "/var/mnt", "/media", "/run/media", "/srv"]

UMGEBUNG = {"HOME", "USER", "LOGNAME", "PATH", "SHELL", "TERM", "COLORTERM", "TZ", "LANG", "LANGUAGE",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"}


def _voll(ort: str | Path) -> Path:
    return Path(ort).expanduser().resolve()


def kontoordner(daten: Path, konten: list[str] = ()) -> list[Path]:
    heim = Path.home()
    return sorted({heim / ".claude", *(p for p in heim.glob(".claude*") if p.is_dir()), *(daten / "konten").glob("*"), *map(Path, konten)})


def geheime_orte(daten: Path, konten: list[str] = ()) -> list[str]:
    """Orte mit Zugangsdaten, einschließlich der Anmeldedateien aller Claude-Konten (~/.claude, ~/.claude-work, ...)."""
    orte = [o for o in GEHEIME_ORTE if not o.endswith("share/werkbote")]  # darin liegt auch der Arbeitsordner des Auftrags
    orte += ["~/.claude.json", *(str(o / d) for o in kontoordner(daten, konten) for d in KONTO_DATEIEN)]
    # Zeigt ein Eintrag über einen Symlink woandershin, muss auch das Ziel gesperrt sein.
    ziele = [str(_voll(o)) for o in orte]
    return list(dict.fromkeys(orte + [z for z in ziele if Path(z).exists()]))


def freigabe_verboten(ort: str, daten: Path, konten: list[str] = ()) -> bool:
    """True, wenn der Ort geheim ist, in einem geheimen Ort liegt oder einen enthält."""
    if any(z in ort for z in "*?[") or not (ort.startswith("/") or ort.startswith("~/")):
        return True
    ziel = _voll(ort)
    geheim = [_voll(o) for o in GEHEIME_ORTE] + [_voll(daten), _voll("~/.claude.json"), *map(_voll, kontoordner(daten, konten))]
    if Path.home().resolve().is_relative_to(ziel):
        return True
    return any(ziel.is_relative_to(g) or g.is_relative_to(ziel) for g in geheim)


def umgebung(zusaetzlich: list[str] = ()) -> dict[str, str]:
    """Nur diese kurze Liste, dazu lokal pro Projekt freigegebene Namen. Alles andere bleibt draußen."""
    return {n: w for n, w in os.environ.items() if n in UMGEBUNG or n.startswith("LC_") or n in zusaetzlich}
