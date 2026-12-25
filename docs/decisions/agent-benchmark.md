---
node_type: decision
title: Measure the KB in tokens an agent spends, not in ranking quality
description: "Why kbbench is not enough, and the four-arm agentbench design (bare/docs/indexed/onto) that measures cold-start and onboarding cost of a repo with and without the knowledge base."
service: _platform
status: active
updated: 2026-12-12
tags: [benchmark, tokens, onboarding, cold-start, agents, adr]
generated: { by: claude-code/opus-5, at: 2026-12-12T00:00:00Z }
links:
  documents: [../../bench/agentbench.py]
  depends_on: [okf-alignment.md]
  relates_to: [ontoship-positioning.md, ../../bench/kbbench.py]
---

# Decision: measure the KB in tokens, with a four-arm agent benchmark

## Context

`kbbench` answers "does the engine rank the right doc first?" and it answered it
well: 0.69 hit@1 against grep's 0.30 ([okf-alignment.md](okf-alignment.md)). But
that is a statement about a ranking function, and nobody adopts a ranking
function. The question a team actually asks before adopting OntoShip is:

> A new agent is dropped into our repo with zero context. Does the knowledge base
> make it cheaper, and by how much — and was building the KB worth what it cost?

Nothing in the repo measures that today. The gap matters commercially too: the
plugins that spread in 2026 all led with one token number, because that is the
unit teams are billed in. Ranking metrics do not travel.

## Decision

Add `bench/agentbench.py`: run a real agent on real tasks in the same repo
prepared four different ways, and compare what it spends.

### Arms

| arm | repo contains | isolates |
|---|---|---|
| **A** `bare` | code only, docs removed | the floor |
| **B** `docs` | the same markdown, no gitmark — agent greps it | value of *writing docs at all* |
| **C** `indexed` | docs + `gitmark search`, frontmatter and `docs/ontology.md` removed | **value of the index** |
| **D** `onto` | docs + gitmark + ontology, lint-clean | **value of the ontology** |

Two arms would be dishonest. "Repo with our product beats bare repo" is a claim
about documentation existing, not about OntoShip, and the first serious reader
will say so. The load-bearing comparisons are **B→C** and **C→D**: they are the
only ones that separate this tool from "a folder of markdown". If B→C turns out
small, that is a finding worth having before someone else publishes it.

**The baseline keeps its tools.** A and B get Read, Glob and Grep. A crippled
baseline would invalidate every number in the table.

### Task kinds

| kind | task | graded by | status |
|---|---|---|---|
| `locate` | "which file answers this?" | gold path, mechanical | **v0** |
| `answer` | needs synthesis across docs | gold answer + judge model | later |
| `act` | make a small change | the repo's own tests | later |

v0 implements `locate` and reuses the existing kbbench QA format, so the 198
questions already collected work unchanged — same gold, new unit of measure.

### Metrics

Per arm, median over `--runs`: total tokens, **uncached input tokens**, output
tokens, tool calls, turns, wall clock, cost, success rate, and
`first_hit_tokens` — tokens burned before the agent first touches a gold file.

`first_hit_tokens` is the onboarding number: the price of orientation for an
agent that has never seen the repo. It is the one intended for the README.

**Success and tokens are always reported together.** An agent that gives up
early is cheap. A token saving with a success drop is a regression.

### Amortisation

The KB is not free — `/onto-doc` costs tokens to produce. Report it as its own
line and derive:

```
break-even = cost of building the KB / tokens saved per task
```

so the claim becomes "the KB pays for itself on the 7th question" rather than a
bare multiplier. The build cost will be found anyway; publishing it first is
cheaper than being caught omitting it.

## Consequences

**Isolation is part of the measurement.** Runs pass `--setting-sources project`
so the operator's own `~/.claude` memory and global `CLAUDE.md` do not leak into
the result, `--allowedTools` is fixed per arm, `--model` is pinned to a full
version string rather than an alias, and `--max-turns` caps runaway loops (a
run that hits the cap counts as a failure, not as a cheap success). Arms are
built in a scratch copy, never in the source repo.

**Non-determinism is handled by repetition, not hope.** Default `--runs 5`,
medians reported, spread published. A single run is an anecdote.

**Prompt caching is reported separately.** Cache hits make the second run of
anything look cheap for reasons unrelated to the KB, so uncached input tokens
are a column of their own and arm order should be alternated.

### Known threats to validity

1. **Questions written from the docs** measure how well the KB was fitted to the
   questions. For agentbench, questions must be written from *code*, ideally by a
   different model than the one under test.
2. **Selection bias.** Seven KBs the author also maintains is a biased sample. At
   least one repo must be somebody else's, with its KB produced by `/onto-doc`
   without hand-tuning, or the numbers will not be believed — correctly.
3. **Vocabulary leak.** A question phrased in ontology terms (`node_type`, a
   type name) hands arms C and D an unearned advantage.
4. **The natural experiment is stronger than the synthetic one.** A production
   repo has 617 KB commits since March 2026, so a real "before" state exists in
   git. Running one task set against the commit before the KB and against today
   needs no synthetic arms at all — git already recorded A and B.

## Status

Design and harness landed; **no results yet**. The tables stay empty until a run
happens on QA sets that satisfy threat 1, and no number from this benchmark goes
into the README before then.
