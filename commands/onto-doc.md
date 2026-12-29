---
description: Build the ENTIRE knowledge base for this repo — survey the codebase, then dispatch kb-curate curator agents per area to produce docs/ (per-service READMEs, reference specs, runbooks, decisions, entry point) following the OntoShip ontology, then lint + index + map. Use to bootstrap or rebuild a project's whole KB.
allowed-tools: Bash(python3:*), Task
---

`gitmark.py` below is the project's own copy `.claude/skills/kb-search/gitmark.py` if it exists,
otherwise `${CLAUDE_PLUGIN_ROOT}/skills/kb-search/gitmark.py`. Run it with `python3` from
the project root and spell the path out: a shell variable triggers a permission prompt.

Build (or rebuild) the **whole OntoShip KB** for this repository by fanning out curator agents.

Scope hint: `$ARGUMENTS` — empty = whole repo; or a subset (e.g. `services/api services/billing`, or "only reference docs").

The project's own rules win over the defaults below: read its `AGENTS.md`, `docs/ontology.md` and rules
for `docs/` first, and pass them to every curator. Files the project protects are changed only with
a human's consent.

## Plan

1. **Survey the repo** — map top-level dirs, services/modules, entry points, build/deploy
   files, and existing docs. Check current coverage:
   `gitmark.py stat`.

2. **Decompose into doc areas** — one unit of work per area:
   - each service/component → `docs/services/<svc>/README.md` (`node_type: service`)
   - cross-cutting specs (architecture, billing, limits, security) → `docs/reference/` (`reference`)
   - operational procedures → `docs/ops/` (`runbook` / `gotcha`)
   - architectural decisions → `docs/decisions/` (`decision`)

3. **Dispatch curators (fan-out)** — for each area spawn a **subagent (Task)** that follows the
   `kb-curate` skill on that slice only:
   - search first (don't duplicate); pick `node_type` + correct folder;
   - write frontmatter (`node_type`, `title`, `service`, `status: active`, `updated`);
   - add ≥1 typed link to the code it documents (`documents:[src/…]` / `implemented_by`);
   - leave a folder index with a `gitmark:toc` block alone; `gitmark.py toc --write` rebuilds all of
     them once, after every curator is done. Add a line by hand only to an index without the block.
   Run independent areas in parallel; keep each agent scoped to its area to avoid collisions.

4. **Entry point + indexes** — `AGENTS.md` is the entry point: a header (what the project is,
   3–5 key rules) and a short tree of `docs/` linking `docs/README.md`. `CLAUDE.md`
   imports it with a line `@AGENTS.md`. If that line is there, leave the file alone; if all rules
   sit in `CLAUDE.md`, move them to `AGENTS.md`, no copies (lint I9).
   `docs/README.md` is the master index, and every folder has a README index.

5. **Verify & derive** —
   `gitmark.py lint` (fix broken links / orphans /
   missing frontmatter), then `gitmark.py index`, then
   `gitmark.py map`.

6. **Report** — how many docs created/updated, KB coverage before→after, lint result, and the
   map path. List any areas that need a human decision.

Principle: md+git is the source of truth; derived (index, graph) is regenerated. Never
duplicate — edit existing docs. Keep curator agents scoped so they don't fight over files.
