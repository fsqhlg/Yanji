"""SQLite outbox, checkpoints and a fenced work queue for a single research workspace."""

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .agent import network_call, observe
from .contracts import APPROVAL_TTL, Study, compact, fingerprint, initial, memory_id
from .retrieval import add_candidates, excerpt
from .skills import skill
from .windows import note_chunks

NOTES = json.loads((Path(__file__).parents[1] / "sources.json").read_text("utf-8"))
LEASE = 30
ATTEMPTS = 3
MEMORY_TTL = 30 * 86400


class DispatchDeferred(Exception):
    """The lease was released and a future dispatch time committed instead."""


class ModelDeferred(DispatchDeferred):
    pass


class Conflict(Exception):
    pass


def public(state):
    view = {
        k: v for k, v in state.items() if k not in {"library", "memories", "candidates", "guide"}
    }
    view["candidates"] = [
        {k: d[k] for k in ("id", "title", "url", "origin", "digest")} for d in state["candidates"]
    ]
    view["evidence"] = [{**e, "memory_id": memory_id(e)} for e in state["evidence"]]
    return view


def row_state(row):
    return {
        **json.loads(row["data"]),
        **{name: row[name] for name in ("id", "version", "status", "created", "updated", "due")},
    }


def event(kind, detail, **meta):
    return {"kind": kind, "detail": detail, **meta}


def request_permission(s, now):
    s["pending"].update(
        challenge=secrets.token_urlsafe(18), expires=now + APPROVAL_TTL, approved=False
    )
    s["status"] = "waiting"


class Store:
    def __init__(self, path, clock=time.time, *, lease_seconds=LEASE):
        self.lease_seconds = lease_seconds
        self.path = str(path)
        self.clock = clock
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, request_key TEXT UNIQUE, digest TEXT,
                status TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL, due REAL NOT NULL DEFAULT 0,
                lease TEXT, lease_until REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS ready ON runs(status, due, lease_until);
            CREATE TABLE IF NOT EXISTS trace(
                run INTEGER NOT NULL REFERENCES runs(id), seq INTEGER NOT NULL, at REAL NOT NULL,
                info TEXT NOT NULL, PRIMARY KEY(run,seq)
            );
            CREATE TABLE IF NOT EXISTS memories(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT UNIQUE, doc TEXT NOT NULL, saved REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS recent_memory ON memories(saved DESC, id DESC);
            CREATE TABLE IF NOT EXISTS limits(provider TEXT PRIMARY KEY, ready REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS reservations(
                run INTEGER PRIMARY KEY REFERENCES runs(id), lease TEXT NOT NULL, estimate INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS retired_requests(key_digest TEXT PRIMARY KEY);
            """)
        with self.connection(write=True) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
                ).fetchone():
                    self._legacy(db)
                db.execute("PRAGMA user_version=2")

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def _legacy(self, db):
        """Copy V1 runs once. Keep original tables intact, never replay external calls."""
        for row in db.execute("SELECT id,state FROM jobs"):
            old = json.loads(row["state"])
            s = initial(Study(topic=old["topic"]), "offline", skill("brief"), old["sources"], [])
            if old["step"]:
                s.update(step=old["step"], plan=[old["topic"][:120]])
                saved = old["evidence"]
                add_candidates(s, saved, "library")
                s["evidence"] = [excerpt(d, s["topic"], 600) for d in s["candidates"]]
                add_candidates(s, [old["sources"][i] for i in old["queue"]], "library")
                s["queries"] = [
                    {
                        "tool": "search",
                        "query": old["topic"],
                        "ids": [d["id"] for d in s["candidates"]],
                    }
                ]
            if old["phase"] == "done":
                s.update(
                    phase="done",
                    report=old["report"],
                    end_reason="旧版报告",
                    claims=[{"text": e["text"], "refs": [e["id"]]} for e in s["evidence"]],
                )
            self._insert(db, s, None, None, "done" if s["phase"] == "done" else "paused", row["id"])

    def _insert(self, db, data, key, digest, status, job=None):
        now = self.clock()
        created = event("create", "导入旧版快照" if job else "已保存研究目标与资料快照")
        if "token_budget" in data:
            created["token_budget"] = data["token_budget"]
        idx = db.execute(
            """INSERT INTO runs(id,request_key,digest,status,version,data,created,updated)
                         VALUES(?,?,?,?,1,?,?,?)""",
            (job, key, digest, status, compact(data), now, now),
        ).lastrowid
        db.execute(
            "INSERT INTO trace VALUES(?,1,?,?)",
            (idx, now, compact(created)),
        )
        return idx

    def create(self, spec, model_id="offline", key=None, run=False, docs=None):
        # Keep legacy boolean fingerprints. A single step is a separate intent,
        # committed with the run, never a second command on a replayed request.
        digest = fingerprint([spec.model_dump(), run])
        with self.connection(write=True) as db:
            if key:
                row = db.execute(
                    """SELECT id, digest, json_extract(data,'$.model_id') model_id
                       FROM runs WHERE request_key=?""",
                    (key,),
                ).fetchone()
                if row:
                    if row["digest"] != digest or row["model_id"] != model_id:
                        raise Conflict("请求标识已用于其他任务")
                    return row["id"]
                if db.execute(
                    "SELECT 1 FROM retired_requests WHERE key_digest=?", (fingerprint(key),)
                ).fetchone():
                    raise Conflict("原任务已删除。如需重新执行，请使用新的请求标识")
            notes = (NOTES if docs is None else docs) if spec.source == "library" else []
            if spec.source == "notes":
                notes = note_chunks(spec.notes)
            # Pin the consent scope without copying the contents of unrelated private notes.
            memories = (
                [
                    dict(row)
                    for row in db.execute(
                        """SELECT id,ref,saved FROM memories WHERE saved>?
                     ORDER BY saved DESC,id DESC LIMIT 40""",
                        (self.clock() - MEMORY_TTL,),
                    )
                ]
                if spec.memory
                else []
            )
            data = initial(spec, model_id, skill(spec.skill), notes, memories)
            status = "once" if run == "step" else ("running" if run else "paused")
            return self._insert(db, data, key, digest, status)

    @staticmethod
    def _row(db, job):
        row = db.execute("SELECT * FROM runs WHERE id=?", (job,)).fetchone()
        if not row:
            raise KeyError(job)
        return row

    @staticmethod
    def _events(db, job, after=0):
        return [
            {**json.loads(r["info"]), "seq": r["seq"], "at": r["at"]}
            for r in db.execute(
                "SELECT * FROM trace WHERE run=? AND seq>? ORDER BY seq", (job, after)
            )
        ]

    def snapshot(self, job):
        """Read state and receipts from one WAL snapshot, even during a review or a new step."""
        with self.connection() as db:
            db.execute("BEGIN")
            return row_state(self._row(db, job)), self._events(db, job)

    def pair(self, earlier, later):
        """Read both immutable inputs from one WAL snapshot. No trace or model call is needed."""
        with self.connection() as db:
            db.execute("BEGIN")
            return row_state(self._row(db, earlier)), row_state(self._row(db, later))

    def get(self, job, *, internal=False):
        if internal:
            with self.connection() as db:
                return row_state(self._row(db, job))
        state, records = self.snapshot(job)
        return {**public(state), "events": records}

    def events(self, job, after):
        with self.connection() as db:
            return self._events(db, job, after)

    def recent(self, limit=50, before=None):
        with self.connection() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,version,status,created,updated,
                 json_extract(data,'$.topic') topic, json_extract(data,'$.source') source,
                 json_extract(data,'$.step') step FROM runs WHERE id < ? ORDER BY id DESC LIMIT ?""",
                    (before or 2**63 - 1, limit),
                )
            ]

    def _write(self, db, s, info, *, keep_attempts=False, keep_lease=False):
        # The trace sequence IS the public revision. One checkpoint and one event per revision.
        now = self.clock()
        version = s["version"] + 1
        data = {
            k: v
            for k, v in s.items()
            if k not in {"id", "version", "status", "created", "updated", "due"}
        }
        db.execute(
            """UPDATE runs SET data=?,version=?,status=?,updated=?,due=?,
            attempts=CASE WHEN ? THEN attempts ELSE 0 END,
            lease=CASE WHEN ? THEN lease ELSE NULL END,
            lease_until=CASE WHEN ? THEN lease_until ELSE 0 END WHERE id=?""",
            (
                compact(data),
                version,
                s["status"],
                now,
                s["due"],
                keep_attempts,
                keep_lease,
                keep_lease,
                s["id"],
            ),
        )
        db.execute(
            "INSERT INTO trace VALUES(?,?,?,?)",
            (s["id"], version, now, compact({**info, "step": s["step"], "status": s["status"]})),
        )

    def renew(self, job, token):
        """A heartbeat cannot resurrect an expired or cancelled lease."""
        with self.connection(write=True) as db:
            now = self.clock()
            return (
                db.execute(
                    """UPDATE runs SET lease_until=? WHERE id=? AND lease=?
                              AND lease_until>?""",
                    (now + self.lease_seconds, job, token, now),
                ).rowcount
                == 1
            )

    def _leased_row(self, db, job, token):
        # A cancelled task may already have been removed when the response arrives.
        return db.execute(
            "SELECT * FROM runs WHERE id=? AND lease=? AND lease_until>?",
            (job, token, self.clock()),
        ).fetchone()

    def reserve_model(self, job, token, estimate):
        # Record the uncertain cost before dispatch, without holding a transaction during HTTP.
        with self.connection(write=True) as db:
            row = self._leased_row(db, job, token)
            if not row:
                return False
            # Another worker can receive Retry-After while this one builds context.
            # Check in the reservation transaction, only for actual provider calls.
            s = row_state(row)
            ready = db.execute(
                "SELECT ready FROM limits WHERE provider=?", ("model:" + s["model_id"],)
            ).fetchone()
            if not ready or ready[0] <= self.clock():
                db.execute("INSERT INTO reservations VALUES(?,?,?)", (job, token, estimate))
                return True
            if s["status"] == "pausing":
                s["status"] = "paused"
            s["due"] = ready[0]
            db.execute("UPDATE runs SET attempts=attempts-1 WHERE id=?", (job,))
            self._write(
                db,
                s,
                event("throttle", "等待模型服务允许下一次请求", phase="decide", ready=s["due"]),
                keep_attempts=True,
            )
        # Raise outside the transaction so the wait, pause and attempt refund survive.
        raise ModelDeferred

    @staticmethod
    def _uncertain(db, s):
        """A missing receipt cannot be interpreted as a free request."""
        row = db.execute(
            "DELETE FROM reservations WHERE run=? RETURNING estimate", (s["id"],)
        ).fetchone()
        if not row:
            return {}
        usage = {"calls": 1, "input": 0, "output": 0, "estimated": row[0]}
        for k, value in usage.items():
            s["usage"][k] += value
        return {"usage": usage, "unconfirmed": True}

    def command(self, job, action, version, challenge=None):
        with self.connection(write=True) as db:
            row = self._row(db, job)
            s = row_state(row)
            now = self.clock()
            status = s["status"]
            if action not in ("pause", "cancel") and version != s["version"]:
                raise Conflict("进度已变化，请刷新后再试")
            keep = False
            audit = {}
            if action in ("step", "run") and status in ("paused", "failed"):
                s["status"] = "once" if action == "step" else "running"
                if status == "failed":
                    s["due"] = 0
                if s["pending"]:
                    s["pending"]["resume"] = s["status"]
                s["error"] = ""
                msg = "执行一步" if action == "step" else "后台继续执行"
            elif action == "pause" and status in ("running", "once"):
                keep = bool(row["lease"] and row["lease_until"] > now)
                s["status"] = "pausing" if keep else "paused"
                msg = "当前操作结束后暂停" if keep else "已暂停"
            elif action == "cancel" and status not in ("done", "cancelled"):
                s.update(status="cancelled", pending=None)
                msg = "任务已取消"
            elif action in ("approve", "deny", "renew") and status == "waiting":
                p = s["pending"]
                if challenge != p["challenge"]:
                    raise Conflict("此审批凭证与当前请求不匹配")
                audit = {"binding": p["binding"], "granted": False}
                if action == "deny":
                    s["queries"].append(
                        {"tool": "search", "query": p["args"]["query"], "ids": [], "denied": True}
                    )
                    observe(s, "search", "用户拒绝了本次联网检索，不要重复请求")
                    s["status"] = "paused"
                    msg = "已拒绝，本次未联网"
                elif action == "renew" or now >= p["expires"]:
                    # A browser clock may be fast. Refresh never means consent, even
                    # while the old challenge is still valid on the server.
                    request_permission(s, now)
                    msg = (
                        "已刷新审批，请重新核对"
                        if action == "renew"
                        else "原审批已过期，请重新核对"
                    )
                else:
                    p["approved"] = True
                    audit["granted"] = True
                    s["status"] = p["resume"]
                    msg = "已授权本次检索"
            else:
                raise Conflict("当前状态不支持此操作")
            if row["lease"] and not keep:
                audit.update(self._uncertain(db, s))
            self._write(
                db,
                s,
                event("control", msg, command=action, **audit),
                keep_lease=keep,
                keep_attempts=keep or action == "pause" or status == "paused",
            )

    def claim(self):
        """The transaction ends BEFORE any model/tool work starts."""
        with self.connection(write=True) as db:
            now = self.clock()
            row = db.execute(
                """SELECT * FROM runs WHERE status IN ('running','once','pausing')
              AND due<=? AND lease_until<=? ORDER BY updated,id LIMIT 1""",
                (now, now),
            ).fetchone()
            if not row:
                return None
            s = row_state(row)
            if row["lease"]:
                info = event("expired", "上一工作进程失联，已回收租约", **self._uncertain(db, s))
                self._write(db, s, info, keep_attempts=True)
                s["version"] += 1
            if s["status"] == "pausing":
                s["status"] = "paused"
                # Losing a worker while pausing consumes an attempt on this same action.
                self._write(
                    db,
                    s,
                    event("control", "工作租约已过期，任务已暂停", command="pause"),
                    keep_attempts=True,
                )
                return None
            if row["attempts"] >= ATTEMPTS:
                s.update(status="failed", error="工作进程多次失联，已暂停自动重试")
                if s["pending"] and network_call(s, s["pending"]):
                    s["pending"]["approved"] = False
                self._write(db, s, event("failure", s["error"]))
                return None
            p = s["pending"]
            if p and network_call(s, p) and p.get("approved") and p["expires"] > now:
                # Admission precedes the lease. Waiting for a provider slot must not reset
                # the attempt counter or consume one of the three actual calls.
                provider = s["source"]
                ready = db.execute(
                    "SELECT ready FROM limits WHERE provider=?", (provider,)
                ).fetchone()
                if ready and ready[0] > now:
                    s["due"] = ready[0]
                    self._write(
                        db,
                        s,
                        event("throttle", "等待数据源允许下一次请求", tool="search"),
                        keep_attempts=True,
                    )
                    return None
            token = secrets.token_hex(16)
            db.execute(
                "UPDATE runs SET lease=?,lease_until=?,attempts=attempts+1 WHERE id=?",
                (token, now + self.lease_seconds, s["id"]),
            )
            return s, token, row["attempts"] + 1

    def reserve_search(self, job, token):
        """Recheck the provider in the last transaction before dispatch."""
        with self.connection(write=True) as db:
            row = self._leased_row(db, job, token)
            if not row:
                return False
            s = row_state(row)
            now = self.clock()
            # Invalid or expired permissions go straight to the runner's
            # approval challenge. They must not consume a slot or wait.
            if not s["pending"].get("approved") or now >= s["pending"]["expires"]:
                return True
            provider = s["source"]
            limit = db.execute("SELECT ready FROM limits WHERE provider=?", (provider,)).fetchone()
            if not limit or limit[0] <= now:
                if provider == "arxiv" and s["pending"]["expires"] > now:
                    db.execute("INSERT OR REPLACE INTO limits VALUES(?,?)", (provider, now + 3.2))
                return True
            if s["status"] == "pausing":
                s["status"] = "paused"
            s["due"] = limit[0]
            db.execute("UPDATE runs SET attempts=attempts-1 WHERE id=?", (job,))
            self._write(
                db,
                s,
                event("throttle", "等待数据源允许下一次请求", tool="search"),
                keep_attempts=True,
            )
        raise DispatchDeferred

    def commit(self, s, token, info, *, retry=False):
        with self.connection(write=True) as db:
            # A late response can only extend the provider deadline. It must
            # never revive a removed run or commit any stale job-local state.
            pending = s["pending"]
            search = pending and network_call(s, pending)
            if info.get("not_before") and (search or info.get("phase") == "decide"):
                provider = s["source"] if search else "model:" + s["model_id"]
                db.execute(
                    """INSERT INTO limits VALUES(?,?) ON CONFLICT(provider)
                             DO UPDATE SET ready=MAX(ready,excluded.ready)""",
                    (provider, info["not_before"]),
                )
            row = self._leased_row(db, s["id"], token)
            if not row:
                return False
            if s["version"] != row["version"] and row["status"] != "pausing":
                return False
            if info["kind"] == "tool" and info["tool"] == "recall" and not self._still_saved(db, s):
                # Revocation can race a slow ranker. Discard the whole result and resolve
                # the same local read again. The pending decision is still durable.
                original = row_state(row)
                if original["status"] == "pausing":
                    original["status"] = "paused"
                self._write(
                    db,
                    original,
                    event(
                        "retry",
                        "收藏已过期或被移除，丢弃本次召回结果",
                        tool="recall",
                        phase="act",
                        revoked=True,
                        ms=info["ms"],
                    ),
                    keep_attempts=True,
                )
                return True
            db.execute("DELETE FROM reservations WHERE run=? AND lease=?", (s["id"], token))
            if row["status"] == "pausing":
                s["version"] = row["version"]
                if s["status"] in ("running", "once"):
                    s["status"] = "paused"
                if s["status"] == "waiting":
                    s["pending"]["resume"] = "once"
            if search and s["status"] == "failed":
                pending["approved"] = False
            self._write(db, s, info, keep_attempts=retry)
            return True

    def remove(self, job, version):
        """Forget one terminal snapshot and its bookmarks. Never replay its creation key."""
        with self.connection(write=True) as db:
            row = self._row(db, job)
            if row["version"] != version:
                raise Conflict("研究记录已变化，请刷新并再次确认")
            if row["status"] not in ("done", "cancelled"):
                raise Conflict("请先完成或终止任务")
            if row["request_key"]:
                db.execute(
                    "INSERT INTO retired_requests VALUES(?)", (fingerprint(row["request_key"]),)
                )
            count = db.execute(
                "DELETE FROM memories WHERE json_extract(doc, '$.from_job')=?", (job,)
            ).rowcount
            db.execute("DELETE FROM reservations WHERE run=?", (job,))
            db.execute("DELETE FROM trace WHERE run=?", (job,))
            db.execute("DELETE FROM runs WHERE id=?", (job,))
            return count

    def review(self, job, version, index, verdict):
        """Human judgements are separate from the immutable generated answer."""
        with self.connection(write=True) as db:
            s = row_state(self._row(db, job))
            if s["status"] != "done" or s["version"] != version:
                raise Conflict("请重新载入已完成的报告")
            if not 0 <= index < len(s["claims"]):
                raise KeyError(index)
            key = str(index)
            reviews = s.setdefault("reviews", {})
            if verdict == "clear":
                reviews.pop(key, None)
            elif verdict in {"supported", "partial", "unsupported"}:
                reviews[key] = verdict
            else:
                raise ValueError("unknown review")
            self._write(
                db,
                s,
                event(
                    "review",
                    "人工核对第 " + str(index + 1) + " 条结论",
                    index=index,
                    verdict=verdict,
                ),
            )

    def remember(self, job, ref):
        with self.connection(write=True) as db:
            state = row_state(self._row(db, job))
            doc = next((d for d in state["evidence"] if d["id"] == ref), None)
            if not doc:
                raise KeyError(ref)
            note = {k: doc[k] for k in ("title", "text", "url")}
            note["from_job"] = job
            note["memory_id"] = memory_id(doc)
            note["offset"] = doc.get("offset", 0) + doc["start"]
            db.execute(
                """INSERT INTO memories(ref,doc,saved) VALUES(?,?,?)
                      ON CONFLICT(ref) DO UPDATE SET saved=excluded.saved,doc=excluded.doc""",
                (note["memory_id"], compact(note), self.clock()),
            )

    def resolve_memories(self, s):
        """Intersect task-time consent with the current unexpired bookmarks."""
        if not s["memory"]:
            return []
        result = []
        with self.connection() as db:
            db.execute("BEGIN")
            cutoff = self.clock() - MEMORY_TTL
            for entry in s["memories"]:
                # Legacy tasks may contain a full note. Never fall back to its old text.
                ref = entry.get("ref", entry.get("memory_id"))
                row = db.execute(
                    "SELECT id,doc,saved FROM memories WHERE ref=? AND saved>?", (ref, cutoff)
                ).fetchone()
                if not row or (
                    "id" in entry and (entry["id"], entry["saved"]) != (row["id"], row["saved"])
                ):
                    continue
                note = json.loads(row["doc"])
                note["bookmark"] = {
                    "id": row["id"],
                    "from_job": note["from_job"],
                    "saved": row["saved"],
                    "ref": ref,
                }
                result.append(note)
        return result

    def _still_saved(self, db, state):
        cutoff = self.clock() - MEMORY_TTL
        selected = set(state["queries"][-1]["ids"])
        for doc in state["candidates"]:
            if doc["id"] not in selected:
                continue
            mark = doc["bookmark"]
            if (
                mark["ref"] != memory_id(doc)
                or not db.execute(
                    """SELECT 1 FROM memories WHERE id=? AND ref=? AND saved=? AND saved>?""",
                    (mark["id"], mark["ref"], mark["saved"], cutoff),
                ).fetchone()
            ):
                return False
        return True

    def memories(self, db=None):
        if db is None:
            with self.connection() as connection:
                return self.memories(connection)
        return [
            {"id": m["id"], "saved": m["saved"], "doc": json.loads(m["doc"])}
            for m in db.execute(
                "SELECT * FROM memories WHERE saved>? ORDER BY saved DESC,id DESC LIMIT 40",
                (self.clock() - MEMORY_TTL,),
            )
        ]

    def forget(self, idx):
        with self.connection(write=True) as db:
            db.execute("DELETE FROM memories WHERE id=?", (idx,))
