from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIP_CHECK = ROOT / "scripts" / "ship-check"


def run_check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(SHIP_CHECK), "--repo", str(repo), *args],
        check=False,
        capture_output=True,
        text=True,
    )


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def initialize_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / ".env.example").write_text("EXAMPLE=value\n", encoding="utf-8")
    (repo / "README.md").write_text("test\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "initial")
    return repo


def test_worktree_check_requires_feature_branch(tmp_path: Path) -> None:
    repo = initialize_repo(tmp_path)
    result = run_check(repo)
    assert result.returncode == 1
    assert "feature branch" in result.stderr


def test_staged_check_rejects_generated_artifact(tmp_path: Path) -> None:
    repo = initialize_repo(tmp_path)
    git(repo, "switch", "-c", "feature/test")
    (repo / "uv.lock").write_text("generated\n", encoding="utf-8")
    git(repo, "add", "uv.lock")

    result = run_check(repo, "--staged")

    assert result.returncode == 1
    assert "forbidden staged path: uv.lock" in result.stderr


def test_ci_check_accepts_example_env_file(tmp_path: Path) -> None:
    repo = initialize_repo(tmp_path)
    (repo / ".github").mkdir()
    (repo / ".github" / "workflows").mkdir()
    workflow = repo / ".github" / "workflows" / "ci.yml"
    workflow.write_text(
        "steps:\n  - uses: actions/checkout/"
        "0123456789abcdef0123456789abcdef01234567\n",
        encoding="utf-8",
    )
    git(repo, "add", ".github/workflows/ci.yml")
    git(repo, "commit", "-m", "workflow")

    result = run_check(repo, "--ci")

    assert result.returncode == 0, result.stderr


def test_ship_this_rejects_pre_staged_files(tmp_path: Path) -> None:
    repo = initialize_repo(tmp_path)
    git(repo, "switch", "-c", "feature/test")
    scripts = repo / "scripts"
    scripts.mkdir()
    (scripts / "ship-this").write_text(
        (ROOT / "scripts" / "ship-this").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (scripts / "ship-check").write_text(
        SHIP_CHECK.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / "README.md").write_text("pre-staged\n", encoding="utf-8")
    git(repo, "add", "README.md")

    result = subprocess.run(
        [
            "python3",
            str(scripts / "ship-this"),
            "--branch",
            "feature/test",
            "--message",
            "test",
            "--title",
            "test",
            "--body",
            "test",
            "README.md",
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "pre-staged files" in result.stderr
