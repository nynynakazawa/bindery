"""Optional local embeddings.

Semantic search is a genuine improvement over keyword matching, but the models
that provide it are large. Making embeddings optional keeps the base install at
zero dependencies, which matters because this server has to start reliably
inside two different agent runtimes.

Every backend here is local. Nothing in this module calls a paid API - sending
each query to a hosted embedding service would reintroduce exactly the running
token cost the project exists to remove.
"""

from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Protocol


class EmbeddingBackend(Protocol):
    name: str
    dim: int

    def encode(self, texts: list[str]) -> list[list[float]]: ...


#: Multilingual models, smallest first. A list rather than one name because
#: pinning a single one is how semantic search quietly stopped working:
#: `intfloat/multilingual-e5-small` was hard-coded here, fastembed dropped it
#: from its registry, every construction raised, and the exception was caught
#: and read as "no backend installed". Installing the extra did nothing and
#: said nothing.
#:
#: Multilingual is the requirement, not a preference - an English-only model
#: cannot embed the Japanese half of a bilingual vault.
MULTILINGUAL_MODELS = (
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "intfloat/multilingual-e5-small",
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2",
    "intfloat/multilingual-e5-large",
)


#: How long a failed model fetch keeps later non-interactive loads from trying
#: again. A sync runs every few minutes in a fresh process, so without this
#: every one of them repeated a multi-minute download that had just failed and
#: held the sync for it. An hour bounds that to a dozen attempts a day at most,
#: while a model that becomes reachable is picked up the same hour. Explicit
#: setup (`bindery setup`, `bindery index --embed`) ignores it.
FETCH_RETRY_COOLDOWN_SECONDS = 60 * 60

_FAILURE_MARKER = ".bindery-fetch-failed"


def fastembed_cache_dir() -> Path:
    """Where fastembed keeps its model files.

    fastembed defaults to ``<tmp>/fastembed_cache``. A temporary directory is
    the wrong home for a 240MB download: it vanishes on reboot or when a VM is
    replaced, and every sync after that fetched the model again, in-line.

    ``BINDERY_FASTEMBED_CACHE_DIR`` wins, then fastembed's own
    ``FASTEMBED_CACHE_PATH`` (so a machine already configured for fastembed
    keeps its location), then the platform's per-user cache directory.
    """
    for variable in ("BINDERY_FASTEMBED_CACHE_DIR", "FASTEMBED_CACHE_PATH"):
        value = os.environ.get(variable)
        if value:
            return Path(value).expanduser()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        xdg = os.environ.get("XDG_CACHE_HOME")
        # The XDG spec says a relative value is invalid and must be ignored.
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".cache"
    return base / "bindery" / "fastembed"


def _legacy_cache_dir() -> Path:
    """fastembed's own default, where earlier versions left the model."""
    return Path(tempfile.gettempdir()) / "fastembed_cache"


def _has_models(directory: Path) -> bool:
    try:
        return any(entry.name.startswith("models--") for entry in directory.iterdir())
    except OSError:
        return False


def _migrate_legacy_cache(target: Path) -> None:
    """Copy a model left in the old temporary cache into ``target``.

    Best-effort: any failure leaves ``target`` as it was and the model is
    fetched normally. Copied rather than moved, because another process may be
    reading the old location right now. Each entry is copied under a private
    name and renamed into place, so two processes migrating at once cannot
    leave a half-copied model where fastembed would read it, and an entry that
    already exists is skipped. (POSIX rename may still replace an empty entry
    created in the instant before it; that loses nothing.) Partial downloads
    are left behind - fastembed fetches whatever is missing.
    """
    legacy = _legacy_cache_dir()
    try:
        if legacy.resolve() == target.resolve() or not _has_models(legacy) or _has_models(target):
            return
        entries = [entry for entry in legacy.iterdir() if entry.name != ".locks"]
    except OSError:
        return
    for entry in entries:
        destination = target / entry.name
        if destination.exists() or destination.is_symlink():
            continue
        staging = target / f".{entry.name}.migrating-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            if entry.is_dir() and not entry.is_symlink():
                # The hub layout links snapshots to blobs with relative links;
                # keep them as links rather than doubling the size.
                shutil.copytree(
                    entry, staging, symlinks=True, ignore=shutil.ignore_patterns("*.incomplete", "*.lock")
                )
            else:
                shutil.copy2(entry, staging, follow_symlinks=False)
            if destination.exists() or destination.is_symlink():
                continue  # another process finished first; theirs stands
            os.rename(staging, destination)
        except Exception:
            pass
        finally:
            if staging.is_dir() and not staging.is_symlink():
                shutil.rmtree(staging, ignore_errors=True)
            elif staging.exists() or staging.is_symlink():
                try:
                    staging.unlink()
                except OSError:
                    pass


def _prepared_cache_dir() -> Path | None:
    """The persistent cache directory, created, or ``None`` if it cannot be.

    ``None`` means "let fastembed use its default" - an unwritable cache
    location must cost persistence, not semantic search.
    """
    try:
        target = fastembed_cache_dir()
        target.mkdir(parents=True, exist_ok=True)
    except Exception:
        return None
    _migrate_legacy_cache(target)
    return target


def _failure_marker() -> Path:
    return fastembed_cache_dir() / _FAILURE_MARKER


def _fetch_cooldown_remaining(now: float | None = None) -> float:
    """Seconds until a failed fetch may be retried; 0 when there is none."""
    try:
        failed_at = float(_failure_marker().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0.0
    elapsed = (time.time() if now is None else now) - failed_at
    # Tolerate a clock that moved back a little, but a timestamp far in the
    # future must not hold the cooldown indefinitely.
    if not -FETCH_RETRY_COOLDOWN_SECONDS < elapsed < FETCH_RETRY_COOLDOWN_SECONDS:
        return 0.0
    return min(FETCH_RETRY_COOLDOWN_SECONDS, FETCH_RETRY_COOLDOWN_SECONDS - elapsed)


def _fetch_cooldown_active(now: float | None = None) -> bool:
    return _fetch_cooldown_remaining(now) > 0


def _record_fetch_failure() -> None:
    marker = _failure_marker()
    staging = marker.with_name(f"{marker.name}.{os.getpid()}-{uuid.uuid4().hex[:8]}")
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        staging.write_text(f"{time.time():.3f}\n", encoding="utf-8")
        os.replace(staging, marker)
    except Exception:
        try:
            staging.unlink()
        except OSError:
            pass


def _clear_fetch_failure() -> None:
    try:
        _failure_marker().unlink()
    except Exception:
        pass


class _FastEmbedBackend:
    """`fastembed` - ONNX runtime, no torch, multilingual model available."""

    name = "fastembed"

    def __init__(self, *, local_files_only: bool = False) -> None:
        from fastembed import TextEmbedding  # type: ignore[import-not-found]

        try:
            available = {m["model"]: m for m in TextEmbedding.list_supported_models()}
        except Exception:
            available = {}
        options: dict = {"local_files_only": True} if local_files_only else {}
        # The same directory in both modes: a dashboard search that looks for
        # the model anywhere else finds nothing, even when it is on disk.
        cache_dir = _prepared_cache_dir()
        if cache_dir is not None:
            options["cache_dir"] = str(cache_dir)
        for candidate in MULTILINGUAL_MODELS:
            if available and candidate not in available:
                continue
            try:
                self._model = TextEmbedding(model_name=candidate, **options)
            except Exception:
                continue
            self.model_name = candidate
            entry = available.get(candidate) or {}
            self.dim = int(entry.get("dim") or len(self.encode(["dimension probe"])[0]))
            return
        raise RuntimeError("fastembed has no supported multilingual model")

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, vec)) for vec in self._model.embed(texts)]


class _SentenceTransformersBackend:
    """`sentence-transformers` - heavier, but common in existing environments."""

    name = "sentence-transformers"

    def __init__(self, *, local_files_only: bool = False) -> None:
        from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]

        last: Exception | None = None
        options = {"local_files_only": True} if local_files_only else {}
        for candidate in MULTILINGUAL_MODELS:
            try:
                self._model = SentenceTransformer(candidate, **options)
            except Exception as exc:
                last = exc
                continue
            self.model_name = candidate
            self.dim = int(self._model.get_sentence_embedding_dimension())
            return
        raise RuntimeError(f"no multilingual model could be loaded: {last}")

    def encode(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, normalize_embeddings=False)
        return [list(map(float, vec)) for vec in vectors]


_cache: dict[bool, tuple[EmbeddingBackend | None, float | None]] = {}
_cache_lock = threading.Lock()


def load_backend(*, local_files_only: bool = False, explicit: bool = False) -> EmbeddingBackend | None:
    """Return the first available backend, or ``None`` when none is installed.

    Cache by mode, including misses. A dashboard search only uses cached model
    files, and a cache miss must not prevent later explicit model setup.

    A missing backend is a normal, supported state rather than an error: the
    keyword index alone is a working system.

    A model that could not be fetched is recorded on disk, and for
    ``FETCH_RETRY_COOLDOWN_SECONDS`` afterwards a load only looks at files
    already present - so a sync in a new process skips semantic indexing at
    once instead of blocking on the same failing download. ``explicit=True`` is
    for commands where the user asked for the model; it ignores the cooldown
    and retries a miss this process already cached.
    """
    with _cache_lock:
        if local_files_only in _cache:
            backend, expires = _cache[local_files_only]
            fresh = expires is None or time.monotonic() < expires
            if fresh and not (explicit and backend is None):
                return backend
        backend, expires = _resolve_backend(local_files_only=local_files_only, explicit=explicit)
        _cache[local_files_only] = (backend, expires)
        return backend


def _resolve_backend(*, local_files_only: bool, explicit: bool) -> tuple[EmbeddingBackend | None, float | None]:
    """The backend and, for a miss, the monotonic time to look again.

    A miss without an expiry is kept for the life of the process, as before:
    nothing is installed, so looking again would find nothing new.
    """
    if local_files_only:
        # Never downloads, so it neither waits for nor records a failure.
        return _first_backend(local_files_only=True)[0], None
    remaining = 0.0 if explicit else _fetch_cooldown_remaining()
    if remaining > 0:
        backend = _first_backend(local_files_only=True)[0]
        if backend is not None:
            return backend, None
        # Look again when the cooldown runs out, so a long-running server does
        # not keep this miss for its whole life.
        return None, time.monotonic() + remaining
    backend, fetch_failed = _first_backend(local_files_only=False)
    if fetch_failed:
        # Even when a later backend loaded: the next process would otherwise
        # sit through the same failing download before reaching it.
        _record_fetch_failure()
    elif backend is not None:
        _clear_fetch_failure()
    if backend is None and fetch_failed:
        return None, time.monotonic() + FETCH_RETRY_COOLDOWN_SECONDS
    return backend, None


def _first_backend(*, local_files_only: bool) -> tuple[EmbeddingBackend | None, bool]:
    """The first backend that loads, and whether an earlier one was installed but failed.

    An import error is not a fetch failure: a machine without the library must
    not enter a cooldown that outlasts installing it.
    """
    failed = False
    for factory in (_FastEmbedBackend, _SentenceTransformersBackend):
        try:
            return factory(local_files_only=local_files_only), failed
        except ImportError:
            continue
        except Exception:
            failed = True
            continue
    return None, failed


def reset_backend() -> None:
    """Forget the cached backend. For tests."""
    with _cache_lock:
        _cache.clear()


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)
