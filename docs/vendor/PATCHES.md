# Patches to vendored LCME (smallh/memory/lcme)

Source: github.com/gschaidergabriel/lcme commit in `LCME_COMMIT` line 1 (zip sha256 on line 2). MIT, see LCME-LICENSE.txt.
Baseline run of the unpatched original in a clean venv with numpy only: 9 passed, 15 failed, 5 skipped
(13 failures = hard `sentence_transformers` import in storage.py/hippocampus.py).

1. `core.py` reset helper: absolute `import lcme.x` -> relative imports (package now lives under smallh.memory).
2. `storage.py` `_get_model`: backend resolver `smallh.memory.embed.get_encoder` (sentence-transformers optional, numpy hash fallback, embedding-space guard file).
3. `hippocampus.py` `_get_embedding`: same resolver.
4. `hippocampus.py`, `neural_cortex.py`: `torch` shim with `no_grad` so the modules import without torch (Hippocampus still raises "PyTorch required"; core catches it, neural layer stays off).

After patches: 24 passed, 5 skipped (tests/vendor_test_lcme.py).
