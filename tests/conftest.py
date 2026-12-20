import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bindery.config import Config  # noqa: E402
from bindery.indexer import reindex  # noqa: E402
from bindery.store import Store  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_sessions(monkeypatch):
    """Keep the suite off this machine's actual transcripts.

    Episode capture reads the real ~/.claude and ~/.codex by design, so
    without this every test that constructs a server would import the
    developer's own sessions into a temporary vault - slow, and a surprising
    thing for a test run to do. Tests that exercise capture set up a fake home
    and turn it back on.
    """
    monkeypatch.setenv("BINDERY_EPISODES", "0")
    # And off the real embedding model: loading it is seconds of ONNX startup
    # per process, and tests that care about ranking supply a deterministic
    # stand-in instead.
    monkeypatch.setenv("BINDERY_SEMANTIC", "0")


@pytest.fixture(autouse=True)
def no_client_location_overrides(monkeypatch):
    # These move client config files out of the test's fake home. The suite
    # may itself run inside such an agent (CLAUDE_CONFIG_DIR is set for a
    # second Claude account), which would point installs at the real files.
    for name in ("CLAUDE_CONFIG_DIR", "VIBE_HOME", "CLINE_DIR", "KIMI_CODE_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def isolated_model_cache(monkeypatch, tmp_path):
    # The fastembed cache, its failure marker and the migration from the old
    # temporary cache all touch per-user directories. Keep a test from
    # writing there - or copying this machine's real 240MB model around.
    monkeypatch.setenv("BINDERY_FASTEMBED_CACHE_DIR", str(tmp_path / "model-cache"))
    monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
    monkeypatch.setattr("bindery.embed._legacy_cache_dir", lambda: tmp_path / "legacy-model-cache")


@pytest.fixture(autouse=True)
def use_file_key_store(monkeypatch):
    # Test keys belong in temporary state directories, including in daemon
    # subprocesses that inherit this environment.
    monkeypatch.setenv("BINDERY_KEY_STORE", "file")


@pytest.fixture
def vault(tmp_path):
    directory = tmp_path / "vault"
    directory.mkdir()
    return directory


@pytest.fixture
def config(vault, tmp_path):
    return Config.resolve(vault=vault, state_dir=tmp_path / "state", semantic=False)


@pytest.fixture
def indexed(config):
    def _build() -> Store:
        store = Store(config.db_path)
        reindex(config, store)
        return store

    return _build
