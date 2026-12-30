#!/usr/bin/env python3
"""Foundry — central maintenance & repo-finder hub for the Ottailo Suite."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

FOUNDRY_DIR = Path(__file__).resolve().parent
DEFAULT_SUITE_DIR = FOUNDRY_DIR.parent
DEFAULT_WORKSPACE = DEFAULT_SUITE_DIR.parent
DEFAULT_REPOS_DIR = DEFAULT_WORKSPACE / "Repos"
RADAR_SCRIPT = DEFAULT_WORKSPACE / ".agents" / "skills" / "skill-foundry" / "scripts" / "radar.py"

SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache"}
SCAN_EXTS = {".py", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".css", ".html", ".md", ".json"}
TODO_PATTERN = re.compile(r"\b" + "TO" + r"DO\b")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def discover_manifests(suite_dir: Path) -> list[tuple[Path, dict]]:
    """Discover all suite/<Tool>/engine.manifest.json files sorted by folder name."""
    results: list[tuple[Path, dict]] = []
    if not suite_dir.exists():
        return results
    for entry in sorted(suite_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        manifest_path = entry / "engine.manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            data = {"_error": str(exc), "name": entry.name}
        results.append((entry, data))
    return results


def extract_licenses(manifest: dict) -> str:
    """Summarize license provenance from manifest and pinnedSources."""
    licenses: list[str] = []
    if manifest.get("license"):
        licenses.append(str(manifest["license"]))
    for src in manifest.get("pinnedSources", []) or []:
        if isinstance(src, dict) and src.get("license"):
            lic = str(src["license"])
            if lic not in licenses:
                licenses.append(lic)
    return ", ".join(licenses) if licenses else "unspecified"


def cmd_status(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    manifests = discover_manifests(suite_dir)
    rows = []
    for tool_dir, data in manifests:
        pinned = data.get("pinnedSources") or []
        rows.append({
            "tool": data.get("name", tool_dir.name),
            "dir": tool_dir.name,
            "version": data.get("version", "?"),
            "personal_use": bool(data.get("personal_use", False)),
            "pinned_count": len(pinned) if isinstance(pinned, list) else 0,
            "license": extract_licenses(data),
            "testCmd": data.get("testCmd", ""),
            "error": data.get("_error", ""),
        })

    if args.json:
        print(json.dumps({"suite_dir": str(suite_dir), "count": len(rows), "tools": rows}, indent=2))
        return 0

    print(f"Ottailo Suite Status ({len(rows)} tools in {suite_dir}):")
    if not rows:
        print("  (no engine.manifest.json files found)")
        return 0
    header = f"{'Tool':<12} {'Pinned':>6} {'License':<22} {'Personal':<8} {'testCmd'}"
    print(header)
    print("-" * len(header))
    for r in rows:
        print(
            f"{r['tool']:<12} {r['pinned_count']:>6} {r['license'][:22]:<22} "
            f"{str(r['personal_use']):<8} {r['testCmd']}"
        )
    return 0


def cmd_test_all(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    manifests = discover_manifests(suite_dir)
    if not manifests:
        print(f"No suite tools found in {suite_dir}", file=sys.stderr)
        return 1

    results = []
    failed = False
    for tool_dir, data in manifests:
        name = data.get("name", tool_dir.name)
        test_cmd = data.get("testCmd")
        if not test_cmd:
            results.append({"tool": name, "ok": False, "error": "missing testCmd", "duration_s": 0.0})
            failed = True
            if not args.no_fail_fast:
                break
            continue

        t0 = time.monotonic()
        proc = subprocess.run(
            test_cmd,
            cwd=str(tool_dir),
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        dt = round(time.monotonic() - t0, 2)
        ok = proc.returncode == 0
        results.append({
            "tool": name,
            "ok": ok,
            "returncode": proc.returncode,
            "duration_s": dt,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        })
        if not args.json:
            tag = "PASS" if ok else "FAIL"
            print(f"[{tag}] {name} ({dt}s): {test_cmd}")
            if not ok:
                if proc.stdout.strip():
                    print(proc.stdout.strip())
                if proc.stderr.strip():
                    print(proc.stderr.strip(), file=sys.stderr)
        if not ok:
            failed = True
            if not args.no_fail_fast:
                break

    if args.json:
        print(json.dumps({"passed": not failed, "results": results}, indent=2))
    else:
        passed_n = sum(1 for r in results if r["ok"])
        print(f"Summary: {passed_n}/{len(results)} passed.")
    return 1 if failed else 0


def _resolve_repo_name(src) -> str:
    if isinstance(src, str):
        return Path(src).name
    if isinstance(src, dict):
        for key in ("repo", "name", "folder", "path"):
            val = src.get(key)
            if val:
                return Path(str(val)).name
    return ""


def _run_git(repo_path: Path, *git_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), *git_args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _inspect_repo_head(repo_path: Path, pinned_sha: str) -> tuple[str, str]:
    """Return (status, head_or_error) comparing repo HEAD against pinned_sha."""
    if not repo_path.is_dir():
        return "missing-repo", ""
    proc = _run_git(repo_path, "rev-parse", "HEAD")
    if proc.returncode != 0:
        return "git-error", proc.stderr.strip()
    head = proc.stdout.strip()
    if not pinned_sha:
        return "unpinned", head
    if head == pinned_sha or (len(pinned_sha) >= 7 and head.startswith(pinned_sha)):
        return "up-to-date", head
    return "outdated", head


def cmd_diff_repos(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    repos_dir = Path(args.repos_dir).resolve()
    manifests = discover_manifests(suite_dir)

    findings = []
    has_issue = False
    for tool_dir, data in manifests:
        tool_name = data.get("name", tool_dir.name)
        for src in data.get("pinnedSources", []) or []:
            repo_name = _resolve_repo_name(src)
            pinned_sha = src.get("sha", "") if isinstance(src, dict) else ""
            if not repo_name:
                continue
            status, head = _inspect_repo_head(repos_dir / repo_name, pinned_sha)
            if status in ("missing-repo", "git-error", "outdated"):
                has_issue = True
            findings.append({"tool": tool_name, "repo": repo_name, "status": status, "pinned": pinned_sha, "head": head})

    if args.json:
        print(json.dumps({"repos_dir": str(repos_dir), "findings": findings}, indent=2))
    else:
        print(f"Repo Diff ({len(findings)} pinned sources checked against {repos_dir}):")
        for f in findings:
            p_short = f["pinned"][:10] if f["pinned"] else "-"
            h_short = f["head"][:10] if f["head"] else "-"
            print(f"  [{f['status']:<12}] {f['tool']} <- {f['repo']} (pinned={p_short}, head={h_short})")
    return 1 if (args.strict and has_issue) else 0


def cmd_radar(args: argparse.Namespace) -> int:
    if not RADAR_SCRIPT.is_file():
        print(f"radar.py not found at {RADAR_SCRIPT}", file=sys.stderr)
        return 1
    cmd = [sys.executable, "-I", str(RADAR_SCRIPT), args.radar_cmd, *args.radar_args]
    proc = subprocess.run(cmd)
    return proc.returncode


def _iter_tool_files(tool_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, filenames in os.walk(tool_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in filenames:
            files.append(Path(root) / fname)
    return files


def cmd_bloat_check(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    if not suite_dir.is_dir():
        print(f"Suite directory not found: {suite_dir}", file=sys.stderr)
        return 1

    tool_dirs = [d for d in sorted(suite_dir.iterdir(), key=lambda p: p.name.lower()) if d.is_dir() and not d.name.startswith(".")]
    report = []
    all_ok = True

    for tool_dir in tool_dirs:
        violations: list[str] = []
        manifest_path = tool_dir / "engine.manifest.json"
        max_files = args.max_files
        if not manifest_path.is_file():
            violations.append("missing engine.manifest.json")
        else:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest.get("personal_use") is not True:
                    violations.append("engine.manifest.json must set personal_use: true")
                if not manifest.get("name"):
                    violations.append("engine.manifest.json missing name")
                if not manifest.get("testCmd"):
                    violations.append("engine.manifest.json missing testCmd")
                if not isinstance(manifest.get("pinnedSources"), list):
                    violations.append("engine.manifest.json pinnedSources must be a list")
                if isinstance(manifest.get("maxSourceFiles"), int) and manifest["maxSourceFiles"] > max_files:
                    max_files = manifest["maxSourceFiles"]
            except (OSError, json.JSONDecodeError) as exc:
                violations.append(f"invalid engine.manifest.json: {exc}")

        files = _iter_tool_files(tool_dir)
        if len(files) > max_files:
            violations.append(f"source file count {len(files)} exceeds limit {max_files}")

        for fpath in files:
            if fpath.suffix.lower() not in SCAN_EXTS:
                continue
            try:
                text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for idx, line in enumerate(text.splitlines(), 1):
                if TODO_PATTERN.search(line):
                    rel = fpath.relative_to(tool_dir)
                    violations.append(f"marker found in {rel}:{idx}")
                    break

        ok = len(violations) == 0
        if not ok:
            all_ok = False
        report.append({"tool": tool_dir.name, "ok": ok, "files": len(files), "violations": violations})

    if args.json:
        print(json.dumps({"ok": all_ok, "tools": report}, indent=2))
    else:
        for r in report:
            tag = "PASS" if r["ok"] else "FAIL"
            print(f"[{tag}] {r['tool']} ({r['files']} files)")
            for v in r["violations"]:
                print(f"       - {v}")
    return 0 if all_ok else 1


def _summarize_mechanisms(changed_files: list[str], commits: list[str]) -> list[str]:
    """Derive affected mechanism areas from changed file paths and commit subjects."""
    areas: list[str] = []
    for fpath in changed_files:
        parts = Path(fpath).parts
        area = parts[0] if len(parts) > 1 else fpath
        if area not in areas:
            areas.append(area)
    if not areas and commits:
        for line in commits:
            msg = line.split(" ", 1)[1] if " " in line else line
            tag = msg.split(":", 1)[0].strip() if ":" in msg else msg[:40]
            if tag and tag not in areas:
                areas.append(tag)
    return areas


def cmd_upgrade_brief(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    repos_dir = Path(args.repos_dir).resolve()
    manifests = discover_manifests(suite_dir)

    grouped: dict[tuple[str, str], dict] = {}
    for tool_dir, data in manifests:
        tool_name = data.get("name", tool_dir.name)
        for src in data.get("pinnedSources", []) or []:
            repo_name = _resolve_repo_name(src)
            pinned_sha = src.get("sha", "") if isinstance(src, dict) else ""
            if not repo_name or not pinned_sha:
                continue
            repo_path = repos_dir / repo_name
            status, head = _inspect_repo_head(repo_path, pinned_sha)
            if status != "outdated":
                continue

            key = (repo_name, pinned_sha)
            if key not in grouped:
                rev_range = f"{pinned_sha}..HEAD"
                log_proc = _run_git(repo_path, "log", rev_range, "--oneline", "-n", str(args.max_commits))
                diff_proc = _run_git(repo_path, "diff", "--name-only", rev_range)
                git_error = ""
                if log_proc.returncode == 0:
                    commits = [line.strip() for line in log_proc.stdout.splitlines() if line.strip()]
                else:
                    git_error = log_proc.stderr.strip() or "git log failed"
                    commits = []
                if diff_proc.returncode == 0:
                    changed_files = [line.strip() for line in diff_proc.stdout.splitlines() if line.strip()]
                else:
                    changed_files = []
                    if not git_error:
                        git_error = diff_proc.stderr.strip() or "git diff failed"

                grouped[key] = {
                    "repo": repo_name,
                    "pinned_sha": pinned_sha,
                    "head": head,
                    "affected_tools": [],
                    "commits": commits,
                    "changed_files": changed_files,
                    "changed_mechanisms": _summarize_mechanisms(changed_files, commits),
                    "git_error": git_error,
                }
            grouped[key]["affected_tools"].append({
                "tool": tool_name,
                "declared_mechanism": src.get("mechanism", "") if isinstance(src, dict) else "",
            })

    briefs = list(grouped.values())
    if args.json:
        print(json.dumps({
            "suite_dir": str(suite_dir),
            "repos_dir": str(repos_dir),
            "outdated_count": len(briefs),
            "briefs": briefs,
        }, indent=2))
        return 0

    lines = [f"# Foundry Upgrade Brief ({len(briefs)} upstream updates)"]
    if not briefs:
        lines.append("")
        lines.append("All pinned repositories are up to date.")
        print("\n".join(lines))
        return 0

    for b in briefs:
        tools_str = ", ".join(t["tool"] for t in b["affected_tools"])
        lines.extend([
            "",
            f"## {b['repo']} (`{b['pinned_sha'][:10]}` -> `{b['head'][:10]}`)",
            f"- **Affected suite tools**: {tools_str}",
            f"- **Changed mechanisms**: {', '.join(b['changed_mechanisms']) if b['changed_mechanisms'] else 'unknown'}",
        ])
        declared = [f"{t['tool']}: {t['declared_mechanism']}" for t in b["affected_tools"] if t["declared_mechanism"]]
        if declared:
            lines.append(f"- **Declared usage**: {'; '.join(declared)}")
        if b["git_error"]:
            lines.append(f"- **Git note**: {b['git_error']}")
        if b["commits"]:
            lines.append("- **Upstream commits**:")
            for c in b["commits"]:
                lines.append(f"  - `{c}`")
        if b["changed_files"]:
            lines.append("- **Changed files**:")
            for fpath in b["changed_files"]:
                lines.append(f"  - `{fpath}`")
    print("\n".join(lines))
    return 0


def _validate_manifest(manifest_path: Path) -> list[str]:
    """Validate required fields and pinnedSources schema in an engine.manifest.json."""
    if not manifest_path.is_file():
        return ["missing engine.manifest.json"]
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"invalid engine.manifest.json: {exc}"]
    if not isinstance(data, dict):
        return ["manifest root must be a JSON object"]

    violations: list[str] = []
    for field in ("name", "version", "testCmd"):
        val = data.get(field)
        if not isinstance(val, str) or not val.strip():
            violations.append(f"missing or empty {field}")
    if data.get("personal_use") is not True:
        violations.append("personal_use must be true")

    pinned = data.get("pinnedSources")
    if not isinstance(pinned, list):
        violations.append("pinnedSources must be a list")
    else:
        for idx, src in enumerate(pinned):
            if not isinstance(src, dict):
                violations.append(f"pinnedSources[{idx}] must be an object")
                continue
            for key in ("repo", "sha", "license"):
                val = src.get(key)
                if not isinstance(val, str) or not val.strip():
                    violations.append(f"pinnedSources[{idx}] missing or empty {key}")
    return violations


def cmd_manifest_audit(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    if not suite_dir.is_dir():
        print(f"Suite directory not found: {suite_dir}", file=sys.stderr)
        return 1

    tool_dirs = [d for d in sorted(suite_dir.iterdir(), key=lambda p: p.name.lower()) if d.is_dir() and not d.name.startswith(".")]
    report = []
    all_ok = True
    for tool_dir in tool_dirs:
        violations = _validate_manifest(tool_dir / "engine.manifest.json")
        ok = len(violations) == 0
        if not ok:
            all_ok = False
        report.append({"tool": tool_dir.name, "ok": ok, "violations": violations})

    if args.json:
        print(json.dumps({"ok": all_ok, "count": len(report), "tools": report}, indent=2))
    else:
        for r in report:
            tag = "PASS" if r["ok"] else "FAIL"
            print(f"[{tag}] {r['tool']}")
            for v in r["violations"]:
                print(f"       - {v}")
        passed = sum(1 for r in report if r["ok"])
        print(f"Summary: {passed}/{len(report)} manifests valid.")
    return 0 if all_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Foundry — Ottailo Suite maintenance CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="List all suite tools, pinnedSources, license provenance, and testCmd")
    p_status.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_status.add_argument("--json", action="store_true")

    p_test = sub.add_parser("test-all", help="Run every tool's testCmd, failing fast on regression")
    p_test.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_test.add_argument("--no-fail-fast", action="store_true")
    p_test.add_argument("--json", action="store_true")

    p_diff = sub.add_parser("diff-repos", help="Compare Repos/<name> HEAD vs pinnedSources[].sha")
    p_diff.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_diff.add_argument("--repos-dir", default=str(DEFAULT_REPOS_DIR))
    p_diff.add_argument("--strict", action="store_true")
    p_diff.add_argument("--json", action="store_true")

    p_brief = sub.add_parser("upgrade-brief", help="Generate JSON/Markdown Upgrade Brief for outdated pinnedSources")
    p_brief.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_brief.add_argument("--repos-dir", default=str(DEFAULT_REPOS_DIR))
    p_brief.add_argument("--max-commits", type=int, default=10)
    p_brief.add_argument("--markdown", action="store_true")
    p_brief.add_argument("--json", action="store_true")

    p_audit = sub.add_parser("manifest-audit", help="Validate all suite/*/engine.manifest.json files")
    p_audit.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_audit.add_argument("--json", action="store_true")

    p_radar = sub.add_parser("radar", help="Delegate to skill-foundry radar.py (doctor, status, harvest, triage, plan)")
    p_radar.add_argument("radar_cmd", choices=["doctor", "status", "harvest", "triage", "plan"])
    p_radar.add_argument("radar_args", nargs=argparse.REMAINDER)

    p_bloat = sub.add_parser("bloat-check", help="Verify each tool stays lean with valid personal_use manifest")
    p_bloat.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_bloat.add_argument("--max-files", type=int, default=15)
    p_bloat.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "status": cmd_status,
        "test-all": cmd_test_all,
        "diff-repos": cmd_diff_repos,
        "upgrade-brief": cmd_upgrade_brief,
        "manifest-audit": cmd_manifest_audit,
        "radar": cmd_radar,
        "bloat-check": cmd_bloat_check,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
