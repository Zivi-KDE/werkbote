# Werkbote

*[English version](README.md)*

Werkbote verbindet Claude im Web mit Claude Code auf deinem PC. Claude im Web legt einen Auftrag in ein privates
GitHub-Repo, den Briefkasten. Werkbote holt ihn ab, startet Claude Code im passenden Projekt und legt einen Bericht
zurück. Claude im Web liest den Bericht und schickt bei Bedarf den nächsten Auftrag.

![Übersicht mit einem laufenden und einem wartenden Auftrag](bilder/uebersicht-de.png)

Es gibt keinen Tunnel, keinen offenen Port und keinen eigenen Server, nur ausgehende Git-Verbindungen.

> Inoffizielles Projekt, nicht mit Anthropic verbunden.

> **Beta.** Werkbote ist neu und lief bisher nur auf einem Rechner. Der automatische Start nach einem Neustart
> (`werkbote dienst an`) ist noch nicht getestet. Sieh nach einem Neustart mit `werkbote` nach, ob es läuft.

## Voraussetzungen

- Linux mit Python ab 3.11 und Git. Entwickelt und ausprobiert auf Bazzite (Fedora Atomic).
- [Claude Code](https://code.claude.com/docs) ab 2.1.259.
- `bwrap` und `socat` für die Sandbox.
- Claude Code angemeldet: Starte einmal `claude` und folge der Anmeldung.
- [uv](https://docs.astral.sh/uv/) für die Installation.
- [GitHub CLI](https://cli.github.com/), angemeldet mit `gh auth login`. Werkbote nutzt diese Anmeldung und prüft damit, ob dein
  Briefkasten privat ist. Eine andere Git-Anmeldung bei GitHub geht auch, dann kann Werkbote das aber nicht prüfen.
- Git muss deinen Namen kennen: `git config --global user.name "Dein Name"` und `git config --global user.email "du@adresse"`.
- Ein Claude im Web, das in dein privates Repo schreiben darf. Teste das zuerst mit einer kleinen Datei.

## Installation

```
git clone https://github.com/Zivi-KDE/werkbote.git
cd werkbote
uv tool install .
```

Findet dein Terminal `werkbote` danach nicht, gib `uv tool update-shell` ein und öffne ein neues Terminal. Später aktualisieren:
`git pull`, dann `uv tool install --reinstall .`. Läuft der Dienst, starte ihn neu: `werkbote dienst aus`, `werkbote dienst an`.

## Schnellstart

1. Lege den Briefkasten an, ein **privates** Repo auf GitHub: `gh repo create werkbote-post --private`. Es darf leer sein.
2. Gib `werkbote` ein. Beim ersten Mal startet die Einrichtung und fragt nach der Adresse des Briefkastens, zum Beispiel
   `https://github.com/dein-name/werkbote-post`.
3. Wechsle in deinen Projektordner und gib `werkbote projekt add` ein. Es fragt nach:
   - einem kurzen Namen und einer Beschreibung. Beides sieht Claude im Web.
   - den Testbefehlen, die Claude Code starten darf. Ohne Angabe kann es nur Dateien ändern.
   - `nachfragen` oder `automatisch`. Bei `nachfragen` gibst du jeden Auftrag mit `werkbote ja` frei. Das ist die sichere Wahl
     für den Anfang.
   - der Erlaubnis, ein Git-Repo anzulegen, falls der Ordner noch keins ist. Lege vorher eine `.gitignore` an, damit
     Zwischendateien wie `__pycache__/` nicht in den Änderungen landen.
   - der Erlaubnis, den Ordner eines Werkzeugs zu lesen, falls ein Befehl ein Programm aus deinem Home-Verzeichnis oder aus
     Homebrew nutzt.
4. Gib `werkbote` ein und wähle im Menü „starten“. Lass das Fenster offen.
5. Gib Claude im Web Zugriff auf das Briefkasten-Repo und sag Claude im Web: „Lies ANLEITUNG_FUER_CLAUDE.md im Repo werkbote-post und arbeite damit. Mein Ziel: …“
6. Ist ein Auftrag fertig, zeigt `werkbote nimm` die Änderungen und übernimmt sie in dein Projekt.

## Im Alltag

Du musst dir nur `werkbote` merken. Es zeigt, was läuft, was auf dich wartet und was fertig ist, mit einem Menü dazu.

| Befehl | Bedeutung |
|---|---|
| `werkbote` | Übersicht und Menü |
| `werkbote ja [nr]` | wartenden Auftrag ansehen und freigeben |
| `werkbote nein [nr]` | wartenden Auftrag ablehnen |
| `werkbote nimm [nr]` | Änderungen ansehen und übernehmen |
| `werkbote stopp [nr]` | einen Auftrag abbrechen, ohne Nummer alles anhalten |
| `werkbote weiter` | wieder Aufträge annehmen |
| `werkbote rein [nr]` | beendeten Auftrag als normale Claude-Code-Sitzung öffnen |
| `werkbote hilfe` | diese Befehle; alle übrigen mit `werkbote hilfe alles` |

Alle Befehle gibt es auch auf Englisch (`yes`, `no`, `take`, `stop`, `resume`, `open`, `help`), egal welche Sprache eingestellt ist.

Jeder Auftrag hat eine kurze Nummer, die nie neu vergeben wird. Ohne Nummer nimmt Werkbote den einzigen passenden
Auftrag oder lässt dich wählen.

## Mehrere Aufträge gleichzeitig

Vorgabe: 2 insgesamt, 1 pro Projekt. Mehr pro Projekt: `werkbote projekt gleichzeitig <projekt> 2`. Die Gesamtzahl steht
als `gleichzeitig` in `~/.config/werkbote/config.toml`. Fortsetzungen warten immer auf ihren Vorgänger.

## Modell und Konten

- `werkbote projekt modell <projekt> sonnet` legt ein Modell fest, `standard` hebt es auf.
- `werkbote konto add arbeit` richtet ein weiteres Claude-Konto ein, zum Beispiel um Privates und Arbeit zu trennen.
  `werkbote projekt konto <projekt> arbeit` ordnet es einem Projekt fest zu.
- Jedes Konto hat einen eigenen Ordner (`CLAUDE_CONFIG_DIR`), und die Anmeldung macht Claude Code selbst. Werkbote liest,
  kopiert und speichert keine Anmeldedaten. `~/.claude` bleibt das Standardkonto.
- Ein Auftrag aus dem Briefkasten kann weder Konto noch Modell wählen. Fortsetzungen bleiben beim Konto des ersten Auftrags.
- **Werkbote wechselt nie das Konto, wenn ein Limit erreicht ist.** Dafür gibt es auch keine Einstellung. Der Auftrag
  wartet und macht später mit demselben Konto weiter: von allein, wenn Claude Code eine Uhrzeit nennt, sonst nach
  `werkbote ja <nr>`. Projekte mit anderen Konten laufen normal weiter.

## Aufräumen

- `werkbote aufraeumen` zeigt beendete Aufträge und löscht nach deinem Ja Arbeitsordner, Branches, Protokolle und Berichte, auf
  Wunsch auch die Dateien im Briefkasten (in dessen Git-Historie bleiben sie). `werkbote aufraeumen 30` nimmt nur, was älter als
  30 Tage ist. Für nicht übernommene Änderungen fragt es jedes Mal einzeln. Gelöschte Aufträge starten nie wieder, und ihre
  Nummern werden nicht neu vergeben.
- `werkbote projekt weg <name>` nimmt ein Projekt aus Werkbote. Der Projektordner bleibt unberührt.
- `werkbote konto weg <name>` entfernt nur den Eintrag. Anmeldung und Ordner des Kontos bleiben.

## Sprache

Werkbote erkennt die Sprache aus `LC_ALL`, `LC_MESSAGES`, `LANGUAGE` und `LANG`: Deutsch bei `de…`, sonst Englisch. Fest
einstellen: `werkbote sprache de`, `en` oder `auto`. Feldnamen, Statuswerte und Ordner im Briefkasten sind immer gleich.

Eine Sprache ergänzen:

1. Kopiere `src/werkbote/sprachen/en.toml`, zum Beispiel als `fr.toml`.
2. Übersetze die Texte. Schlüssel, `{Platzhalter}` und `@MARKEN@` bleiben, wie sie sind. `anleitung_datei` braucht einen
   eigenen Dateinamen.
3. Starte `tests/parallel.sh`. Ein Test meldet fehlende Schlüssel und Platzhalter.

Mehr ist nicht nötig, Werkbote findet die Datei von selbst. Fehlt ein Text, erscheint er auf Englisch.

## Sicherheit

**Wer in deinen Briefkasten schreiben kann, kann auf deinem PC Arbeit auslösen.** Das gilt auch, wenn Claude im Web
durch einen fremden Text getäuscht wird. Das schützt dich:

- Ohne ausdrückliche Zustimmung fragt Werkbote bei jedem Auftrag nach. Den Automatikbetrieb schaltest du nur lokal
  und pro Projekt ein. Eine Freigabe gilt nur für genau diesen Inhalt.
- Aufträge nennen nur Namen aus deiner lokalen Liste, nie Pfade, Befehle oder Optionen.
- Jeder Auftrag läuft in einem eigenen Git-Worktree. In dein Projekt kommt nur, was du mit `nimm` bestätigst.
- Ein Auftrag kann keine Claude-Code-Befehle wie `/config` auslösen und das eingestellte Modell nicht ändern.
- `lesen` hat keine Befehle. `bauen` darf nur Dateien im Arbeitsordner ändern und deine eingetragenen Befehle starten.
- Befehle laufen in der Sandbox von Claude Code: kein Internet und kein Schreiben außerhalb des Arbeitsordners. Dein
  Home-Verzeichnis, `/tmp` und eingehängte Laufwerke sind auch zum Lesen gesperrt, ebenso für die Lesewerkzeuge von Claude
  Code. Startet die Sandbox nicht, bleibt `bauen` gesperrt. Auch andere Programme auf deinem PC, etwa deine übrigen
  Claude-Sitzungen, erreichen Befehle nicht.
- Braucht ein Befehl ein Werkzeug aus dem Home-Verzeichnis, gibst du genau diesen Ordner frei:
  `werkbote projekt lesbar <projekt> <ordner>`. Orte mit Zugangsdaten lassen sich nicht freigeben.
- Befehle sehen nur eine kurze Liste von Umgebungsvariablen. Weitere Namen trägst du in `~/.config/werkbote/config.toml`
  beim Projekt ein: `umgebung = ["NAME"]`.
- MCP-Server, Plugins, Skills, Hooks und das automatische Gedächtnis sind aus. Weder deine Einstellungen aus `~/.claude` noch
  die des Projekts gelten, sie können den Schutz also nicht aufweichen. Auch deine globale `CLAUDE.md` wird nicht gelesen.
- Werkbote prüft jede Stunde, ob der Briefkasten noch privat ist. Ist er öffentlich, hält es an.
- Tageslimit (20 pro Projekt) und höchstens 5 Fortsetzungen in Folge. `werkbote stopp` bricht sofort ab.
- `bypassPermissions` wird nirgends unterstützt.

Was das **nicht** leistet:

- **Der Filter für Berichte findet nicht alles.** Er entfernt bekannte Token-Muster, Werte aus `.env`-Dateien und
  deinen Home-Pfad und die E-Mail-Adressen aus deiner Git-Konfiguration. Unbekannte Formate rutschen durch.
- Die Sandbox ist laut Anthropic keine harte Sicherheitsgrenze. Befehle können weiterhin Systemdateien
  (etwa in `/etc`) und das Projekt samt Git-Historie lesen, und was sie ausgeben, kann im Bericht landen.
- `werkbote rein` öffnet eine normale Claude-Code-Sitzung. Darin gelten Sandbox, Befehlsliste und Limits nicht.
- Übernommener Code läuft später ohne Sandbox. Lies den Diff.
- Die Anmeldung schützt dein GitHub-Konto. Nutze dort Zwei-Faktor-Anmeldung.

## Grenzen

- Dein PC muss an sein.
- Bisher startet Werkbote nur Claude Code. Die Schnittstelle für andere Programme liegt in `programm.py`.
- Jeder Auftrag verbraucht Kontingent deines Claude-Abos. Ein gesetzter `ANTHROPIC_API_KEY` wird
  nicht weitergegeben. Willst du ihn nutzen, trage ihn beim Projekt unter `umgebung` ein. Dann entstehen API-Kosten.
- Befehle haben kein Internet, `npm install` klappt also nicht. Einzelne Adressen erlaubst du in
  `~/.config/werkbote/config.toml` beim Projekt mit `hosts = ["registry.npmjs.org"]`.
- Dateien, die Git ignoriert (etwa `node_modules` oder `.env`), fehlen im Arbeitsordner.
- Projekteigene Claude-Einstellungen gelten nicht. Eine `CLAUDE.md` im Projektordner liest Claude Code trotzdem.
- Ein `@` im Auftragstext kommt bei Claude Code als `[@ ]` an. Sonst könnten Aufträge fremde Dateien anhängen.
- Während eines Auftrags entsteht etwa ein Commit pro Minute im Briefkasten.

## Alternativen

- [Claude Code Remote Control](https://code.claude.com/docs/en/remote-control): offizielle Funktion. Du steuerst eine
  lokale Sitzung direkt vom Browser oder Handy. Willst du selbst mitlesen und antworten, ist das meist die bessere Wahl.
- [Kualarz/bridge](https://github.com/Kualarz/bridge): übergibt Aufträge per MCP über einen lokalen Dienst.
- [ctrlrelay](https://github.com/AInvirion/ctrlrelay): arbeitet zugewiesene GitHub-Issues ab, öffnet Pull Requests und
  fragt per Telegram nach.
- [Tandem](https://github.com/Maxmedawar/tandem): steuert laufende Agenten wie Claude Code oder Codex auf mehreren
  Rechnern aus einem Chat heraus, per MCP. Kann deutlich mehr als Werkbote.

## Entwicklung

`tests/parallel.sh` startet alle Tests in wenigen Sekunden, `python3 -m unittest` geht auch, braucht aber etwa eine Minute. Sie nutzen ein nachgebautes `claude` und verbrauchen kein Kontingent.
Lizenz: [MIT](LICENSE).
