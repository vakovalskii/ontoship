# Benchmarks

Two of them, one level apart:

| harness | question | unit |
|---|---|---|
| [`kbbench.py`](#kbbench--retrieval) | does the engine rank the right doc first? | hit@1, MRR |
| [`agentbench.py`](#agentbench--what-it-costs-an-agent) | does the KB make a cold agent cheaper? | tokens |

---

# kbbench — retrieval

Answers one question with numbers: **given a question, does the engine put the doc that
answers it at the top?** Used to compare gitmark versions against each other and against
`grep` (what an agent does without the skill).

## QA set

JSONL, one question per line, `gold` = repo-relative path(s) of the answering doc:

```json
{"id": "acme-01", "kind": "paraphrase", "q": "how do we roll back a bad deploy?", "gold": ["docs/ops/deploy.md"]}
```

`kind`: `paraphrase` (natural question, not copying the title), `keyword` (2–4 terms you
would type), `typo` (keywords with realistic typos / wrong morphology). Generate ~30 per
repo — an agent reading 30 docs and writing one question each works well; ask it to
describe the need the way someone who has *not* read the doc would.

QA sets describe private projects, so keep them out of git: `bench/local/` and
`bench/results/` are gitignored.

## Run

```bash
python3 bench/kbbench.py \
  --repo acme=~/src/acme --qa acme=bench/local/acme.jsonl \
  --repo beta=~/src/beta --qa beta=bench/local/beta.jsonl \
  --engine grep \
  --engine old=bench/local/variants/gitmark_v01.py \
  --engine new=skills/kb-search/gitmark.py \
  --json bench/results/run.json
```

`--engine NAME=path/to/gitmark.py[,extra,search,args]` — any gitmark-compatible CLI
(`--root R index`, `--root R search Q -k K --json`). The previous version is one
`git show <ref>:skills/kb-search/gitmark.py > …` away.

Engines rebuild `.gitmark/index.db` inside each repo. To leave real repos untouched, run
against a mirror: copy just the `*.md` (+ `.gitignore`, `.gitmarkignore`) into a scratch
dir, `git init` it and `git add` the files the original repo tracks.

Output: hit@1, hit@5, MRR@k overall, per query kind and per repo; search latency; index
time and file count per repo. `--json` keeps per-question ranks and top-5 for failure
analysis.

## Tuning

`gitmark.py` reads `GITMARK_TUNE='{"CHANNEL_W": {...}, "PRIOR": {...}, "RRF_K": 5}'` so
ranking weights can be grid-searched without editing code. Split questions into dev/test
(e.g. odd/even), pick on dev, report test.

## Results so far

See [docs/decisions/okf-alignment.md](../docs/decisions/okf-alignment.md).

---

# agentbench — what it costs an agent

kbbench measures a ranking function. Nobody adopts a ranking function. This one asks the
question teams actually ask: **a new agent is dropped into the repo cold — does the KB
make it cheaper, and did building the KB pay for itself?** The unit is tokens.

## Arms

The same repo, prepared four ways:

| arm | repo contains | isolates |
|---|---|---|
| `A` | code only, docs removed | the floor |
| `B` | the same markdown, no gitmark | value of writing docs at all |
| `C` | docs + `gitmark search`, frontmatter and `docs/ontology.md` removed | **value of the index** |
| `D` | docs + gitmark + ontology, lint-clean | **value of the ontology** |

The comparisons that matter are **B→C** and **C→D**. A→D only proves documented beats
undocumented, which nobody disputes. In `A` and `B` the agent keeps Read/Glob/Grep — a
crippled baseline would make every number worthless.

## Run

QA sets are the kbbench ones, unchanged — same gold, new unit:

```bash
python3 bench/agentbench.py \
  --repo acme=~/src/acme --qa acme=bench/local/acme.jsonl \
  --arm B --arm C --runs 5 \
  --json bench/results/agent.json

python3 bench/agentbench.py ... --dry-run    # print the commands, spend nothing
```

Per arm, median over `--runs`: success rate, total tokens, uncached input tokens, tool
calls, turns, cost, and **`first_hit_tokens`** — tokens burned before the agent first
touches the right file. That last one is the cold-start/onboarding number.

**How C differs from D.** Both get the index. In `C` the YAML frontmatter is stripped from
every markdown file and `docs/ontology.md` is removed before indexing, so the text is the
same and only the typed layer is gone. Without that the two arms are one tree and C→D
measures run-to-run noise.

**Grading is strict.** A run succeeds only when the last `ANSWER:` line names exactly one
path and it is a gold path. No `ANSWER:` line, or a line listing several candidates, is a
failure.

**Read success and tokens together.** An agent that gives up early is cheap; a token
saving with a success drop is a regression.

## Rules that keep it honest

- `--setting-sources project` — otherwise you measure your own `~/.claude`, not the repo.
- `--model` takes a full version string, never an alias.
- `--runs 5` and medians: agents are non-deterministic, one run is an anecdote.
- Uncached input is its own column; prompt caching makes any second run look cheap.
- Arms are built in a scratch copy — the source repo is never touched.
- Questions must be written **from the code**, not from the docs, or you are measuring how
  well the KB was fitted to the questions.
- Report the cost of building the KB (`/onto-doc`) as its own line, and derive the
  break-even: "pays for itself on the Nth question".

Design, threats to validity and what is still unimplemented (`answer`, `act` task kinds):
[docs/decisions/agent-benchmark.md](../docs/decisions/agent-benchmark.md).

**No results yet** — the harness landed, the run has not happened.
