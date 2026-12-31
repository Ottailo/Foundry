#!/usr/bin/env python3
"""Unit tests for Foundry maintain.py (status, bloat-check, diff-repos, upgrade-brief, manifest-audit)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

FOUNDRY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FOUNDRY_DIR))

import maintain  # noqa: E402


def _write_manifest(tool_dir: Path, data: dict) -> None:
    tool_dir.mkdir(parents=True, exist_ok=True)
    (tool_dir / "engine.manifest.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


class TestFoundryMaintain(unittest.TestCase):
    def test_status_lists_tools_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp) / "suite"
            _write_manifest(suite_dir / "Alpha", {
                "name": "Alpha",
                "version": "1.0.0",
                "personal_use": True,
                "license": "MIT",
                "testCmd": "python -m unittest",
                "pinnedSources": [{"repo": "demo", "sha": "abc1234", "license": "Apache-2.0"}],
            })
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = maintain.main(["status", "--suite-dir", str(suite_dir), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["count"], 1)
            tool = payload["tools"][0]
            self.assertEqual(tool["tool"], "Alpha")
            self.assertEqual(tool["pinned_count"], 1)
            self.assertIn("MIT", tool["license"])
            self.assertIn("Apache-2.0", tool["license"])
            self.assertEqual(tool["testCmd"], "python -m unittest")

    def test_bloat_check_passes_clean_and_fails_on_todo_or_missing_personal_use(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp) / "suite"
            clean_dir = suite_dir / "CleanTool"
            _write_manifest(clean_dir, {
                "name": "CleanTool",
                "personal_use": True,
                "testCmd": "python -m unittest",
                "pinnedSources": [],
            })
            (clean_dir / "cli.py").write_text("print('ok')\n", encoding="utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_ok = maintain.main(["bloat-check", "--suite-dir", str(suite_dir), "--json"])
            self.assertEqual(rc_ok, 0)

            bad_dir = suite_dir / "BadTool"
            _write_manifest(bad_dir, {
                "name": "BadTool",
                "personal_use": False,
                "testCmd": "python -m unittest",
                "pinnedSources": [],
            })
            marker = "TO" + "DO"
            (bad_dir / "bad.py").write_text(f"# {marker}: finish later\n", encoding="utf-8")

            buf_bad = io.StringIO()
            with redirect_stdout(buf_bad):
                rc_fail = maintain.main(["bloat-check", "--suite-dir", str(suite_dir), "--json"])
            self.assertEqual(rc_fail, 1)
            report = json.loads(buf_bad.getvalue())
            bad_entry = next(t for t in report["tools"] if t["tool"] == "BadTool")
            self.assertFalse(bad_entry["ok"])
            self.assertTrue(any("personal_use" in v for v in bad_entry["violations"]))
            self.assertTrue(any("marker found" in v for v in bad_entry["violations"]))

    def test_diff_repos_detects_up_to_date_outdated_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repos_dir = root / "Repos"
            repo_a = repos_dir / "sample-repo"
            repo_a.mkdir(parents=True)
            subprocess.run(["git", "init"], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_a, check=True, capture_output=True)
            (repo_a / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo_a, check=True, capture_output=True)
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_a, check=True, capture_output=True, text=True).stdout.strip()

            suite_dir = root / "suite"
            _write_manifest(suite_dir / "ToolA", {
                "name": "ToolA",
                "personal_use": True,
                "testCmd": "python -m unittest",
                "pinnedSources": [
                    {"repo": "sample-repo", "sha": head},
                    {"repo": "sample-repo", "sha": "0000000deadbeef"},
                    {"repo": "nonexistent-repo", "sha": "1234567"},
                ],
            })

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = maintain.main([
                    "diff-repos",
                    "--suite-dir", str(suite_dir),
                    "--repos-dir", str(repos_dir),
                    "--json",
                ])
            self.assertEqual(rc, 0)
            findings = json.loads(buf.getvalue())["findings"]
            statuses = [f["status"] for f in findings]
            self.assertEqual(statuses, ["up-to-date", "outdated", "missing-repo"])

    def test_upgrade_brief_reports_commits_files_and_affected_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repos_dir = root / "Repos"
            repo_a = repos_dir / "upstream-lib"
            repo_a.mkdir(parents=True)
            subprocess.run(["git", "init"], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_a, check=True, capture_output=True)
            (repo_a / "scripts").mkdir()
            (repo_a / "scripts" / "scanner.py").write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: initial scanner"], cwd=repo_a, check=True, capture_output=True)
            pinned_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=repo_a, check=True, capture_output=True, text=True
            ).stdout.strip()

            (repo_a / "scripts" / "scanner.py").write_text("v2\n", encoding="utf-8")
            (repo_a / "rules").mkdir()
            (repo_a / "rules" / "policy.json").write_text("{}\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: add policy rules and scanner v2"], cwd=repo_a, check=True, capture_output=True)
            head_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=repo_a, check=True, capture_output=True, text=True
            ).stdout.strip()

            suite_dir = root / "suite"
            _write_manifest(suite_dir / "ToolOne", {
                "name": "ToolOne",
                "version": "1.0.0",
                "personal_use": True,
                "testCmd": "python -m unittest",
                "pinnedSources": [
                    {
                        "repo": "Repos/upstream-lib",
                        "sha": pinned_sha,
                        "license": "MIT",
                        "mechanism": "scanner engine",
                    }
                ],
            })
            _write_manifest(suite_dir / "ToolTwo", {
                "name": "ToolTwo",
                "version": "1.0.0",
                "personal_use": True,
                "testCmd": "python -m unittest",
                "pinnedSources": [
                    {
                        "repo": "Repos/upstream-lib",
                        "sha": head_sha,
                        "license": "MIT",
                    }
                ],
            })

            buf_json = io.StringIO()
            with redirect_stdout(buf_json):
                rc_json = maintain.main([
                    "upgrade-brief",
                    "--suite-dir", str(suite_dir),
                    "--repos-dir", str(repos_dir),
                    "--json",
                ])
            self.assertEqual(rc_json, 0)
            payload = json.loads(buf_json.getvalue())
            self.assertEqual(payload["outdated_count"], 1)
            brief = payload["briefs"][0]
            self.assertEqual(brief["repo"], "upstream-lib")
            self.assertEqual(brief["pinned_sha"], pinned_sha)
            self.assertEqual(brief["head"], head_sha)
            self.assertEqual([t["tool"] for t in brief["affected_tools"]], ["ToolOne"])
            self.assertTrue(any("add policy rules and scanner v2" in c for c in brief["commits"]))
            self.assertIn("scripts/scanner.py", brief["changed_files"])
            self.assertIn("rules/policy.json", brief["changed_files"])
            self.assertIn("scripts", brief["changed_mechanisms"])
            self.assertIn("rules", brief["changed_mechanisms"])

            buf_md = io.StringIO()
            with redirect_stdout(buf_md):
                rc_md = maintain.main([
                    "upgrade-brief",
                    "--suite-dir", str(suite_dir),
                    "--repos-dir", str(repos_dir),
                    "--markdown",
                ])
            self.assertEqual(rc_md, 0)
            md_out = buf_md.getvalue()
            self.assertIn("# Foundry Upgrade Brief (1 upstream updates)", md_out)
            self.assertIn("ToolOne", md_out)
            self.assertIn("scripts/scanner.py", md_out)

    def test_manifest_audit_validates_required_fields_and_pinned_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp) / "suite"
            _write_manifest(suite_dir / "ValidTool", {
                "name": "ValidTool",
                "version": "1.0.0",
                "personal_use": True,
                "testCmd": "python -m unittest",
                "pinnedSources": [
                    {"repo": "Repos/demo", "sha": "abc1234", "license": "MIT"},
                ],
            })

            buf_ok = io.StringIO()
            with redirect_stdout(buf_ok):
                rc_ok = maintain.main(["manifest-audit", "--suite-dir", str(suite_dir), "--json"])
            self.assertEqual(rc_ok, 0)
            self.assertTrue(json.loads(buf_ok.getvalue())["ok"])

            _write_manifest(suite_dir / "BrokenTool", {
                "name": "BrokenTool",
                "version": "",
                "personal_use": False,
                "testCmd": "   ",
                "pinnedSources": [
                    {"repo": "Repos/demo", "sha": ""},
                ],
            })

            buf_bad = io.StringIO()
            with redirect_stdout(buf_bad):
                rc_bad = maintain.main(["manifest-audit", "--suite-dir", str(suite_dir), "--json"])
            self.assertEqual(rc_bad, 1)
            report = json.loads(buf_bad.getvalue())
            self.assertFalse(report["ok"])
            broken = next(t for t in report["tools"] if t["tool"] == "BrokenTool")
            self.assertFalse(broken["ok"])
            self.assertTrue(any("version" in v for v in broken["violations"]))
            self.assertTrue(any("personal_use" in v for v in broken["violations"]))
            self.assertTrue(any("testCmd" in v for v in broken["violations"]))
            self.assertTrue(any("pinnedSources[0] missing or empty sha" in v for v in broken["violations"]))
            self.assertTrue(any("pinnedSources[0] missing or empty license" in v for v in broken["violations"]))

    def test_doctor_parallel_and_registry_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp) / "suite"
            _write_manifest(suite_dir / "Alpha", {
                "name": "Alpha",
                "version": "1.0.0",
                "personal_use": True,
                "testCmd": "python -c \"print('ok')\"",
                "pinnedSources": [{"repo": "demo", "sha": "abc1234", "license": "MIT"}],
            })
            _write_manifest(suite_dir / "Foundry", {
                "name": "Foundry",
                "version": "1.0.0",
                "personal_use": True,
                "testCmd": "python -c \"print('ok')\"",
                "pinnedSources": [],
            })
            reg_path = suite_dir / "Foundry" / "SUITE_REGISTRY.json"
            reg_path.write_text(json.dumps({"tools": [{"name": "Alpha"}, {"name": "Foundry"}]}), encoding="utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = maintain.main(["doctor", "--suite-dir", str(suite_dir), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["checks"]["test_all"]["passed"], 2)

            reg_path.write_text(json.dumps({"tools": [{"name": "Alpha"}]}), encoding="utf-8")
            buf_drift = io.StringIO()
            with redirect_stdout(buf_drift):
                rc_drift = maintain.main(["doctor", "--suite-dir", str(suite_dir), "--json"])
            self.assertEqual(rc_drift, 1)
            drift_payload = json.loads(buf_drift.getvalue())
            self.assertFalse(drift_payload["checks"]["manifest_audit"]["ok"])
            self.assertTrue(any("Foundry" in i for i in drift_payload["checks"]["manifest_audit"]["issues"]))

    def test_audit_skill_tokens_budget_and_top(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skills_dir = Path(tmp) / "skills"
            (skills_dir / "heavy").mkdir(parents=True)
            (skills_dir / "heavy" / "SKILL.md").write_text("---\nname: heavy\ndescription: " + ("x" * 200) + "\n---\n", encoding="utf-8")
            (skills_dir / "light").mkdir(parents=True)
            (skills_dir / "light" / "SKILL.md").write_text("---\nname: light\ndescription: " + ("y" * 40) + "\n---\n", encoding="utf-8")

            ok, stats = maintain._audit_skill_tokens(skills_dir, budget=100, top_n=1)
            self.assertTrue(ok)
            self.assertEqual(stats["total_tokens"], 60)
            self.assertEqual(stats["top"][0]["skill"], "heavy")

            fail_ok, _ = maintain._audit_skill_tokens(skills_dir, budget=40, top_n=2)
            self.assertFalse(fail_ok)

    def test_studio_audit_tiers_frontmatter_and_leak_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp) / "suite"
            build_dir = suite_dir / "BuildStudio"
            _write_manifest(build_dir, {
                "name": "BuildStudio",
                "version": "2.0.0",
                "studioTier": "build",
                "personal_use": True,
                "testCmd": "python -m unittest",
                "pinnedSources": [],
            })
            for doc in ("AGENTS.md", "CLAUDE.md", "README.md", "docs/TOOLS.md", "THIRD_PARTY_NOTICES.md"):
                p = build_dir / doc
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# Doc\n", encoding="utf-8")
            (build_dir / "skills" / "core").mkdir(parents=True)
            (build_dir / "skills" / "core" / "SKILL.md").write_text(
                "---\nname: core\ndescription: Core studio workflow.\n---\n# Core\n",
                encoding="utf-8",
            )
            (build_dir / "setup").mkdir()
            (build_dir / "setup" / "install.py").write_text("print('ok')\n", encoding="utf-8")
            (build_dir / "templates").mkdir()
            (build_dir / "templates" / "starter.txt").write_text("ok\n", encoding="utf-8")
            (build_dir / "pipelines").mkdir()
            (build_dir / "pipelines" / "run.py").write_text("print('ok')\n", encoding="utf-8")

            audit_dir = suite_dir / "AuditStudio"
            _write_manifest(audit_dir, {
                "name": "AuditStudio",
                "version": "2.0.0",
                "studioTier": "audit",
                "personal_use": True,
                "testCmd": "python -m unittest",
                "pinnedSources": [],
            })
            for doc in ("AGENTS.md", "CLAUDE.md", "README.md", "docs/TOOLS.md", "THIRD_PARTY_NOTICES.md"):
                p = audit_dir / doc
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# Doc\n", encoding="utf-8")
            (audit_dir / "skills" / "lint").mkdir(parents=True)
            (audit_dir / "skills" / "lint" / "SKILL.md").write_text(
                "---\nname: lint\ndescription: Audit workflow.\n---\n# Lint\n",
                encoding="utf-8",
            )
            (audit_dir / "setup").mkdir()
            (audit_dir / "setup" / "install.py").write_text("print('ok')\n", encoding="utf-8")

            buf_ok = io.StringIO()
            with redirect_stdout(buf_ok):
                rc_ok = maintain.main(["studio-audit", "--suite-dir", str(suite_dir), "--strict", "--json"])
            self.assertEqual(rc_ok, 0)
            self.assertTrue(json.loads(buf_ok.getvalue())["ok"])

            # Introduce leak + missing build templates + bad frontmatter
            (audit_dir / "skills" / "lint" / "SKILL.md").write_text("# No frontmatter\n", encoding="utf-8")
            leak_str = "Co-" + "Authored-By: Test"
            (build_dir / "README.md").write_text(f"# Build\n{leak_str}\n", encoding="utf-8")
            (build_dir / "templates" / "starter.txt").unlink()

            buf_fail = io.StringIO()
            with redirect_stdout(buf_fail):
                rc_fail = maintain.main(["studio-audit", "--suite-dir", str(suite_dir), "--strict", "--json"])
            self.assertEqual(rc_fail, 1)
            rep = json.loads(buf_fail.getvalue())
            b_rep = next(t for t in rep["tools"] if t["tool"] == "BuildStudio")
            a_rep = next(t for t in rep["tools"] if t["tool"] == "AuditStudio")
            self.assertTrue(any("leak (ai_attribution)" in v for v in b_rep["violations"]))
            self.assertTrue(any("templates/" in v for v in b_rep["violations"]))
            self.assertTrue(any("YAML frontmatter" in v for v in a_rep["violations"]))


if __name__ == "__main__":
    unittest.main()
