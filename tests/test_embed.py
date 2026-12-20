"""Choosing an embedding model.

The failure this guards against is silent: a hard-coded model name that the
library later dropped, an exception swallowed by `load_backend`, and semantic
search reporting itself as "not installed" on a machine where it was.
"""

from __future__ import annotations

import pytest

import bindery.embed as embed


class FakeTextEmbedding:
    """Stands in for fastembed, with a registry that can be varied."""

    supported: list[dict] = []
    constructed: list[str] = []
    local_modes: list[bool] = []
    cache_dirs: list[str | None] = []
    #: Simulates a model that cannot be downloaded, or is not on disk.
    fetch_fails = False
    on_disk = True

    def __init__(self, model_name: str, *, local_files_only: bool = False, cache_dir: str | None = None):
        FakeTextEmbedding.local_modes.append(local_files_only)
        FakeTextEmbedding.cache_dirs.append(cache_dir)
        if model_name not in {m["model"] for m in self.supported}:
            raise ValueError(f"Model {model_name} is not supported in TextEmbedding.")
        if local_files_only and not self.on_disk:
            raise ValueError("model files are not in the cache")
        if not local_files_only and self.fetch_fails:
            raise ConnectionError("could not download the model")
        FakeTextEmbedding.constructed.append(model_name)
        self.model_name = model_name

    def embed(self, texts):
        return [[0.1] * 384 for _ in texts]

    @classmethod
    def list_supported_models(cls):
        return cls.supported


@pytest.fixture(autouse=True)
def reset():
    embed.reset_backend()
    FakeTextEmbedding.constructed = []
    FakeTextEmbedding.local_modes = []
    FakeTextEmbedding.cache_dirs = []
    FakeTextEmbedding.fetch_fails = False
    FakeTextEmbedding.on_disk = True
    yield
    embed.reset_backend()


import sys  # noqa: E402
import types  # noqa: E402


def _fake_fastembed(monkeypatch, supported):
    FakeTextEmbedding.supported = supported
    module = types.ModuleType("fastembed")
    module.TextEmbedding = FakeTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", module)


def test_the_first_supported_model_is_used(monkeypatch):
    _fake_fastembed(monkeypatch, [
        {"model": embed.MULTILINGUAL_MODELS[0], "dim": 384},
        {"model": embed.MULTILINGUAL_MODELS[1], "dim": 384},
    ])
    backend = embed._FastEmbedBackend()
    assert backend.model_name == embed.MULTILINGUAL_MODELS[0]
    assert backend.dim == 384


def test_an_unsupported_first_choice_falls_through(monkeypatch):
    """Exactly what happened: the pinned model left the registry."""
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[2], "dim": 768}])
    backend = embed._FastEmbedBackend()
    assert backend.model_name == embed.MULTILINGUAL_MODELS[2]
    assert backend.dim == 768
    assert embed.MULTILINGUAL_MODELS[0] not in FakeTextEmbedding.constructed


def test_no_supported_model_is_an_error_not_a_shrug(monkeypatch):
    _fake_fastembed(monkeypatch, [{"model": "some/english-only-model", "dim": 384}])
    with pytest.raises(RuntimeError):
        embed._FastEmbedBackend()


def test_every_candidate_is_multilingual():
    """An English-only model cannot embed the Japanese half of a vault."""
    for name in embed.MULTILINGUAL_MODELS:
        assert "multilingual" in name.lower() or "e5" in name.lower()


def test_the_backend_is_resolved_once(monkeypatch):
    """Constructing it loads an ONNX model from disk; a search must not repeat that."""
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[0], "dim": 384}])
    first = embed.load_backend()
    second = embed.load_backend()
    assert first is second
    assert FakeTextEmbedding.constructed == [embed.MULTILINGUAL_MODELS[0]]


def test_a_missing_backend_is_remembered_too(monkeypatch):
    """Otherwise every search retries two failing imports."""
    monkeypatch.setitem(sys.modules, "fastembed", None)
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    assert embed.load_backend() is None
    assert embed.load_backend() is None


def test_local_backend_only_uses_cached_model_files(monkeypatch):
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[0], "dim": 384}])
    local = embed.load_backend(local_files_only=True)
    assert local is not None
    assert embed.load_backend(local_files_only=True) is local
    assert embed.load_backend() is not None
    assert FakeTextEmbedding.local_modes == [True, False]


# --- where the model is kept --------------------------------------------------

import time  # noqa: E402
from pathlib import Path  # noqa: E402


@pytest.fixture
def home(monkeypatch, tmp_path):
    fake = tmp_path / "home"
    fake.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake))
    monkeypatch.delenv("BINDERY_FASTEMBED_CACHE_DIR", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    return fake


def test_linux_uses_xdg_cache_home(monkeypatch, home, tmp_path):
    monkeypatch.setattr(embed.sys, "platform", "linux")
    assert embed.fastembed_cache_dir() == home / ".cache" / "bindery" / "fastembed"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert embed.fastembed_cache_dir() == tmp_path / "xdg" / "bindery" / "fastembed"
    # A relative value is invalid by the spec and ignored.
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")
    assert embed.fastembed_cache_dir() == home / ".cache" / "bindery" / "fastembed"


def test_macos_uses_library_caches(monkeypatch, home):
    monkeypatch.setattr(embed.sys, "platform", "darwin")
    assert embed.fastembed_cache_dir() == home / "Library" / "Caches" / "bindery" / "fastembed"


def test_windows_uses_local_app_data(monkeypatch, home, tmp_path):
    monkeypatch.setattr(embed.sys, "platform", "win32")
    assert embed.fastembed_cache_dir() == home / "AppData" / "Local" / "bindery" / "fastembed"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert embed.fastembed_cache_dir() == tmp_path / "local" / "bindery" / "fastembed"


def test_environment_overrides_the_platform_default(monkeypatch, home, tmp_path):
    monkeypatch.setattr(embed.sys, "platform", "linux")
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "fastembed-own"))
    assert embed.fastembed_cache_dir() == tmp_path / "fastembed-own"
    monkeypatch.setenv("BINDERY_FASTEMBED_CACHE_DIR", str(tmp_path / "ours"))
    assert embed.fastembed_cache_dir() == tmp_path / "ours"


def test_the_cache_dir_is_passed_in_both_modes(monkeypatch, tmp_path):
    """The dashboard's local-only load must look where the model was saved."""
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[0], "dim": 384}])
    embed.load_backend()
    embed.load_backend(local_files_only=True)
    expected = str(tmp_path / "model-cache")
    assert FakeTextEmbedding.local_modes == [False, True]
    assert FakeTextEmbedding.cache_dirs == [expected, expected]
    assert (tmp_path / "model-cache").is_dir()


def test_an_unusable_cache_dir_falls_back_to_the_default(monkeypatch, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("BINDERY_FASTEMBED_CACHE_DIR", str(blocker / "cache"))
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[0], "dim": 384}])
    assert embed.load_backend() is not None
    assert FakeTextEmbedding.cache_dirs == [None]


def _legacy_model(root: Path) -> None:
    model = root / "models--Qdrant--some-model"
    snapshot = model / "snapshots" / "abc"
    snapshot.mkdir(parents=True)
    (model / "blobs").mkdir()
    (model / "blobs" / "deadbeef").write_bytes(b"onnx weights")
    try:
        (snapshot / "model.onnx").symlink_to(Path("..") / ".." / "blobs" / "deadbeef")
    except OSError:
        # Windows without the symlink privilege; the hub falls back to copies.
        (snapshot / "model.onnx").write_bytes(b"onnx weights")
    (model / "blobs" / "partial.incomplete").write_bytes(b"half")
    (root / ".locks").mkdir()
    (root / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55\n")


def test_a_model_in_the_old_temporary_cache_is_carried_over(monkeypatch, tmp_path):
    legacy = tmp_path / "legacy-model-cache"
    _legacy_model(legacy)
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[0], "dim": 384}])
    assert embed.load_backend() is not None

    target = tmp_path / "model-cache"
    onnx = target / "models--Qdrant--some-model" / "snapshots" / "abc" / "model.onnx"
    assert onnx.read_bytes() == b"onnx weights"
    assert onnx.is_symlink() == (legacy / onnx.relative_to(target)).is_symlink()
    assert not (target / "models--Qdrant--some-model" / "blobs" / "partial.incomplete").exists()
    assert (target / "CACHEDIR.TAG").exists()
    assert not (target / ".locks").exists()
    assert not [p for p in target.iterdir() if ".migrating-" in p.name]
    # Copied, not moved: another process may still be reading the old one.
    assert (legacy / "models--Qdrant--some-model").is_dir()


def test_migration_never_overwrites_a_model_already_in_place(tmp_path):
    legacy = tmp_path / "legacy-model-cache"
    _legacy_model(legacy)
    target = tmp_path / "model-cache"
    (target / "models--Qdrant--some-model").mkdir(parents=True)
    (target / "models--Qdrant--some-model" / "mine").write_text("keep")
    embed._migrate_legacy_cache(target)
    assert sorted(p.name for p in (target / "models--Qdrant--some-model").iterdir()) == ["mine"]
    assert not (target / "CACHEDIR.TAG").exists()


def test_a_failed_migration_does_not_fail_the_load(monkeypatch, tmp_path):
    _legacy_model(tmp_path / "legacy-model-cache")

    def broken_copy(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(embed.shutil, "copytree", broken_copy)
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[0], "dim": 384}])
    assert embed.load_backend() is not None
    assert not [p for p in (tmp_path / "model-cache").iterdir() if ".migrating-" in p.name]


# --- not retrying a failed download on every sync -----------------------------


def _unreachable_model(monkeypatch):
    _fake_fastembed(monkeypatch, [{"model": embed.MULTILINGUAL_MODELS[0], "dim": 384}])
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    FakeTextEmbedding.fetch_fails = True
    FakeTextEmbedding.on_disk = False


def _new_process():
    embed.reset_backend()
    FakeTextEmbedding.local_modes = []


def test_a_failed_fetch_is_not_retried_by_the_next_process(monkeypatch, tmp_path):
    _unreachable_model(monkeypatch)
    assert embed.load_backend() is None
    assert (tmp_path / "model-cache" / embed._FAILURE_MARKER).exists()

    _new_process()
    assert embed.load_backend() is None
    # Only a look at files already on disk, never another download.
    assert FakeTextEmbedding.local_modes == [True]


def test_the_cooldown_still_uses_a_model_already_on_disk(monkeypatch):
    _unreachable_model(monkeypatch)
    assert embed.load_backend() is None
    _new_process()
    FakeTextEmbedding.on_disk = True
    assert embed.load_backend() is not None
    assert FakeTextEmbedding.local_modes == [True]


def test_explicit_setup_ignores_the_cooldown(monkeypatch):
    _unreachable_model(monkeypatch)
    assert embed.load_backend() is None
    FakeTextEmbedding.local_modes = []
    # Same process, miss already cached - the user asked, so try again.
    assert embed.load_backend(explicit=True) is None
    assert FakeTextEmbedding.local_modes == [False]


def test_the_fetch_is_retried_once_the_cooldown_passes(monkeypatch, tmp_path):
    _unreachable_model(monkeypatch)
    assert embed.load_backend() is None
    marker = tmp_path / "model-cache" / embed._FAILURE_MARKER
    marker.write_text(f"{time.time() - embed.FETCH_RETRY_COOLDOWN_SECONDS - 1:.0f}\n")
    _new_process()
    FakeTextEmbedding.fetch_fails = False
    assert embed.load_backend() is not None
    assert FakeTextEmbedding.local_modes == [False]
    # Success clears the record.
    assert not marker.exists()


def test_a_cooldown_miss_expires_in_a_long_running_process(monkeypatch):
    _unreachable_model(monkeypatch)
    assert embed.load_backend() is None
    _new_process()
    assert embed.load_backend() is None  # cooldown miss, cached with an expiry
    clock = time.monotonic() + embed.FETCH_RETRY_COOLDOWN_SECONDS + 1
    monkeypatch.setattr(embed.time, "monotonic", lambda: clock)
    FakeTextEmbedding.local_modes = []
    embed.load_backend()
    assert FakeTextEmbedding.local_modes  # looked again


def test_explicit_success_clears_the_failure(monkeypatch, tmp_path):
    _unreachable_model(monkeypatch)
    assert embed.load_backend() is None
    FakeTextEmbedding.fetch_fails = False
    assert embed.load_backend(explicit=True) is not None
    assert not (tmp_path / "model-cache" / embed._FAILURE_MARKER).exists()
    _new_process()
    assert embed.load_backend() is not None
    assert FakeTextEmbedding.local_modes == [False]


def test_a_missing_library_starts_no_cooldown(monkeypatch, tmp_path):
    """Installing the library must take effect on the next sync, not an hour later."""
    monkeypatch.setitem(sys.modules, "fastembed", None)
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    assert embed.load_backend() is None
    assert not (tmp_path / "model-cache" / embed._FAILURE_MARKER).exists()


def test_a_local_only_miss_starts_no_cooldown(monkeypatch, tmp_path):
    _unreachable_model(monkeypatch)
    assert embed.load_backend(local_files_only=True) is None
    assert not (tmp_path / "model-cache" / embed._FAILURE_MARKER).exists()


def test_an_unwritable_failure_record_is_not_an_error(monkeypatch, tmp_path):
    _unreachable_model(monkeypatch)
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory")
    monkeypatch.setattr(embed, "_failure_marker", lambda: blocker / "marker")
    assert embed.load_backend() is None
    _new_process()
    assert embed.load_backend() is None  # no record, so it simply tries again
    assert FakeTextEmbedding.local_modes == [False]


def test_a_future_timestamp_does_not_hold_the_cooldown(tmp_path):
    marker = tmp_path / "model-cache" / embed._FAILURE_MARKER
    marker.parent.mkdir(parents=True)
    marker.write_text(f"{time.time() + 10 * embed.FETCH_RETRY_COOLDOWN_SECONDS:.0f}\n")
    assert not embed._fetch_cooldown_active()
    marker.write_text("garbage")
    assert not embed._fetch_cooldown_active()


def test_a_fallback_backend_does_not_end_the_cooldown(monkeypatch, tmp_path):
    """fastembed failed to download; another backend loading must not hide that."""
    _unreachable_model(monkeypatch)

    class Fallback:
        name = "fallback"
        dim = 3

        def __init__(self, *, local_files_only=False):
            pass

    monkeypatch.setattr(embed, "_SentenceTransformersBackend", Fallback)
    assert isinstance(embed.load_backend(), Fallback)
    assert (tmp_path / "model-cache" / embed._FAILURE_MARKER).exists()
    _new_process()
    assert isinstance(embed.load_backend(), Fallback)
    assert FakeTextEmbedding.local_modes == [True]


def test_the_failing_process_itself_retries_after_the_cooldown(monkeypatch):
    _unreachable_model(monkeypatch)
    assert embed.load_backend() is None
    FakeTextEmbedding.local_modes = []
    assert embed.load_backend() is None
    assert FakeTextEmbedding.local_modes == []  # cached miss
    clock = time.monotonic() + embed.FETCH_RETRY_COOLDOWN_SECONDS + 1
    monkeypatch.setattr(embed.time, "monotonic", lambda: clock)
    embed.load_backend()
    assert FakeTextEmbedding.local_modes  # looked again


def test_a_late_cooldown_miss_waits_only_for_the_time_left(monkeypatch, tmp_path):
    _unreachable_model(monkeypatch)
    marker = tmp_path / "model-cache" / embed._FAILURE_MARKER
    marker.parent.mkdir(parents=True)
    failed_at = 1_000_000.0
    marker.write_text(f"{failed_at:.3f}\n")
    now = failed_at + embed.FETCH_RETRY_COOLDOWN_SECONDS - 60
    assert embed._fetch_cooldown_remaining(now) == pytest.approx(60)
