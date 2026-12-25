"""Packaging and documentation smoke tests for Task 7 (no Docker daemon required)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(".")


def test_dockerignore_excludes_sensitive_and_runtime_artifacts() -> None:
    path = ROOT / ".dockerignore"
    assert path.is_file()
    content = path.read_text(encoding="utf-8")

    for pattern in (".venv", ".git", ".env", "__pycache__", ".pytest_cache", "eval/reports", "data/*.db"):
        assert pattern in content, f"Missing '{pattern}' in .dockerignore"


def test_dockerfile_backend_auto_seeds_and_runs_uvicorn() -> None:
    path = ROOT / "Dockerfile.backend"
    assert path.is_file()
    content = path.read_text(encoding="utf-8")

    assert "FROM python:3.12-slim" in content
    assert "pyproject.toml" in content
    assert "backend/" in content
    assert "backend.app.db.seed_db" in content
    assert "uvicorn backend.app.main:app" in content
    assert "EXPOSE 8000" in content


def test_dockerfile_frontend_isolated_and_runs_streamlit() -> None:
    path = ROOT / "Dockerfile.frontend"
    assert path.is_file()
    content = path.read_text(encoding="utf-8")

    assert "FROM python:3.12-slim" in content
    assert "pyproject.toml" in content
    assert "frontend/" in content
    # Preserve BE/FE isolation at image level
    assert "COPY backend/" not in content
    assert "streamlit" in content
    assert "frontend/app.py" in content
    assert "8501" in content


def test_docker_compose_wires_backend_and_frontend_with_healthcheck() -> None:
    path = ROOT / "docker-compose.yml"
    assert path.is_file()
    content = path.read_text(encoding="utf-8")

    assert re.search(r"^\s*backend:\s*$", content, re.MULTILINE)
    assert re.search(r"^\s*frontend:\s*$", content, re.MULTILINE)
    assert "Dockerfile.backend" in content
    assert "Dockerfile.frontend" in content
    assert "8000:8000" in content
    assert "8501:8501" in content
    assert "./data:/app/data" in content
    assert "healthcheck:" in content
    assert "/health" in content
    assert "BACKEND_URL: http://backend:8000" in content
    assert "condition: service_healthy" in content


def test_readme_contains_mermaid_architecture_eval_and_run_guides() -> None:
    path = ROOT / "README.md"
    assert path.is_file()
    content = path.read_text(encoding="utf-8")

    assert "```mermaid" in content
    assert "Defense-in-Depth" in content
    assert "Evaluation & Benchmark" in content
    assert "--mode mock" in content
    assert "--mode live" in content
    assert "Key Engineering Trade-offs" in content
    assert "uvicorn backend.app.main:app" in content
    assert "streamlit run frontend/app.py" in content
    assert "docker compose up --build" in content
    assert "docs/WALKTHROUGH.md" in content


def test_walkthrough_dissects_all_three_cases_and_references_real_modules() -> None:
    path = ROOT / "docs" / "WALKTHROUGH.md"
    assert path.is_file()
    content = path.read_text(encoding="utf-8")

    # Must dissect all 3 canonical execution scenarios + exercises
    assert "Ca 1" in content and "Happy Path" in content
    assert "Ca 2" in content and "Self-Correction" in content
    assert "Ca 3" in content and "SECURITY_VIOLATION" in content
    assert "out_of_scope" in content
    assert "Bài tập tự code lại" in content

    # Must reference real repo modules accurately
    for expected_ref in (
        "introspection.py",
        "schema_linker.py",
        "glossary.py",
        "guardrail.py",
        "executor.py",
        "pipeline.py",
        "prompts.py",
        "charts.py",
    ):
        assert expected_ref in content, f"Missing module reference '{expected_ref}' in docs/WALKTHROUGH.md"
