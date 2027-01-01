#!/usr/bin/env python3
"""Nachgebautes Claude Code für Tests. Der Auftragstext steuert, was passiert."""
import json
import os
import sys
import time
from pathlib import Path

konto = os.environ.get("CLAUDE_CONFIG_DIR", "")
if sys.argv[1:2] == ["auth"]:
    marke = Path(konto or Path.home() / ".claude") / "angemeldet"
    if sys.argv[2] == "login":
        marke.touch()
    sys.exit(0 if marke.exists() else 1)
if "-p" not in sys.argv:  # normale Sitzung über 'werkbote rein'
    Path("von-hand.txt").write_text(" ".join(sys.argv[1:]) + f"\nkonto={konto}\n")
    sys.exit(0)
text = sys.stdin.read()
with open(os.environ["FALSCH_LOG"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "stdin": text, "cwd": os.getcwd(), "konto": konto, "tmp": os.environ.get("CLAUDE_CODE_TMPDIR"), "env": sorted(os.environ)}) + "\n")


def raus(**e):
    print(json.dumps({"session_id": "sitzung-1", **e}), flush=True)


raus(type="system", subtype="init")
raus(type="assistant", message={"content": [{"type": "text", "text": "Ich fange an."},
                                            {"type": "tool_use", "name": "Bash", "input": {"command": "make test"}},
                                            {"type": "tool_use", "name": "Read", "input": {"file_path": os.getcwd() + "/a.txt"}}]})
limit = Path(os.environ["FALSCH_LOG"] + ".limit" + konto.replace("/", "_"))
if limit.exists():
    Path("teil.txt").write_text("teil\n")
    bis = limit.read_text().strip()
    if bis != "nur-text":
        raus(type="rate_limit_event", rate_limit_info={"status": "rejected", **({"resetsAt": float(bis)} if bis else {})})
    raus(type="result", subtype="success", is_error=True, result="You've hit your session limit · resets 3:45pm")
    sys.exit(1)
if "ABGEMELDET" in text:
    raus(type="result", subtype="success", is_error=True, result="Not logged in · Please run /login")
    sys.exit(1)
if "TREFFEN" in text:  # wird nur fertig, wenn zwei Läufe wirklich gleichzeitig da sind
    ort = Path(os.environ["FALSCH_LOG"] + ".treffen")
    ort.mkdir(exist_ok=True)
    (ort / str(os.getpid())).touch()
    schluss = time.monotonic() + 10
    while len(list(ort.iterdir())) < 2:
        if time.monotonic() > schluss:
            sys.exit(9)
        time.sleep(0.02)
if "HAENGEN" in text:
    Path("halb.txt").write_text("halb\n")
    with open(os.environ["FALSCH_LOG"] + ".laeuft", "a") as f:
        f.write("x")
    time.sleep(120)
if "ABSTURZ" in text:
    sys.stderr.write("kaputt\n")
    sys.exit(3)
if "GITHAKEN" in text:
    import subprocess
    subprocess.run(["git", "init", "-q", "fremd"], check=True)
    Path("fremd/x").write_text("x")
if "GEHEIM" in text:
    Path(".env").write_text("API_ZUGANG=streng-vertraulich\n")
    Path("notiz.txt").write_text(f"ghp_{'a' * 36}\n{Path.home()}/privat\n")
if "SCHREIBEN" in text:
    with open("neu.txt", "a") as f:
        f.write("Zeile\n")
fehler = "FEHLSCHLAG" in text
raus(type="result", subtype="success", is_error=fehler,
     result="Limit erreicht" if fehler else (text if "MAIL" in text else "") + f"## Zusammenfassung\n\nErledigt in {os.getcwd()} streng-vertraulich ghp_{'b' * 36}\n\nWERKBOTE-QUESTIONS\n\nWelche Farbe?",
     permission_denials=[{"tool_name": "Bash", "tool_input": {"command": "curl boese"}}])
