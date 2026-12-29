"""Config loading: env indirection, hash stability, stage tags."""

from faro.config import STAGE_TAGS, load_config


def _write(tmp_path, toml: str, profile: str = "- I work on Aurora\n"):
    (tmp_path / "faro.toml").write_text(toml)
    (tmp_path / "profile.md").write_text(profile)


BASE = """
[schedule]
local_time = "07:00"
timezone = "America/Los_Angeles"

[store]
backend = "sqlite"
sqlite_path = ".local/t.db"
dsn = "env:FARO_TEST_DSN"

[[sections]]
name = "AI Industry Developments"
hints = "models"

[llm.stages.triage]
chain = ["groq/llama-3.3-70b-versatile"]
"""


def test_env_indirection_resolves(tmp_path, monkeypatch):
    monkeypatch.setenv("FARO_TEST_DSN", "postgresql://faro_app:pw@host/db")
    _write(tmp_path, BASE)
    cfg = load_config(tmp_path)
    assert cfg.store.dsn == "postgresql://faro_app:pw@host/db"


def test_missing_env_resolves_empty(tmp_path, monkeypatch):
    monkeypatch.delenv("FARO_TEST_DSN", raising=False)
    _write(tmp_path, BASE)
    assert load_config(tmp_path).store.dsn == ""


def test_hash_ignores_secret_values_but_tracks_config_and_profile(tmp_path, monkeypatch):
    _write(tmp_path, BASE)
    monkeypatch.setenv("FARO_TEST_DSN", "a")
    h1 = load_config(tmp_path).config_hash
    monkeypatch.setenv("FARO_TEST_DSN", "b")
    assert load_config(tmp_path).config_hash == h1  # secret VALUES never affect the hash

    _write(tmp_path, BASE.replace("07:00", "06:30"))
    assert load_config(tmp_path).config_hash != h1  # config changes do

    _write(tmp_path, BASE, profile="- Something else\n")
    assert load_config(tmp_path).config_hash != h1  # profile changes do


def test_stage_tags_are_code_level():
    assert STAGE_TAGS == {
        "triage": "personal",
        "digest_map": "public",
        "digest_reduce": "public",
        "attention": "personal",
    }


def test_sections_and_chains_parse(tmp_path):
    _write(tmp_path, BASE)
    cfg = load_config(tmp_path)
    assert cfg.sections[0].name == "AI Industry Developments"
    assert cfg.llm.stages["triage"].chain == ("groq/llama-3.3-70b-versatile",)


def test_profile_hints(tmp_path):
    _write(tmp_path, BASE, profile="# P\n- Principal engineer at ExampleCorp\n- Aurora side project\n- watch: MCP\n- fourth line\n")
    cfg = load_config(tmp_path)
    hints = cfg.profile_hints()
    assert len(hints) == 3 and "ExampleCorp" in hints[0]
