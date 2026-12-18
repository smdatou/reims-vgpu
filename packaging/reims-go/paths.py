"""Pinned release inputs and checkout-relative host patch generation."""
import os
from pathlib import Path
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
WORKTREE = Path(os.environ.get("REIMS_SOURCE", HERE.parents[1])).resolve()
BASE_DIR = Path(os.environ.get("REIMS_P1_DIR", HERE / "p1")).resolve()
DOWNLOADS = Path(os.environ.get("REIMS_OUTPUT", WORKTREE / "target/reims-go")).resolve()
ZSTD = Path(os.environ.get("REIMS_ZSTD") or shutil.which("zstd") or "zstd.exe").resolve()
UPSTREAM = "85d71eb0220e3e71d7670c792057a36fe324b54c"


def host_diff(lock=False):
    paths = ["Cargo.lock"] if lock else [".", ":!Cargo.lock", ":!packaging/reims-go"]
    return subprocess.check_output([
        "git", "-C", str(WORKTREE), "diff", "--no-ext-diff", "--binary",
        "--abbrev=7", "--no-renames", UPSTREAM, "--", *paths
    ])
