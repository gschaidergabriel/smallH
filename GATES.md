# Gates: smallH build (LCME memory, thalamus, EPQ, regelkreis, personas + router)

OWNS: smallh/**, tests/**, docs/**, README.md

Scope: smallH runs numpy-only with vendored LCME memory, thalamus v2 gate, EPQ with a provably working control loop, and a persona router, every module covered by passing tests.

- [x] G1: EPQ port passes its ported suite
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_epq.py && echo GATE_EPQ_OK
  EXPECT: GATE_EPQ_OK
  EVIDENCE: automatic-evidence=v1; definition-sha256=17d3f062058c3be78365a82e0af3140b80673cec6f861417293e9fd16118aac8; exit=0; EXPECT=matched; output-sha256=8a8081eb421a2c920d10e70ad499a9e1c498e094b49de1c8ee10d085892d5e4b; output-bytes=235; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=19a3b77b71eb/15 entries

- [x] G2: vendored LCME suite is collected by default pytest and passes
  CHECK: test -f tests/test_vendor_lcme.py && .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_vendor_lcme.py && echo GATE_LCME_OK
  EXPECT: GATE_LCME_OK
  EVIDENCE: automatic-evidence=v1; definition-sha256=c517cfb09527ddc02de4ee4357f8caf31093b5f875c1329f70f8d435b9507d2b; exit=0; EXPECT=matched; output-sha256=0fe87d08c052d405037e63d62a2162bcaca8ada5839c1bf831436792db964dbc; output-bytes=123; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=19a3b77b71eb/15 entries

- [ ] G3: memory store (redaction, recall) passes tests
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_memory.py && echo GATE_MEM_OK
  EXPECT: GATE_MEM_OK
  EVIDENCE: pending

- [ ] G4: thalamus GainCtl and gate have tests and pass
  CHECK: test -f tests/test_gainctl.py && test -f tests/test_thalamus.py && .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_gainctl.py tests/test_thalamus.py && echo GATE_THAL_OK
  EXPECT: GATE_THAL_OK
  EVIDENCE: pending

- [ ] G5: regelkreis ablation test passes (feedback ON regulates a step disturbance, OFF does not)
  CHECK: test -f tests/test_regelkreis.py && .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_regelkreis.py && echo GATE_RK_OK
  EXPECT: GATE_RK_OK
  EVIDENCE: pending

- [ ] G6: persona router has a labelled eval set and its tests pass
  CHECK: test -f tests/data/persona_eval.json && .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_persona_router.py && echo GATE_PERS_OK
  EXPECT: GATE_PERS_OK
  EVIDENCE: pending

- [ ] G7: whole suite green
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests && echo GATE_ALL_OK
  EXPECT: GATE_ALL_OK
  EVIDENCE: pending

- [ ] G8: README states real test counts and honest limits (hash embedder lexical only, hippocampus off without torch, no consciousness claim); reviewed by Claude
  EVIDENCE: pending

- [ ] G9: vector GWT bus (one publish site, conservation law, competition, drill) passes tests
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_gwt.py && echo GATE_GWT_OK
  EXPECT: GATE_GWT_OK
  EVIDENCE: pending

- [ ] G10: connector key pool (rotation, cooldown, dead keys, no secret leaks) passes tests
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_keys.py tests/test_connector_providers.py && echo GATE_CKEYS_OK
  EXPECT: GATE_CKEYS_OK
  EVIDENCE: pending

- [ ] G11: connector failover/race/all over many keys and models against a local fake server passes
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_pool.py && echo GATE_CPOOL_OK
  EXPECT: GATE_CPOOL_OK
  EVIDENCE: pending

- [ ] G12: connector CLI check/models/status/ask works and prints no key values
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_cli.py && echo GATE_CCLI_OK
  EXPECT: GATE_CCLI_OK
  EVIDENCE: pending

- [ ] G13: dynamic per-model token cap learner (discovery, re-adjust on errors, EOL, TTL, no key leaks) passes tests
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_caps.py && echo GATE_CAPS_OK
  EXPECT: GATE_CAPS_OK
  EVIDENCE: pending
