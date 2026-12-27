"""Phase 0 reference models, not production client/server code.

Pure structured merge (not a Markdown serializer) and a disposable SQLite CAS
experiment. This module must not be imported by StillPoint runtime code.
"""
import sqlite3


class MergeConflict(ValueError):
    pass


ABSENT = object()


def merge_value(base, local, remote):
    """A missing value is *not* the same as an unhydrated file."""
    if local == remote:
        return local
    if local == base:
        return remote
    if remote == base:
        return local
    raise MergeConflict("divergent changes")


def merge_record(base, local, remote):
    """Merge explicit fields, preserving absent vs null and rejecting delete/edit."""
    if ABSENT in (base, local, remote):
        return merge_value(base, local, remote)
    merged = {}
    for field in sorted(base.keys() | local.keys() | remote.keys()):
        try:
            value = merge_value(*(r.get(field, ABSENT) for r in (base, local, remote)))
        except MergeConflict as exc:
            raise MergeConflict(field) from exc
        if value is not ABSENT:
            merged[field] = value
    return merged


def index_by_id(records):
    result = {}
    for record in records:
        identity = record["id"]
        if identity in result:
            raise MergeConflict("duplicate ID: " + identity)
        result[identity] = {k: v for k, v in record.items() if k != "id"}
    return result


def merge_records(base, local, remote):
    """Merge one complete logical scope; returns conflicts with all three copies."""
    b, l, r = map(index_by_id, (base, local, remote))
    result, conflicts = {}, {}
    for identity in sorted(b.keys() | l.keys() | r.keys()):
        versions = tuple(x.get(identity, ABSENT) for x in (b, l, r))
        try:
            value = merge_record(*versions)
        except MergeConflict as exc:
            conflicts[identity] = {
                "reason": str(exc),
                "versions": [None if v is ABSENT else v for v in versions],
            }
            continue
        if value is not ABSENT:
            result[identity] = value
    return result, conflicts


def merge_manifest(base, local_intents, remote):
    """Full base/remote logical manifests; local intent map contains only changes.

    None is an intentional deletion. No intent means unchanged, even when the
    local bytes were never hydrated or have been evicted.
    """
    result = dict(remote)
    conflicts = {}
    for path, intent in local_intents.items():
        versions = (base.get(path), intent, remote.get(path))
        try:
            selected = merge_value(*versions)
        except MergeConflict:
            conflicts[path] = versions
            continue  # Leave remote intact; caller must retain base/local separately.
        if selected is None:
            result.pop(path, None)
        else:
            result[path] = selected
    return result, conflicts


def initialize_db(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE head (vault TEXT PRIMARY KEY, checkpoint TEXT NOT NULL, generation INTEGER NOT NULL);
        CREATE TABLE commits (
            vault TEXT NOT NULL, operation TEXT NOT NULL,
            parent TEXT NOT NULL, parent_generation INTEGER NOT NULL, checkpoint TEXT NOT NULL, generation INTEGER NOT NULL,
            PRIMARY KEY (vault, operation)
        );
        INSERT INTO head VALUES ('fixture', 'base', 0);
        """)


def publish(path, vault, expected, checkpoint, operation, *, generation, abort=False):
    """CAS and receipt in one transaction, serialized across OS processes.

    Assumes immutable objects/manifest were already verified. No authorization
    or GC integration. A receipt proves publication, not that it is still head.
    """
    with sqlite3.connect(path, timeout=10) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT parent, parent_generation, checkpoint, generation FROM commits WHERE vault=? AND operation=?",
                         (vault, operation)).fetchone()
        head = db.execute("SELECT checkpoint, generation FROM head WHERE vault=?", (vault,)).fetchone()
        if head is None:
            raise ValueError("unknown vault")
        if row is not None:
            if row[:3] != (expected, generation, checkpoint):
                return {"status": "operation_mismatch", "head": head[0], "generation": head[1]}
            return {"status": "replayed", "head": head[0], "generation": head[1], "published": checkpoint, "published_generation": row[3]}
        if head != (expected, generation):
            return {"status": "conflict", "head": head[0], "generation": head[1]}
        next_generation = generation + 1
        db.execute("UPDATE head SET checkpoint=?, generation=? WHERE vault=?", (checkpoint, next_generation, vault))
        db.execute("INSERT INTO commits VALUES (?, ?, ?, ?, ?, ?)", (vault, operation, expected, generation, checkpoint, next_generation))
        if abort:
            raise RuntimeError("simulated failure before commit")
        return {"status": "published", "head": checkpoint, "generation": next_generation, "published": checkpoint, "published_generation": next_generation}
