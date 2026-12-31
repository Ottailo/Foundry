# AGENTS.md — Foundry Suite Meta-Hub

You are working inside **Foundry**, the central governance and verification hub for the 11-repo **Ottailo Hybrid Agent Studios** (`hub`: `Foundry`; `build`: `Cutline`, `Voxel`, `Forma`, `Conduit`, `Atlas`; `audit`: `Aegis`, `EdgeLab`, `Veritas`, `Beacon`, `Persona`).

## Golden Rules

1. **Never vendor upstream repositories.** Each Studio pins upstream references in `engine.manifest.json` (`pinnedSources`) and documents licenses in `THIRD_PARTY_NOTICES.md`.
2. **Enforce tiered Studio contracts.** Run `python maintain.py studio-audit --strict` after modifying any Studio.
3. **Zero private leaks or AI attribution.** `studio-audit` and `doctor` reject private paths, IPs, brand names, and attribution headers across all 11 repos.
4. **Always run the full gate.** Before committing or deploying, `python maintain.py doctor` must exit 0.

## Command Routing

| Goal | Command |
| --- | --- |
| Full suite health gate | `python maintain.py doctor` |
| Verify tiered Studio structure & leaks | `python maintain.py studio-audit --strict` |
| Check pinned upstream SHAs | `python maintain.py diff-repos --strict` |
| Generate upstream upgrade brief | `python maintain.py upgrade-brief --markdown` |
| Run all 11 test suites in parallel | `python maintain.py test-all --parallel` |
| Enforce file caps & zero placeholder markers | `python maintain.py bloat-check` |
| Audit skill token budget | `python maintain.py skills-check --budget 4000` |
| Sync clean suite archive to remote host | `python sync_vps.py` |
