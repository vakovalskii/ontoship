#!/usr/bin/env python3
"""agentbench — what the knowledge base costs an agent, in tokens.

kbbench asks "does the engine rank the right doc first?". This asks the question
one level up: **drop an agent into the repo cold — does the KB make it cheaper?**

Each task is run in several *arms* — the same repo, prepared differently:

    A  bare      code only, no docs at all                 (floor)
    B  docs      the same markdown, no gitmark             (value of writing docs)
    C  indexed   docs + gitmark search                     (value of the index)
    D  onto      docs + gitmark + ontology (lint-clean)    (value of the ontology)

The interesting numbers are B→C and C→D. A→D only proves that documented beats
undocumented, which nobody disputes. In A and B the agent still has Read/Glob/Grep:
a crippled baseline would make the whole measurement worthless.

Task kinds (v0 implements `locate` only):
    locate   "which file answers this?"  → graded against gold paths, no judge
    answer   needs synthesis             → gold answer + judge model   (TODO)
    act      make a change               → graded by the repo's tests  (TODO)

Reuses the kbbench QA format, so existing gold sets work as-is:
    {"id": "x-01", "kind": "paraphrase|keyword|typo", "q": "...", "gold": ["docs/a.md"]}

Metrics per arm: median total tokens, uncached input tokens, success rate, tool
calls, turns, cost, and `first_hit_tokens` — tokens burned before the agent first
touches the right file. That last one is the cold-start/onboarding number.

Usage:
    agentbench.py --repo acme=~/src/acme --qa acme=bench/local/acme.jsonl \\
                  --arm B --arm C --runs 5 --json bench/results/agent.json
    agentbench.py ... --dry-run          # print the commands, spend nothing

Nothing here talks to the network itself; it shells out to the agent CLI.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# What each arm strips from the copy of the repo, relative to its root.
# Order matters only for readability; every path is removed if present.
ARMS: dict[str, dict] = {
    "A": {
        "label": "bare (no docs)",
        "strip": ["AGENTS.md", "CLAUDE.md", ".claude", ".qwen", "skills", "commands", "docs"],
        "gitmark": False,
    },
    "B": {
        "label": "docs, no gitmark",
        "strip": ["AGENTS.md", "CLAUDE.md", ".claude", ".qwen", "skills", "commands"],
        "gitmark": False,
    },
    "C": {
        "label": "docs + gitmark",
        "strip": [],
        "gitmark": True,
    },
    "D": {
        "label": "docs + gitmark + ontology",
        "strip": [],
        "gitmark": True,
        "require_lint_clean": True,
    },
}

BASE_TOOLS = ["Read", "Glob", "Grep"]
GITMARK_TOOLS = ["Bash(python3 *gitmark.py *)"]

PROMPT_LOCATE = (
    "You are working in this repository. Question: {q}\n\n"
    "Find which file in the repo answers it. Reply with the repo-relative path "
    "on the last line, prefixed with ANSWER: and nothing else after it. "
    "Do not edit any file."
)

ANSWER_RE = re.compile(r"ANSWER:\s*(.+)", re.IGNORECASE)


# ─────────────────────────── repo preparation ───────────────────────────
def prepare(repo: Path, arm: str, scratch: Path, gitmark: Path | None) -> Path:
    """Copy the repo into a scratch dir and strip it down to the arm's shape.

    Always works on a copy: arms mutate the tree (and C/D build an index), so
    pointing an arm at a real repo would corrupt the next arm's starting state.
    """
    spec = ARMS[arm]
    dst = scratch / f"arm-{arm}"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(repo, dst, symlinks=True,
                    ignore=shutil.ignore_patterns(".gitmark", "__pycache__", "node_modules"))

    for rel in spec["strip"]:
        p = dst / rel
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()

    if spec["gitmark"]:
        if gitmark is None:
            raise SystemExit(f"arm {arm} needs --gitmark pointing at gitmark.py")
        shutil.copy2(gitmark, dst / "gitmark.py")
        r = subprocess.run([sys.executable, "gitmark.py", "index"],
                           cwd=dst, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise SystemExit(f"arm {arm}: gitmark index failed\n{r.stderr}")
        if spec.get("require_lint_clean"):
            r = subprocess.run([sys.executable, "gitmark.py", "lint"],
                               cwd=dst, capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                print(f"  ! arm {arm}: lint is not clean — the ontology arm is "
                      f"measuring a KB with debt:\n{r.stdout[-800:]}", file=sys.stderr)
    return dst


# ─────────────────────────── one agent run ───────────────────────────
def agent_cmd(prompt: str, arm: str, args) -> list[str]:
    tools = list(BASE_TOOLS) + (GITMARK_TOOLS if ARMS[arm]["gitmark"] else [])
    cmd = [args.agent_cli, "-p", prompt,
           "--output-format", "stream-json", "--verbose",
           "--model", args.model,
           "--max-turns", str(args.max_turns),
           "--allowedTools", *tools]
    # Isolation: without this the benchmark measures the operator's own global
    # CLAUDE.md and memory, not the repo under test.
    if args.setting_sources:
        cmd += ["--setting-sources", args.setting_sources]
    if args.yolo:
        cmd += ["--dangerously-skip-permissions"]
    return cmd


def parse_stream(lines, gold: list[str]) -> dict:
    """Aggregate a stream-json run: usage, tool calls, and when the agent first
    touched a gold file (the cold-start number)."""
    out = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0,
           "tool_calls": 0, "turns": 0, "cost": None, "error": False,
           "text": "", "first_hit_tokens": None}
    seen_tokens = 0

    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError:
            continue

        if ev.get("type") == "assistant":
            msg = ev.get("message", {})
            u = msg.get("usage") or {}
            seen_tokens += (u.get("input_tokens", 0) + u.get("output_tokens", 0))
            for blk in msg.get("content", []):
                if blk.get("type") == "tool_use":
                    out["tool_calls"] += 1
                    if out["first_hit_tokens"] is None:
                        blob = json.dumps(blk.get("input", {}), ensure_ascii=False)
                        if any(g in blob for g in gold):
                            out["first_hit_tokens"] = seen_tokens

        elif ev.get("type") == "result":
            u = ev.get("usage") or {}
            out["input"] = u.get("input_tokens", 0)
            out["output"] = u.get("output_tokens", 0)
            out["cache_read"] = u.get("cache_read_input_tokens", 0)
            out["cache_creation"] = u.get("cache_creation_input_tokens", 0)
            out["turns"] = ev.get("num_turns", 0)
            out["cost"] = ev.get("total_cost_usd")
            out["error"] = bool(ev.get("is_error"))
            out["text"] = ev.get("result") or ""

    out["total"] = out["input"] + out["output"] + out["cache_read"] + out["cache_creation"]
    # Uncached input is the honest cross-run number: prompt caching makes a
    # second run look cheap for reasons that have nothing to do with the KB.
    out["uncached_input"] = out["input"]
    return out


def graded(res: dict, gold: list[str]) -> bool:
    if res["error"]:
        return False
    m = ANSWER_RE.search(res["text"] or "")
    claimed = (m.group(1) if m else res["text"] or "").strip().strip("`'\" ")
    return any(claimed.endswith(g) or g in claimed for g in gold)


def run_task(task: dict, root: Path, arm: str, args) -> dict:
    gold = task["gold"]
    cmd = agent_cmd(PROMPT_LOCATE.format(q=task["q"]), arm, args)
    if args.dry_run:
        print("    " + " ".join(repr(c) if " " in c else c for c in cmd))
        return {"dry_run": True}
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                       timeout=args.timeout)
    res = parse_stream(p.stdout.splitlines(), gold)
    res["seconds"] = round(time.perf_counter() - t0, 2)
    res["ok"] = graded(res, gold)
    res["id"] = task["id"]
    res["kind"] = task.get("kind", "?")
    return res


# ─────────────────────────── aggregation ───────────────────────────
def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def summarize(rows: list[dict]) -> dict:
    done = [r for r in rows if not r.get("dry_run")]
    if not done:
        return {}
    return {
        "n": len(done),
        "success": round(sum(r["ok"] for r in done) / len(done), 3),
        "tokens_total": med([r["total"] for r in done]),
        "tokens_uncached_in": med([r["uncached_input"] for r in done]),
        "tokens_out": med([r["output"] for r in done]),
        "first_hit_tokens": med([r["first_hit_tokens"] for r in done]),
        "tool_calls": med([r["tool_calls"] for r in done]),
        "turns": med([r["turns"] for r in done]),
        "seconds": med([r["seconds"] for r in done]),
        "cost_usd": round(sum(r["cost"] or 0 for r in done), 4),
    }


def print_table(res: dict):
    cols = ["success", "tokens_total", "tokens_uncached_in", "first_hit_tokens",
            "tool_calls", "turns", "cost_usd"]
    print(f"\n{'arm':<28} " + " ".join(f"{c:>18}" for c in cols))
    print("-" * (29 + 19 * len(cols)))
    for arm, s in res["arms"].items():
        if not s:
            continue
        label = f"{arm}  {ARMS[arm]['label']}"
        print(f"{label:<28} " + " ".join(f"{str(s.get(c, '—')):>18}" for c in cols))
    print("\nmedian of --runs per task; success is the share of tasks whose gold "
          "file the agent named.\nSuccess and tokens must be read together: an "
          "agent that gives up is cheap.")


# ─────────────────────────── main ───────────────────────────
def load_qa(path: Path) -> list[dict]:
    tasks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            tasks.append(json.loads(line))
    return tasks


def main(argv=None):
    ap = argparse.ArgumentParser(description="agent-level KB benchmark: tokens, not bytes")
    ap.add_argument("--repo", action="append", default=[], help="NAME=PATH")
    ap.add_argument("--qa", action="append", default=[], help="NAME=qa.jsonl (kbbench format)")
    ap.add_argument("--arm", action="append", default=[], choices=list(ARMS),
                    help="repeatable; default B and C")
    ap.add_argument("--gitmark", default="skills/kb-search/gitmark.py",
                    help="engine copied into the arms that get one")
    ap.add_argument("--runs", type=int, default=5,
                    help="runs per task; agents are non-deterministic, 1 run is an anecdote")
    ap.add_argument("--limit", type=int, default=0, help="first N tasks only (smoke runs)")
    ap.add_argument("--agent-cli", default="claude")
    ap.add_argument("--model", default="claude-opus-5-5",
                    help="pin the full version, not an alias, or the numbers age badly")
    ap.add_argument("--max-turns", type=int, default=25)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--setting-sources", default="project",
                    help="keep the operator's ~/.claude out of the measurement; '' to disable")
    ap.add_argument("--yolo", action="store_true",
                    help="--dangerously-skip-permissions; arms are disposable copies")
    ap.add_argument("--dry-run", action="store_true", help="print commands, spend nothing")
    ap.add_argument("--json", help="write per-run results here")
    args = ap.parse_args(argv)

    repos = dict(x.split("=", 1) for x in args.repo)
    qas = dict(x.split("=", 1) for x in args.qa)
    if not repos:
        ap.error("need at least one --repo NAME=PATH")
    missing = set(repos) - set(qas)
    if missing:
        ap.error(f"no --qa for: {', '.join(sorted(missing))}")
    arms = args.arm or ["B", "C"]
    gitmark = Path(args.gitmark).expanduser().resolve() if any(ARMS[a]["gitmark"] for a in arms) else None
    if gitmark and not gitmark.exists():
        ap.error(f"--gitmark not found: {gitmark}")

    out = {"meta": {"model": args.model, "runs": args.runs, "arms": arms,
                    "repos": list(repos), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
           "rows": [], "arms": {}}

    with tempfile.TemporaryDirectory(prefix="agentbench-") as tmp:
        scratch = Path(tmp)
        for arm in arms:
            rows = []
            for name, rpath in repos.items():
                repo = Path(rpath).expanduser().resolve()
                tasks = load_qa(Path(qas[name]).expanduser())
                if args.limit:
                    tasks = tasks[:args.limit]
                print(f"[{arm}] {name}: {len(tasks)} tasks × {args.runs} runs "
                      f"— {ARMS[arm]['label']}")
                root = prepare(repo, arm, scratch, gitmark)
                for t in tasks:
                    for _ in range(args.runs):
                        r = run_task(t, root, arm, args)
                        r["repo"], r["arm"] = name, arm
                        rows.append(r)
                        if args.dry_run:
                            break
            out["rows"] += rows
            out["arms"][arm] = summarize(rows)

    if not args.dry_run:
        print_table(out)
    if args.json:
        p = Path(args.json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n→ {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
