import ast
import contextlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from werkbote import ablauf, claude, cli, konfig, post, schutz, sprache, zustand
from werkbote.ablauf import Werkbote
from werkbote.auftrag import AuftragFehler, fuer_claude, lesen, sichtbar
from werkbote.filter import filtern
from werkbote.git import GitFehler
from werkbote.konfig import Konfig, KonfigFehler, Konto, Profil, Projekt

FALSCH = str(Path(__file__).with_name("falsches_claude.py"))


def g(ordner, *args):
    return subprocess.run(["git", *args], cwd=ordner, check=True, capture_output=True, text=True).stdout.strip()


def auftrag(kennung, text="SCHREIBEN", **felder):
    kopf = {"id": kennung, "projekt": "spiel", "titel": "Ein Titel", "profil": "bauen", "fortsetzung_von": ""} | felder
    return "+++\n" + "".join(f"{n} = {json.dumps(w)}\n" for n, w in kopf.items() if w is not None) + f"+++\n\n## Ziel\n{text}\n"


class Basis(unittest.TestCase):
    lang = "de_DE.UTF-8"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.log = self.tmp / "claude.log"
        umgebung = {"HOME": str(self.tmp / "heim"), "XDG_CONFIG_HOME": str(self.tmp / "konfig"), "XDG_DATA_HOME": str(self.tmp / "daten"),
                    "FALSCH_LOG": str(self.log), "GIT_CONFIG_NOSYSTEM": "1"}
        p = mock.patch.dict(os.environ, umgebung)
        p.start()
        self.addCleanup(p.stop)
        for v in ("ANTHROPIC_API_KEY", *sprache.VARIABLEN):
            os.environ.pop(v, None)
        os.environ["LANG"] = self.lang
        sprache.setzen("auto")
        for ziel in (mock.patch.object(ablauf, "melde_desktop"), mock.patch.object(claude, "sandbox_fehler", return_value=None),
                     mock.patch.object(schutz, "UMGEBUNG", schutz.UMGEBUNG | {"FALSCH_LOG"})):
            ziel.start()
            self.addCleanup(ziel.stop)
        (self.tmp / "heim").mkdir()
        self.fern = self.tmp / "post.git"
        g(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.fern))
        self.web = self.tmp / "web"
        g(self.tmp, "clone", "-q", str(self.fern), str(self.web))
        self.projekt = self.tmp / "heim" / "spiel"
        self.projekt.mkdir()
        g(self.projekt, "init", "-q", "-b", "main")
        for r in (self.web, self.projekt):
            g(r, "config", "user.name", "Test")
            g(r, "config", "user.email", "test@localhost")
        g(self.web, "switch", "-q", "-C", "main")
        (self.web / "README.md").write_text("Post\n")
        self.web_push("README.md")
        (self.projekt / "a.txt").write_text("a\n")
        g(self.projekt, "add", "-A")
        g(self.projekt, "commit", "-q", "-m", "Start")
        self.k = Konfig(url=str(self.fern), claude=FALSCH, projekte={
            "spiel": Projekt(str(self.projekt), betrieb="automatisch", auto_profile=["lesen", "bauen"], befehle=["make test"], umgebung=["FALSCH_LOG"])})
        self.daten = konfig.daten_ordner()
        self.ausgabe = []
        self.w = self.werkbote()

    def werkbote(self, **kw):
        w = Werkbote(self.k, self.daten, self.ausgabe.append, **kw)
        w.post.pause = 0.01
        w.post.einrichten()
        return w

    def web_push(self, *namen, branch="main"):
        g(self.web, "add", "-A", *namen)
        g(self.web, "commit", "-q", "-m", "web")
        g(self.web, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")

    def senden(self, kennung, inhalt=None, branch="main", **felder):
        if branch == "main":
            g(self.web, "fetch", "-q")
            g(self.web, "reset", "-q", "--hard", "origin/main")
        (self.web / "auftraege").mkdir(exist_ok=True)
        (self.web / "auftraege" / f"{kennung}.md").write_text(inhalt or auftrag(kennung, **felder))
        self.web_push("auftraege", branch=branch)

    def fern_datei(self, name):
        p = subprocess.run(["git", "show", f"main:{name}"], cwd=self.fern, capture_output=True, text=True)
        return p.stdout if p.returncode == 0 else None

    def status(self, kennung):
        return json.loads(self.fern_datei(f"status/{kennung}.json"))

    def bis(self, bedingung, zeit=20):
        schluss = time.monotonic() + zeit
        while not bedingung():
            self.assertLess(time.monotonic(), schluss, self.ausgabe)
            time.sleep(0.05)

    def warte_auf_lauf(self, anzahl=1):
        datei = Path(f"{self.log}.laeuft")
        self.bis(lambda: datei.exists() and len(datei.read_text()) >= anzahl)

    def zweites_projekt(self, name="musik", **kw):
        pfad = self.tmp / "heim" / name
        g(self.tmp, "clone", "-q", str(self.projekt), str(pfad))
        g(pfad, "config", "user.name", "Test")
        g(pfad, "config", "user.email", "test@localhost")
        self.k.projekte[name] = Projekt(str(pfad), betrieb="automatisch", auto_profile=["lesen", "bauen"], umgebung=["FALSCH_LOG"], **kw)
        return pfad

    def befehl(self, *args, eingaben=(), tty=True):
        """Führt einen Befehl aus und gibt (Code, Ausgabe) zurück. Unerwartete Rückfragen lassen den Test scheitern."""
        konfig.speichern(self.k)
        aus = io.StringIO()
        with mock.patch("builtins.input", side_effect=[*eingaben]), mock.patch.object(cli.sys.stdin, "isatty", return_value=tty, create=True), \
                contextlib.redirect_stdout(aus), contextlib.redirect_stderr(aus):
            code = cli.haupt([*args])
        return code, aus.getvalue()

    def im_hintergrund(self):
        t = threading.Thread(target=self.w.runde)
        t.start()
        self.addCleanup(lambda: (self.w.stopp.set(), t.join(20)))
        return t

    def laeufe(self):
        return [json.loads(z) for z in self.log.read_text().splitlines()] if self.log.exists() else []


class Automatik(Basis):
    def test_erfolg_von_auftrag_bis_bericht(self):
        self.senden("a-1")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")
        bericht = self.fern_datei("berichte/a-1.md")
        for teil in ("neu.txt", "+Zeile", "werkbote/a-1", "Welche Farbe?", "curl boese", "Dauer"):
            self.assertIn(teil, bericht)
        self.assertEqual(bericht.count("## Zusammenfassung"), 1)
        self.assertFalse((self.projekt / "neu.txt").exists())
        self.assertEqual(g(self.projekt, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertIn("neu.txt", g(self.projekt, "show", "--name-only", "werkbote/a-1"))
        self.w.runde()
        self.assertEqual(len(self.laeufe()), 1)

    def test_anzeige_kuerzt_pfade_auch_ueber_symlink(self):
        self.daten.parent.rename(self.tmp / "echt")
        os.symlink(self.tmp / "echt", self.daten.parent)
        self.senden("a-1")
        self.werkbote().runde()
        self.assertIn("[1]   ▸ Read: a.txt", self.ausgabe)

    def test_befehlszeile_ist_sicher(self):
        self.senden("a-1", text="SCHREIBEN @~/.ssh/id_rsa")
        self.w.runde()
        lauf = self.laeufe()[0]
        argv = lauf["argv"]
        self.assertNotIn("SCHREIBEN", " ".join(argv))
        self.assertIn("SCHREIBEN", lauf["stdin"])
        self.assertNotIn("@~", lauf["stdin"])
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(argv[argv.index("--permission-prompts") + 1], "none")
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("Bash(make test)", argv)
        self.assertNotIn("--bare", argv)
        self.assertNotIn("dangerously", " ".join(argv))
        s = json.loads(argv[argv.index("--settings") + 1])["sandbox"]
        self.assertTrue(s["enabled"] and s["failIfUnavailable"] and not s["allowUnsandboxedCommands"])
        self.assertIn(str(self.projekt / ".git"), s["filesystem"]["denyWrite"])

    def test_anmeldedaten_aller_konten_gesperrt(self):
        for name in (".claude", ".claude-work", ".claude-arbeit"):
            (self.tmp / "heim" / name).mkdir()
        (self.tmp / "heim" / ".claude-work" / ".credentials.json").write_text("x")
        self.senden("a-1")
        self.w.runde()
        argv = self.laeufe()[0]["argv"]
        s = json.loads(argv[argv.index("--settings") + 1])
        gesperrt = [e["path"] for e in s["sandbox"]["credentials"]["files"] if e["mode"] == "deny"]
        for name in (".claude", ".claude-work", ".claude-arbeit"):
            datei = f"{self.tmp}/heim/{name}/.credentials.json"
            self.assertIn(datei, gesperrt)
            self.assertIn(f"Read(/{datei})", s["permissions"]["deny"])

    def test_lesen_hat_keine_befehle(self):
        self.senden("a-1", profil="lesen", text="nur schauen")
        self.w.runde()
        argv = self.laeufe()[0]["argv"]
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
        self.assertNotIn("--allowedTools", argv)

    def test_tageslimit(self):
        self.k.projekte["spiel"].tageslimit = 1
        self.senden("a-1")
        self.senden("a-2")
        self.w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2")], ["fertig", "wartet_auf_freigabe"])
        self.assertEqual(len(self.laeufe()), 1)

    def test_fortsetzung_und_grenze(self):
        self.k.max_fortsetzungen = 1
        self.senden("a-1")
        self.senden("a-2", fortsetzung_von="a-1")
        self.senden("a-3", fortsetzung_von="a-2")
        self.w.runde()
        erst, zweit = self.laeufe()
        self.assertEqual(zweit["argv"][zweit["argv"].index("--resume") + 1], "sitzung-1")
        self.assertEqual(erst["cwd"], zweit["cwd"])
        self.assertEqual(self.status("a-2")["branch"], "werkbote/a-1")
        self.assertEqual(g(self.projekt, "show", "werkbote/a-1:neu.txt"), "Zeile\nZeile")
        self.assertEqual(self.status("a-3")["status"], "wartet_auf_freigabe")

    def test_nicht_erlaubtes_profil_fragt_nach(self):
        self.k.projekte["spiel"].auto_profile = ["lesen"]
        self.senden("a-1")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "wartet_auf_freigabe")
        self.assertEqual(self.laeufe(), [])

    def test_ohne_sandbox_gesperrt_und_danach_weiter(self):
        self.senden("a-1")
        with mock.patch.object(claude, "sandbox_fehler", return_value="bwrap fehlt"):
            self.w.runde()
        self.assertIn("Sandbox", self.status("a-1")["grund"])
        self.assertEqual(self.laeufe(), [])
        self.werkbote().runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")

    def test_auftrag_von_claude_branch(self):
        self.senden("a-1", branch="claude/test")
        self.senden("a-2", branch="anderer/test")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")
        self.assertIsNone(self.fern_datei("status/a-2.json"))

    def test_ungespeicherte_aenderungen_stehen_im_bericht(self):
        (self.projekt / "a.txt").write_text("anders\n")
        self.senden("a-1")
        self.w.runde()
        self.assertIn("Änderungen ohne Commit", self.fern_datei("berichte/a-1.md"))
        self.assertEqual((self.projekt / "a.txt").read_text(), "anders\n")

    def test_api_key_nur_nach_lokaler_freigabe(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}):
            self.senden("a-1")
            self.w.runde()
            self.assertNotIn("ANTHROPIC_API_KEY", self.laeufe()[0]["env"])
            self.assertFalse(any("API-Kosten" in z for z in self.ausgabe))
            self.k.projekte["spiel"].umgebung.append("ANTHROPIC_API_KEY")
            self.senden("a-2")
            self.w.runde()
        self.assertIn("ANTHROPIC_API_KEY", self.laeufe()[1]["env"])
        self.assertTrue(any("API-Kosten" in z for z in self.ausgabe))


class Nachfragen(Basis):
    def setUp(self):
        super().setUp()
        self.k.projekte["spiel"].betrieb = "nachfragen"

    def test_ja_und_nein(self):
        self.senden("a-1")
        self.senden("a-2")
        self.w.runde()
        self.assertEqual(self.laeufe(), [])
        for i in ("a-1", "a-2"):
            self.w.zustand.entscheiden(i, self.status(i)["auftrag_hash"], i == "a-1")
        self.w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2")], ["fertig", "abgelehnt"])

    def test_geaenderter_inhalt_braucht_neue_freigabe(self):
        self.senden("a-1")
        self.w.runde()
        self.w.zustand.entscheiden("a-1", self.status("a-1")["auftrag_hash"], True)
        self.senden("a-1", text="etwas ganz anderes")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "wartet_auf_freigabe")
        self.assertEqual(self.laeufe(), [])
        self.w.zustand.entscheiden("a-1", self.status("a-1")["auftrag_hash"], True)
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")

    def test_freigeben_befehl(self):
        konfig.speichern(self.k)
        self.senden("a-1", text="vers\u200bteckt")
        self.w.runde()
        aus = io.StringIO()
        with mock.patch("builtins.input", return_value="ja"), contextlib.redirect_stdout(aus):
            self.assertEqual(cli.haupt(["freigeben", "a-1"]), 0)
        self.assertIn("vers<U+200B>teckt", aus.getvalue())
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")


class Fehlerfaelle(Basis):
    def test_fehler_trotz_subtype_success(self):
        self.senden("a-1", text="FEHLSCHLAG")
        self.senden("a-2", text="ABSTURZ")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fehler")
        self.assertIn("Limit erreicht", self.status("a-1")["grund"])
        self.assertIn("Exit-Code 3", self.status("a-2")["grund"])

    def test_ungueltige_auftraege(self):
        faelle = {"b-1": {"projekt": "fremd"}, "b-2": {"profil": "alles"}, "b-3": {"modell": "opus"}, "b-4": {"titel": None},
                  "b-5": {"projekt": "../spiel"}, "b-6": {"fortsetzung_von": "gibtsnicht"}, "b-7": {"id": "anders"}}
        for kennung, felder in faelle.items():
            self.senden(kennung, **felder)
        self.senden("b-8", inhalt="einfach Text\n")
        self.w.runde()
        for kennung in [*faelle, "b-8"]:
            self.assertEqual(self.status(kennung)["status"], "abgelehnt", kennung)
            self.assertTrue(self.status(kennung)["grund"])
        self.assertEqual(self.laeufe(), [])

    def test_doppelte_id(self):
        self.senden("a-1")
        self.w.runde()
        self.senden("a-1", text="anderer Inhalt")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")
        self.assertIn("anderem Inhalt", self.status("a-1")["hinweis"])
        self.assertEqual(len(self.laeufe()), 1)

    def test_zwei_fassungen_gleichzeitig(self):
        self.senden("a-1", branch="claude/x", text="eins")
        self.senden("a-1", text="zwei")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "abgelehnt")
        self.assertEqual(self.laeufe(), [])

    def test_neuinstallation_wiederholt_nichts(self):
        self.senden("a-1")
        self.w.runde()
        self.daten.rename(self.tmp / "alt")
        self.werkbote().runde()
        self.assertEqual(len(self.laeufe()), 1)

    def test_symlinks_und_unterordner(self):
        (self.web / "auftraege" / "tief").mkdir(parents=True)
        os.symlink("/etc/passwd", self.web / "auftraege" / "a-1.md")
        (self.web / "auftraege" / "tief" / "a-2.md").write_text(auftrag("a-2"))
        (self.web / "auftraege" / "GROSS.md").write_text(auftrag("GROSS"))
        self.web_push("auftraege")
        self.w.runde()
        self.assertEqual(self.laeufe(), [])
        self.assertEqual(sum("Ignoriert" in z for z in self.ausgabe), 3)

    def test_symlink_statt_berichte_ordner(self):
        os.symlink("../../heim", self.web / "berichte")
        self.web_push("berichte")
        self.senden("a-1")
        self.w.runde()
        self.assertTrue(any("Hochladen klappt gerade nicht" in z for z in self.ausgabe), self.ausgabe)
        self.assertEqual([p.name for p in (self.tmp / "heim").iterdir()], ["spiel"])

    def test_fremdes_git_repo_wird_nicht_committet(self):
        self.senden("a-1", text="GITHAKEN")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fehler")
        self.assertIn("fremdes Git-Repo", self.status("a-1")["grund"])

    def test_push_konflikt(self):
        echt, einmal = self.w.post._holen, []

        def dazwischen():
            echt()
            if not einmal and list(self.w.post.ausgang.rglob("*.json")):
                einmal.append(1)
                (self.web / "dazwischen.txt").write_text("x")
                g(self.web, "fetch", "-q")
                g(self.web, "reset", "-q", "--soft", "origin/main")
                self.web_push("dazwischen.txt")

        self.senden("a-1")
        with mock.patch.object(self.w.post, "_holen", dazwischen):
            self.w.runde()
        self.assertTrue(einmal)
        self.assertEqual(self.status("a-1")["status"], "fertig")
        self.assertEqual(self.fern_datei("dazwischen.txt"), "x")

    def test_offline_wird_nachgeholt(self):
        self.senden("a-1")
        with mock.patch.object(self.w.post, "_schieben", side_effect=GitFehler("offline")):
            self.w.runde()
        self.assertIsNone(self.fern_datei("status/a-1.json"))
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")
        self.assertEqual(len(self.laeufe()), 1)

    def test_zeitlimit(self):
        self.k.zeitlimit_minuten = 0.02
        self.senden("a-1", text="HAENGEN")
        self.w.runde()
        self.assertIn("Zeitlimit", self.status("a-1")["grund"])


class Anhalten(Basis):
    def test_pause_bricht_sofort_ab(self):
        self.k.herzschlag_sekunden = 1
        self.senden("a-1", text="HAENGEN")
        self.senden("a-2")
        t = threading.Thread(target=self.w.runde)
        t.start()
        self.warte_auf_lauf()
        time.sleep(1.5)
        self.assertEqual(self.status("a-1")["status"], "laeuft")
        self.w.zustand.pausendatei.touch()
        t.join(20)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.status("a-1")["status"], "unterbrochen")
        self.assertIn("halb.txt", g(self.projekt, "show", "--name-only", "werkbote/a-1"))
        self.w.runde()
        self.assertEqual(self.status("a-2")["status"], "in_warteschlange")
        self.assertEqual(len(self.laeufe()), 1)
        self.w.zustand.pausendatei.unlink()
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "unterbrochen")
        self.assertEqual(self.status("a-2")["status"], "fertig")

    def test_strg_c_im_echten_prozess(self):
        konfig.speichern(self.k)
        self.senden("a-1", profil="lesen", text="HAENGEN")
        env = os.environ | {"PYTHONPATH": str(Path(cli.__file__).parents[1]), "PATH": "/usr/bin:/bin"}
        p = subprocess.Popen([sys.executable, "-m", "werkbote", "start", "--dienst"], env=env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        try:
            self.warte_auf_lauf()
            zweiter = subprocess.run([sys.executable, "-m", "werkbote", "einmal"], env=env, capture_output=True, text=True)
            self.assertIn("läuft schon", zweiter.stderr)
            p.send_signal(signal.SIGINT)
            self.assertEqual(p.wait(30), 0)
        finally:
            p.kill()
        self.assertEqual(self.status("a-1")["status"], "unterbrochen")

    def test_absturz_startet_nicht_neu(self):
        self.senden("a-1")
        self.w.zustand.schreiben({"id": "a-1", "status": "laeuft", "projekt": "spiel", "auftrag_hash": "x"})
        self.w.nach_absturz()
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "unterbrochen")
        self.assertEqual(self.laeufe(), [])


class FilterUndText(Basis):
    def test_bericht_ohne_geheimnisse(self):
        self.senden("a-1", text="GEHEIM")
        self.w.runde()
        alles = self.fern_datei("berichte/a-1.md") + self.fern_datei("status/a-1.json")
        for geheim in ("ghp_", "streng-vertraulich", str(self.tmp / "heim")):
            self.assertNotIn(geheim, alles)
        self.assertIn("[ENTFERNT]", alles)
        self.assertIn("~/privat", alles)

    def test_muster(self):
        for t in ("sk-ant-api03-" + "x" * 30, "github_pat_" + "a" * 30, "AKIA" + "A" * 16, "Authorization: Bearer " + "q" * 20,
                  "https://ich:geheimes@example.com", 'password = "supergeheim1"',
                  "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"):
            self.assertIn("[ENTFERNT]", filtern(t), t)
        self.assertEqual(filtern("Ein normaler Satz über token und Passwörter."), "Ein normaler Satz über token und Passwörter.")

    def test_unsichtbares(self):
        self.assertEqual(sichtbar("a\x1b[2Jb\u202ec\r\nä ü 🙂"), "a<U+001B>[2Jb<U+202E>c<U+000D>\nä ü 🙂")

    def test_at_zeichen_haengt_keine_datei_an(self):
        self.assertNotRegex(fuer_claude(lesen(auftrag("a", text='@/etc/passwd "@~/x" @a').encode(), "a")), r"@\S*[/~a]")

    def test_id_regeln(self):
        for kennung in ("../x", "A", "a" * 81, "a_b"):
            with self.assertRaises(AuftragFehler):
                lesen(auftrag(kennung).encode(), kennung)


class Einstellungen(Basis):
    def test_hin_und_zurueck(self):
        konfig.speichern(self.k)
        self.assertEqual(konfig.laden(), self.k)
        self.assertEqual(konfig.konfig_datei().stat().st_mode & 0o777, 0o600)

    def test_gefaehrliches_wird_abgelehnt(self):
        for profil in (Profil("bypassPermissions", []), Profil("acceptEdits", ["Bash"], ["Bash"]), Profil("acceptEdits", ["Bash"], ["Bash(*)"])):
            self.k.profile = {"x": profil}
            with self.assertRaises(KonfigFehler):
                self.k.pruefen()
        for befehl in ("a && b", "x)", "*", "$(y)", "a,b", ""):
            with self.assertRaises(KonfigFehler):
                konfig.pruefe_befehl(befehl)

    def eingaben(self, *antworten):
        return mock.patch("builtins.input", side_effect=[*antworten])

    def test_init_projekt_add_uebernehmen(self):
        frei = self.tmp / "heim" / "Neues Projekt"
        frei.mkdir()
        (frei / "x.txt").write_text("x\n")
        (self.tmp / "heim" / ".gitconfig").write_text("[user]\n name = T\n email = t@localhost\n")
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(cli.shutil, "which", side_effect=lambda n: FALSCH if n == "claude" else None):
            with self.eingaben(str(self.fern), "ja"):
                self.assertEqual(cli.haupt(["init"]), 0)
            with self.eingaben("ja", "ja", "", "Testprojekt", "make test", "", "automatisch", ""):
                self.assertEqual(cli.haupt(["projekt", "add", str(frei)]), 0)
        self.assertIn("werkbote ja", self.fern_datei("ANLEITUNG_FUER_CLAUDE.md"))
        self.assertNotIn("@BRANCH@", self.fern_datei("ANLEITUNG_FUER_CLAUDE.md"))
        self.assertIn("neues-projekt", self.fern_datei("projekte.json"))
        self.assertNotIn(str(self.tmp), self.fern_datei("projekte.json"))
        k = konfig.laden()
        self.assertEqual(k.projekte["neues-projekt"].auto_profile, ["lesen", "bauen"])
        self.k = k
        self.senden("a-1", projekt="neues-projekt")
        self.werkbote().runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")
        with contextlib.redirect_stdout(io.StringIO()) as aus, self.eingaben("nein"):
            cli.haupt(["uebernehmen", "a-1"])
        self.assertIn("+Zeile", aus.getvalue())
        self.assertFalse((frei / "neu.txt").exists())
        with contextlib.redirect_stdout(io.StringIO()), self.eingaben("ja"):
            self.assertEqual(cli.haupt(["uebernehmen", "a-1"]), 0)
        self.assertTrue((frei / "neu.txt").exists())

    def test_projekt_add_ohne_klare_antwort_fragt_nach(self):
        konfig.speichern(self.k)
        with contextlib.redirect_stdout(io.StringIO()), self.eingaben("spiel", "ja", "", "", "", "hm ja vielleicht"):
            self.assertEqual(cli.haupt(["projekt", "add", str(self.projekt)]), 0)
        self.assertEqual(konfig.laden().projekte["spiel"].betrieb, "nachfragen")

    def test_oeffentlicher_briefkasten_bricht_ab(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as fehler, \
                self.eingaben("https://github.com/a/b"), mock.patch.object(cli, "sichtbarkeit", return_value="oeffentlich"):
            self.assertEqual(cli.haupt(["init"]), 1)
        self.assertIn("ÖFFENTLICH", fehler.getvalue())
        self.assertFalse(konfig.konfig_datei().exists())


class Bedienung(Basis):
    def test_nummern_bleiben_und_werden_nie_neu_vergeben(self):
        self.senden("b-1")
        self.senden("b-2", profil="gibtsnicht")
        self.w.runde()
        self.assertEqual([self.status(i)["nr"] for i in ("b-1", "b-2")], [1, 2])
        self.assertIn("Nummer: 1", self.fern_datei("berichte/b-1.md"))
        (self.daten / "auftraege" / "b-2.json").unlink()
        self.senden("a-0", text="nichts")
        w = self.werkbote()
        w.runde()
        self.assertEqual(self.status("a-0")["nr"], 3)

    def test_alte_auftraege_bekommen_nummern_nach_beginn(self):
        for kennung, zeit in (("z-alt", "2026-01-01T00:00:00+00:00"), ("a-neu", "2026-01-02T00:00:00+00:00")):
            konfig.schreibe_atomar(self.daten / "auftraege" / f"{kennung}.json", json.dumps(
                {"id": kennung, "status": "fertig", "projekt": "spiel", "titel": "T", "auftrag_hash": "x", "begonnen": zeit}))
        w = self.werkbote()
        w.nach_absturz()
        w.runde()
        self.assertEqual([self.status(i)["nr"] for i in ("z-alt", "a-neu")], [1, 2])

    def test_ja_ohne_nummer_nimmt_einzigen_und_fragt_bei_mehreren(self):
        self.k.projekte["spiel"].betrieb = "nachfragen"
        self.senden("a-1")
        self.w.runde()
        code, text = self.befehl("ja", eingaben=["ja"])
        self.assertEqual(code, 0, text)
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")
        self.senden("a-2")
        self.senden("a-3")
        self.w.runde()
        self.assertEqual(self.befehl("nein", tty=False)[0], 1)
        self.assertEqual(self.befehl("nein", eingaben=["99"])[0], 1)
        self.assertEqual(self.befehl("nein", eingaben=["3"])[0], 0)
        self.w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-2", "a-3")], ["wartet_auf_freigabe", "abgelehnt"])

    def test_nummer_und_id_gleich_wird_gefragt(self):
        self.k.projekte["spiel"].betrieb = "nachfragen"
        self.senden("2")
        self.senden("3")
        self.w.runde()
        code, text = self.befehl("nein", "2", tty=False)
        self.assertEqual(code, 1)
        self.assertIn("mehrere", text)

    def test_uebersicht_zeigt_nur_sinnvolles(self):
        code, text = self.befehl(eingaben=[""])
        self.assertEqual(code, 0, text)
        self.assertNotIn("Änderungen übernehmen", text)
        self.assertIn("in diesem Fenster starten", text)
        self.senden("a-1")
        self.w.runde()
        code, text = self.befehl(eingaben=["1", "ja", "x"])
        self.assertIn("1  Änderungen übernehmen", text)
        self.assertIn("Übernommen.", text)
        self.assertTrue((self.projekt / "neu.txt").exists())
        self.assertNotIn("Änderungen übernehmen", self.befehl(tty=False)[1])

    def test_erster_aufruf_startet_einrichtung(self):
        with mock.patch.object(cli, "cmd_init", side_effect=lambda _: konfig.speichern(self.k)) as init, \
                mock.patch("builtins.input", return_value=""), mock.patch.object(cli.sys.stdin, "isatty", return_value=True, create=True), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.haupt([]), 0)
        init.assert_called_once()

    def test_konflikt_beim_uebernehmen(self):
        self.senden("a-1")
        self.w.runde()
        (self.projekt / "neu.txt").write_text("meine Fassung\n")
        g(self.projekt, "add", "-A")
        g(self.projekt, "commit", "-q", "-m", "meins")
        vorher = g(self.projekt, "rev-parse", "HEAD")
        code, text = self.befehl("nimm", "1")
        self.assertEqual(code, 1)
        self.assertIn("  neu.txt", text)
        self.assertIn("unverändert", text)
        self.assertEqual((g(self.projekt, "rev-parse", "HEAD"), g(self.projekt, "status", "--porcelain")), (vorher, ""))

    def test_uebernehmen_bei_offenen_aenderungen(self):
        self.senden("a-1")
        self.w.runde()
        (self.projekt / "neu.txt").write_text("noch nicht gespeichert\n")
        code, text = self.befehl("nimm", eingaben=["ja"])
        self.assertEqual(code, 1)
        self.assertIn("  neu.txt", text)
        self.assertEqual((self.projekt / "neu.txt").read_text(), "noch nicht gespeichert\n")

    def test_rein(self):
        self.senden("a-1")
        self.w.runde()
        code, text = self.befehl("rein", "1", eingaben=["ja", "ja"])
        self.assertEqual(code, 0, text)
        self.assertIn("Keine Sandbox", text)
        self.assertIn("--resume sitzung-1", g(self.projekt, "show", "werkbote/a-1:von-hand.txt"))
        z = self.w.zustand.lesen("a-1") | {"status": "laeuft"}
        zustand.Zustand(self.daten).schreiben(z)
        self.assertIn("noch nicht beendet", self.befehl("rein", "1")[1])

    def test_vorschlaege(self):
        (self.projekt / "package.json").write_text('{"scripts": {"test": "x"}}')
        (self.projekt / "Makefile").write_text("test:\n\ttrue\n")
        self.assertEqual(cli.befehle_vorschlagen(self.projekt), ["npm test", "make test"])

    def test_meldungen_nennen_einen_befehl(self):
        for args in (["ja"], ["nimm"], ["zeig", "7"], ["projekt", "modell", "fehlt"]):
            code, text = self.befehl(*args)
            self.assertEqual(code, 1)
            self.assertRegex(text, r"werkbote( |$)", args)
        self.assertIn("gh auth login", cli.einfach(GitFehler("fatal: Authentication failed for x")))


class Gleichzeitig(Basis):
    def test_zwei_projekte_wirklich_gleichzeitig_mit_zwei_berichten(self):
        self.zweites_projekt()
        self.senden("a-1", text="TREFFEN SCHREIBEN")
        self.senden("a-2", projekt="musik", text="TREFFEN SCHREIBEN")
        self.w.runde()
        for i in ("a-1", "a-2"):
            self.assertEqual(self.status(i)["status"], "fertig", self.status(i))
            self.assertIn("+Zeile", self.fern_datei(f"berichte/{i}.md"))
        self.assertTrue(any(z.startswith("[1] ") for z in self.ausgabe) and any(z.startswith("[2] ") for z in self.ausgabe))

    def test_mehrere_im_selben_projekt_nur_wenn_erlaubt(self):
        self.k.projekte["spiel"].gleichzeitig = 2
        self.senden("a-1", text="TREFFEN")
        self.senden("a-2", text="TREFFEN")
        self.w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2")], ["fertig"] * 2)
        self.assertEqual(len({x["cwd"] for x in self.laeufe()}), 2)

    def test_blockiertes_projekt_haelt_andere_nicht_auf_und_einzelnes_stoppen(self):
        self.zweites_projekt()
        self.senden("a-1", text="HAENGEN")
        self.senden("a-2")
        self.senden("a-3", projekt="musik")
        t = self.im_hintergrund()
        self.warte_auf_lauf()
        self.bis(lambda: (self.w.zustand.lesen("a-3") or {}).get("status") == "fertig")
        self.bis(lambda: self.fern_datei("status/a-2.json"))
        self.assertEqual(self.status("a-2")["status"], "in_warteschlange")
        self.assertEqual(self.befehl("stopp", "1")[0], 0)
        t.join(20)
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2", "a-3")], ["unterbrochen", "fertig", "fertig"])

    def test_stopp_aus_der_warteschlange(self):
        self.senden("a-1", text="HAENGEN")
        self.senden("a-2")
        t = self.im_hintergrund()
        self.warte_auf_lauf()
        self.befehl("stopp", "2")
        self.bis(lambda: self.w.zustand.lesen("a-2")["status"] == "unterbrochen")
        self.assertEqual(self.w.zustand.lesen("a-1")["status"], "laeuft")
        self.befehl("stopp")
        t.join(20)
        self.assertEqual(self.w.zustand.lesen("a-1")["status"], "unterbrochen")
        self.assertEqual(len(self.laeufe()), 1)

    def test_fortsetzung_wartet_auf_vorgaenger_auch_bei_falscher_reihenfolge(self):
        self.k.projekte["spiel"].gleichzeitig = 2
        self.senden("a-1", fortsetzung_von="z-9")
        self.senden("z-9", text="HAENGEN")
        t = self.im_hintergrund()
        self.warte_auf_lauf()
        time.sleep(0.5)
        self.assertEqual(self.w.zustand.lesen("a-1")["status"], "in_warteschlange")
        self.w.zustand.signal("stopp", "z-9")
        t.join(20)
        self.assertEqual(self.status("a-1")["status"], "fertig")
        erst, zweit = self.laeufe()
        self.assertEqual(erst["cwd"], zweit["cwd"])

    def test_ring_und_abgelehnter_vorgaenger(self):
        self.senden("a-1", fortsetzung_von="a-2")
        self.senden("a-2", fortsetzung_von="a-1")
        self.senden("b-1", profil="gibtsnicht")
        self.senden("b-2", fortsetzung_von="b-1")
        self.w.runde()
        self.assertEqual({self.status(i)["status"] for i in ("a-1", "a-2", "b-1", "b-2")}, {"abgelehnt"})

    def test_zwei_fortsetzungen_nie_im_selben_ordner(self):
        self.k.projekte["spiel"].gleichzeitig = 2
        self.senden("a-1")
        self.w.runde()
        self.senden("a-2", fortsetzung_von="a-1", text="HAENGEN")
        self.senden("a-3", fortsetzung_von="a-1")
        t = self.im_hintergrund()
        self.warte_auf_lauf()
        time.sleep(0.5)
        self.assertEqual(self.w.zustand.lesen("a-3")["status"], "in_warteschlange")
        self.w.zustand.signal("stopp", "a-2")
        t.join(20)
        self.assertEqual(self.status("a-3")["status"], "fertig")

    def test_tageslimit_gilt_trotz_gleichzeitigkeit(self):
        self.k.gleichzeitig = 5
        self.k.projekte["spiel"].gleichzeitig = 5
        self.k.projekte["spiel"].tageslimit = 2
        for n in range(4):
            self.senden(f"a-{n}")
        self.w.runde()
        self.assertEqual(len(self.laeufe()), 2)
        self.assertEqual([self.status(f"a-{n}")["status"] for n in range(4)], ["fertig"] * 2 + ["wartet_auf_freigabe"] * 2)

    def test_absturz_mit_mehreren(self):
        self.zweites_projekt()
        self.k.abfrage_sekunden = 1
        konfig.speichern(self.k)
        self.senden("a-1", profil="lesen", text="HAENGEN")
        self.senden("a-2", profil="lesen", projekt="musik", text="HAENGEN")
        env = os.environ | {"PYTHONPATH": str(Path(cli.__file__).parents[1]), "PATH": "/usr/bin:/bin"}
        p = subprocess.Popen([sys.executable, "-m", "werkbote", "start", "--dienst"], env=env, stdout=subprocess.DEVNULL)
        try:
            self.warte_auf_lauf(2)
            self.bis(lambda: all((zustand.Zustand(self.daten).lesen(i) or {}).get("prozess") for i in ("a-1", "a-2")))
        finally:
            p.kill()
            p.wait()
        temp = [Path(zustand.Zustand(self.daten).lesen(i)["temp"]) for i in ("a-1", "a-2")]
        self.assertTrue(all(o.is_dir() for o in temp))
        pids = [zustand.Zustand(self.daten).lesen(i)["prozess"][0] for i in ("a-1", "a-2")]
        w = self.werkbote()
        w.nach_absturz()
        w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2")], ["unterbrochen"] * 2)
        self.assertIn("halb.txt", self.fern_datei("berichte/a-1.md"))
        self.assertEqual(len(self.laeufe()), 2)

        def tot(pid):
            try:
                return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
            except FileNotFoundError:
                return True
        self.bis(lambda: all(map(tot, pids)))
        self.assertFalse(any(o.exists() for o in temp))


class Konten(Basis):
    def setUp(self):
        super().setUp()
        self.arbeit = self.tmp / "heim" / "konto-arbeit"
        self.arbeit.mkdir()
        self.k.konten["arbeit"] = Konto(str(self.arbeit))
        self.zweites_projekt(konto="arbeit")

    def limit(self, konto, bis):
        datei = Path(f"{self.log}.limit" + str(konto or "").replace("/", "_"))
        if bis is None:
            datei.unlink()
        else:
            datei.write_text(str(bis))

    def test_feste_zuordnung_auch_nach_wechsel(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/falsch"}):
            self.senden("a-1")
            self.senden("a-2", projekt="musik")
            self.w.runde()
            self.k.projekte["musik"].konto = ""
            self.senden("a-3", projekt="musik", fortsetzung_von="a-2")
            self.senden("a-4", projekt="musik")
            self.w.runde()
        konten = {Path(x["cwd"]).name + ("+" if "--resume" in x["argv"] else ""): x["konto"] for x in self.laeufe()}
        self.assertEqual(konten, {"a-1": "", "a-2": str(self.arbeit), "a-2+": str(self.arbeit), "a-4": ""})

    def test_auftrag_kann_konto_und_modell_nicht_waehlen(self):
        self.senden("a-1", konto="arbeit")
        self.senden("a-2", modell="opus")
        self.w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2")], ["abgelehnt"] * 2)

    def test_kontoname_und_ordner_nicht_im_briefkasten(self):
        self.senden("a-1", projekt="musik", text=f"SCHREIBEN {self.arbeit}")
        self.w.runde()
        self.w.projektliste_ablegen()
        self.w.post.hochladen()
        alles = "".join(self.fern_datei(n) for n in ("status/a-1.json", "berichte/a-1.md", "projekte.json"))
        self.assertNotIn("arbeit", alles)

    def test_anmeldedaten_aller_konten_gesperrt(self):
        self.senden("a-1")
        self.w.runde()
        argv = self.laeufe()[0]["argv"]
        orte = [e["path"] for e in json.loads(argv[argv.index("--settings") + 1])["sandbox"]["credentials"]["files"]]
        self.assertIn(f"{self.arbeit}/.credentials.json", orte)

    def test_limit_wartet_und_wechselt_nie_das_konto(self):
        self.limit(self.arbeit, time.time() + 3600)
        self.senden("a-1", projekt="musik")
        self.senden("a-2", projekt="musik")
        self.senden("a-3")
        self.w.runde()
        s = self.status("a-1")
        self.assertEqual(s["status"], "wartet_auf_kontingent")
        self.assertIn("kontingent_bis", s)
        self.assertIn(s["kontingent_bis"], self.fern_datei("berichte/a-1.md"))
        self.assertEqual([self.status(i)["status"] for i in ("a-2", "a-3")], ["in_warteschlange", "fertig"])
        self.limit(self.arbeit, None)
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "wartet_auf_kontingent")
        z = self.w.zustand.lesen("a-1")
        self.w.zustand.schreiben(z | {"kontingent_bis": "2026-01-01T00:00:00+00:00"})
        w = self.werkbote()  # auch über einen Neustart hinweg
        w.nach_absturz()
        w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2")], ["fertig"] * 2)
        musik = [x for x in self.laeufe() if "/musik/" in x["cwd"]]
        self.assertEqual({x["konto"] for x in musik}, {str(self.arbeit)})
        self.assertEqual(musik[1]["argv"][musik[1]["argv"].index("--resume") + 1], "sitzung-1")
        self.assertIn("teil.txt", self.fern_datei("berichte/a-1.md"))
        self.assertEqual(w.zustand.laeufe_heute("musik"), 2)

    def test_limit_ohne_uhrzeit_wartet_auf_mich(self):
        for bis in ("", "nur-text", "5"):
            with self.subTest(bis=bis):
                kennung = "a-" + (bis or "leer")
                self.limit("", bis)
                self.senden(kennung)
                self.w.runde()
                self.assertEqual(self.status(kennung)["status"], "wartet_auf_kontingent")
                self.assertNotIn("kontingent_bis", self.status(kennung))
                self.limit("", None)
                self.w.runde()
                self.assertEqual(self.status(kennung)["status"], "wartet_auf_kontingent")
                self.assertEqual(self.befehl("ja")[0], 0)
                self.w.runde()
                self.assertEqual(self.status(kennung)["status"], "fertig")

    def test_fehlendes_konto_faellt_nie_auf_standard_zurueck(self):
        self.senden("a-1", projekt="musik")
        self.w.runde()
        self.k.projekte["musik"].konto = ""
        del self.k.konten["arbeit"]
        self.senden("a-2", projekt="musik", fortsetzung_von="a-1")
        self.w.runde()
        self.assertEqual(self.status("a-2")["status"], "abgelehnt")
        self.assertEqual(len(self.laeufe()), 1)

    def test_konto_add(self):
        code, text = self.befehl("konto", "add", "privat")
        self.assertEqual(code, 0, text)
        neu = konfig.laden()
        self.assertTrue((Path(neu.konten["privat"].ordner) / "angemeldet").exists())
        self.k = neu
        da = self.tmp / "heim" / ".claude-work"
        da.mkdir()
        (da / ".credentials.json").write_text("geheim")
        (da / "angemeldet").touch()
        code, text = self.befehl("konto", "add", "extra", eingaben=["ja"])
        self.assertEqual(konfig.laden().konten["extra"].ordner, str(da))
        self.assertNotIn("geheim", text)
        self.assertEqual(sorted(p.name for p in da.iterdir()), [".credentials.json", "angemeldet"])
        self.k = konfig.laden()
        self.assertEqual(self.befehl("projekt", "konto", "spiel", "extra")[0], 0)
        self.assertEqual(konfig.laden().projekte["spiel"].konto, "extra")

    def test_rein_nutzt_konto_des_auftrags(self):
        self.senden("a-1", projekt="musik")
        self.w.runde()
        self.k.projekte["musik"].konto = ""
        code, text = self.befehl("rein", eingaben=["ja", "ja"])
        self.assertEqual(code, 0, text)
        self.assertIn(f"konto={self.arbeit}", g(self.k.projekte["musik"].pfad, "show", "werkbote/a-1:von-hand.txt"))

    def test_festes_modell(self):
        self.assertEqual(self.befehl("projekt", "modell", "spiel", "sonnet")[0], 0)
        self.k.projekte["spiel"].modell = "sonnet"
        self.senden("a-1")
        self.senden("a-2", projekt="musik")
        self.w.runde()
        argv = {Path(x["cwd"]).name: x["argv"] for x in self.laeufe()}
        self.assertEqual(argv["a-1"][argv["a-1"].index("--model") + 1], "sonnet")
        self.assertNotIn("--model", argv["a-2"])
        self.k.projekte["spiel"].modell = "-boese"
        with self.assertRaises(KonfigFehler):
            self.k.pruefen()


class Sprachen(Basis):
    def test_erkennung(self):
        faelle = [({}, "en"), ({"LANG": "de_DE.UTF-8"}, "de"), ({"LANG": "de"}, "de"), ({"LANG": "C.UTF-8"}, "en"), ({"LANG": "fr_FR"}, "en"),
                  ({"LANG": "en_US", "LANGUAGE": "de:en"}, "de"), ({"LANG": "de_DE", "LC_MESSAGES": "en_GB"}, "en"), ({"LANG": "", "LC_ALL": ""}, "en"),
                  ({"LC_ALL": "de_AT@euro", "LC_MESSAGES": "en_US", "LANG": "en_US"}, "de"), ({"LANGUAGE": "", "LANG": "de_CH"}, "de")]
        for umgebung, erwartet in faelle:
            with self.subTest(umgebung), mock.patch.dict(os.environ, umgebung):
                for v in sprache.VARIABLEN:
                    if v not in umgebung:
                        os.environ.pop(v, None)
                self.assertEqual(sprache.erkennen(), erwartet)

    def test_alle_sprachen_haben_dieselben_schluessel_und_platzhalter(self):
        def platzhalter(text):
            return set(re.findall(r"{(\w+)}|@([A-Z]+)@", text))
        vorlage = sprache.texte("en")
        dateien = []
        for code in sprache.verfuegbar():
            texte = sprache.texte(code)
            self.assertEqual(set(texte), set(vorlage), code)
            for n, text in texte.items():
                self.assertTrue(text.strip(), n)
                self.assertEqual(platzhalter(text), platzhalter(vorlage[n]), f"{code}: {n}")
            dateien.append(texte["anleitung_datei"])
        self.assertEqual(len(dateien), len(set(dateien)))

    def test_code_benutzt_nur_vorhandene_texte_mit_richtigen_werten(self):
        benutzt = set()
        for datei in Path(cli.__file__).parent.glob("*.py"):
            for n in ast.walk(ast.parse(datei.read_text())):
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "t" and n.args and isinstance(n.args[0], ast.Constant):
                    name = n.args[0].value
                    benutzt.add(name)
                    self.assertIn(name, sprache.texte("en"))
                    self.assertEqual({k.arg for k in n.keywords}, set(re.findall(r"{(\w+)}", sprache.texte("en")[name])), name)
        frei = {n for n in sprache.texte("en") if not n.startswith(("status_", "anleitung"))} - benutzt
        self.assertEqual(frei, set())

    def test_fehlender_text_erscheint_englisch(self):
        sprache.setzen("de")
        with mock.patch.dict(sprache.texte("de")):
            del sprache.texte("de")["uebernommen"]
            self.assertEqual(sprache.t("uebernommen"), "Taken over.")

    def test_befehle_gelten_immer_in_beiden_sprachen(self):
        p = cli.parser()
        paare = [("ja", "yes"), ("nein", "no"), ("nimm", "take"), ("stopp", "stop"), ("weiter", "resume"), ("rein", "open"), ("hilfe", "help"),
                 ("sprache", "language"), ("projekt liste", "project list"), ("projekt add", "project add"), ("konto liste", "account list"),
                 ("konto add x", "account add x"), ("dienst an", "service on"), ("projekt modell x", "project model x"), ("zeig", "show")]
        for lang in ("de", "en"):
            sprache.setzen(lang)
            for a, b in paare:
                self.assertIs(p.parse_args(a.split()).funktion, p.parse_args(b.split()).funktion, (a, b))
        for wort in ("ja", "yes", "J", "Y"):
            self.assertTrue(cli.ist_ja(wort))

    def test_dienst_an_und_on(self):
        for wort, ziel in (("an", "an"), ("on", "an"), ("aus", "aus"), ("off", "aus")):
            with mock.patch.object(cli.dienst, ziel, return_value=None) as f, mock.patch.object(cli.dienst, "laeuft", return_value=False):
                code, text = self.befehl("dienst", wort)
                self.assertEqual(code, 0)
                self.assertIn("Der Dienst läuft" if ziel == "an" else "Der Dienst ist aus", text)
            f.assert_called_once()

    def test_sprache_fest_einstellen(self):
        code, text = self.befehl("sprache", "en")
        self.assertEqual((code, text), (0, "Language: en\n"))
        self.k = konfig.laden()
        self.assertIn("You only need one word", self.befehl("hilfe")[1])
        self.assertIn("Available", self.befehl("sprache", "xx")[1])
        self.assertEqual(self.befehl("language", "auto")[0], 0)
        self.k = konfig.laden()
        self.assertIn("Du brauchst nur ein Wort", self.befehl("help")[1])

    def test_wechsel_wirkt_im_laufenden_werkbote(self):
        konfig.speichern(self.k)
        w = self.werkbote(neu_laden=konfig.laden)
        self.senden("a-1")
        w.runde()
        self.k.sprache = "en"
        konfig.speichern(self.k)
        self.senden("a-2")
        w.runde()
        self.assertIn("# Bericht", self.fern_datei("berichte/a-1.md"))
        self.assertIn("# Report", self.fern_datei("berichte/a-2.md"))
        self.assertEqual(self.status("a-2")["status"], "fertig")

    def test_anleitungen_in_beiden_sprachen(self):
        from werkbote.texte import anleitungen
        a = anleitungen("main", ["claude/*"], 5)
        self.assertEqual(set(a), {"ANLEITUNG_FUER_CLAUDE.md", "GUIDE_FOR_CLAUDE.md"})
        for text in a.values():
            self.assertNotRegex(text, r"@[A-Z]+@")
            for wort in ("fortsetzung_von", *("wartet_auf_freigabe in_warteschlange laeuft wartet_auf_kontingent fertig fehler abgelehnt unterbrochen".split()),
                         "auftraege/", "berichte/", "projekte.json", "`nr`", "kontingent_bis", "main", "claude/*"):
                self.assertIn(wort, text)

    def test_dienstdatei_uebernimmt_sprache(self):
        with mock.patch.dict(os.environ, {"LC_ALL": "de_DE.UTF-8"}):
            self.assertIn('Environment="LC_ALL=de_DE.UTF-8"', cli.dienst.inhalt())


class OhneSprache(Basis):
    """Ein ganzer Durchgang auf einem System ohne gesetzte Sprache: alles Englisch, nichts Deutsches dazwischen."""
    lang = ""
    DEUTSCH = re.compile(r"[äöüßÄÖÜ]|\b(Auftrag|Projekt|nicht|wird|Bericht|Grund|Konto|Ordner|ist|und|mit|ja|nein|nimm|stopp|weiter|Dauer|Nummer|Keine)\b")

    def pruefe(self, text):
        text = re.sub(r"`[^`]*`|```.*?```|SCHREIBEN|FEHLSCHLAG|## Ziel|Ein Titel|von-hand|spiel|Ich fange an\.|Erledigt.*|Welche Farbe\?", "", text, flags=re.S)
        self.assertIsNone(self.DEUTSCH.search(text), text)

    def test_durchgang(self):
        self.k.projekte["spiel"].betrieb = "nachfragen"
        self.senden("a-1")
        self.senden("a-2", profil="gibtsnicht")
        self.senden("a-3")
        self.w.runde()
        for args, eingaben in ((["yes", "1"], ["yes"]), (["no", "3"], []), ([], [""]), (["status"], []), (["help", "all"], []), (["project", "list"], [])):
            code, text = self.befehl(*args, eingaben=eingaben)
            self.assertEqual(code, 0, text)
            self.pruefe(text.replace("## Ziel", ""))
        self.w.runde()
        self.assertEqual([self.status(i)["status"] for i in ("a-1", "a-2", "a-3")], ["fertig", "abgelehnt", "abgelehnt"])
        for i in ("a-1", "a-2"):
            self.pruefe(self.fern_datei(f"berichte/{i}.md"))
            self.pruefe(self.status(i).get("grund", ""))
        self.pruefe("\n".join(self.ausgabe))
        for args in (["take", "99"], ["quatsch"], ["account", "list"], ["open", "1"], ["show", "1"], ["take", "1"]):
            eingaben = ["no"] if args[0] in ("open", "take") else []
            try:
                self.pruefe(self.befehl(*args, eingaben=eingaben)[1].replace("quatsch", ""))
            except SystemExit:
                pass


class Rechte(Basis):
    def test_keine_zusaetzlichen_rechte(self):
        self.assertEqual(claude.freigaben(self.k.profile["bauen"], self.k.projekte["spiel"]), ["Bash(make test)"])


class Pruefung(Basis):
    """Ergebnisse der Codeprüfung von 0.3.0. Jeder Test schlägt ohne die jeweilige Korrektur fehl."""

    def einstellung(self, n=0):
        argv = self.laeufe()[n]["argv"]
        return json.loads(argv[argv.index("--settings") + 1])

    def test_1_titel_ist_nie_ein_befehl(self):
        for n, titel in enumerate(("/config", "/model", "  /config", "!ls", "#x")):
            self.senden(f"a-{n}", titel=titel, text="theme=light")
        self.senden("b-1", titel="/config", text="theme=light", fortsetzung_von="a-0")
        self.w.runde()
        self.assertEqual(len(self.laeufe()), 6)
        for lauf in self.laeufe():
            self.assertRegex(lauf["stdin"], r"\ATask from the Werkbote mailbox:\n\n")
            self.assertIn("--disable-slash-commands", lauf["argv"])

    def test_1_auch_nach_kontingent_pause(self):
        Path(f"{self.log}.limit").write_text("")
        self.senden("a-1", titel="/config")
        self.w.runde()
        Path(f"{self.log}.limit").unlink()
        self.w.zustand.signal("weiter", "a-1")
        self.w.runde()
        self.assertTrue(self.laeufe()[1]["stdin"].startswith("(Note from Werkbote"))

    def test_2_home_ist_gesperrt(self):
        werkzeug = self.tmp / "heim" / "werkzeug"
        werkzeug.mkdir()
        self.k.projekte["spiel"].lesbar = ["~/werkzeug"]
        self.senden("a-1")
        self.senden("a-2", profil="lesen")
        self.w.runde()
        for n in (0, 1):
            self.assertTrue(self.einstellung(n)["permissions"]["blockReadsOutsideWorkingDirectories"])
            self.assertFalse(self.einstellung(n)["autoMemoryEnabled"])
        fs = self.einstellung()["sandbox"]["filesystem"]
        for ort in ("~/", "/home", "/var/home", "/tmp", "/run/user"):
            self.assertIn(ort, fs["denyRead"])
        self.assertEqual(fs["allowRead"], [str(werkzeug)])

    def test_2_geheimes_laesst_sich_nicht_freigeben(self):
        heim = self.tmp / "heim"
        (heim / ".ssh").mkdir()
        (heim / ".codex").mkdir()
        os.symlink(heim / ".ssh", heim / "harmlos")
        for ort in ("~/.ssh", "~/.ssh/id", "~/.codex", "~/", str(heim), "/", str(self.tmp), "~/.config", "~/.local/share", "~/.claude", "~/.claude-x/..",
                    "~/harmlos", "~/werk*", "relativ", "~/.local/share/werkbote/protokolle", str(self.daten)):
            self.k.projekte["spiel"].lesbar = [ort]
            with self.assertRaises(KonfigFehler, msg=ort):
                self.k.pruefen()
        self.k.projekte["spiel"].lesbar = ["~/.local/bin", "~/.nvm", "/home/linuxbrew/.linuxbrew"]
        self.k.pruefen()

    def test_2_symlink_wechsel_kurz_vor_start(self):
        self.k.projekte["spiel"].lesbar = ["~/werkzeug"]
        (self.tmp / "heim" / ".ssh").mkdir()
        os.symlink(self.tmp / "heim" / ".ssh", self.tmp / "heim" / "werkzeug")
        self.senden("a-1")
        self.w.runde()
        self.assertEqual(self.laeufe(), [])
        self.assertEqual(self.status("a-1")["status"], "fehler")
        self.assertNotIn("temp", self.w.zustand.lesen("a-1"))

    def test_2_jeder_auftrag_hat_eigenen_temp_ordner(self):
        self.senden("a-1")
        self.senden("a-2")
        self.w.runde()
        orte = [x["tmp"] for x in self.laeufe()]
        self.assertEqual(len(set(orte)), 2)
        self.assertFalse(any(Path(o).exists() for o in orte))

    def test_2_projekt_add_schlaegt_werkzeug_vor(self):
        ort = self.tmp / "heim" / "werkzeug" / "bin"
        ort.mkdir(parents=True)
        (ort / "bau").write_text("#!/bin/sh\n")
        (ort / "bau").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{ort}:{os.environ['PATH']}"}):
            code, text = self.befehl("projekt", "add", str(self.projekt), eingaben=["neu", "", "bau test", "", "nachfragen", "ja"])
        self.assertEqual(code, 0, text)
        self.assertEqual(konfig.laden().projekte["neu"].lesbar, [str(ort.parent)])

    def test_nicht_angemeldet_nennt_naechsten_schritt(self):
        self.senden("a-1", text="ABGEMELDET")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fehler")
        self.assertIn("werkbote doctor", self.status("a-1")["grund"])

    def test_werkzeugfrage_kommt_nur_einmal(self):
        ort = self.tmp / "heim" / "werkzeug" / "bin"
        ort.mkdir(parents=True)
        (ort / "bau").write_text("#!/bin/sh\n")
        (ort / "bau").chmod(0o755)
        os.symlink(self.tmp / "heim" / "werkzeug", self.tmp / "heim" / "verweis")  # wie /home -> /var/home
        with mock.patch.dict(os.environ, {"PATH": f"{self.tmp}/heim/verweis/bin:{os.environ['PATH']}"}):
            for antwort in ("ja", "nein"):
                code, text = self.befehl("projekt", "add", str(self.projekt), eingaben=["p" + antwort, "", "bau a", "bau b", "", "nachfragen", antwort])
                self.assertEqual(code, 0, text)
                self.k = konfig.laden()
        self.assertEqual(self.k.projekte["pnein"].lesbar, [])
        self.assertEqual(len(self.k.projekte["pja"].lesbar), 1)

    def test_menue_im_home_fragt_nach_dem_ordner(self):
        self.k.projekte.clear()
        alt = os.getcwd()
        os.chdir(self.tmp / "heim")
        self.addCleanup(os.chdir, alt)
        code, text = self.befehl(eingaben=["1", str(self.projekt), "", "", "make test", "", "nachfragen", "x"])
        self.assertEqual(code, 0, text)
        self.assertIn("spiel", konfig.laden().projekte)

    def test_einrichtung_sagt_wenn_claude_nicht_angemeldet_ist(self):
        with mock.patch.object(cli.shutil, "which", side_effect=lambda n: FALSCH if n in ("claude", FALSCH) else None):
            self.assertIn("noch nicht angemeldet", self.befehl("init", eingaben=["", "ja"])[1])
            (self.tmp / "heim" / ".claude").mkdir()
            (self.tmp / "heim" / ".claude" / "angemeldet").touch()
            self.assertNotIn("noch nicht angemeldet", self.befehl("init", eingaben=["", "ja"])[1])

    def test_3_keine_einstellungen_von_ausserhalb(self):
        self.senden("a-1")
        self.w.runde()
        argv = self.laeufe()[0]["argv"]
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")

    def test_4_umgebung_ist_eine_kurze_liste(self):
        geheim = {"OPENAI_API_KEY": "x", "GEMINI_API_KEY": "x", "MEIN_TOKEN": "x", "SSH_AUTH_SOCK": "x", "DBUS_SESSION_BUS_ADDRESS": "x", "ERLAUBT": "x"}
        self.k.projekte["spiel"].umgebung.append("ERLAUBT")
        self.senden("a-1")
        with mock.patch.dict(os.environ, geheim):
            self.w.runde()
        env = set(self.laeufe()[0]["env"])
        self.assertEqual(env & set(geheim), {"ERLAUBT"})
        self.assertTrue({"HOME", "PATH", "LANG"} <= env)
        self.assertEqual({n for n in env if not (n in schutz.UMGEBUNG or n.startswith("LC_"))}, {"ERLAUBT", "CLAUDE_CODE_TMPDIR"})
        for name in ("CLAUDE_CONFIG_DIR", "LD_PRELOAD", "A B", "X=1"):
            self.k.projekte["spiel"].umgebung = [name]
            with self.assertRaises(KonfigFehler):
                self.k.pruefen()

    def test_sitzungstoken_bleibt_befehlen_verborgen(self):
        self.senden("a-1")
        self.w.runde()
        e = self.einstellung()
        verborgen = {v["name"] for v in e["sandbox"]["credentials"]["envVars"] if v["mode"] == "deny"}
        self.assertLessEqual({"CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET"}, verborgen)
        self.assertEqual(e["crossSessionInbound"], "refuse")
        self.assertNotIn("allowAllUnixSockets", e["sandbox"]["network"])

    def test_5_alte_auftraege_kosten_nichts(self):
        (self.web / "auftraege").mkdir()
        for n in range(60):
            (self.web / "auftraege" / f"a-{n}.md").write_text(auftrag(f"a-{n}", text=f"Nummer {n}"))
        self.web_push("auftraege")
        aufrufe = []
        echt = post.git

        def zaehlen(*args, **kw):
            aufrufe.append(args[0])
            return echt(*args, **kw)
        with mock.patch.object(post, "git", zaehlen):
            self.w.post.holen()
            erst = self.w.post.auftraege()
            self.assertLess(len(aufrufe), 12)
            aufrufe.clear()
            self.assertEqual(self.w.post.auftraege(), erst)
            self.assertNotIn("ls-tree", aufrufe)
        self.assertEqual({n: next(iter(f.values())).decode().split()[-1] for n, f in erst.items()}, {f"a-{n}": str(n) for n in range(60)})
        self.senden("a-neu")
        self.w.post.holen()
        self.assertIn("a-neu", self.w.post.auftraege())

    def test_6_oeffentlich_haelt_an_netzfehler_nicht(self):
        with mock.patch.object(post, "sichtbarkeit", return_value="unbekannt"):
            self.w.privat_pruefen()
        self.assertFalse(self.w.post.gesperrt)
        with mock.patch.object(post, "sichtbarkeit", return_value="oeffentlich"):
            self.w.privat_pruefen()
        self.senden("a-1")
        self.w.runde()
        self.w.post.ablegen("status/x.json", "{}")
        self.w.post.hochladen()
        self.assertEqual(self.laeufe(), [])
        self.assertIsNone(self.w.zustand.lesen("a-1"))
        self.assertIsNone(self.fern_datei("status/x.json"))
        with mock.patch.object(post, "sichtbarkeit", return_value="unbekannt"):
            self.w.privat_pruefen()
        self.assertTrue(self.w.post.gesperrt)
        with mock.patch.object(post, "sichtbarkeit", return_value="privat"):
            self.w.privat_pruefen()
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fertig")

    def test_6_dienst_prueft_regelmaessig(self):
        self.k.abfrage_sekunden = 1
        with mock.patch.object(ablauf, "PRUEFABSTAND", 0.1), mock.patch.object(post, "sichtbarkeit", return_value="oeffentlich"):
            t = threading.Thread(target=self.w.schleife)
            t.start()
            self.addCleanup(lambda: (self.w.stopp.set(), t.join(20)))
            self.bis(lambda: self.w.post.gesperrt)
        self.assertTrue(any("ÖFFENTLICH" in z for z in self.ausgabe))

    def test_7_volle_platte_beendet_den_dienst_nicht(self):
        self.k.abfrage_sekunden = 1
        echt, kaputt = self.w.abholen, [1, 1]

        def voll():
            if kaputt:
                kaputt.pop()
                raise OSError(28, "No space left on device")
            echt()
        self.senden("a-1")
        with mock.patch.object(self.w, "abholen", voll), mock.patch.object(self.w.stopp, "wait", side_effect=lambda s: time.sleep(0.05)):
            t = threading.Thread(target=self.w.schleife)
            t.start()
            self.addCleanup(lambda: (self.w.stopp.set(), t.join(20)))
            self.bis(lambda: self.fern_datei("status/a-1.json") and self.status("a-1")["status"] == "fertig")
        self.assertTrue(any("No space left" in z for z in self.ausgabe))

    def test_7_ergebnis_wird_nachgeholt(self):
        echt, fehler = zustand.schreibe_atomar, [1, 1, 1]

        def voll(pfad, inhalt):
            if fehler and pfad.name == "a-1.json" and ('"fertig"' in str(inhalt) or '"fehler"' in str(inhalt)):
                fehler.pop()
                raise OSError(28, "No space left on device")
            echt(pfad, inhalt)
        self.senden("a-1")
        with mock.patch.object(zustand, "schreibe_atomar", voll):
            self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "fehler")
        self.assertIn("nicht speichern", self.status("a-1")["grund"])
        self.assertEqual(len(self.laeufe()), 1)

    def test_7_beschaedigte_dateien(self):
        self.senden("a-1")
        self.senden("a-2")
        self.w.runde()
        (self.daten / "auftraege" / "a-1.json").write_text('{"id": "a-1", "sta')
        (self.daten / "nummern.json").write_text("")
        w = self.werkbote()
        w.nach_absturz()
        self.senden("a-3")
        w.runde()
        self.assertEqual(self.status("a-1")["status"], "unterbrochen")
        self.assertEqual([self.status(i)["status"] for i in ("a-2", "a-3")], ["fertig", "fertig"])
        self.assertEqual(len(self.laeufe()), 3)
        self.assertEqual(len(list((self.daten / "beschaedigt").iterdir())), 2)
        self.assertEqual(self.status("a-2")["nr"], 2)
        self.assertEqual(len({z["nr"] for z in w.zustand.alle()}), 3)
        self.assertEqual(len(self.laeufe()), 3)
        w = self.werkbote()
        w.nach_absturz()
        w.runde()
        self.assertEqual(len(self.laeufe()), 3)

    def test_7_beschaedigtes_nein_wird_neu_gefragt(self):
        self.senden("a-1")
        (self.daten / "freigaben").mkdir(parents=True)
        (self.daten / "freigaben" / "a-1.json").write_text("{kaputt")
        self.w.runde()
        self.assertEqual(self.status("a-1")["status"], "wartet_auf_freigabe")
        self.assertEqual(self.laeufe(), [])

    def test_8_hinweis_bei_unfertigen(self):
        self.senden("a-1", text="FEHLSCHLAG SCHREIBEN")
        self.senden("a-2")
        self.w.runde()
        self.assertIn("ACHTUNG: Auftrag 1 ist nicht sauber", self.befehl("nimm", "1", eingaben=["nein"])[1])
        self.assertNotIn("ACHTUNG", self.befehl("nimm", "2", eingaben=["nein"])[1])
        self.assertEqual(self.befehl("nimm", "1", eingaben=["ja"])[0], 0)

    def test_9_weitere_token(self):
        for t in ("ya29." + "a0Af" * 10, "glsa_" + "A1b2" * 8 + "_abcd1234", "1//0" + "g" * 40, "GOCSPX-" + "x" * 28, "SG." + "a" * 22 + "." + "b" * 43,
                  "https://hooks.slack.com/services/" + "T000/B000/" + "x" * 24, "123456789:AA" + "h" * 33, "dop_v1_" + "a" * 64, "gsk_" + "a" * 40,
                  "xai-" + "b" * 40, "hvs." + "c" * 30, "shpat_" + "a" * 32, "AccountKey=" + "Z" * 40, "lin_api_" + "a" * 40, "dckr_pat_" + "a" * 27):
            self.assertIn("[ENTFERNT]", filtern(f"x {t} y"), t)
            self.assertNotIn(t[-12:], filtern(f"x {t} y"))

    def test_9_eigene_mailadressen(self):
        (self.tmp / "heim" / ".gitconfig").write_text("[user]\n email = Ich.Selbst@example.org\n")
        g(self.projekt, "config", "user.email", "projekt@example.org")
        self.senden("a-1", text="MAIL ich.selbst@example.org projekt@example.org andere@example.org SCHREIBEN")
        self.w.runde()
        bericht = self.fern_datei("berichte/a-1.md")
        self.assertNotIn("ich.selbst", bericht.lower())
        self.assertNotIn("projekt[@ ]example.org", bericht)
        self.assertIn("andere[@ ]example.org", bericht)
        self.assertNotIn("selbst", filtern("Von ich.selbst@EXAMPLE.org", ["Ich.Selbst@example.org"]))


class Aufraeumen(Basis):
    def test_projekt_weg(self):
        self.senden("a-1")
        self.senden("a-2", text="HAENGEN")
        t = self.im_hintergrund()
        self.warte_auf_lauf()
        code, text = self.befehl("projekt", "weg", "spiel")
        self.assertEqual(code, 1)
        self.assertIn("[2]", text)
        self.w.zustand.signal("stopp", "a-2")
        t.join(20)
        vorher = sorted(p.name for p in self.projekt.iterdir())
        code, text = self.befehl("projekt", "weg", "spiel", eingaben=["nein"])
        self.assertIn("[1]", text)
        self.assertIn("spiel", konfig.laden().projekte)
        self.assertEqual(self.befehl("project", "remove", "spiel", eingaben=["ja"])[0], 0)
        self.assertNotIn("spiel", konfig.laden().projekte)
        self.assertNotIn("spiel", self.fern_datei("projekte.json"))
        self.assertEqual(sorted(p.name for p in self.projekt.iterdir()), vorher)
        self.assertIn("werkbote/a-1", g(self.projekt, "branch"))

    def test_konto_weg(self):
        ordner = self.tmp / "heim" / "konto"
        ordner.mkdir()
        (ordner / ".credentials.json").write_text("bleibt")
        self.k.konten["arbeit"] = Konto(str(ordner))
        self.k.projekte["spiel"].konto = "arbeit"
        code, text = self.befehl("konto", "weg", "arbeit")
        self.assertEqual(code, 1)
        self.assertIn("spiel", text)
        self.k.projekte["spiel"].konto = ""
        self.assertEqual(self.befehl("account", "remove", "arbeit")[0], 0)
        self.assertEqual(konfig.laden().konten, {})
        self.assertEqual((ordner / ".credentials.json").read_text(), "bleibt")

    def drei(self):
        self.senden("a-1", text="nichts")
        self.senden("a-2")
        self.senden("a-3", fortsetzung_von="a-2")
        self.w.runde()

    def dateien(self, kennung):
        return [p for p in self.daten.rglob(f"{kennung}*") if "post.git" not in p.parts]

    def test_nichts_ohne_ja_und_offenes_nur_mit_eigener_frage(self):
        self.drei()
        vorher = sorted(map(str, self.daten.rglob("*")))
        code, text = self.befehl("aufraeumen", eingaben=["nein", "nein"])
        self.assertIn("NICHT übernommen", text)
        self.assertEqual(sorted(p for p in map(str, self.daten.rglob("*")) if "belegt" not in p), sorted(p for p in vorher if "belegt" not in p))
        self.assertEqual(self.befehl("aufraeumen", eingaben=["ja", "nein", "nein"])[0], 0)
        self.assertEqual([p.parent.name for p in self.dateien("a-1")], ["auftraege"])
        self.assertIn("werkbote/a-2", g(self.projekt, "branch"))
        self.assertNotIn("werkbote/a-1", g(self.projekt, "branch"))
        code, text = self.befehl("cleanup", eingaben=["ja", "nein"])
        self.assertEqual(code, 0, text)
        self.assertNotIn("werkbote/a-2", g(self.projekt, "branch"))
        self.assertEqual(g(self.projekt, "worktree", "list").count("\n"), 0)
        self.assertEqual(g(self.projekt, "status", "--porcelain"), "")
        self.assertIsNotNone(self.fern_datei("berichte/a-1.md"))
        self.assertIn("schon aufgeräumt", self.befehl("zeig", "1")[1])
        self.assertIn("nichts aufzuräumen", self.befehl("aufraeumen")[1])

    def test_uebernommenes_braucht_keine_eigene_frage(self):
        self.senden("a-1")
        self.w.runde()
        self.befehl("nimm", "1", eingaben=["ja"])
        code, text = self.befehl("aufraeumen", eingaben=["ja", "nein"])
        self.assertEqual(code, 0, text)
        self.assertTrue((self.projekt / "neu.txt").exists())

    def test_geloeschte_starten_nie_wieder_und_nummern_bleiben_vergeben(self):
        self.drei()
        kopie = {i: (self.web / "auftraege" / f"{i}.md").read_text() for i in ("a-1", "a-2", "a-3") if (self.web / "auftraege" / f"{i}.md").exists()}
        self.assertEqual(self.befehl("aufraeumen", eingaben=["ja", "ja", "ja"])[0], 0)
        for i in ("a-1", "a-2", "a-3"):
            self.assertIsNone(self.fern_datei(f"auftraege/{i}.md"))
            self.assertIsNone(self.fern_datei(f"status/{i}.json"))
        for i, text in kopie.items():
            self.senden(i, inhalt=text)
        self.senden("b-1", text="nichts")
        w = self.werkbote()
        w.runde()
        self.assertEqual(len(self.laeufe()), 4)
        self.assertEqual(self.status("b-1")["nr"], 4)
        self.assertIsNone(self.fern_datei("status/a-1.json"))
        self.daten.rename(self.tmp / "alt")  # auch nach einer Neuinstallation nicht
        self.werkbote().runde()
        self.assertEqual(len(self.laeufe()), 4)

    def test_tageslimit_bleibt_nach_dem_aufraeumen(self):
        self.k.projekte["spiel"].tageslimit = 1
        self.senden("a-1", text="nichts")
        self.w.runde()
        self.befehl("aufraeumen", eingaben=["ja", "ja"])
        self.senden("a-2")
        self.werkbote().runde()
        self.assertEqual(self.status("a-2")["status"], "wartet_auf_freigabe")

    def test_im_laufenden_werkbote_und_nur_bei_unveraendertem_stand(self):
        self.drei()
        self.k.abfrage_sekunden = 1
        w = self.werkbote()
        self.assertTrue(w.zustand.sperren())
        t = threading.Thread(target=w.schleife)
        t.start()
        self.addCleanup(lambda: (w.stopp.set(), t.join(20), w.zustand.entsperren()))
        ordner = Path(w.zustand.lesen("a-2")["ordner"])
        code, text = self.befehl("aufraeumen", eingaben=["ja", "nein", "ja"])
        self.assertEqual(code, 0, text)
        self.bis(lambda: self.fern_datei("auftraege/a-1.md") is None)
        self.assertTrue(w.zustand.lesen("a-1")["geloescht"])

        def antwort(frage_text):
            if "NICHT" in frage_text:
                (ordner / "inzwischen.txt").write_text("neu")
                return "ja"
            return "nein"
        konfig.speichern(self.k)
        with mock.patch("builtins.input", side_effect=antwort), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.haupt(["aufraeumen"]), 1)
        self.assertTrue((ordner / "inzwischen.txt").exists())

    def test_gebrauchtes_bleibt(self):
        self.senden("a-1")
        self.w.runde()
        self.senden("a-2", fortsetzung_von="a-1", text="HAENGEN")
        t = self.im_hintergrund()
        self.warte_auf_lauf()
        self.assertIn("nichts aufzuräumen", self.befehl("aufraeumen")[1])
        self.assertIsNotNone(self.w.wegraeumen(["a-1"], "", False))
        self.w.stopp.set()
        t.join(20)

    def test_aehnliche_ids_und_tage(self):
        self.senden("a-1", text="nichts")
        self.senden("a-1-5")
        self.w.runde()
        self.assertIn("nichts aufzuräumen", self.befehl("aufraeumen", "3")[1])
        self.assertEqual(self.befehl("aufraeumen", "x")[0], 1)
        self.befehl("aufraeumen", eingaben=["ja", "nein", "nein"])
        self.assertTrue((self.daten / "protokolle" / "a-1-5.jsonl").exists())
        self.assertFalse((self.daten / "protokolle" / "a-1.jsonl").exists())

    def test_englisch(self):
        self.drei()
        self.k.sprache = "en"
        code, text = self.befehl("cleanup", eingaben=["yes", "no", "no"])
        self.assertEqual(code, 0)
        self.assertIn("Cleaned up: 1 tasks.", text)


if __name__ == "__main__":
    unittest.main()
