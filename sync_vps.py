#!/usr/bin/env python3
"""Sync local Ottailo Suite directory to a remote VPS and verify remotely."""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

FOUNDRY_DIR = Path(__file__).resolve().parent
DEFAULT_SUITE_DIR = FOUNDRY_DIR.parent
DEFAULT_SSH_KEY = os.environ.get("STUDIOS_VPS_SSH_KEY") or os.environ.get("SUITE_VPS_SSH_KEY", "")
DEFAULT_HOST = os.environ.get("STUDIOS_VPS_HOST") or os.environ.get("SUITE_VPS_HOST", "")
DEFAULT_REMOTE_DIR = "/opt/ottailo-studios"
EXCLUDE_DIRS = {"node_modules", ".git", "__pycache__", ".pytest_cache", "dist", "build"}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def build_tar_bytes(suite_dir: Path) -> tuple[bytes, int]:
    """Create an in-memory tar.gz archive of suite_dir excluding build/cache dirs."""
    buf = io.BytesIO()
    file_count = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for root, dirs, files in os.walk(suite_dir):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
            for fname in sorted(files):
                full_path = Path(root) / fname
                rel_path = full_path.relative_to(suite_dir).as_posix()
                tf.add(full_path, arcname=rel_path, recursive=False)
                file_count += 1
    return buf.getvalue(), file_count


def run_ssh(key_path: Path, host: str, remote_cmd: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    cmd = [
        "ssh",
        "-i", str(key_path),
        "-o", "StrictHostKeyChecking=no",
        "-o", "ConnectTimeout=15",
        host,
        remote_cmd,
    ]
    return subprocess.run(cmd, input=input_bytes, capture_output=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync Ottailo Suite to Oracle VPS")
    parser.add_argument("--suite-dir", default=str(DEFAULT_SUITE_DIR))
    parser.add_argument("--key", default=str(DEFAULT_SSH_KEY))
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--remote-dir", default=DEFAULT_REMOTE_DIR)
    parser.add_argument("--status-only", action="store_true", help="Only run remote maintain.py status (skip test-all)")
    parser.add_argument("--dry-run", action="store_true", help="Build archive and print target without SSH upload")
    args = parser.parse_args(argv)

    suite_dir = Path(args.suite_dir).resolve()
    key_path = Path(args.key)
    if not suite_dir.is_dir():
        print(f"Suite dir not found: {suite_dir}", file=sys.stderr)
        return 1

    tar_bytes, count = build_tar_bytes(suite_dir)
    print(f"Packaged {count} files ({len(tar_bytes)} bytes) from {suite_dir}")

    if args.dry_run:
        print(f"DRY RUN: would sync to {args.host or '<SUITE_VPS_HOST>'}:{args.remote_dir}")
        return 0

    if not args.host or not args.key:
        print("Missing --host / SUITE_VPS_HOST or --key / SUITE_VPS_SSH_KEY", file=sys.stderr)
        return 1

    if not key_path.is_file():
        print(f"SSH key not found: {key_path}", file=sys.stderr)
        return 1

    extract_cmd = (
        f"sudo mkdir -p {args.remote_dir} && "
        f"sudo chown -R $(id -un):$(id -gn) {args.remote_dir} && "
        f"tar -xzf - -C {args.remote_dir}"
    )
    res = run_ssh(key_path, args.host, extract_cmd, input_bytes=tar_bytes)
    if res.returncode != 0:
        print(f"SSH upload failed (exit {res.returncode}):", file=sys.stderr)
        print(res.stderr.decode("utf-8", errors="replace"), file=sys.stderr)
        return res.returncode

    verify_cmd = f"python3 {args.remote_dir}/Foundry/maintain.py status"
    if not args.status_only:
        verify_cmd += f" && python3 {args.remote_dir}/Foundry/maintain.py test-all"

    vres = run_ssh(key_path, args.host, verify_cmd)
    out = vres.stdout.decode("utf-8", errors="replace").strip()
    err = vres.stderr.decode("utf-8", errors="replace").strip()
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    return vres.returncode


if __name__ == "__main__":
    sys.exit(main())
