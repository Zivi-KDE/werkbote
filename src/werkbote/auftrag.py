"""Aufträge lesen und streng prüfen."""

from __future__ import annotations

import hashlib
import re
import tomllib
import unicodedata
from dataclasses import dataclass

from .sprache import t

ID = re.compile(r"[a-z0-9-]{1,80}")
FELDER = {"id", "projekt", "titel", "profil", "fortsetzung_von"}
MAX_BYTES = 200_000
VORSPANN = "Task from the Werkbote mailbox:"


class AuftragFehler(Exception):
    pass


@dataclass(frozen=True)
class Auftrag:
    id: str
    projekt: str
    titel: str
    profil: str
    fortsetzung_von: str
    text: str


def inhalts_hash(roh: bytes) -> str:
    return hashlib.sha256(roh).hexdigest()


def lesen(roh: bytes, datei_id: str) -> Auftrag:
    if len(roh) > MAX_BYTES:
        raise AuftragFehler(t("der_auftrag_ist_groesser_als", max_bytes=MAX_BYTES // 1000))
    try:
        ganz = roh.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise AuftragFehler(t("der_auftrag_ist_kein_gueltiger")) from None
    treffer = re.match(r"\+\+\+[ \t]*\n(.*?)\n\+\+\+[ \t]*(?:\n|$)(.*)", ganz, re.S)
    if not treffer:
        raise AuftragFehler(t("der_kopf_fehlt_ein_auftrag"))
    try:
        kopf = tomllib.loads(treffer[1])
    except tomllib.TOMLDecodeError as e:
        raise AuftragFehler(t("der_kopf_ist_kein_gueltiges", fehler=e)) from None
    if unbekannt := sorted(set(kopf) - FELDER):
        raise AuftragFehler(t("unbekannte_felder_erlaubt_sind", unbekannt=', '.join(unbekannt), felder=', '.join(sorted(FELDER))))
    if fehlend := sorted(FELDER - {"fortsetzung_von"} - set(kopf)):
        raise AuftragFehler(t("es_fehlen_felder", fehlend=', '.join(fehlend)))
    if falsch := sorted(n for n, w in kopf.items() if not isinstance(w, str)):
        raise AuftragFehler(t("diese_felder_muessen_text_in", falsch=', '.join(falsch)))
    a = Auftrag(text=treffer[2].strip(), **{"fortsetzung_von": "", **kopf})
    if not ID.fullmatch(a.id) or a.id != datei_id:
        raise AuftragFehler(t("die_id_darf_nur_kleinbuchstaben"))
    if a.fortsetzung_von and (not ID.fullmatch(a.fortsetzung_von) or a.fortsetzung_von == a.id):
        raise AuftragFehler(t("fortsetzung_von_ist_keine_gueltige"))
    if not a.titel.strip() or len(a.titel) > 200 or sichtbar(a.titel) != a.titel or "\n" in a.titel:
        raise AuftragFehler(t("der_titel_muss_eine_einzelne"))
    if not a.text:
        raise AuftragFehler(t("der_auftragstext_ist_leer"))
    return a


def sichtbar(text: str) -> str:
    """Macht Steuerzeichen und unsichtbare Zeichen sichtbar, damit im Terminal nichts versteckt bleibt."""

    def zeichen(z: str) -> str:
        if z in "\n\t" or " " <= z <= "~":
            return z
        o = ord(z)
        versteckt = (
            unicodedata.category(z) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
            or (z.isspace() and z != " ")
            or 0xFE00 <= o <= 0xFE0F
            or 0xE0100 <= o <= 0xE01EF
            or o in (0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0)
        )
        return f"<U+{o:04X}>" if versteckt else z

    return "".join(map(zeichen, text))


def fuer_claude(a: Auftrag) -> str:
    """Claude Code hängt bei '@pfad' im Prompt Dateien an, auch von außerhalb des Projekts und ohne Rückfrage.
    Mit Leerraum hinter dem @ passiert das nicht."""
    text = a.text.replace("@", "[@ ]")
    hinweis = "(Note from Werkbote: '[@ ]' stands for a plain at sign.)\n\n" if "@" in a.text else ""
    # Beginnt der Prompt mit '/', führt 'claude -p' ihn als Befehl aus, z. B. /config oder /model. Deshalb steht immer diese
    # feste Zeile davor.
    return f"{VORSPANN}\n\n{a.titel.replace('@', '[@ ]')}\n\n{hinweis}{text}\n"
