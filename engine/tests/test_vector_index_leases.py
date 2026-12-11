"""Real Qdrant local concurrency with deterministic vectors, without network."""
from contextlib import closing, nullcontext
import importlib.util
import multiprocessing
from pathlib import Path
import queue
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from early_winter.workbench import knowledge_vectors as vectors
from early_winter.workbench.knowledge_retrieval import rank_documents


SETTINGS = {"version": 1, "enabled": True, "model_name": "lease-fixture",
            "model_fingerprint": "test-only", "min_similarity": .8,
            "chunk_tokens": 80, "overlap_tokens": 16, "threads": 1}
DOCUMENTS = {1: ("", "琥珀的來源與限制", ""), 2: ("", "鈷藍的來源與限制", "")}


class StaticProvider:
    dimension = 2

    def chunks(self, text, token_budget, overlap):
        return [(text, 0, len(text))] if text else []

    def embed_documents(self, texts):
        return [[1., 0.] if "琥珀" in text else [0., 1.] for text in texts]

    def embed_query(self, text):
        return [1., 0.]


def _process_search(cache, role, ready, release, idle, results):
    """The holder deliberately keeps a lease while a second process queues."""
    try:
        vectors.RAG_ROOT = Path(cache)
        with patch.object(vectors, "get_provider", return_value=StaticProvider()):
            with vectors._client(cache) if role == "holder" else nullcontext():
                ready.set()
                if role == "holder" and not release.wait(15):
                    raise TimeoutError("test_release_missing")
                matches, profile = rank_documents("amber", DOCUMENTS,
                    retrieval_mode="hybrid", namespace="shared-index")
            results.put({"role": role, "mode": profile["retrieval"]["effective_mode"],
                         "fallback": profile["retrieval"].get("fallback_reason"),
                         "hits": [ident for ident, row in matches.items() if row["score"] > 0],
                         "active_clients": len(vectors._CLIENTS)})
        if idle is not None and not idle.wait(15):
            raise TimeoutError("test_idle_release_missing")
    except Exception as error:
        results.put({"role": role, "error": type(error).__name__ + ": " + str(error)})


@unittest.skipUnless(importlib.util.find_spec("qdrant_client"), "optional qdrant-client is not installed")
class VectorIndexLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.cache = Path(self.temp.name) / "rag"
        vectors.configure(SETTINGS, cache_root=self.cache)

    def test_nested_lease_reuses_client_and_exception_releases_both_locks(self):
        from qdrant_client import QdrantClient
        with self.assertRaisesRegex(ValueError, "deliberate"):
            with vectors._client(self.cache) as outer:
                with vectors._client(self.cache) as inner:
                    self.assertIs(inner, outer)
                self.assertEqual(outer.get_collections().collections, [])
                raise ValueError("deliberate")
        self.assertEqual(vectors._CLIENTS, {})
        # A non-cooperating external client can open the directory immediately.
        with closing(QdrantClient(path=str(self.cache / "qdrant"))) as raw:
            self.assertEqual(raw.get_collections().collections, [])
        with vectors._client(self.cache):
            pass

    def test_two_live_processes_queue_then_release_index_and_restart_cleanly(self):
        context = multiprocessing.get_context("spawn")
        holder_ready, contender_ready = context.Event(), context.Event()
        release, idle = context.Event(), context.Event()
        results = context.Queue()
        processes = []
        try:
            holder = context.Process(target=_process_search, args=(str(self.cache), "holder",
                holder_ready, release, idle, results))
            processes.append(holder)
            holder.start()
            self.assertTrue(holder_ready.wait(15), "holder did not acquire its Qdrant lease")
            contender = context.Process(target=_process_search, args=(str(self.cache), "contender",
                contender_ready, release, idle, results))
            processes.append(contender)
            contender.start()
            self.assertTrue(contender_ready.wait(15), "contender did not begin its retrieval")
            with self.assertRaises(queue.Empty):
                results.get(timeout=.25)
            release.set()
            rows = [results.get(timeout=15), results.get(timeout=15)]
            self.assertEqual({row["role"] for row in rows}, {"holder", "contender"})
            for row in rows:
                self.assertNotIn("error", row, row)
                self.assertEqual(row["mode"], "hybrid", row)
                self.assertIsNone(row["fallback"], row)
                self.assertEqual(row["hits"], [1])
                self.assertEqual(row["active_clients"], 0)
            self.assertTrue(all(process.is_alive() for process in processes))
            # Both successful processes remain alive and idle; neither owns it.
            with vectors._client(self.cache) as client:
                self.assertEqual(len(client.get_collections().collections), 1)
            idle.set()
            for process in processes:
                process.join(15)
                self.assertEqual(process.exitcode, 0)
            # A fresh process reads the same persisted index after both exit.
            restarted_ready = context.Event()
            restarted = context.Process(target=_process_search, args=(str(self.cache), "restarted",
                restarted_ready, release, None, results))
            processes.append(restarted)
            restarted.start()
            row = results.get(timeout=15)
            self.assertEqual(row["mode"], "hybrid", row)
            self.assertEqual(row["hits"], [1])
            restarted.join(15)
            self.assertEqual(restarted.exitcode, 0)
        finally:
            release.set()
            idle.set()
            for process in processes:
                process.join(2)
                if process.is_alive():
                    process.terminate()
                    process.join(5)
            results.close()

    def test_lease_timeout_is_bounded_and_reports_real_fallback(self):
        import portalocker
        import qdrant_client  # Import initialization is not part of lock waiting.
        with portalocker.Lock(self.cache / ".qdrant-lease.lock", timeout=0):
            start = time.monotonic()
            with patch.object(vectors, "INDEX_LEASE_TIMEOUT_SECONDS", .1), \
                    patch.object(vectors, "RAG_ROOT", self.cache), \
                    patch.object(vectors, "get_provider", return_value=StaticProvider()):
                _, profile = rank_documents("amber", DOCUMENTS,
                    retrieval_mode="hybrid", namespace="shared-index")
            self.assertLess(time.monotonic() - start, 2)
            self.assertEqual(profile["retrieval"]["effective_mode"], "bm25")
            self.assertEqual(profile["retrieval"]["fallback_reason"], "index_busy")
        self.assertEqual(vectors._CLIENTS, {})
        with vectors._client(self.cache):
            pass


if __name__ == "__main__":
    unittest.main()
