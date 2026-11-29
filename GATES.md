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

- [x] G10: connector key pool (rotation, cooldown, dead keys, no secret leaks) passes tests
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_keys.py tests/test_connector_providers.py && echo GATE_CKEYS_OK
  EXPECT: GATE_CKEYS_OK
  EVIDENCE: automatic-evidence=v1; definition-sha256=1b6a7df6b33ed73f7b4b68a4e0d1f08f7b437397fb8f584cbf500ef6569dba68; exit=0; EXPECT=matched; output-sha256=fa2c2848996e51e427de1d03d1c66f0b4cee8fec08c9083a45771b34edb346eb; output-bytes=194; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=74781b2a6afa/16 entries

- [ ] G11: connector failover/race/all over many keys and models against a local fake server passes
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_pool.py && echo GATE_CPOOL_OK
  EXPECT: GATE_CPOOL_OK
  EVIDENCE: pending

- [ ] G12: connector CLI check/models/status/ask works and prints no key values
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_cli.py && echo GATE_CCLI_OK
  EXPECT: GATE_CCLI_OK
  EVIDENCE: pending

- [x] G13: dynamic per-model token cap learner (discovery, re-adjust on errors, EOL, TTL, no key leaks) passes tests
  CHECK: .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_connector_caps.py && echo GATE_CAPS_OK
  EXPECT: GATE_CAPS_OK
  EVIDENCE: automatic-evidence=v1; definition-sha256=3bac4e60b92e03bee84ddbc6068fa30f4ad8d357da26fb6597ffa4885d3d865e; exit=0; EXPECT=matched; output-sha256=a726acccb8408cfad43c714ea94070653dc794731eecb4dd7a30b0f5a57a8b12; output-bytes=112; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=19a3b77b71eb/15 entries

## Rust migration (rust/ workspace; Python stays the oracle until parity gates pass)
Golden vectors come from the Python reference: `python tools/golden.py` (byte-deterministic). Rust tests assert parity.

- [x] R1: golden vectors are deterministic and committed
  CHECK: .venv/bin/python tools/golden.py --out /tmp/smallh-golden-a >/dev/null && .venv/bin/python tools/golden.py --out /tmp/smallh-golden-b >/dev/null && diff -r /tmp/smallh-golden-a /tmp/smallh-golden-b && diff -r golden /tmp/smallh-golden-a && echo GOLDEN_STABLE
  EXPECT: GOLDEN_STABLE
  EVIDENCE: automatic-evidence=v1; definition-sha256=b02608f38991bc16c20c998ea9ebcd56cd0f3ac14a29cb6380c3d356ebaeeb4e; exit=0; EXPECT=matched; output-sha256=25b14a4fc5cbdda4710d1a00a68755c9430268c4a6174c14556dcedd88e41a9d; output-bytes=14; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=74781b2a6afa/16 entries

- [x] R2: hash encoder parity (smallh-hash vs golden/hash.json)
  CHECK: export PATH=$HOME/.cargo/bin:$PATH; cd rust && cargo test -q -p smallh-hash 2>&1 | grep -c "test result: ok. 3 passed"
  EXPECT: 1
  EVIDENCE: automatic-evidence=v1; definition-sha256=715f8fffdb0b6d3e650f4a00e750e9ab5cdc21776422115f4f154d0eb88d7173; exit=0; EXPECT=matched; output-sha256=4355a46b19d348dc2f57c046f8ef63d4538ebb936000f3c9ee954a27460dd865; output-bytes=2; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=74781b2a6afa/16 entries

- [x] R3: caps parity (25 scenarios, parse_limit table, constants, private cache file)
  CHECK: export PATH=$HOME/.cargo/bin:$PATH; cd rust && cargo test -q -p smallh-caps 2>&1 | grep -c "test result: ok. 4 passed"
  EXPECT: 1
  EVIDENCE: automatic-evidence=v1; definition-sha256=56c2db0cbd291289b6cec00c3589c19eb23a30b02bc1a2ef105a783cc4c48f36; exit=0; EXPECT=matched; output-sha256=4355a46b19d348dc2f57c046f8ef63d4538ebb936000f3c9ee954a27460dd865; output-bytes=2; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=74781b2a6afa/16 entries

- [x] R4: release CLI answers like the Python CLI (plan and learn on a shared cache file)
  CHECK: export PATH=$HOME/.cargo/bin:$PATH; cd rust && cargo build --release -q -p smallh-caps && cd .. && D=$(mktemp -d) && export MODELCAPS_DB=$D/c.json && echo '{"p/m":{"max_out":65536,"ctx":131072,"tpm":8000,"src":"metadata","checked":'$(date +%s)',"tps":25.5}}' > $D/c.json && A=$(.venv/bin/python -m smallh.connector.caps plan p m https://x.test/v1 2000) && B=$(rust/target/release/smallh-modelcaps plan p m https://x.test/v1 2000) && A2=$(echo 'max_tokens must be <= 4000' | .venv/bin/python -m smallh.connector.caps learn p m 400 5000 100 100) && B2=$(echo 'max_tokens must be <= 4000' | rust/target/release/smallh-modelcaps learn p m 400 5000 100 100) && [ "$A" = "$B" ] && [ "$A2" = "$B2" ] && echo "CLI_PARITY $A / $A2"
  EXPECT: CLI_PARITY 5744 186 / 4000
  EVIDENCE: automatic-evidence=v1; definition-sha256=36bcde73a942780f17c2d684a459fc6744a56a7b4933b5d550488b2820c65fec; exit=0; EXPECT=matched; output-sha256=10a456be45062cac78ebb2e139b6f4f94f323e1e79d148a5a03a1373f1a1c86f; output-bytes=27; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=74781b2a6afa/16 entries

- [x] R5: connector parity (smallh-connector keys + providers vs golden; written by free models through smallH, tests are read-only oracle)
  CHECK: export PATH=$HOME/.cargo/bin:$PATH; cd rust && cargo test -q -p smallh-connector 2>&1 | grep -cE "test result: ok\. (4|3) passed"
  EXPECT: 2
  EVIDENCE: automatic-evidence=v1; definition-sha256=4ace6f89676409d89bc9132f363b5ee72fad0f04165a47c40ae80f4c9de1760d; exit=0; EXPECT=matched; output-sha256=53c234e5e8472b6ac51c1ae1cab3fe06fad053beb8ebfd8977b010655bfdd3c3; output-bytes=2; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=19a3b77b71eb/15 entries

## Omnipool integration (smallH bridge in API-OMNI-BRAIN)
- [x] O1: bridge tests pass in the live omnipool tree
  CHECK: cd ~/api-omni-brain-pull/repo/src && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider tests/test_smallh_bridge.py 2>&1 | tail -1
  EXPECT: 8 passed
  EVIDENCE: automatic-evidence=v1; definition-sha256=8cc9dd4e76a618e9850228281b62bc1914ba306e5c10e12523772a458999672d; exit=0; EXPECT=matched; output-sha256=5ebaa1b3fb773a5b0dc4061eb29ce888a1f1b120b806d07912aaca387b0b2960; output-bytes=18; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=19a3b77b71eb/15 entries
- [x] O2: live service reports the 20-slot gate and the caps learner
  CHECK: curl -s -m 5 -H 'X-Omnipool: 1' http://127.0.0.1:8799/api/smallh | python3 -c 'import json,sys;d=json.load(sys.stdin);print("GATE",d["limit"],d["caps_on"])'
  EXPECT: GATE 20 True
  EVIDENCE: automatic-evidence=v1; definition-sha256=e62c8dacf96bd69d62dc7df266db402d61b584317a87fcde8cab399232e7edae; exit=0; EXPECT=matched; output-sha256=ed59c630d66cb5f8fda9e15ad904ab2a737edfce22b8203cb65787fd93781238; output-bytes=13; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=19a3b77b71eb/15 entries
- [x] O3: ask.sh (all free tiers) answers through the omnipool and the call is counted there
  CHECK: a=$(curl -s -H 'X-Omnipool: 1' http://127.0.0.1:8799/api/smallh | python3 -c 'import json,sys;print(json.load(sys.stdin)["total"])'); SMALLH=off bash ~/.config/frank_vault/ask.sh "Reply with exactly the word: pong" >/dev/null 2>&1; b=$(curl -s -H 'X-Omnipool: 1' http://127.0.0.1:8799/api/smallh | python3 -c 'import json,sys;print(json.load(sys.stdin)["total"])'); echo "ROUTED $((b-a))"
  EXPECT: ROUTED 1
  EVIDENCE: automatic-evidence=v1; definition-sha256=bd51736ad68f55114018921a01d65beff9d7dcfed07b879e14a887cecec342f6; exit=0; EXPECT=matched; output-sha256=e7bf08bad1f3bbba35a97abca044d969aebc779bcf8bc61680d64862d21d8c6a; output-bytes=9; shell=/bin/sh; cwd=/home/immortal369/repos/github_all/smallH; path=19a3b77b71eb/15 entries
