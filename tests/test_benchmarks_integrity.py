"""Verifies all 6 isolated repair tasks fail initially and original TimeGuard repo is untouched."""

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = ROOT / "benchmarks" / "tasks"
TIMEGUARD_ORIG = Path("/home/luojinghong/LLM_Proj/TimeGuard-RAG-Refactor/backend/timeguard/retrieval/scope.py")
TIMEGUARD_ORIG_SHA256 = "0bb9f1d4358569ee7a269f86cc3d253d3bfe80ea5c3ad704f5b9aac86469e048"


def test_six_tasks_exist_and_fail_public_tests_initially():
    tasks = sorted(p for p in TASKS_DIR.iterdir() if p.is_dir())
    assert len(tasks) == 6
    for task in tasks:
        assert (task / "task.json").exists()
        assert (task / "repo" / "tests" / "test_public.py").exists()
        assert (task / "hidden_tests" / "test_hidden.py").exists()
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "tests/test_public.py"],
            cwd=task / "repo",
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode != 0, f"{task.name} unexpectedly passes public tests before fix!"


def test_original_timeguard_repo_unmodified():
    if TIMEGUARD_ORIG.exists():
        digest = hashlib.sha256(TIMEGUARD_ORIG.read_bytes()).hexdigest()
        assert digest == TIMEGUARD_ORIG_SHA256
