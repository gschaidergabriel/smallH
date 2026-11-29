#!/usr/bin/env python3
"""mutate.py - small mutation tester (stdlib only) to measure whether tests can actually fail.

usage: python tools/mutate.py --src smallh/x/y.py --tests tests/test_y.py [--max 60] [--seed 1] [--timeout 90] [--jobs 2] [--out report.json]

For each sampled mutant (comparison/arith/bool operator flips, constant +1, return->None, negated
conditions, removed call statements) the module is replaced inside a throw-away overlay tree and the
given tests are run. KILLED = tests fail/time out, SURVIVED = tests still pass (a weak spot).
The real source is never modified. Honest limits: no equivalent-mutant detection, a sample (not all)
of mutants is run when --max is smaller than the total, survivors may be equivalent code.
Exit code: 0 if baseline passes and score >= --min-score (default 0.0), 1 otherwise, 2 baseline broken."""
from __future__ import annotations

import argparse
import ast
import concurrent.futures as cf
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
       ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In}
ARITH = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult, ast.Div: ast.Mult, ast.Mod: ast.Mult}
BOOL = {ast.And: ast.Or, ast.Or: ast.And}


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
            b = n.body[0]
            if isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant) and isinstance(b.value.value, str):
                ids.add(id(b.value))
    return ids


def sites(tree: ast.AST) -> list[tuple[str, int, int]]:
    """(kind, node-index in ast.walk order, lineno)"""
    doc = _docstring_ids(tree)
    out = []
    for i, n in enumerate(ast.walk(tree)):
        ln = getattr(n, "lineno", 0)
        if isinstance(n, ast.Compare) and len(n.ops) >= 1 and type(n.ops[0]) in CMP:
            out.append(("cmp", i, ln))
        elif isinstance(n, ast.BinOp) and type(n.op) in ARITH:
            out.append(("arith", i, ln))
        elif isinstance(n, ast.BoolOp) and type(n.op) in BOOL:
            out.append(("bool", i, ln))
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            out.append(("not", i, ln))
        elif isinstance(n, ast.Constant) and id(n) not in doc:
            if isinstance(n.value, bool):
                out.append(("bool_const", i, ln))
            elif isinstance(n.value, (int, float)):
                out.append(("num", i, ln))
        elif isinstance(n, ast.Return) and n.value is not None and not (isinstance(n.value, ast.Constant) and n.value.value is None):
            out.append(("ret_none", i, ln))
        elif isinstance(n, (ast.If, ast.While)):
            out.append(("neg_cond", i, ln))
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and id(n.value) not in doc:
            out.append(("drop_call", i, ln))
        elif isinstance(n, ast.AugAssign):
            out.append(("aug", i, ln))
    return out


def apply(src: str, kind: str, idx: int) -> str:
    tree = ast.parse(src)
    nodes = list(ast.walk(tree))
    n = nodes[idx]
    if kind == "cmp":
        n.ops[0] = CMP[type(n.ops[0])]()
    elif kind == "arith":
        n.op = ARITH[type(n.op)]()
    elif kind == "bool":
        n.op = BOOL[type(n.op)]()
    elif kind == "bool_const":
        n.value = not n.value
    elif kind == "num":
        v = n.value
        n.value = (v + 1) if v != 0 else 1
    elif kind == "ret_none":
        n.value = ast.Constant(value=None)
    elif kind == "neg_cond":
        n.test = ast.UnaryOp(op=ast.Not(), operand=n.test)
    elif kind == "drop_call":
        n.value = ast.Constant(value=None)
    elif kind == "aug":
        n.op = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Add}.get(type(n.op), ast.Sub)()
    ast.fix_missing_locations(tree)
    return ast.unparse(tree)


def _fix_not(src: str, idx: int) -> str:
    """`not x` mutant: drop the negation (replace UnaryOp(Not) by its operand)."""
    tree = ast.parse(src)
    nodes = list(ast.walk(tree))
    target = nodes[idx]

    class T(ast.NodeTransformer):
        def visit_UnaryOp(self, node):
            self.generic_visit(node)
            return node.operand if node is target else node
    # NodeTransformer visits fresh node objects only if untouched; identity check works on same tree
    tree = T().visit(tree)
    ast.fix_missing_locations(tree)
    return ast.unparse(tree)


def overlay(repo: Path, src_rel: Path, mutated: str, dst: Path) -> None:
    """dst mirrors repo: everything symlinked except the chain of directories to src_rel."""
    parts = src_rel.parts
    cur_src, cur_dst = repo, dst
    for depth, part in enumerate(parts):
        last = depth == len(parts) - 1
        for entry in cur_src.iterdir():
            if entry.name in (".git", ".venv", "__pycache__", ".pytest_cache"):
                continue
            if entry.name == part:
                continue
            (cur_dst / entry.name).symlink_to(entry)
        if last:
            (cur_dst / part).write_text(mutated, encoding="utf-8")
        else:
            (cur_dst / part).mkdir()
            cur_src, cur_dst = cur_src / part, cur_dst / part


def run_tests(cwd: Path, tests: list[str], timeout: int, py: str, extra_env: dict) -> tuple[bool, str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **extra_env)
    cmd = [py, "-B", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode == 0, (r.stdout + r.stderr)[-400:]
    except subprocess.TimeoutExpired:
        return False, "timeout"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--tests", nargs="+", required=True)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--max", type=int, default=60)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--min-score", type=float, default=0.0)
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    src_rel = Path(a.src)
    src = (repo / src_rel).read_text(encoding="utf-8")
    py = str(repo / ".venv/bin/python") if (repo / ".venv/bin/python").exists() else sys.executable
    env = {"SMALLH_DATA": tempfile.mkdtemp(prefix="mut-data-")}

    ok, tail = run_tests(repo, a.tests, a.timeout * 3, py, env)
    if not ok:
        print(json.dumps({"error": "baseline tests fail", "tail": tail}))
        return 2
    all_sites = sites(ast.parse(src))
    rnd = random.Random(a.seed)
    pick = all_sites if len(all_sites) <= a.max else rnd.sample(all_sites, a.max)
    pick.sort(key=lambda s: s[2])

    def one(site):
        kind, idx, ln = site
        try:
            mutated = _fix_not(src, idx) if kind == "not" else apply(src, kind, idx)
        except Exception as e:  # unmutatable site
            return {"kind": kind, "line": ln, "status": "skipped", "why": str(e)[:60]}
        if ast.unparse(ast.parse(src)) == mutated:
            return {"kind": kind, "line": ln, "status": "skipped", "why": "identical"}
        tmp = Path(tempfile.mkdtemp(prefix="mut-"))
        try:
            overlay(repo, src_rel, mutated, tmp)
            passed, tail = run_tests(tmp, a.tests, a.timeout, py, env)
            return {"kind": kind, "line": ln, "status": "SURVIVED" if passed else "killed"}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    with cf.ThreadPoolExecutor(a.jobs) as ex:
        res = list(ex.map(one, pick))
    shutil.rmtree(env["SMALLH_DATA"], ignore_errors=True)
    run = [r for r in res if r["status"] != "skipped"]
    killed = sum(r["status"] == "killed" for r in run)
    score = killed / len(run) if run else 1.0
    lines = src.splitlines()
    survivors = [dict(r, code=lines[r["line"] - 1].strip()[:100]) for r in run if r["status"] == "SURVIVED"]
    report = {"src": a.src, "tests": a.tests, "sites_total": len(all_sites), "run": len(run), "killed": killed,
              "survived": len(survivors), "score": round(score, 3), "survivors": survivors}
    if a.out:
        Path(a.out).write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    return 0 if score >= a.min_score else 1


if __name__ == "__main__":
    sys.exit(main())
