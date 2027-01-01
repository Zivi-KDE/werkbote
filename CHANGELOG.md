# Changelog

## 0.4.1 (1. Januar 2027, Beta)

Erste öffentliche Fassung. Noch nicht getestet: der automatische Start nach einem Neustart.

- Befehle sehen das Sitzungstoken und den Nachrichten-Socket von Claude Code nicht mehr, und Aufträge nehmen keine Nachrichten
  anderer Claude-Sitzungen an.
- Die Einrichtung sagt, wenn Claude Code nicht angemeldet ist. Die Frage nach Werkzeug-Ordnern kommt nur noch einmal.
- Im Home-Verzeichnis fragt der Menüpunkt zum Freigeben nach dem Projektordner.
- READMEs: vollständige Voraussetzungen und Schritte für neue Nutzer.

## 0.4.0 (unveröffentlicht)

Sicherheit, nach einer Codeprüfung:

- Ein Auftragstitel wie `/config` konnte Claude-Code-Befehle auslösen. Jetzt steht immer eine feste Zeile davor, und
  Befehle sind abgeschaltet.
- Befehle und Lesewerkzeuge sehen das Home-Verzeichnis nicht mehr. Ausnahmen pro Projekt mit `werkbote projekt lesbar`.
- Benutzereinstellungen, eigene Hooks, Plugins, Skills und das automatische Gedächtnis gelten in Aufträgen nicht mehr.
- Nur eine kurze Liste von Umgebungsvariablen wird weitergegeben, `ANTHROPIC_API_KEY` nur nach Freigabe.
- Jeder Auftrag hat einen eigenen Temp-Ordner.
- Stündliche Prüfung, ob der Briefkasten noch privat ist.
- Der Filter kennt mehr Token-Formate und entfernt E-Mail-Adressen aus der Git-Konfiguration.

Außerdem:

- Neu: `werkbote aufraeumen`, `werkbote projekt weg`, `werkbote konto weg`.
- Alte Aufträge verlangsamen die Abfrage nicht mehr.
- Volle Festplatte und beschädigte Zustandsdateien beenden den Dienst nicht mehr.
- `nimm` weist bei fehlgeschlagenen und unterbrochenen Aufträgen deutlich darauf hin.
- `python3 -m unittest` geht auch im frischen Klon.

## 0.3.0 (unveröffentlicht)

- Deutsch und Englisch, automatisch erkannt oder fest mit `werkbote sprache`. Alle Befehle gelten in beiden Sprachen.
- Zweite Anleitung `GUIDE_FOR_CLAUDE.md` im Briefkasten. Claude Code antwortet in der Sprache des Auftrags.
- Behoben: Mit dem RTK-Hook wurden harmlose Lesebefehle wie `ls` und `cat` verweigert.

## 0.2.0 (unveröffentlicht)

- `werkbote` allein zeigt Übersicht und Menü. Kurze Nummern und kurze Befehle; die alten Befehle gelten weiter.
- Mehrere Aufträge gleichzeitig (Vorgabe 2 insgesamt, 1 pro Projekt) mit Warteschlange und einzelnem Stoppen.
- `werkbote rein` öffnet einen beendeten Auftrag als normale Claude-Code-Sitzung.
- `nimm` erkennt Konflikte, bevor es das Projekt anfasst, und nennt die Dateien.
- Mehrere Claude-Konten und ein festes Modell, jeweils fest pro Projekt. Kein Kontowechsel bei erreichtem Limit.
- Neue Statuswerte `in_warteschlange` und `wartet_auf_kontingent`; die Nummer steht als `nr` in der Statusdatei.
- Sicherheit: Die Sandbox sperrt die Anmeldedateien aller Claude-Konten, nicht nur die von `~/.claude`.
- Geändert: `werkbote start` fragt nicht mehr im laufenden Fenster nach Freigaben. Dafür gibt es `werkbote ja`.

## 0.1.0 (unveröffentlicht)

- Erste Fassung: Aufträge aus einem privaten Git-Repo abholen, mit Claude Code in einem eigenen Worktree ausführen,
  Bericht zurücklegen.
- Automatikbetrieb pro Projekt, Freigabe pro Inhalt, Tageslimit, Fortsetzungen, Pause, systemd-Benutzerdienst.
- Befehle laufen in der Sandbox von Claude Code. Ohne Sandbox bleiben Profile mit Befehlen gesperrt.
