from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
AGENT_DOCS = ROOT / "scripts" / "check-agent-docs.sh"
SECRETS = ROOT / "scripts" / "check-no-secrets.sh"
COMMITS = ROOT / "scripts" / "check-commits.sh"


def run(script: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script), *args], capture_output=True, text=True, cwd=cwd, check=False
    )


def make_tree(
    tmp_path: Path,
    *,
    claude: str = "@AGENTS.md\n",
    agents: str = "make up test\nPORT_VAR\n",
    makefile: str = "up:\n\techo\ntest:\n\techo\n",
    env: str = "PORT_VAR=1\n",
) -> Path:
    (tmp_path / "CLAUDE.md").write_text(claude)
    (tmp_path / "AGENTS.md").write_text(agents)
    (tmp_path / "Makefile").write_text(makefile)
    (tmp_path / ".env.example").write_text(env)
    return tmp_path


def test_agent_docs_pass_on_valid_tree(tmp_path: Path) -> None:
    r = run(AGENT_DOCS, str(make_tree(tmp_path)))
    assert r.returncode == 0, r.stderr


def test_agent_docs_fail_without_import(tmp_path: Path) -> None:
    r = run(AGENT_DOCS, str(make_tree(tmp_path, claude="no import here\n")))
    assert r.returncode == 1
    assert "@AGENTS.md" in r.stderr


def test_agent_docs_fail_on_unmentioned_make_target(tmp_path: Path) -> None:
    tree = make_tree(tmp_path, makefile="up:\n\techo\ntest:\n\techo\nlint:\n\techo\n")
    r = run(AGENT_DOCS, str(tree))
    assert r.returncode == 1
    assert "'lint'" in r.stderr


def test_agent_docs_fail_on_unmentioned_env_var(tmp_path: Path) -> None:
    r = run(AGENT_DOCS, str(make_tree(tmp_path, env="PORT_VAR=1\nNEW_VAR=\n# COMMENTED_VAR=x\n")))
    assert r.returncode == 1
    assert "NEW_VAR" in r.stderr
    assert "COMMENTED_VAR" in r.stderr


def test_agent_docs_target_must_be_a_whole_word(tmp_path: Path) -> None:
    # "uptime" must not satisfy the "up" target
    tree = make_tree(tmp_path, agents="uptime tests PORT_VAR\n")
    r = run(AGENT_DOCS, str(tree))
    assert r.returncode == 1


def test_agent_docs_pass_on_the_real_repo() -> None:
    r = run(AGENT_DOCS)
    assert r.returncode == 0, r.stderr


# --- secrets --------------------------------------------------------------------------


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    return tmp_path


def test_secrets_clean_repo_passes(repo: Path) -> None:
    (repo / "a.txt").write_text("HF_TOKEN=\nnothing here\n")
    git(repo, "add", ".")
    assert run(SECRETS, str(repo)).returncode == 0


@pytest.mark.parametrize(
    "content",
    [
        "HF_TOKEN=hf_" + "a" * 30,
        "token = 'hf_" + "B" * 25 + "'",
        "AUTH_TOKEN=hunter2hunter2",
        "-----BEGIN RSA PRIVATE KEY-----",
        "ghp_" + "x" * 36,
    ],
)
def test_secrets_detected(repo: Path, content: str) -> None:
    (repo / "leak.txt").write_text(content + "\n")
    git(repo, "add", ".")
    r = run(SECRETS, str(repo))
    assert r.returncode == 1


def test_secrets_forbidden_files_detected(repo: Path) -> None:
    (repo / ".env").write_text("X=1\n")
    (repo / "model.gguf").write_text("x")
    git(repo, "add", "-f", ".")
    r = run(SECRETS, str(repo))
    assert r.returncode == 1


# --- commit messages ------------------------------------------------------------------


def test_commits_conventional_passes(repo: Path) -> None:
    (repo / "a").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "feat(api): add thing")
    (repo / "b").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "chore: tidy")
    assert run(COMMITS, cwd=repo).returncode == 0


def test_commits_non_conventional_fails(repo: Path) -> None:
    (repo / "a").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "Fixed stuff")
    r = run(COMMITS, cwd=repo)
    assert r.returncode == 1
    assert "Fixed stuff" in r.stderr


def test_commits_root_initial_commit_is_exempt(repo: Path) -> None:
    (repo / "a").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "Initial commit")
    assert run(COMMITS, cwd=repo).returncode == 0


def test_commits_merges_and_dependabot_dev_scope_pass(repo: Path) -> None:
    """pull_request runs check GitHub's synthetic merge commit; Dependabot uses `deps-dev`."""
    (repo / "a").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "feat: base")
    git(repo, "checkout", "-q", "-b", "side")
    (repo / "b").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "build(deps-dev): Bump types-pyyaml")
    git(repo, "checkout", "-q", "-")
    (repo / "c").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "fix: other")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge abc123 into def456", "side")
    r = run(COMMITS, cwd=repo)
    assert r.returncode == 0, r.stderr


ENSURE_DIRS = ROOT / "scripts" / "ensure-data-dirs.sh"


def ensure_dirs(root: Path, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {"PATH": "/usr/bin:/bin:/run/current-system/sw/bin", **env}
    return subprocess.run(
        ["bash", str(ENSURE_DIRS), str(root)],
        capture_output=True,
        text=True,
        check=False,
        env=clean,
    )


def test_ensure_dirs_creates_the_compose_defaults(tmp_path: Path) -> None:
    r = ensure_dirs(tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "data").is_dir() and (tmp_path / "comfy-data").is_dir()


def test_ensure_dirs_reads_dot_env_including_quotes_and_comments(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "DATA_HOST_DIR=./store/jobs   # where the jobs live\n"
        'COMFY_DATA_DIR="./my models"\n'
        "OTHER=1\n"
    )
    assert ensure_dirs(tmp_path).returncode == 0
    assert (tmp_path / "store" / "jobs").is_dir()
    assert (tmp_path / "my models").is_dir()
    assert not (tmp_path / "data").exists() and not (tmp_path / "comfy-data").exists()


def test_ensure_dirs_environment_beats_dot_env_and_empty_means_default(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("DATA_HOST_DIR=./from-file\nCOMFY_DATA_DIR=\n")
    r = ensure_dirs(tmp_path, DATA_HOST_DIR="./from-env")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "from-env").is_dir() and not (tmp_path / "from-file").exists()
    assert (tmp_path / "comfy-data").is_dir()  # empty value -> compose default


def test_ensure_dirs_accepts_absolute_paths_and_existing_dirs(tmp_path: Path) -> None:
    target = tmp_path / "abs" / "data"
    (tmp_path / "comfy-data").mkdir()
    r = ensure_dirs(tmp_path, DATA_HOST_DIR=str(target))
    assert r.returncode == 0, r.stderr
    assert target.is_dir()


def test_make_up_and_models_create_the_folders_first() -> None:
    makefile = (ROOT / "Makefile").read_text()
    for target, compose_line in (("up", "$(COMPOSE) up"), ("models", "$(COMPOSE) --profile tools")):
        recipe = makefile.split(f"\n{target}:", 1)[1].split("\n\n", 1)[0].splitlines()[1:]
        steps = [line.strip() for line in recipe if line.strip()]
        assert steps[0] == "scripts/ensure-data-dirs.sh", target
        assert steps[1].startswith(compose_line), target
