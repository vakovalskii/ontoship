---
description: Compose or update a knowledge-base document for the given topic following the OntoShip ontology (node_type, frontmatter, typed links, folder README index). Wraps the kb-curate skill.
allowed-tools: Bash(python3:*)
---

`gitmark.py` below is the project's own copy `.claude/skills/kb-search/gitmark.py` if it exists,
otherwise `${CLAUDE_PLUGIN_ROOT}/skills/kb-search/gitmark.py`. Run it with `python3` from
the project root and spell the path out: a shell variable triggers a permission prompt.

Compose or update a KB document for: `$ARGUMENTS`

Follow the `kb-curate` skill (ontology over code). The project's own rules win over the defaults
below: read its `docs/ontology.md` and rules for `docs/` first.

1. **Search first** — `gitmark.py search "$ARGUMENTS"`.
   If the topic already exists → **edit that doc**, don't create a second one.
2. **Pick a `node_type`** — `service` · `reference` · `runbook` · `gotcha` · `decision` ·
   `plan` · `guide` · `report` · `index` (unsure → spec = `reference`, how-to = `guide`)
   and the **right folder** (service → `docs/services/<svc>/`, cross-cutting → `docs/reference/`,
   ops → `docs/ops/`, plan → `docs/plans/`, decision → `docs/decisions/`).
3. **Write frontmatter** — `node_type`, `title`, `description` (one sentence in the words of
   someone who hasn't read the doc), `service`, `status: active`, `updated: <today>`,
   `generated: { by: claude-code/<model>, at: <now>Z }`. Perishable facts → `stale_after`.
   Never add a `human:` entry to `verified` yourself.
4. **Add ≥1 typed link** — to code (`documents`/`implemented_by`) or a sibling doc
   (`depends_on`/`relates_to`). No orphans.
5. **Update the folder `README.md`** (its index): `gitmark.py toc --write` if it has a
   `gitmark:toc` block, otherwise add `- [Title](file.md) — description`.
6. **Lint + reindex** — `gitmark.py lint`
   then `gitmark.py index`.

Report which file you created/updated, its `node_type`, and the links you added.
