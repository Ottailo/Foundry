# Foundry

Central maintenance, manifest auditing, bloat gating, and remote deployment CLI for multi-tool engineering suites.

## What It Does

* `status`: Lists all registered suite tools, manifest metadata, and test commands.
* `manifest-audit`: Validates every tool manifest for required fields, versioning, and runnable test commands.
* `bloat-check`: Enforces per-tool file caps and blocks unresolved placeholder markers from shipping.
* `test-all`: Runs every tool's unit test suite and fails fast on any regression.
* `diff-repos` / `upgrade-brief`: Inspects upstream repository changes and generates structured upgrade briefs.
* `sync_vps.py`: Packages clean source archives and runs remote verification over SSH.

## Usage

```bash
python maintain.py status
python maintain.py manifest-audit
python maintain.py bloat-check
python maintain.py test-all
python maintain.py upgrade-brief --markdown
```

## Tests

```bash
python -m unittest discover -s tests -v
```
