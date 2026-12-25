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

With `--provider claude` it shells out to the agent CLI and opens no socket of its own.
With `--provider openai` it calls the endpoint you name in `--base-url` — the only
network code in this repository, and it lives here, not in gitmark.
"""
from __future__ import annotations

import argparse
import json
import os
import random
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
        "strip": ["docs/ontology.md"],
        "gitmark": True,
        # Same text, same index, no typed layer: frontmatter is removed before
        # indexing. Without this C and D are the same tree and C→D measures noise.
        "strip_frontmatter": True,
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
def prepare(repo: Path, arm: str, scratch: Path, gitmark: Path | None, args_mirror=None) -> Path:
    """Copy the repo into a scratch dir and strip it down to the arm's shape.

    Always works on a copy: arms mutate the tree (and C/D build an index), so
    pointing an arm at a real repo would corrupt the next arm's starting state.
    """
    spec = ARMS[arm]
    dst = scratch / f"arm-{arm}"
    if dst.exists():
        shutil.rmtree(dst)

    if getattr(args_mirror, "mirror_md", False):
        # Markdown-only mirror. Real repos run to gigabytes; copying one per arm
        # per repo is unworkable, and for `locate` tasks the gold is always a doc.
        # Mirrored into a fresh git repo so gitmark's `git ls-files` path is the
        # one actually under test. Note this makes arm A "no docs AND no code".
        dst.mkdir(parents=True)
        r = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--", "*.md"],
                           capture_output=True, timeout=120)
        rels = [x for x in r.stdout.decode("utf-8", "replace").split("\0") if x]
        if not rels:
            rels = [p.relative_to(repo).as_posix() for p in repo.rglob("*.md")
                    if ".git/" not in p.as_posix()]
        for rel in rels:
            tgt = dst / rel
            tgt.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(repo / rel, tgt)
            except OSError:
                continue
        for extra in (".gitignore", ".gitmarkignore"):
            if (repo / extra).is_file():
                shutil.copy2(repo / extra, dst / extra)
        subprocess.run(["git", "init", "-q"], cwd=dst, capture_output=True, timeout=120)
        subprocess.run(["git", "add", "-A"], cwd=dst, capture_output=True, timeout=300)
    else:
        shutil.copytree(repo, dst, symlinks=True,
                        ignore=shutil.ignore_patterns(".gitmark", "__pycache__", "node_modules"))

    for rel in spec["strip"]:
        p = dst / rel
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()

    if spec.get("strip_frontmatter"):
        strip_frontmatter(dst)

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


FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*\r?\n", re.S)


def strip_frontmatter(root: Path) -> int:
    """Remove the leading YAML block from every markdown file under root.
    Returns how many files changed."""
    n = 0
    for p in root.rglob("*.md"):
        if ".git" in p.relative_to(root).parts or not p.is_file():
            continue
        try:
            text = p.read_text("utf-8")
        except (OSError, UnicodeError):
            continue
        new = FRONTMATTER_RE.sub("", text, count=1)
        if new != text:
            p.write_text(new, "utf-8")
            n += 1
    return n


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
    counted = set()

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
            # One message arrives as several events (one per content block), each
            # repeating the same usage: count it once. Cached input is included so
            # the number is on the same scale as tokens_total.
            if msg.get("id") not in counted:
                counted.add(msg.get("id"))
                seen_tokens += sum(u.get(k) or 0 for k in (
                    "input_tokens", "output_tokens",
                    "cache_read_input_tokens", "cache_creation_input_tokens"))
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


# ─────────────────── OpenAI-compatible provider ───────────────────
# The Claude CLI speaks the Anthropic Messages API. Endpoints like
# api.neuraldeep.ru are OpenAI-compatible, so for those we drive the loop
# ourselves: same task, same grading, same token columns — only the transport
# and the tool implementations differ. stdlib only, like the rest of the repo.
TOOLS_BASE = [
    {"type": "function", "function": {
        "name": "read_file", "description": "Read a UTF-8 text file from the repo.",
        "parameters": {"type": "object", "required": ["path"], "properties": {
            "path": {"type": "string", "description": "repo-relative path"},
            "limit": {"type": "integer", "description": "max lines (default 200)"}}}}},
    {"type": "function", "function": {
        "name": "list_files", "description": "List repo-relative paths matching a glob, e.g. '**/*.md'.",
        "parameters": {"type": "object", "required": ["glob"], "properties": {
            "glob": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "grep", "description": "Search file contents with a regular expression. Returns path:line matches.",
        "parameters": {"type": "object", "required": ["pattern"], "properties": {
            "pattern": {"type": "string"},
            "glob": {"type": "string", "description": "restrict to paths matching this glob"}}}}},
]
TOOL_GITMARK = {"type": "function", "function": {
    "name": "gitmark_search",
    "description": "Full-text search over the project knowledge base (FTS5, bm25+trigram+fuzzy). "
                   "Returns the best-matching docs. Prefer this over grep for questions about the project.",
    "parameters": {"type": "object", "required": ["query"], "properties": {
        "query": {"type": "string", "description": "concrete nouns work best, not full sentences"}}}}}

TOOL_CAP = 6000          # chars returned to the model per tool call
MAX_TOOL_HITS = 60


def _safe(root: Path, rel: str) -> Path | None:
    try:
        p = (root / rel).resolve()
        p.relative_to(root.resolve())
        return p
    except (ValueError, OSError):
        return None


HIDDEN = {".git", ".gitmark", "__pycache__", "node_modules"}


def _visible(root: Path, pattern: str):
    """Files matching the glob, minus VCS and index internals: a `**/*` that
    returns sixty paths under .git/ tells the model nothing about the repo."""
    for x in root.glob(pattern):
        if x.is_file() and not HIDDEN.intersection(x.relative_to(root).parts):
            yield x


def exec_tool(name: str, a: dict, root: Path) -> str:
    try:
        if name == "read_file":
            p = _safe(root, a.get("path", ""))
            if not p or not p.is_file():
                return f"no such file: {a.get('path')}"
            lines = p.read_text("utf-8", "replace").splitlines()[: int(a.get("limit") or 200)]
            return "\n".join(lines)[:TOOL_CAP]

        if name == "list_files":
            hits = sorted(x.relative_to(root).as_posix()
                          for x in _visible(root, a.get("glob") or "**/*"))
            return "\n".join(hits[:MAX_TOOL_HITS]) or "no matches"

        if name == "grep":
            rx = re.compile(a["pattern"], re.I)
            out = []
            for f in _visible(root, a.get("glob") or "**/*"):
                try:
                    for i, ln in enumerate(f.read_text("utf-8", "replace").splitlines(), 1):
                        if rx.search(ln):
                            out.append(f"{f.relative_to(root).as_posix()}:{i}: {ln.strip()[:160]}")
                            if len(out) >= MAX_TOOL_HITS:
                                raise StopIteration
                except (OSError, UnicodeError):
                    continue
            return "\n".join(out) or "no matches"

        if name == "gitmark_search":
            r = subprocess.run([sys.executable, "gitmark.py", "search", a["query"], "-k", "8"],
                               cwd=root, capture_output=True, text=True, timeout=120)
            return (r.stdout or r.stderr)[:TOOL_CAP] or "no matches"
    except StopIteration:
        return "\n".join(out)
    except Exception as e:                                   # noqa: BLE001 - tool errors go to the model
        return f"tool error: {type(e).__name__}: {e}"
    return f"unknown tool: {name}"


def openai_chat(args, messages: list, tools: list) -> dict:
    """One chat turn, with retries.

    Transient resets and 429s are the endpoint's problem, not the knowledge
    base's. Without retries they land in the results as agent failures and
    quietly corrupt the comparison — a dead session looks cheap, so the arm
    that got unlucky appears to spend fewer tokens.
    """
    import urllib.error
    import urllib.request
    body = json.dumps({"model": args.model, "messages": messages, "tools": tools,
                       "temperature": 0, "stream": False}, ensure_ascii=False).encode()
    url = args.base_url.rstrip("/") + "/chat/completions"
    last = None
    for attempt in range(args.retries + 1):
        req = urllib.request.Request(url, data=body, headers={
            "Authorization": f"Bearer {args._key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=args.timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (408, 409, 429, 500, 502, 503, 504):
                raise
            try:
                wait = float(e.headers.get("Retry-After") or 0)
            except ValueError:                               # an HTTP date, not seconds
                wait = 0
            wait = wait or min(2 ** attempt, 30)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            last = e
            wait = min(2 ** attempt, 30)
        if attempt < args.retries:
            time.sleep(wait + random.random())
    raise last


def run_openai_task(task: dict, root: Path, arm: str, args) -> dict:
    gold = task["gold"]
    tools = list(TOOLS_BASE) + ([TOOL_GITMARK] if ARMS[arm]["gitmark"] else [])
    messages = [{"role": "user", "content": PROMPT_LOCATE.format(q=task["q"])}]
    res = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0, "tool_calls": 0,
           "turns": 0, "cost": None, "error": False, "text": "", "first_hit_tokens": None,
           "usage_reported": True, "stop": "answered"}
    seen = 0

    for _ in range(args.max_turns):
        try:
            r = openai_chat(args, messages, tools)
        except Exception as e:                                # noqa: BLE001
            res["error"], res["text"], res["stop"] = True, f"{type(e).__name__}: {e}", "api_error"
            break
        res["turns"] += 1
        u = r.get("usage") or {}
        if u:
            res["input"] += u.get("prompt_tokens", 0)
            res["output"] += u.get("completion_tokens", 0)
        else:
            # The endpoint did not report usage; estimate so the run is not silently
            # unmeasured, and mark the row so the table can say so.
            res["usage_reported"] = False
            res["input"] += len(json.dumps(messages, ensure_ascii=False)) // 4
            res["output"] += len(json.dumps(r.get("choices", []), ensure_ascii=False)) // 4
        seen = res["input"] + res["output"]

        msg = (r.get("choices") or [{}])[0].get("message") or {}
        messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
        calls = msg.get("tool_calls") or []
        if not calls:
            res["text"] = msg.get("content") or ""
            break

        for c in calls:
            res["tool_calls"] += 1
            fn = c.get("function", {})
            try:
                a = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                a = {}
            if res["first_hit_tokens"] is None and any(
                    g in json.dumps(a, ensure_ascii=False) for g in gold):
                res["first_hit_tokens"] = seen
            messages.append({"role": "tool", "tool_call_id": c.get("id"),
                             "content": exec_tool(fn.get("name", ""), a, root)})
    else:
        res["stop"] = "max_turns"                             # a cap hit is a failure, not a cheap win
        res["error"] = True

    res["total"] = res["input"] + res["output"]
    res["uncached_input"] = res["input"]
    return res


def graded(res: dict, gold: list[str]) -> bool:
    """True when the last ANSWER: line names one path and it is a gold path.

    No ANSWER: line is a failure, and so is a line listing several candidates:
    an agent that names five files has not located the answer, and counting it
    would reward the arm that hedges most."""
    if res["error"]:
        return False
    found = ANSWER_RE.findall(res["text"] or "")
    if not found:
        return False
    claimed = found[-1].strip().strip("`'\"*. ").lstrip("./")
    if len(claimed.split()) != 1:
        return False
    return any(claimed == g or claimed.endswith("/" + g) for g in gold)


def run_task(task: dict, root: Path, arm: str, args) -> dict:
    gold = task["gold"]
    if args.provider == "openai":
        if args.dry_run:
            print(f"    POST {args.base_url.rstrip('/')}/chat/completions "
                  f"model={args.model} arm={arm} q={task['q'][:60]!r}")
            return {"dry_run": True}
        t0 = time.perf_counter()
        res = run_openai_task(task, root, arm, args)
    else:
        cmd = agent_cmd(PROMPT_LOCATE.format(q=task["q"]), arm, args)
        if args.dry_run:
            print("    " + " ".join(repr(c) if " " in c else c for c in cmd))
            return {"dry_run": True}
        t0 = time.perf_counter()
        try:
            p = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                               timeout=args.timeout)
            res = parse_stream(p.stdout.splitlines(), gold)
        except subprocess.TimeoutExpired as e:
            partial = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            res = parse_stream(partial.splitlines(), gold)
            res["error"], res["stop"] = True, "timeout"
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
        # False when the endpoint returned no `usage`, so the token columns are
        # 4-bytes-per-token estimates rather than counts. Never hide this.
        "tokens_measured": all(r.get("usage_reported", True) for r in done),
        "hit_max_turns": sum(r.get("stop") == "max_turns" for r in done),
        "api_errors": sum(r.get("stop") == "api_error" for r in done),
        "timeouts": sum(r.get("stop") == "timeout" for r in done),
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
    for arm, s in res["arms"].items():
        if s and not s.get("tokens_measured", True):
            print(f"! arm {arm}: the endpoint reported no `usage` — token columns are "
                  f"estimates (4 bytes/token), not counts.")
        if s and s.get("hit_max_turns"):
            print(f"! arm {arm}: {s['hit_max_turns']} run(s) hit --max-turns (counted as failures)")
        if s and s.get("timeouts"):
            print(f"! arm {arm}: {s['timeouts']} run(s) hit --timeout (counted as failures)")
        if s and s.get("api_errors"):
            print(f"! arm {arm}: {s['api_errors']} run(s) failed with an API error")


# ─────────────────────────── main ───────────────────────────
def load_qa(path: Path) -> list[dict]:
    tasks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            tasks.append(json.loads(line))
    return tasks


def save(out: dict, pending: list, args):
    """Write everything finished so far. `pending` are rows of the arm still running."""
    if not args.json:
        return
    p = Path(args.json)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(out, rows=out["rows"] + pending), ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, p)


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
    ap.add_argument("--provider", choices=["claude", "openai"], default="claude",
                    help="claude: drive the Claude CLI. openai: any OpenAI-compatible "
                         "endpoint (agentbench runs the tool loop itself)")
    ap.add_argument("--base-url", default="https://api.neuraldeep.ru/v1",
                    help="OpenAI-compatible base URL, used with --provider openai")
    ap.add_argument("--api-key-file", default="~/.config/neuraldeep/key",
                    help="file holding the API key; or set NEURALDEEP_API_KEY. "
                         "Never pass the key as an argument — it lands in ps and shell history")
    ap.add_argument("--agent-cli", default="claude")
    ap.add_argument("--model", default="claude-opus-5-5",
                    help="pin the full version, not an alias, or the numbers age badly")
    ap.add_argument("--max-turns", type=int, default=25)
    ap.add_argument("--retries", type=int, default=4,
                    help="retries per chat turn on reset/429/5xx; without these a transient reset is recorded as an agent failure and skews the arm")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--setting-sources", default="project",
                    help="keep the operator's ~/.claude out of the measurement; '' to disable")
    ap.add_argument("--yolo", action="store_true",
                    help="--dangerously-skip-permissions; arms are disposable copies")
    ap.add_argument("--mirror-md", action="store_true",
                    help="mirror only tracked *.md into each arm instead of the whole repo; real repos are gigabytes and the gold for `locate` is always a doc")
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
    args._key = ""
    if args.provider == "openai" and not args.dry_run:
        kf = Path(args.api_key_file).expanduser()
        args._key = os.environ.get("NEURALDEEP_API_KEY", "") or (
            kf.read_text().strip() if kf.is_file() else "")
        if not args._key:
            ap.error(f"no API key: set NEURALDEEP_API_KEY or put it in {kf}")
    gitmark = Path(args.gitmark).expanduser().resolve() if any(ARMS[a]["gitmark"] for a in arms) else None
    if gitmark and not gitmark.exists():
        ap.error(f"--gitmark not found: {gitmark}")

    out = {"meta": {"model": args.model, "provider": args.provider,
                    "base_url": args.base_url if args.provider == "openai" else None,
                    "runs": args.runs, "arms": arms, "repos": list(repos),
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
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
                root = prepare(repo, arm, scratch, gitmark, args)
                for t in tasks:
                    for _ in range(args.runs):
                        r = run_task(t, root, arm, args)
                        r["repo"], r["arm"] = name, arm
                        rows.append(r)
                        if args.dry_run:
                            break
                        save(out, rows, args)       # hours of runs must survive a crash
            out["rows"] += rows
            out["arms"][arm] = summarize(rows)

    if not args.dry_run:
        print_table(out)
    if args.json:
        save(out, [], args)
        print(f"\n→ {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
