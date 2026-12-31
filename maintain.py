#!/usr/bin/env python3
"""Foundry — central maintenance & repo-finder hub for the Ottailo Suite."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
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
DEFAULT_REGISTRY = FOUNDRY_DIR / "SUITE_REGISTRY.json"
SKILLS_SCRIPTS_DIR = DEFAULT_WORKSPACE / ".agents" / "skills" / "skill-foundry" / "scripts"
RADAR_SCRIPT = SKILLS_SCRIPTS_DIR / "radar.py"
ADD_REPO_SCRIPT = SKILLS_SCRIPTS_DIR / "add_repo.py"
SYNC_SKILLS_SCRIPT = DEFAULT_WORKSPACE / ".agents" / "scripts" / "sync_and_verify.py"

SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache"}
SCAN_EXTS = {".py", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".css", ".html", ".md", ".json", ".yml", ".yaml", ".service"}
TODO_PATTERN = re.compile(r"\b" + "TO" + r"DO\b")
TIER_MAX_FILES = {"build": 45, "audit": 25, "hub": 25}
_LEAK_PATTERNS = [
    ("machine_path", re.compile(r"(?:c:[/\\]users[/\\]hp|/users/hp)", re.I)),
    ("private_ip", re.compile(r"140\.238\.65\.251")),
    ("private_account", re.compile(r"(?:48735120|oracle_vps)", re.I)),
    ("private_brand", re.compile(r"\b(?:voice_card|asfacile|machivital|whotstreet|ziqura|ottailobhegbe)\b", re.I)),
    ("ai_attribution", re.compile(r"co-" + r"authored-by", re.I)),
]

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


def _run_single_tool_test(tool_dir: Path, data: dict) -> dict:
    """Execute one tool's testCmd and return a structured result dict."""
    name = data.get("name", tool_dir.name)
    test_cmd = data.get("testCmd")
    if not test_cmd:
        return {"tool": name, "ok": False, "error": "missing testCmd", "duration_s": 0.0, "stdout": "", "stderr": ""}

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
    return {
        "tool": name,
        "testCmd": test_cmd,
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "duration_s": dt,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def _run_all_tests(manifests: list[tuple[Path, dict]], parallel: bool = False, workers: int = 0, no_fail_fast: bool = False) -> tuple[bool, list[dict]]:
    """Run tests across manifests sequentially or in parallel, returning (all_ok, results)."""
    results: list[dict] = []
    if parallel:
        max_workers = workers if workers > 0 else min(8, max(1, len(manifests)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(lambda item: _run_single_tool_test(item[0], item[1]), manifests))
        failed = any(not r["ok"] for r in results)
        return (not failed), results

    failed = False
    for tool_dir, data in manifests:
        res = _run_single_tool_test(tool_dir, data)
        results.append(res)
        if not res["ok"]:
            failed = True
            if not no_fail_fast:
                break
    return (not failed), results


def cmd_test_all(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    manifests = discover_manifests(suite_dir)
    if not manifests:
        print(f"No suite tools found in {suite_dir}", file=sys.stderr)
        return 1

    all_ok, results = _run_all_tests(
        manifests,
        parallel=bool(getattr(args, "parallel", False)),
        workers=int(getattr(args, "workers", 0) or 0),
        no_fail_fast=bool(getattr(args, "no_fail_fast", False)),
    )

    if args.json:
        print(json.dumps({"passed": all_ok, "results": results}, indent=2))
    else:
        for res in results:
            tag = "PASS" if res["ok"] else "FAIL"
            cmd_str = res.get("testCmd") or res.get("error", "")
            print(f"[{tag}] {res['tool']} ({res['duration_s']}s): {cmd_str}")
            if not res["ok"]:
                if res.get("stdout"):
                    print(res["stdout"])
                if res.get("stderr"):
                    print(res["stderr"], file=sys.stderr)
        passed_n = sum(1 for r in results if r["ok"])
        print(f"Summary: {passed_n}/{len(results)} passed.")
    return 0 if all_ok else 1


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
                if isinstance(manifest.get("studioTier"), str) and manifest["studioTier"] in TIER_MAX_FILES:
                    max_files = max(max_files, TIER_MAX_FILES[manifest["studioTier"]])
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


def _check_registry_sync(suite_dir: Path, registry_path: Path) -> list[str]:
    """Verify SUITE_REGISTRY.json tool list matches discovered suite/<Tool> manifests."""
    if not registry_path.is_file():
        return []
    try:
        reg = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"invalid SUITE_REGISTRY.json: {exc}"]

    reg_names = {str(t.get("name", "")).strip() for t in (reg.get("tools") or []) if isinstance(t, dict) and t.get("name")}
    actual_names = {data.get("name", tool_dir.name) for tool_dir, data in discover_manifests(suite_dir)}
    violations: list[str] = []
    missing_from_reg = sorted(actual_names - reg_names)
    extra_in_reg = sorted(reg_names - actual_names)
    if missing_from_reg:
        violations.append(f"SUITE_REGISTRY.json missing tools: {', '.join(missing_from_reg)}")
    if extra_in_reg:
        violations.append(f"SUITE_REGISTRY.json has unknown tools: {', '.join(extra_in_reg)}")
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

    registry_path = Path(args.registry).resolve() if getattr(args, "registry", None) else (suite_dir / "Foundry" / "SUITE_REGISTRY.json")
    registry_violations = _check_registry_sync(suite_dir, registry_path)
    if registry_violations:
        all_ok = False

    if args.json:
        print(json.dumps({"ok": all_ok, "count": len(report), "tools": report, "registry_violations": registry_violations}, indent=2))
    else:
        for r in report:
            tag = "PASS" if r["ok"] else "FAIL"
            print(f"[{tag}] {r['tool']}")
            for v in r["violations"]:
                print(f"       - {v}")
        for v in registry_violations:
            print(f"[FAIL] Registry: {v}")
        passed = sum(1 for r in report if r["ok"])
        print(f"Summary: {passed}/{len(report)} manifests valid.")
    return 0 if all_ok else 1


def _run_external_python(script_path: Path, extra_args: list[str], missing_msg: str) -> int:
    """Delegate to a Tier 1 workspace script with -I, degrading cleanly if absent (e.g. on VPS)."""
    if not script_path.is_file():
        print(missing_msg, file=sys.stderr)
        return 1
    proc = subprocess.run([sys.executable, "-I", str(script_path), *extra_args])
    return proc.returncode


def cmd_onboard(args: argparse.Namespace) -> int:
    return _run_external_python(
        ADD_REPO_SCRIPT,
        [args.url, *args.add_args],
        f"add_repo.py not found at {ADD_REPO_SCRIPT} (workspace-only Tier 3 onboarding)",
    )


def _audit_skill_tokens(skills_dir: Path, budget: int = 0, top_n: int = 0) -> tuple[bool, dict]:
    """Measure SKILL.md description token cost (~chars/4) inspired by agent-skills-doctor."""
    entries: list[dict] = []
    if skills_dir.is_dir():
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            text = skill_md.read_text(encoding="utf-8", errors="replace")
            desc = ""
            m = re.search(r"^description:\s*(.+)$", text, re.MULTILINE)
            if m:
                desc = m.group(1).strip().strip("'\"")
            tokens = max(1, len(desc) // 4) if desc else 0
            entries.append({"skill": skill_md.parent.name, "desc_chars": len(desc), "tokens": tokens, "lines": len(text.splitlines())})
    entries.sort(key=lambda e: e["tokens"], reverse=True)
    total_tokens = sum(e["tokens"] for e in entries)
    ok = True if budget <= 0 else (total_tokens <= budget)
    return ok, {"ok": ok, "total_tokens": total_tokens, "budget": budget, "top": entries[:top_n] if top_n > 0 else entries[:5], "count": len(entries)}


def cmd_skills_check(args: argparse.Namespace) -> int:
    extra = ["--sync"] if args.sync else []
    budget = int(getattr(args, "budget", 0) or 0)
    top_n = int(getattr(args, "top", 0) or 0)
    if not SYNC_SKILLS_SCRIPT.is_file():
        msg = f"sync_and_verify.py not found at {SYNC_SKILLS_SCRIPT} (skipping on standalone/VPS host)"
        if args.allow_missing:
            print(f"[SKIP] {msg}")
            return 0
        print(msg, file=sys.stderr)
        return 1
    rc = _run_external_python(SYNC_SKILLS_SCRIPT, extra, "")
    if budget > 0 or top_n > 0:
        ok, stats = _audit_skill_tokens(DEFAULT_WORKSPACE / ".agents" / "skills", budget=budget, top_n=top_n)
        print(f"Skill Token Budget: {stats['total_tokens']} tokens across {stats['count']} skills" + (f" (budget={budget})" if budget > 0 else ""))
        for item in stats["top"]:
            print(f"  - {item['skill']}: ~{item['tokens']} tokens ({item['lines']} lines)")
        if not ok:
            print(f"[FAIL] Skill token budget exceeded: {stats['total_tokens']} > {budget}", file=sys.stderr)
            return 1
    return rc


def _validate_skill_frontmatter(skill_md: Path) -> list[str]:
    """Ensure a portable SKILL.md starts with YAML frontmatter containing name and description."""
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [f"{skill_md.name}: unreadable ({exc})"]
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return [f"{skill_md.parent.name}/SKILL.md missing YAML frontmatter"]
    end_idx = None
    for idx in range(1, min(len(lines), 40)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return [f"{skill_md.parent.name}/SKILL.md unclosed YAML frontmatter"]
    fm_block = "\n".join(lines[1:end_idx])
    violations: list[str] = []
    if not re.search(r"^name:\s*\S+", fm_block, re.MULTILINE):
        violations.append(f"{skill_md.parent.name}/SKILL.md frontmatter missing name")
    if not re.search(r"^description:\s*\S+", fm_block, re.MULTILINE):
        violations.append(f"{skill_md.parent.name}/SKILL.md frontmatter missing description")
    return violations


def _scan_leaks(tool_dir: Path, tool_name: str) -> list[str]:
    """Scan all text files in tool_dir for private paths, IPs, brands, or AI attribution."""
    violations: list[str] = []
    for fpath in _iter_tool_files(tool_dir):
        if fpath.suffix.lower() not in SCAN_EXTS:
            continue
        rel = fpath.relative_to(tool_dir).as_posix()
        if tool_name == "Foundry" and rel in {"maintain.py", "tests/test_foundry.py"}:
            continue
        try:
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for label, pat in _LEAK_PATTERNS:
            for idx, line in enumerate(text.splitlines(), 1):
                if pat.search(line):
                    violations.append(f"leak ({label}) in {rel}:{idx}")
                    break
    return violations


def _audit_single_studio(tool_dir: Path, manifest: dict, strict: bool = False) -> tuple[list[str], bool]:
    """Validate tiered Studio contract and anti-leak rules for a single suite tool."""
    name = manifest.get("name", tool_dir.name)
    tier = manifest.get("studioTier")
    violations: list[str] = []

    if tier is None:
        if strict:
            violations.append("missing studioTier (expected build, audit, or hub)")
        return violations + _scan_leaks(tool_dir, name), False

    if tier not in TIER_MAX_FILES:
        violations.append(f"invalid studioTier: {tier!r} (expected build, audit, or hub)")
        return violations + _scan_leaks(tool_dir, name), True

    for req_file in ("AGENTS.md", "CLAUDE.md", "README.md", "docs/TOOLS.md", "THIRD_PARTY_NOTICES.md"):
        if not (tool_dir / req_file).is_file():
            violations.append(f"missing {req_file}")

    skills_dir = tool_dir / "skills"
    skill_files = sorted(skills_dir.glob("*/SKILL.md")) if skills_dir.is_dir() else []
    if not skill_files:
        violations.append("missing skills/*/SKILL.md")
    else:
        for sf in skill_files:
            violations.extend(_validate_skill_frontmatter(sf))

    if tier in ("build", "audit"):
        if not ((tool_dir / "setup" / "install.py").is_file() or (tool_dir / "setup" / "install.mjs").is_file()):
            violations.append("missing setup/install.py or setup/install.mjs")

    if tier == "build":
        templates_dir = tool_dir / "templates"
        pipelines_dir = tool_dir / "pipelines"
        if not templates_dir.is_dir() or not any(templates_dir.rglob("*")):
            violations.append("build studio requires non-empty templates/ directory")
        if not pipelines_dir.is_dir() or not any(pipelines_dir.iterdir()):
            violations.append("build studio requires non-empty pipelines/ directory")

    violations.extend(_scan_leaks(tool_dir, name))
    return violations, True


def cmd_studio_audit(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite_dir).resolve()
    manifests = discover_manifests(suite_dir)
    if not manifests:
        print(f"No suite tools found in {suite_dir}", file=sys.stderr)
        return 1

    report = []
    all_ok = True
    for tool_dir, data in manifests:
        violations, checked_tier = _audit_single_studio(tool_dir, data, strict=bool(getattr(args, "strict", False)))
        ok = len(violations) == 0
        if not ok:
            all_ok = False
        report.append({
            "tool": data.get("name", tool_dir.name),
            "tier": data.get("studioTier", "legacy" if not checked_tier else data.get("studioTier")),
            "ok": ok,
            "violations": violations,
        })

    if args.json:
        print(json.dumps({"ok": all_ok, "count": len(report), "tools": report}, indent=2))
    else:
        print(f"Studio Audit ({len(report)} tools in {suite_dir}):")
        for r in report:
            tag = "PASS" if r["ok"] else "FAIL"
            print(f"  [{tag}] {r['tool']} (tier={r['tier']})")
            for v in r["violations"]:
                print(f"         - {v}")
    return 0 if all_ok else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    """Single-command suite health gate: manifest-audit + registry-sync + studio-audit + bloat-check + parallel test-all."""
    suite_dir = Path(args.suite_dir).resolve()
    manifests = discover_manifests(suite_dir)
    if not manifests:
        print(f"No suite tools found in {suite_dir}", file=sys.stderr)
        return 1

    manifest_ok = True
    manifest_issues: list[str] = []
    for tool_dir, _ in manifests:
        v = _validate_manifest(tool_dir / "engine.manifest.json")
        if v:
            manifest_ok = False
            manifest_issues.extend(f"{tool_dir.name}: {item}" for item in v)

    reg_path = suite_dir / "Foundry" / "SUITE_REGISTRY.json"
    reg_issues = _check_registry_sync(suite_dir, reg_path)
    if reg_issues:
        manifest_ok = False
        manifest_issues.extend(reg_issues)

    studio_ok = True
    studio_issues: list[str] = []
    for tool_dir, data in manifests:
        sv, _ = _audit_single_studio(tool_dir, data, strict=False)
        if sv:
            studio_ok = False
            studio_issues.extend(f"{data.get('name', tool_dir.name)}: {item}" for item in sv)

    bloat_buf = io.StringIO()
    bloat_args = argparse.Namespace(suite_dir=str(suite_dir), max_files=args.max_files, json=True)
    orig_stdout = sys.stdout
    try:
        sys.stdout = bloat_buf
        bloat_rc = cmd_bloat_check(bloat_args)
    finally:
        sys.stdout = orig_stdout
    bloat_data = json.loads(bloat_buf.getvalue())
    bloat_ok = bloat_rc == 0

    tests_ok, test_results = _run_all_tests(manifests, parallel=not args.sequential, workers=args.workers, no_fail_fast=True)

    overall_ok = manifest_ok and studio_ok and bloat_ok and tests_ok
    payload = {
        "ok": overall_ok,
        "suite_dir": str(suite_dir),
        "checks": {
            "manifest_audit": {"ok": manifest_ok, "issues": manifest_issues},
            "studio_audit": {"ok": studio_ok, "issues": studio_issues},
            "bloat_check": {"ok": bloat_ok, "tools": bloat_data.get("tools", [])},
            "test_all": {"ok": tests_ok, "passed": sum(1 for r in test_results if r["ok"]), "total": len(test_results), "results": test_results},
        },
    }

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Foundry Doctor ({len(manifests)} tools in {suite_dir}):")
        print(f"  [{'PASS' if manifest_ok else 'FAIL'}] manifest-audit & registry-sync")
        for issue in manifest_issues:
            print(f"         - {issue}")
        print(f"  [{'PASS' if studio_ok else 'FAIL'}] studio-audit & leak-scan")
        for issue in studio_issues:
            print(f"         - {issue}")
        print(f"  [{'PASS' if bloat_ok else 'FAIL'}] bloat-check")
        for t in bloat_data.get("tools", []):
            if not t.get("ok"):
                print(f"         - {t['tool']}: {', '.join(t.get('violations', []))}")
        passed_n = sum(1 for r in test_results if r["ok"])
        print(f"  [{'PASS' if tests_ok else 'FAIL'}] test-all ({passed_n}/{len(test_results)} passed)")
        for r in test_results:
            if not r["ok"]:
                print(f"         - {r['tool']} failed ({r.get('duration_s', 0)}s)")
    return 0 if overall_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Foundry — Ottailo Suite maintenance CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="List all suite tools, pinnedSources, license provenance, and testCmd")
    p_status.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_status.add_argument("--json", action="store_true")

    p_test = sub.add_parser("test-all", help="Run every tool's testCmd, failing fast on regression")
    p_test.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_test.add_argument("--no-fail-fast", action="store_true")
    p_test.add_argument("--parallel", action="store_true", help="Run tool test suites concurrently")
    p_test.add_argument("--workers", type=int, default=0, help="Max worker threads when --parallel is set")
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
    p_audit.add_argument("--registry", default="")
    p_audit.add_argument("--json", action="store_true")

    p_radar = sub.add_parser("radar", help="Delegate to skill-foundry radar.py (doctor, status, harvest, triage, plan)")
    p_radar.add_argument("radar_cmd", choices=["doctor", "status", "harvest", "triage", "plan"])
    p_radar.add_argument("radar_args", nargs=argparse.REMAINDER)

    p_onboard = sub.add_parser("onboard", help="Safely sparse-clone/dry-run a GitHub repo via skill-foundry add_repo.py")
    p_onboard.add_argument("url")
    p_onboard.add_argument("add_args", nargs=argparse.REMAINDER)

    p_skills = sub.add_parser("skills-check", help="Validate/sync Tier 1 .agents/skills harnesses via sync_and_verify.py")
    p_skills.add_argument("--sync", action="store_true")
    p_skills.add_argument("--allow-missing", action="store_true")
    p_skills.add_argument("--budget", type=int, default=0, help="Fail if total skill description tokens exceed budget")
    p_skills.add_argument("--top", type=int, default=0, help="Show top N heaviest skills by token cost")

    p_studio = sub.add_parser("studio-audit", help="Validate tiered Studio contracts, SKILL.md frontmatter, and anti-leak rules")
    p_studio.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_studio.add_argument("--strict", action="store_true", help="Fail if any tool is missing studioTier")
    p_studio.add_argument("--json", action="store_true")

    p_doctor = sub.add_parser("doctor", help="Run manifest-audit, registry-sync, studio-audit, bloat-check, and parallel test-all")
    p_doctor.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    p_doctor.add_argument("--max-files", type=int, default=15)
    p_doctor.add_argument("--sequential", action="store_true")
    p_doctor.add_argument("--workers", type=int, default=0)
    p_doctor.add_argument("--json", action="store_true")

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
        "onboard": cmd_onboard,
        "skills-check": cmd_skills_check,
        "doctor": cmd_doctor,
        "studio-audit": cmd_studio_audit,
        "bloat-check": cmd_bloat_check,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
