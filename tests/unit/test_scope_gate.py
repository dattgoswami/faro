"""The gate must fire on planted forbidden code (canary) and pass real src/ (clean).

A gate you have never seen fail is not a gate — specs/04 §3.4.
"""

from pathlib import Path

from tools.scope_gate import scan

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_canary_gmail_mutation_fires(tmp_path):
    gmail_dir = tmp_path / "src" / "connectors" / "gmail"
    gmail_dir.mkdir(parents=True)
    (gmail_dir / "evil.py").write_text(
        "def nuke(service):\n    service.users().messages().trash(userId='me')\n"
    )
    violations = scan(tmp_path / "src", tmp_path)
    assert violations, "gate failed to fire on a planted .trash( call"
    assert any("trash" in v for v in violations)


def test_canary_modal_import_outside_adapters_fires(tmp_path):
    pkg = tmp_path / "src" / "pipeline"
    pkg.mkdir(parents=True)
    (pkg / "sneaky.py").write_text("import modal\n")
    violations = scan(tmp_path / "src", tmp_path)
    assert any("import modal" in v for v in violations)


def test_canary_http_import_outside_allowlist_fires(tmp_path):
    pkg = tmp_path / "src" / "pipeline"
    pkg.mkdir(parents=True)
    (pkg / "leaky.py").write_text("import requests\n")
    violations = scan(tmp_path / "src", tmp_path)
    assert any("egress allowlist" in v for v in violations)


def test_canary_forbidden_scope_string_fires(tmp_path):
    pkg = tmp_path / "src"
    pkg.mkdir(parents=True)
    (pkg / "cfg.py").write_text('SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]\n')
    violations = scan(tmp_path / "src", tmp_path)
    assert any("gmail.modify" in v for v in violations)


def test_real_src_is_clean():
    violations = scan(REPO_ROOT / "src", REPO_ROOT)
    assert violations == [], f"scope-gate violations in src/: {violations}"
