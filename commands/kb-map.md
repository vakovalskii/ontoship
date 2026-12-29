---
description: Build the OntoShip KB graph (gitmark map) — collapsible tree + rendered markdown + force/radial link graph as a self-contained HTML — and point the user to it.
allowed-tools: Bash(python3:*)
---

`gitmark.py` below is the project's own copy `.claude/skills/kb-search/gitmark.py` if it exists,
otherwise `${CLAUDE_PLUGIN_ROOT}/skills/kb-search/gitmark.py`. Run it with `python3` from
the project root and spell the path out: a shell variable triggers a permission prompt.

Generate and surface the knowledge-base map.

Optional `$ARGUMENTS` = output path (default `docs/docs-map.html`).

Do:
1. Refresh the index: `gitmark.py index`
2. Build the map: `gitmark.py map -o "${ARGUMENTS:-docs/docs-map.html}"`
3. Tell the user the output path and that it's a self-contained HTML (tree + link graph), and offer to open it (`open <path>`) or `serve` it.
