# Foundry

Central governance, manifest auditing, tiered Studio auditing, bloat gating, and remote verification hub for the 11-repo **Ottailo Hybrid Agent Studios**.

## What It Does

* `doctor`: Single-command gate running `manifest-audit`, `registry-sync`, `studio-audit` (with anti-leak scan), `bloat-check`, and parallel `test-all`.
* `studio-audit`: Enforces tiered Studio structure (`hub`, `build`, `audit`), `SKILL.md` frontmatter validity, and zero private-leak/attribution hygiene.
* `status`: Lists all registered studios, pinned upstream sources, licenses, and test commands.
* `bloat-check`: Enforces tier-aware per-studio file caps and blocks unresolved placeholder markers.
* `diff-repos` / `upgrade-brief`: Compares local upstream clones against `pinnedSources[].sha` and generates upgrade briefs.
* `sync_vps.py`: Packages clean source archives and runs remote verification over SSH.

## Usage

```bash
python maintain.py doctor
python maintain.py studio-audit --strict
python maintain.py diff-repos --strict
python maintain.py test-all --parallel
```

## Tests

```bash
python -m unittest discover -s tests -v
```
