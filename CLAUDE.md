# CLAUDE.md — Foundry Suite Meta-Hub

Read [AGENTS.md](AGENTS.md) and [SUITE_REGISTRY.json](SUITE_REGISTRY.json) before making changes to any Studio in the suite.

- Run `python maintain.py doctor` after edits to verify `manifest-audit`, `registry-sync`, `studio-audit`, `bloat-check`, and `test-all` (11/11).
- Never commit generated artifacts, `.env` files, or private workspace paths into public Studio repositories.
