---
name: suite-governance
description: Audit, test, diff, and maintain all 11 Ottailo Hybrid Agent Studios using Foundry maintain.py.
---

# Suite Governance Skill

## Workflow

1. Check suite inventory and tier mapping:
   ```bash
   python maintain.py status
   ```
2. Validate manifests, tiered Studio contracts, anti-leak rules, file caps, and all 11 unit test suites:
   ```bash
   python maintain.py doctor
   python maintain.py studio-audit --strict
   ```
3. Verify upstream `pinnedSources` alignment before releasing:
   ```bash
   python maintain.py diff-repos --strict
   python maintain.py upgrade-brief --markdown
   ```
