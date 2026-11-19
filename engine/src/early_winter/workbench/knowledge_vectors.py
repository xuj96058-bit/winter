"""Optional offline semantic retrieval; SQLite remains the source of truth.

Only vectors and opaque record/version hashes are persisted. Every query is
filtered to the exact, currently-authorized chunk IDs supplied by its caller.
Model preparation is explicit: query-time inference never downloads anything.
"""
from __future__ import annotations

import atexit
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import threading
from uuid import NAMESPACE_URL, uuid5


ROOT = Path(__file__).resolve().parents[3]
RAG_ROOT = ROOT / ".local" / "rag"
DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
ALGORITHM = "bm25_dense_rrf_v1"
_LOCK = threading.RLock()
_CLIENTS = {}
_PROVIDERS = {}
INDEX_LEASE_TIMEOUT_SECONDS = 30


class VectorUnavailable(RuntimeError):
    """A safe, non-content-bearing reason for falling back to lexical search."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _root(cache_root=None):
    return Path(cache_root or RAG_ROOT).resolve()


def artifact_fingerprint(model_directory):
    """Hash actual model/tokenizer artifacts, excluding cache bookkeeping."""
    directory = Path(model_directory).resolve()
    files = sorted(p for p in directory.rglob("*") if p.is_file()
                   and p.suffix.lower() in {".onnx", ".onnx_data", ".json", ".txt", ".model", ".data", ".bin"}
                   and not any(part.startswith(".") for part in p.relative_to(directory).parts))
    if not files or not any(p.suffix == ".onnx" for p in files):
        raise VectorUnavailable("model_not_cached")
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(directory).as_posix().encode("utf-8"))
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _validated(settings):
    if not isinstance(settings, dict) or settings.get("version") != 1:
        raise VectorUnavailable("invalid_settings")
    result = dict(settings)
    result.setdefault("enabled", False)
    result.setdefault("model_name", DEFAULT_MODEL)
    result.setdefault("chunk_tokens", 120)
    result.setdefault("overlap_tokens", 24)
    result.setdefault("threads", 4)
    result.setdefault("min_similarity", .35)
    result.setdefault("rrf_k", 60)
    if (type(result["enabled"]) is not bool or not isinstance(result["model_name"], str)
            or not result["model_name"] or not isinstance(result.get("model_fingerprint"), str)
            or not result["model_fingerprint"]
            or type(result["chunk_tokens"]) is not int or not 16 <= result["chunk_tokens"] <= 8192
            or type(result["overlap_tokens"]) is not int or not 0 <= result["overlap_tokens"] < result["chunk_tokens"]
            or type(result["threads"]) is not int or not 1 <= result["threads"] <= 32
            or type(result["min_similarity"]) not in (int, float)
            or not math.isfinite(result["min_similarity"]) or not -1 <= result["min_similarity"] <= 1
            or type(result["rrf_k"]) is not int or not 1 <= result["rrf_k"] <= 1000):
        raise VectorUnavailable("invalid_settings")
    return result


def load_settings(cache_root=None):
    path = _root(cache_root) / "settings.json"
    try:
        return _validated(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise VectorUnavailable("not_configured") from None
    except (OSError, ValueError, TypeError):
        raise VectorUnavailable("invalid_settings") from None


def configure(settings=None, *, cache_root=None, **values):
    """Atomically save explicit local settings; does not download or index.

    Required: model_fingerprint from artifact_fingerprint(model_directory).
    min_similarity is a calibration setting, not a probability of relevance.
    """
    settings = _validated({"version": 1, **(settings or {}), **values})
    directory = _root(cache_root)
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / "settings.json.tmp"
    temporary.write_text(_json(settings) + "\n", encoding="utf-8")
    temporary.replace(directory / "settings.json")
    return settings


def requested_mode(mode=None):
    """An explicit argument wins over the environment and local defaults."""
    selected = mode if mode is not None else os.environ.get("EARLY_WINTER_RETRIEVAL_MODE")
    if selected is not None:
        if selected not in {"bm25", "hybrid"}:
            raise ValueError("retrieval_mode must be 'bm25' or 'hybrid'.")
        return selected
    try:
        return "hybrid" if load_settings()["enabled"] else "bm25"
    except VectorUnavailable:
        return "bm25"


def status(*, cache_root=None):
    """Lightweight configuration status; no model load or network access."""
    directory = _root(cache_root)
    try:
        settings = load_settings(directory)
    except VectorUnavailable as error:
        return {"configured": False, "enabled": False, "reason": str(error), "cache_root": str(directory)}
    return {"configured": True, **settings, "cache_root": str(directory),
            "model_cache_present": any((directory / "models").rglob("*.onnx")),
            "index_present": (directory / "qdrant").exists()}


class FastEmbedProvider:
    """CPU-only pretrained embeddings with token-aware, nontruncating chunks."""
    def __init__(self, settings, cache_root):
        try:
            from fastembed import TextEmbedding
            from tokenizers import Tokenizer
        except ImportError:
            raise VectorUnavailable("embedding_dependency_missing") from None
        directory = _root(cache_root) / "models"
        if not directory.exists():
            raise VectorUnavailable("model_not_cached")
        try:
            self.engine = TextEmbedding(settings["model_name"], cache_dir=str(directory),
                threads=settings["threads"], providers=["CPUExecutionProvider"], local_files_only=True)
            backend = self.engine.model
            actual = artifact_fingerprint(backend._model_dir)
            if actual != settings["model_fingerprint"]:
                raise VectorUnavailable("model_fingerprint_changed")
            self.dimension = backend.model_description.dim
            # FastEmbed's inference tokenizer is truncated/padded. Clone it so
            # offset discovery can cover the entire original document.
            self.tokenizer = Tokenizer.from_str(backend.tokenizer.to_str())
            self.tokenizer.no_truncation()
            self.tokenizer.no_padding()
            truncation = backend.tokenizer.truncation or {}
            self.max_tokens = max(16, int(truncation.get("max_length", 128)) - 8)
        except VectorUnavailable:
            raise
        except Exception:
            raise VectorUnavailable("model_not_ready") from None

    def chunks(self, text, token_budget, overlap):
        budget = min(token_budget, self.max_tokens)
        overlap = min(overlap, budget - 1)
        offsets = self.tokenizer.encode(text, add_special_tokens=False).offsets
        if not offsets:
            return []
        result = []
        for position in range(0, len(offsets), budget - overlap):
            window = offsets[position:position + budget]
            start, end = window[0][0], window[-1][1]
            if end > start:
                result.append((text[start:end], start, end))
            if position + budget >= len(offsets):
                break
        return result

    def embed_documents(self, texts):
        # The backend applies model-specific passage prefixes (none for MiniLM).
        return [value.tolist() for value in self.engine.passage_embed(texts, batch_size=32)]

    def embed_query(self, text):
        # Long questions are represented by every chunk rather than truncated.
        chunks = self.chunks(text, self.max_tokens, min(24, self.max_tokens // 4))
        if not chunks:
            raise VectorUnavailable("empty_query")
        rows = [value.tolist() for value in self.engine.query_embed([row[0] for row in chunks])]
        return _unit([sum(row[i] for row in rows) / len(rows) for i in range(self.dimension)])


def get_provider(settings, cache_root=None):
    """Inject/patch this factory in deterministic tests; never replace production embeddings."""
    key = (str(_root(cache_root)), settings["model_name"], settings["model_fingerprint"], settings["threads"])
    with _LOCK:
        if key not in _PROVIDERS:
            _PROVIDERS[key] = FastEmbedProvider(settings, cache_root)
        return _PROVIDERS[key]


def _unit(vector):
    vector = [float(value) for value in vector]
    if not vector or any(not math.isfinite(value) for value in vector):
        raise VectorUnavailable("invalid_embedding")
    length = math.sqrt(sum(value * value for value in vector))
    if not length:
        raise VectorUnavailable("invalid_embedding")
    return [value / length for value in vector]


@contextmanager
def _client(cache_root):
    """Lease the local index for one operation, never for the process lifetime.

    The sidecar lease queues cooperating processes before Qdrant takes its
    own exclusive directory lock. The process RLock also makes nested use in
    one thread safe. Idle workbenches retain their embedding model, but no
    Qdrant client or filesystem lock. OS locks are released on process exit.
    """
    try:
        from qdrant_client import QdrantClient
        import portalocker
    except ImportError:
        raise VectorUnavailable("vector_dependency_missing") from None
    path = _root(cache_root) / "qdrant"
    key = str(path)
    with _LOCK:
        if key in _CLIENTS:
            # Only this thread can enter while an outer context owns _LOCK.
            yield _CLIENTS[key]
            return
        path.mkdir(parents=True, exist_ok=True)
        lease = portalocker.Lock(path.parent / ".qdrant-lease.lock", mode="a+",
            timeout=INDEX_LEASE_TIMEOUT_SECONDS, check_interval=.05,
            flags=portalocker.LOCK_EX | portalocker.LOCK_NB)
        try:
            lease.acquire()
        except portalocker.exceptions.LockException:
            raise VectorUnavailable("index_busy") from None
        try:
            # A pre-upgrade process or external raw Qdrant client may not use
            # our lease. Detect that owner before constructing a losing client
            # (whose constructor can leave a lock descriptor open).
            try:
                with (path / ".lock").open("a+") as handle:
                    portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                    portalocker.unlock(handle)
            except portalocker.exceptions.LockException:
                raise VectorUnavailable("index_busy") from None
            try:
                client = QdrantClient(path=key, force_disable_check_same_thread=True)
            except RuntimeError:
                raise VectorUnavailable("index_busy") from None
            _CLIENTS[key] = client
            try:
                yield client
            finally:
                try:
                    client.close()
                finally:
                    _CLIENTS.pop(key, None)
        finally:
            lease.release()


def close_indexes():
    """Compatibility cleanup; completed operations already release all clients."""
    with _LOCK:
        for client in _CLIENTS.values():
            client.close()
        _CLIENTS.clear()


atexit.register(close_indexes)


def _identity(settings, namespace):
    if namespace is None or not str(namespace):
        raise VectorUnavailable("namespace_required")
    namespace_hash = _hash(str(namespace))
    model_hash = _hash({key: settings[key] for key in
                       ("model_name", "model_fingerprint", "chunk_tokens", "overlap_tokens")})
    return "ew_" + namespace_hash[:16] + "_" + model_hash[:16], namespace_hash, model_hash


def _records(documents, identities, provider, settings, collection):
    records, versions = {}, {}
    for ident, fields in documents.items():
        if len(fields) != 3 or any(not isinstance(value, str) for value in fields):
            raise ValueError("documents must contain heading, original and understanding strings.")
        record_key = _hash(ident)
        version = _hash({"fields": fields, "identity": (identities or {}).get(ident, {})})
        versions[record_key] = version
        # Heading-only similarity cannot qualify every passage in a book.
        for field, text in (("original", fields[1]), ("understanding", fields[2])):
            for ordinal, (chunk, start, end) in enumerate(provider.chunks(
                    text, settings["chunk_tokens"], settings["overlap_tokens"])):
                point_id = str(uuid5(NAMESPACE_URL, _json([collection, record_key, version, field, ordinal, _hash(chunk)])))
                records[point_id] = {"id": ident, "text": chunk, "field": field, "start": start, "end": end,
                    "payload": {"record_key": record_key, "version": version,
                                "field": field, "ordinal": ordinal}}
    return records, versions


def _sync(client, collection, records, versions, provider, *, prune=False):
    from qdrant_client import models
    if not client.collection_exists(collection):
        client.create_collection(collection, vectors_config=models.VectorParams(
            size=provider.dimension, distance=models.Distance.COSINE))
    ids = list(records)
    existing = set()
    for offset in range(0, len(ids), 256):
        existing.update(str(point.id) for point in client.retrieve(collection,
            ids=ids[offset:offset + 256], with_payload=False, with_vectors=False))
    missing = [ident for ident in ids if ident not in existing]
    touched = {records[ident]["payload"]["record_key"] for ident in missing}
    # Only touched records are invalidated. A scoped query must never remove
    # unselected sources from another session's shared vector index.
    for record_key in touched:
        client.delete(collection, points_selector=models.FilterSelector(filter=models.Filter(
            must=[models.FieldCondition(key="record_key", match=models.MatchValue(value=record_key))],
            must_not=[models.FieldCondition(key="version", match=models.MatchValue(value=versions[record_key]))])))
    for offset in range(0, len(missing), 32):
        batch = missing[offset:offset + 32]
        vectors = provider.embed_documents([records[ident]["text"] for ident in batch])
        if len(vectors) != len(batch):
            raise VectorUnavailable("invalid_embedding")
        points = []
        for ident, vector in zip(batch, vectors):
            vector = _unit(vector)
            if len(vector) != provider.dimension:
                raise VectorUnavailable("invalid_embedding")
            points.append(models.PointStruct(id=ident, vector=vector, payload=records[ident]["payload"]))
        client.upsert(collection, points=points)
    if prune:
        # Explicit full refresh only: caller attests documents is the complete
        # authorized current corpus, not one selected-source/as_of subset.
        cursor = None
        stale = []
        while True:
            rows, cursor = client.scroll(collection, offset=cursor, limit=256,
                                          with_payload=False, with_vectors=False)
            stale.extend(point.id for point in rows if str(point.id) not in records)
            if cursor is None:
                break
        for offset in range(0, len(stale), 256):
            client.delete(collection, points_selector=models.PointIdsList(points=stale[offset:offset + 256]))
    return len(missing)


def _settings(settings, cache_root):
    value = _validated(settings) if settings is not None else load_settings(cache_root)
    if not value["enabled"]:
        raise VectorUnavailable("disabled")
    return value


def prepare_index(documents, *, namespace, identities=None, settings=None,
                  provider=None, cache_root=None, prune=False):
    """Index supplied records; prune=True requires the complete current corpus.

    documents is {id: (heading, original, current_understanding)}.
    identities is {id: {revision, content_hash, ...}}. No prose is persisted.
    An injected provider must implement dimension, chunks, embed_documents,
    and embed_query; production always uses the pretrained FastEmbed provider.
    """
    settings = _settings(settings, cache_root)
    with _LOCK:
        provider = provider or get_provider(settings, cache_root)
        collection, namespace_hash, model_hash = _identity(settings, namespace)
        records, versions = _records(documents, identities, provider, settings, collection)
        with _client(cache_root) as client:
            indexed = _sync(client, collection, records, versions, provider, prune=prune)
    return {"indexed_chunks": indexed, "eligible_chunks": len(records), "documents": len(documents),
            "embedding_model": settings["model_name"], "model_fingerprint": settings["model_fingerprint"],
            "index_namespace": namespace_hash, "index_version": model_hash, "collection": collection,
            "dimensions": provider.dimension, "pruned": bool(prune)}


def vector_search(query, documents, *, namespace, identities=None, settings=None,
                  provider=None, cache_root=None):
    """Retrieve only current eligible IDs, including after edits and deletions."""
    from qdrant_client import models
    settings = _settings(settings, cache_root)
    if not query.strip() or not documents:
        raise VectorUnavailable("no_candidates" if not documents else "empty_query")
    with _LOCK:
        provider = provider or get_provider(settings, cache_root)
        collection, namespace_hash, model_hash = _identity(settings, namespace)
        records, versions = _records(documents, identities, provider, settings, collection)
        vector = _unit(provider.embed_query(query))
        if len(vector) != provider.dimension:
            raise VectorUnavailable("invalid_embedding")
        hits = {}
        # Query a bounded batch of exact IDs then merge. Filters never include
        # another book/version/namespace, even if its vector ranks first globally.
        ids = list(records)
        with _client(cache_root) as client:
            indexed = _sync(client, collection, records, versions, provider)
            for offset in range(0, len(ids), 512):
                batch = ids[offset:offset + 512]
                result = client.query_points(collection, query=vector,
                    query_filter=models.Filter(must=[models.HasIdCondition(has_id=batch)]),
                    limit=len(batch), score_threshold=settings["min_similarity"],
                    with_payload=False, with_vectors=False)
                for point in result.points:
                    row = records.get(str(point.id))
                    if row is None:
                        continue
                    score = float(point.score)
                    # Derived summaries can help retrieval, but original evidence
                    # wins equally similar hits and remains available for citation.
                    adjusted = score * (1.0 if row["field"] == "original" else .9)
                    previous = hits.get(row["id"])
                    if previous is None or adjusted > previous["score"]:
                        hits[row["id"]] = {"score": adjusted, "cosine": score, "field": row["field"],
                                            "start": row["start"], "end": row["end"]}
    return hits, {"embedding_model": settings["model_name"], "model_fingerprint": settings["model_fingerprint"],
                  "index_namespace": namespace_hash, "index_version": model_hash,
                  "eligible_chunks": len(records), "indexed_chunks": indexed,
                  "semantic_hits": len(hits), "min_similarity": settings["min_similarity"],
                  "rrf_k": settings["rrf_k"], "model_name": settings["model_name"],
                  "vector_backend": "qdrant_local"}


def hybrid_matches(query, documents, matches, *, namespace, identities=None, retrieval_profile="research"):
    """Fuse lexical and semantic rankings; fallbacks never masquerade as vectors."""
    diagnostics = {"requested_mode": "hybrid", "effective_mode": "bm25", "algorithm": "bm25_concepts_v2"}
    try:
        hits, vector_diagnostics = vector_search(query, documents, namespace=namespace, identities=identities)
    except VectorUnavailable as error:
        diagnostics["fallback_reason"] = str(error)
        return matches, diagnostics
    except ImportError:
        diagnostics["fallback_reason"] = "vector_dependency_missing"
        return matches, diagnostics
    except Exception:
        # A damaged/locked optional cache must not interrupt the source database
        # or reveal request prose via exception text. It can be rebuilt explicitly.
        diagnostics["fallback_reason"] = "vector_backend_error"
        return matches, diagnostics
    lexical = sorted((ident for ident in matches if matches[ident]["score"] > 0),
                     key=lambda ident: (-matches[ident]["score"], str(ident)))
    semantic = sorted((ident for ident in hits if ident in matches),
                      key=lambda ident: (-hits[ident]["score"], str(ident)))
    lexical_ranks = {ident: rank for rank, ident in enumerate(lexical, 1)}
    semantic_ranks = {ident: rank for rank, ident in enumerate(semantic, 1)}
    k = vector_diagnostics.get("rrf_k", 60)
    for ident, match in matches.items():
        match["lexical_score"] = match["score"]
        if ident in lexical_ranks:
            match["lexical_rank"] = lexical_ranks[ident]
        if ident in semantic_ranks:
            match["semantic_rank"] = semantic_ranks[ident]
        match["score"] = round(sum(1 / (k + ranks[ident]) for ranks in (lexical_ranks, semantic_ranks)
                                   if ident in ranks), 8)
        if ident in hits:
            match["semantic_score"] = round(hits[ident].get("cosine", hits[ident]["score"]), 6)
            match["_semantic_span"] = {key: hits[ident][key] for key in ("field", "start", "end")}
    diagnostics.update(vector_diagnostics, effective_mode="hybrid", algorithm=ALGORITHM)
    if retrieval_profile == "reading":
        diagnostics["retrieval_profile"] = "reading"
    return matches, diagnostics
