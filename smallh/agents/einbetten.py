"""Text embeddings from an OpenAI-compatible /embeddings endpoint (default: NVIDIA free pool).

Keys come from the caller (a name -> value dict) and are never printed or put into error messages.
"""
from __future__ import annotations

import itertools
import json
import threading
import urllib.error
import urllib.request

MODELL = "nvidia/nemotron-3.5-embed-1b"
BASIS = "https://integrate.api.nvidia.com/v1"


class Einbetter:
    def __init__(self, keys: dict[str, str], modell: str = MODELL, basis: str = BASIS,
                 timeout: float = 30.0, oeffnen=urllib.request.urlopen) -> None:
        werte = [v for _, v in sorted(keys.items()) if v]
        if not werte:
            raise ValueError("Einbetter needs at least one key")
        self._keys, self.modell, self._basis, self._timeout, self._oeffnen = werte, modell, basis, timeout, oeffnen
        self._ring, self._lock = itertools.cycle(range(len(werte))), threading.Lock()

    def _post(self, texte: list[str], art: str) -> list[list[float]]:
        body = json.dumps({"model": self.modell, "input": texte, "input_type": art,
                           "encoding_format": "float", "truncate": "END"}).encode()
        letzter = "no attempt"
        for _ in self._keys:
            with self._lock:
                key = self._keys[next(self._ring)]
            req = urllib.request.Request(f"{self._basis}/embeddings", data=body, headers={
                "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            try:
                with self._oeffnen(req, timeout=self._timeout) as antwort:
                    daten = json.load(antwort)["data"]
                vektoren = [d["embedding"] for d in sorted(daten, key=lambda d: d["index"])]
                if len(vektoren) == len(texte):
                    return vektoren
                letzter = "answer has the wrong number of vectors"
            except urllib.error.HTTPError as exc:
                letzter = f"HTTP {exc.code}"
            except (OSError, ValueError, KeyError, TypeError) as exc:
                letzter = type(exc).__name__
        raise RuntimeError(f"embedding failed on every key: {letzter}")

    def anfrage(self, text: str) -> list[float]:
        return self._post([text], "query")[0]

    def passagen(self, texte: list[str], stapel: int = 32) -> list[list[float]]:
        aus: list[list[float]] = []
        for i in range(0, len(texte), stapel):
            aus += self._post(texte[i:i + stapel], "passage")
        return aus
