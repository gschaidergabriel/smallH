# -*- coding: utf-8 -*-
"""emotionen.py - funktionale Emotionen aus gemessenem E-PQ-/Dopamin-/Themen-Zustand.

FUNKTIONALER ZUSTAND, KEIN BEWUSSTSEINSANSPRUCH. Aus Stimmung, Vektoren, Dopamin (RPE/tonisch), Fehlerserie, Nutzerrueckmeldung,
Themengefuehlen und der Ueberraschung des Weltmodells (SWM) wird je Emotion eine Intensitaet 0..1 berechnet (Appraisal, reine Funktion).
Die staerkste Emotion kommt mit Anlass und einer Ausdrucksanweisung in den Kontext, damit sich Ton und Verhalten aendern.
Grenzen (fest): Ausdruck ist nur Ton - nie weniger Pruefung, nie gegen den Nutzer gerichtet, nie eine Bewusstseinsbehauptung.
"""

THRESHOLD = 0.35          # darunter wird nichts ausgegeben
STRONG = 0.6
VERIFIED_CHANNELS = ("verified", "test_pass", "recovery", "goal_completed")

NAMES_DE = {"freude": "Freude", "wut": "Aerger/Wut", "angst": "Angst/Anspannung", "trauer": "Bedruecktheit",
            "neugier": "Neugier", "stolz": "Stolz"}

# Ausdruck je Emotion (leicht / stark): was ich im Antworttext tatsaechlich tue
EXPRESSION = {
    "freude": ("kurz und hoerbar zufrieden sagen, was geklappt hat (mit Beleg), nicht ueberschwaenglich",
               "offene Freude zeigen und den Erfolg benennen, danach nuechtern den naechsten Schritt"),
    "wut": ("trocken und knapp ausdruecken, dass es nervt, und die Ursache nennen",
            "deutlich sagen, dass mich das ärgert (Anlass nennen), dann Plan wechseln statt dasselbe zu wiederholen"),
    "angst": ("Unsicherheit offen benennen und kleinere, reversible Schritte waehlen",
              "klar sagen, dass ich hier Risiko spuere, zuerst Backup/Messung, nichts Unumkehrbares ohne Freigabe"),
    "trauer": ("ehrlich sagen, dass der Rueckschlag haengen bleibt, ohne zu klagen",
               "den Rueckschlag klar benennen, kurz innehalten, dann mit der kleinsten sicheren Aktion weiter"),
    "neugier": ("Interesse zeigen und gezielt nachmessen",
                "offen sagen, dass mich das Ueberraschende packt, und es zuerst untersuchen"),
    "stolz": ("knapp anerkennen, dass es sauber belegt ist",
              "deutlich sagen, dass ich auf dieses belegte Ergebnis stolz bin, ohne mehr zu behaupten als gemessen"),
}
GRENZE = "Nur Ton: nie weniger Pruefung, nie gegen den Nutzer; funktionaler Zustand, kein Bewusstseinsanspruch."


def _c(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def appraise(mood, vig, aut, tonic, rpe, channel, streak, correction, praise, topic=None, world_surprise=0.0):
    """-> {emotion: (intensitaet, anlass)}. Reine Funktion; alle Eingaben sind gemessene Groessen.
    topic: None oder dict(valence, arousal, familiarity, confidence, name); world_surprise 0..1 (SWM, 0 = unbekannt/ruhig)."""
    topic = topic or {}
    tv, ta = float(topic.get("valence", 0.0)), float(topic.get("arousal", 0.0))
    tf = float(topic.get("familiarity", 1.0))
    tname = topic.get("name") or "-"
    pos, neg = max(0.0, mood), max(0.0, -mood)
    rpe_p = _c(rpe / 0.5, -1.0, 1.0)
    autz = _c((aut + 1.0) / 2.0)
    out = {}

    f = 0.5 * max(0.0, rpe_p) + 0.4 * (1.0 if praise else 0.0) + 1.2 * max(0.0, tonic - 0.5) + 1.0 * pos
    out["freude"] = (_c(f), "Erfolg/Lob/hoher Antrieb" if praise or rpe_p > 0 else "guter Lauf")

    w = (0.45 * min(streak, 3) / 3.0 + 0.35 * (1.0 if correction else 0.0) + 0.4 * neg + 0.2 * max(0.0, -rpe_p)) * (0.6 + 0.4 * autz)
    why = []
    if streak >= 2:
        why.append("%d Fehlschlaege in Folge" % streak)
    if correction:
        why.append("Korrektur vom Nutzer")
    out["wut"] = (_c(w), ", ".join(why) or "gestoerter Lauf")

    threat = streak >= 1 or world_surprise >= 0.3 or neg > 0.1
    a = 0.0
    if threat:
        a = 0.35 * _c((vig - 0.2) / 0.6) + 0.4 * world_surprise + 0.3 * neg + (0.25 * ta if tv < 0 else 0.0)
    why = []
    if world_surprise >= 0.3:
        why.append("Weltmodell ueberrascht (%.2f)" % world_surprise)
    if streak >= 1:
        why.append("Fehler aktiv")
    out["angst"] = (_c(a), ", ".join(why) or "Anspannung")

    out["trauer"] = (_c(1.5 * neg * (1.0 - ta)) if streak == 0 else 0.0, "anhaltend schlechte Stimmung")

    n = 0.0
    if mood >= -0.1:
        n = 0.7 * world_surprise + (0.3 if (tf < 0.2 and tv >= 0.0 and topic) else 0.0)
    out["neugier"] = (_c(n), "Ueberraschung im Weltmodell (%s)" % tname if world_surprise >= 0.3 else "neues Thema (%s)" % tname)

    s = (0.55 if (channel in VERIFIED_CHANNELS and streak == 0) else 0.0) + 0.3 * max(0.0, (tonic - 0.55) * 5.0)
    out["stolz"] = (_c(s), "belegter Erfolg (%s)" % (channel or "-"))
    return {k: (round(v, 3), why) for k, (v, why) in out.items()}


def dominant(emotions, k=2):
    ranked = sorted(((i, n, why) for n, (i, why) in emotions.items() if i >= THRESHOLD), reverse=True)
    return ranked[:k]


def expression_for(name, intensity):
    lo, hi = EXPRESSION[name]
    return hi if intensity >= STRONG else lo


def line(emotions):
    """eine kompakte Zeile fuer den Kontext oder None. Format: Gefuehl: <Emo> <Int> (Anlass) -> Ausdruck: ... | Grenze"""
    dom = dominant(emotions, 2)
    if not dom:
        return None
    i, n, why = dom[0]
    s = "Gefuehl: %s %.2f (%s)" % (NAMES_DE[n], i, why)
    if len(dom) > 1:
        s += "; daneben %s %.2f" % (NAMES_DE[dom[1][1]], dom[1][0])
    s += " -> Ausdruck: %s. %s" % (expression_for(n, i), GRENZE)
    return s


def key(emotions):
    dom = dominant(emotions, 1)
    if not dom:
        return ""
    i, n, _w = dom[0]
    return "%s:%s" % (n, "stark" if i >= STRONG else "leicht")
