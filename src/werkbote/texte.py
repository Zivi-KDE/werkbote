"""Die Anleitung für Claude im Web, die Werkbote in jeder Sprache in den Briefkasten legt."""

from .sprache import texte, verfuegbar


def anleitungen(branch: str, muster: list[str], kette: int) -> dict[str, str]:
    """Dateiname -> Inhalt, je Sprache eine Datei."""
    werte = {"@BRANCH@": branch, "@KETTE@": str(kette), "@MUSTER@": ", ".join(f"`{m}`" for m in muster) or "–"}
    fertig = {}
    for code in verfuegbar():
        text = texte(code).get("anleitung", "")
        for marke, wert in werte.items():
            text = text.replace(marke, wert)
        if text and texte(code).get("anleitung_datei"):
            fertig[texte(code)["anleitung_datei"]] = text
    return fertig
