from __future__ import annotations

import re
from pathlib import Path


def test_development_foundation_files_and_constraints_exist() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    mcp_root = repo_root / "MCP"
    core_root = repo_root / "CORE"

    assert (repo_root / ".editorconfig").read_text(encoding="utf-8").strip()
    assert (repo_root / ".python-version").read_text(encoding="utf-8").strip() == "3.14"
    assert (repo_root / ".github" / "workflows" / "mcp-ci.yml").is_file()
    assert (mcp_root / ".pre-commit-config.yaml").is_file()
    assert (mcp_root / "scripts" / "check_source_size.py").is_file()
    migrations = sorted(path.name for path in (core_root / "migrations").glob("*.sql"))
    assert migrations == [
        "001_initial.sql",
        "002_search.sql",
        "003_narrative.sql",
        "004_drafts.sql",
        "005_structured_drafts.sql",
        "006_style_analysis_foundation.sql",
        "007_style_analysis_semantics.sql",
        "008_style_analysis_corpus_profile.sql",
        "009_style_analysis_external_agent.sql",
        "010_archive_source_snapshots.sql",
    ]
    assert not (mcp_root / "migrations").exists()

    pyproject_text = (mcp_root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.14"' in pyproject_text
    assert '"mcp>=2.0,<3.0"' in pyproject_text
    assert '"httpx>=0.28,<1.0"' in pyproject_text
    assert "novel-production-core" not in pyproject_text
    assert "rev: v0.16.4" in (mcp_root / ".pre-commit-config.yaml").read_text(
        encoding="utf-8"
    )


def test_development_foundation_enforces_phase1_coverage_and_ruff_rules() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    mcp_root = repo_root / "MCP"

    pyproject_text = (mcp_root / "pyproject.toml").read_text(encoding="utf-8")
    workflow_text = (repo_root / ".github" / "workflows" / "mcp-ci.yml").read_text(
        encoding="utf-8"
    )

    assert "fail_under = 80" in pyproject_text
    assert "show_missing = true" in pyproject_text
    assert '"UP"' in pyproject_text
    assert '"B"' in pyproject_text
    assert (
        "uv run pytest -W error --cov=src/novel_mcp --cov-report=term-missing"
        in workflow_text
    )


def test_phase_c_cutover_runbook_uses_module_entrypoint() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    runbook_path = repo_root / "docs" / "runbooks" / "phase-c-mcp-http-cutover.md"
    runbook = runbook_path.read_text(encoding="utf-8")

    assert "uv run --python 3.14 python -m novel_mcp.mcp_server\n" in runbook
    assert (
        "uv run --python 3.14 python -m novel_mcp.mcp_server --api-url http://127.0.0.1:8765"
        in runbook
    )
    assert "uv run novel-mcp" not in runbook


def test_services_and_cli_contain_no_raw_sql_statements() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    source_root = repo_root / "CORE" / "src" / "novel_core"
    source_paths = sorted((source_root / "services").glob("*.py"))
    sql_tokens = re.compile(
        r"\b(?:SELECT|INSERT|UPDATE|DELETE|BEGIN|COMMIT|ROLLBACK)\b"
    )

    for source_path in source_paths:
        source = source_path.read_text(encoding="utf-8")
        assert sql_tokens.search(source) is None, source_path.name
