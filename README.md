<p align="center">
  <img src="assets/banner.svg" alt="Foundry Meta-Hub Banner" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-2.0.0-38bdf8?style=flat-square" alt="Version 2.0.0" />
  <img src="https://img.shields.io/badge/tier-meta--hub-0ea5e9?style=flat-square" alt="Meta-Hub" />
  <img src="https://img.shields.io/badge/license-MIT-10b981?style=flat-square" alt="MIT License" />
</p>

# Foundry

**One command to keep eleven agent studios honest.**

Most multi-repo toolkits drift out of sync the moment you blink — manifests go stale, tests silently break, or someone accidentally commits a local path. **Foundry** sits one level above your studio folders and runs the whole health check in one shot: manifest validation, registry sync, tiered studio structure, private-leak scanning, bloat caps, and parallel unit tests.

```mermaid
flowchart LR
  A[maintain.py doctor] --> B[manifest-audit + registry-sync]
  A --> C[studio-audit + leak-scan]
  A --> D[bloat-check]
  A --> E[parallel test-all across 11 studios]
```

## Point Your Agent Here

Drop Foundry next to your studios (in `studios/`, `~/Downloads/`, or any folder you like — it resolves its parent directory dynamically):

```bash
git clone https://github.com/Ottailo/Foundry.git
cd Foundry
python maintain.py doctor
python maintain.py studio-audit --strict
```

## What It Checks

* `doctor`: Runs `manifest-audit`, `registry-sync`, `studio-audit` (with anti-leak scan), `bloat-check`, and parallel `test-all`.
* `studio-audit --strict`: Verifies `hub`, `build`, and `audit` studio contracts, `SKILL.md` YAML frontmatter, and zero private-leak/attribution hygiene.
* `diff-repos --strict` / `upgrade-brief --markdown`: Compares local upstream clones against `pinnedSources[].sha` and prints what changed upstream.
* `bloat-check`: Enforces tier-aware file caps and blocks unfinished placeholder markers.
* `sync_vps.py`: Packages a clean tarball and verifies `maintain.py status` and `test-all` on a remote host over SSH.

## Works Anywhere

Foundry discovers sibling studios via `Path(__file__).resolve().parent.parent`, not a hardcoded folder name. Clone it alone or alongside any subset of the 11 studios.

## Tests

```bash
python -m unittest discover -s tests -v
```
