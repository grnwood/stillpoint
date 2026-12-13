"""Dependency-free tests of phase 0 design contracts."""
import multiprocessing
import pathlib
import sqlite3
import tempfile
import unittest

from sync_contract import (MergeConflict, initialize_db, merge_manifest,
                           merge_records, publish)

ID = "550e8400-e29b-41d4-a716-446655440000"
OTHER = "550e8400-e29b-41d4-a716-446655440001"
BASE = {"id": ID, "status": "todo", "due": "2026-12-19",
        "path": "/Home/Home.md", "text": "Repair", "unknown": "<!-- other -->"}


def racer(db, name, barrier, queue):
    barrier.wait(timeout=10)
    queue.put((name, publish(db, "fixture", "base", name, name, generation=0)))


class SemanticMergeTests(unittest.TestCase):
    def test_completion_and_due_date(self):
        result, conflicts = merge_records([BASE], [dict(BASE, status="done")],
                                         [dict(BASE, due="2026-12-20")])
        self.assertFalse(conflicts)
        self.assertEqual(result[ID]["status"], "done")
        self.assertEqual(result[ID]["due"], "2026-12-20")
        self.assertEqual(result[ID]["unknown"], BASE["unknown"])

    def test_divergent_due_date_keeps_versions_and_unrelated_addition(self):
        local = dict(BASE, due="2026-12-20")
        remote = dict(BASE, due="2026-12-21")
        result, conflicts = merge_records([BASE], [local, {"id": OTHER, "text": "New"}], [remote])
        self.assertEqual(set(result), {OTHER})
        self.assertEqual(conflicts[ID]["reason"], "due")
        self.assertEqual([v["due"] for v in conflicts[ID]["versions"]],
                         ["2026-12-19", "2026-12-20", "2026-12-21"])

    def test_delete_edit(self):
        result, conflicts = merge_records([BASE], [], [dict(BASE, status="done")])
        self.assertFalse(result)
        self.assertIsNone(conflicts[ID]["versions"][1])

    def test_move_and_edit_only_logical_not_file_serialization(self):
        result, conflicts = merge_records([BASE], [dict(BASE, path="/Other/Other.md")],
                                         [dict(BASE, text="Repair floor")])
        self.assertFalse(conflicts)
        self.assertEqual(result[ID]["path"], "/Other/Other.md")
        self.assertEqual(result[ID]["text"], "Repair floor")

    def test_divergent_moves(self):
        _, conflicts = merge_records([BASE], [dict(BASE, path="/A/A.md")],
                                     [dict(BASE, path="/B/B.md")])
        self.assertEqual(conflicts[ID]["reason"], "path")

    def test_duplicate_id(self):
        with self.assertRaises(MergeConflict):
            merge_records([BASE], [BASE, BASE], [BASE])

    def test_independent_captures(self):
        a, b = {"id": ID, "text": "A"}, {"id": OTHER, "text": "B"}
        result, conflicts = merge_records([], [a], [b])
        self.assertFalse(conflicts)
        self.assertEqual(set(result), {ID, OTHER})

    def test_explicit_null_distinct_from_missing(self):
        result, conflicts = merge_records([BASE], [dict(BASE, due=None)], [BASE])
        self.assertFalse(conflicts)
        self.assertIsNone(result[ID]["due"])
        local = {k: v for k, v in BASE.items() if k != "due"}
        result, conflicts = merge_records([BASE], [local], [BASE])
        self.assertFalse(conflicts)
        self.assertNotIn("due", result[ID])


class SelectiveManifestTests(unittest.TestCase):
    def test_remote_only_attachment_preserved(self):
        base = {"page": "old", "video": "large", "foreign": "opaque"}
        remote = dict(base, video="new-large", added="remote-new")
        result, conflicts = merge_manifest(base, {"page": "edit"}, remote)
        self.assertFalse(conflicts)
        self.assertEqual(result, dict(remote, page="edit"))

    def test_explicit_deletion_vs_edit(self):
        result, conflicts = merge_manifest({"a": "v1", "b": "v1"},
                                           {"a": None, "b": None}, {"a": "v2", "b": "v1"})
        self.assertEqual(result, {"a": "v2"})
        self.assertEqual(conflicts, {"a": ("v1", None, "v2")})

    def test_remote_delete_not_resurrected_by_eviction(self):
        self.assertEqual(merge_manifest({"a": "v1"}, {}, {}), ({}, {}))


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = str(pathlib.Path(self.temp.name) / "cas.sqlite")
        initialize_db(self.db)

    def test_two_processes_exactly_one_winner(self):
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        queue = ctx.Queue()
        workers = [ctx.Process(target=racer, args=(self.db, name, barrier, queue))
                   for name in ("desktop", "mobile")]
        try:
            for worker in workers:
                worker.start()
            results = dict(queue.get(timeout=15) for _ in workers)
            for worker in workers:
                worker.join(timeout=10)
                self.assertEqual(worker.exitcode, 0)
            winner, = [name for name, result in results.items() if result["status"] == "published"]
            loser, = [name for name, result in results.items() if result["status"] == "conflict"]
            self.assertEqual(results[loser]["head"], winner)
            with sqlite3.connect(self.db) as db:
                self.assertEqual(db.execute("SELECT checkpoint FROM head").fetchone(), (winner,))
                self.assertEqual(db.execute("SELECT count(*) FROM commits").fetchone(), (1,))
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                worker.join()
            queue.close()

    def test_lost_response_after_head_advances(self):
        publish(self.db, "fixture", "base", "one", "op1", generation=0)
        publish(self.db, "fixture", "one", "two", "op2", generation=1)
        self.assertEqual(publish(self.db, "fixture", "base", "one", "op1", generation=0),
                         {"status": "replayed", "head": "two", "generation": 2, "published": "one", "published_generation": 1})
        self.assertEqual(publish(self.db, "fixture", "base", "different", "op1", generation=0)["status"],
                         "operation_mismatch")

    def test_repeated_checkpoint_does_not_reopen_stale_head(self):
        publish(self.db, "fixture", "base", "one", "op1", generation=0)
        publish(self.db, "fixture", "one", "base", "op2", generation=1)
        result = publish(self.db, "fixture", "base", "stale", "stale-op", generation=0)
        self.assertEqual(result, {"status": "conflict", "head": "base", "generation": 2})

    def test_transaction_rollback_preserves_head_and_receipt(self):
        with self.assertRaises(RuntimeError):
            publish(self.db, "fixture", "base", "one", "op1", generation=0, abort=True)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT checkpoint FROM head").fetchone(), ("base",))
            self.assertEqual(db.execute("SELECT count(*) FROM commits").fetchone(), (0,))
        self.assertEqual(publish(self.db, "fixture", "base", "one", "op1", generation=0)["status"], "published")


if __name__ == "__main__":
    unittest.main()
