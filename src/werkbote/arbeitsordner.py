"""Ein eigener Git-Worktree pro Auftragskette. Der normale Arbeitsordner bleibt unberührt."""

from __future__ import annotations

from pathlib import Path

from .sprache import t
from .git import GitFehler, git, git_text

OHNE_ENV = ["--", ".", ":(exclude,glob)**/.env", ":(exclude,glob)**/.env.*"]
DIFF = ["--no-ext-diff", "--no-textconv", "--ignore-submodules=all", "--no-color"]


class Arbeitsordner:
    def __init__(self, projekt: Path, pfad: Path, branch: str):
        self.projekt, self.pfad, self.branch = projekt, pfad, branch
        self.gitdir: Path | None = None

    def vorbereiten(self, neu: bool) -> None:
        git("worktree", "prune", ordner=self.projekt)
        if not self.pfad.exists():
            self.pfad.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if neu:
                git("worktree", "add", "-q", "-b", self.branch, str(self.pfad), "HEAD", ordner=self.projekt)
            else:
                git("worktree", "add", "-q", str(self.pfad), self.branch, ordner=self.projekt)
        elif neu:
            raise GitFehler(t("der_arbeitsordner_existiert_schon", pfad=self.pfad))
        # Der Verweis in .git könnte manipuliert sein. Deshalb muss er in das Repo des Projekts zeigen.
        gemeinsam = self.haupt_git(self.projekt)
        verweis = self.pfad / ".git"
        ziel = verweis.read_text().removeprefix("gitdir:").strip() if verweis.is_file() and not verweis.is_symlink() else ""
        if not ziel or Path(ziel).resolve().parent != gemeinsam / "worktrees":
            raise GitFehler(t("der_git_verweis_im_arbeitsordner"))
        self.gitdir = Path(ziel).resolve()
        if self._text("symbolic-ref", "--short", "HEAD") != self.branch:
            raise GitFehler(t("im_arbeitsordner_ist_nicht_der", branch=self.branch))

    @staticmethod
    def haupt_git(projekt: Path) -> Path:
        return Path(git_text("rev-parse", "--path-format=absolute", "--git-common-dir", ordner=projekt)).resolve()

    def _git(self, *args: str, **kw):
        env = {"GIT_DIR": str(self.gitdir), "GIT_WORK_TREE": str(self.pfad)} | kw.pop("env", {})
        return git(*args, ordner=self.pfad, env=env, **kw)

    def _text(self, *args: str, **kw) -> str:
        return self._git(*args, **kw).stdout.decode("utf-8", errors="replace").strip()

    def stand(self) -> str:
        return self._text("rev-parse", "HEAD")

    def offen(self) -> bool:
        return bool(self._text("status", "--porcelain", "--ignore-submodules=all"))

    def committen(self, nachricht: str) -> None:
        neue = self._git("ls-files", "-z", "-o", "--exclude-standard").stdout.split(b"\0")
        if fremd := [n.decode(errors="replace") for n in neue if n.endswith(b"/")]:
            raise GitFehler(t("im_arbeitsordner_liegt_ein_fremdes", fremd=fremd[0]))
        self._git("add", "-A")
        if self._git("diff", "--cached", "--quiet", *DIFF, pruefen=False).returncode == 0:
            return
        env = {}
        if not self._git("config", "user.email", pruefen=False).stdout.strip():
            env = {f"GIT_{r}_{f}": w for r in ("AUTHOR", "COMMITTER") for f, w in (("NAME", "Werkbote"), ("EMAIL", "werkbote@localhost"))}
        self._git("commit", "-q", "--no-verify", "-F", "-", eingabe=nachricht.encode(), env=env)

    def aenderungen(self, basis: str) -> tuple[str, str]:
        return (self._text("diff", "--name-status", *DIFF, basis, "HEAD"),
                self._text("diff", *DIFF, basis, "HEAD", *OHNE_ENV))


def ungespeichert(projekt: Path) -> bool:
    return bool(git_text("status", "--porcelain", "--ignore-submodules=all", ordner=projekt))
