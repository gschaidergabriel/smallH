# EPQ port notes (smallh/epq)

Source: ~/.claude/hooks/gefuehl (upgraded EPQ of this install, 2026-11-28; donor lineage: needle-mouth mund_v5 epq.py, schema OMEGAMOUTH_EPQ/v1).

| smallH file | source | source sha256 |
|---|---|---|
| smallh/epq/epq.py | gefuehl/epq.py | c8bd445ff9b38eed68c9b36b364a500483df3a8bac15e34215dd5ba449b5364a |
| smallh/epq/dopamin.py | gefuehl/dopamin.py | e7c654877b1d310dd89f6a3053d242e62edb84dd82b4971ca05be8ad80499952 |
| smallh/epq/themen.py | gefuehl/themen.py | 39e30e3432d7c858e9853197a8b4cd1a1bc46b5f3048ee55d2ee01c423d0bdf5 |
| smallh/epq/emotionen.py | gefuehl/emotionen.py | d0e044e0a5201f5e25092a2a1253600402ec2ac384bfba48b151cff09407de60 |
| smallh/epq/engine.py | gefuehl/claude_gefuehl.py | 01ef06d53276deb914f7ab2a7f0f838d38c10fd3104ec723bba810724929946b |
| tests/test_epq.py | gefuehl/tests/test_gefuehl.py | 7bb87639118632bdcfe6a777a37204661c3c58a12d58f1b8213abbd8964b7f06 |

## Changes against the source (everything else is byte-identical logic)
1. `engine.py`: state env `GEFUEHL_STATE_DIR` -> `SMALLH_EPQ_DIR`; default state dir `$SMALLH_DATA/epq` (else `~/.local/share/smallh/epq`).
2. `engine.py` `_signal_db_path`: the donor wrote user signals into the host's `unified.db` by default. Now OPT-IN only via `SMALLH_SIGNAL_DB` (`GEFUEHL_SIGNAL_DB` still honoured). Default = no write.
3. `engine.py` `_bindung`: loaded a host module from `~/repos/.../frank-brain-mcp`. Now only if `FRANK_BEZIEHUNG_PY` is set; default off.
4. `tests/test_epq.py`: imports `engine` instead of `claude_gefuehl`, package dir `smallh/epq`, env rename. No assertion removed or weakened (128 tests, 57 subtests pass).
5. `themen.py` still reads an SWM `counters.json` read-only if `SWM_STATE_DIR` points to one; otherwise confidence stays unknown (never invented).

Policy kept: functional state only, no consciousness claim (LABEL in engine.py).
