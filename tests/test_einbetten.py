"""Behaviour tests for smallh.agents.einbetten and the vector path of wahl.waehle."""
import io
import json
import urllib.error

import pytest

from smallh.agents import wahl
from smallh.agents.einbetten import Einbetter


class Antwort(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def server(log, fehler_bis=0, vertauscht=False):
    """Fake opener: records (key, input_type, n), fails the first `fehler_bis` calls with 429."""
    def oeffnen(req, timeout=None):
        body = json.loads(req.data)
        log.append((req.get_header("Authorization"), body["input_type"], len(body["input"])))
        if len(log) <= fehler_bis:
            raise urllib.error.HTTPError(req.full_url, 429, "limit", {}, None)
        daten = [{"index": i, "embedding": [float(len(t)), 1.0]} for i, t in enumerate(body["input"])]
        return Antwort(json.dumps({"data": daten[::-1] if vertauscht else daten}).encode())
    return oeffnen


def test_query_and_passages_are_embedded_in_input_order_with_the_right_input_type():
    log = []
    e = Einbetter({"K1": "secret-1"}, oeffnen=server(log, vertauscht=True))
    assert e.anfrage("abc") == [3.0, 1.0]
    assert e.passagen(["a", "bb", "ccc"], stapel=2) == [[1.0, 1.0], [2.0, 1.0], [3.0, 1.0]]
    assert [(t, n) for _, t, n in log] == [("query", 1), ("passage", 2), ("passage", 1)]


def test_a_rate_limited_key_falls_over_to_the_next_and_errors_never_leak_keys():
    log = []
    e = Einbetter({"A": "secret-a", "B": "secret-b"}, oeffnen=server(log, fehler_bis=1))
    assert e.anfrage("x") == [1.0, 1.0] and len(log) == 2 and log[0][0] != log[1][0]
    with pytest.raises(RuntimeError) as exc:
        Einbetter({"A": "secret-a", "B": "secret-b"}, oeffnen=server([], fehler_bis=9)).anfrage("x")
    assert "HTTP 429" in str(exc.value) and "secret" not in str(exc.value)


def test_no_key_is_a_configuration_error():
    with pytest.raises(ValueError):
        Einbetter({})


def test_query_vector_reaches_the_selector_as_a_file_that_is_removed_afterwards():
    seen = {}

    def runner(cmd, timeout):
        datei = cmd[cmd.index("--vektor") + 1]
        seen["inhalt"] = json.load(open(datei))
        seen["datei"] = datei
        return 0, json.dumps({"treffer": [{"id": "x/y"}]}), ""
    assert wahl.waehle("task", vektor=[0.5, 0.25], runner=runner) == [{"id": "x/y"}]
    import os
    assert seen["inhalt"] == [0.5, 0.25] and not os.path.exists(seen["datei"])
    wahl.waehle("task", runner=lambda cmd, t: (0, '{"treffer": []}', "") if "--vektor" not in cmd else (1, "", "x"))
