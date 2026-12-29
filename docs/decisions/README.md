---
node_type: index
title: Decisions
service: _platform
status: active
links:
  part_of: [../README.md]
---

# Decisions

Architectural / product decisions (ADRs) — recorded so conclusions are enforced, not
re-argued.

| Decision | What it settles |
|---|---|
| [ontoship-positioning.md](ontoship-positioning.md) | What OntoShip is for: team experience-transfer for AI-agent dev (not OSS-for-stars, not search engine) |
| [okf-alignment.md](okf-alignment.md) | OKF-compatible frontmatter (description, trust, stale_after), indexed frontmatter, and the retrieval benchmark that measured gitmark 0.2 |
| [agent-benchmark.md](agent-benchmark.md) | Measure the KB in tokens an agent spends: the four-arm agentbench design (bare/docs/indexed/onto), cold-start cost and amortisation |
| [plugin-split.md](plugin-split.md) | Two plugins, project rules over plugin defaults, a pinned project copy over the plugin's script |
