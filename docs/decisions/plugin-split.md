---
node_type: decision
title: Knowledge base and dev-flow are separate plugins
description: "Why /ship and dev-flow moved out of the gitmark plugin, and what wins when the plugin and a project's own rules disagree."
service: _platform
status: active
updated: 2026-12-29
generated: { by: claude-code/opus-5-6, at: 2026-12-29T09:00:00Z }
links:
  documents: [../../.claude-plugin/marketplace.json, ../../plugins/ontoship-flow]
  relates_to: [../reference/architecture.md]
---

# Knowledge base and dev-flow are separate plugins

## Context

A project with its own branch and release process wanted only the knowledge base. The single plugin
also brought `/ship`, which merges through `dev`, and advised rewriting a `CLAUDE.md` that the
project's own check protects. The project had to copy the files and patch their text on every update.

## Decision

- `gitmark` is the knowledge base only. `ontoship-flow` carries `/ship`, `dev-flow`, `dev-loop`.
- The skills are defaults. The project's `AGENTS.md`, `docs/ontology.md` and rules win.
- A project's own `.claude/skills/kb-search/gitmark.py` wins over the plugin's script: it is pinned to
  a reviewed version and is the one CI runs.
- The version is bumped on every plugin change, otherwise installed copies do not update.

## Consequences

- `/ship` disappears for 0.4 users until they install `ontoship-flow`.
- With auto-update on, whatever lands in `main` reaches people without another review. `main` takes
  changes only through a reviewed merge.

## Rejected

- **One plugin with a setting that hides the flow.** Skills are loaded from folders; a switch would
  have to live in the text of each one.
- **Separate repositories.** The flow writes its specs through the knowledge base and is tested with it.
