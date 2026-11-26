import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from ..models import VenusExecutionError


class JobRepositoryPort(Protocol):
    def admit(self, request: dict, digest: str, mode: str) -> tuple[dict, bool]: ...
    def get(self, job_id: str) -> dict: ...
    def claim(self, job_id: str) -> dict | None: ...
    def finish(self, job_id: str, outcome: str, diagnostic: str, returncode: int | None) -> None: ...
    def station(self) -> dict: ...
    def cancel(self, job_id: str) -> dict: ...
    def prevent_dispatch(self, request, digest, mode) -> dict: ...


class SQLiteJobRepository:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY, attempt_id TEXT UNIQUE NOT NULL,
                    request TEXT NOT NULL, digest TEXT NOT NULL, mode TEXT NOT NULL,
                    state TEXT NOT NULL, diagnostic TEXT NOT NULL,
                    returncode INTEGER, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS station (
                    id INTEGER PRIMARY KEY CHECK(id=1), job_id TEXT
                );
                INSERT OR IGNORE INTO station VALUES(1, NULL);
                CREATE TABLE IF NOT EXISTS physical_permission (
                    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS job_cancellations (
                    job_id TEXT PRIMARY KEY, previous_state TEXT NOT NULL,
                    previous_diagnostic TEXT NOT NULL,
                    cancelled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def physical_permission(self, default):
        with self.connection() as db:
            row = db.execute("SELECT enabled FROM physical_permission WHERE id=1").fetchone()
        return default if row is None else bool(row["enabled"])

    def set_physical_permission(self, enabled):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT job_id FROM station WHERE id=1").fetchone()[0]:
                raise VenusExecutionError("STATION_RESERVED")
            db.execute("INSERT OR REPLACE INTO physical_permission VALUES(1, ?)", (int(enabled),))

    def record(self, row) -> dict:
        return {**json.loads(row["request"]), "request_sha256": row["digest"],
                "mode": row["mode"], "state": row["state"],
                "diagnostic": row["diagnostic"], "process_returncode": row["returncode"]}

    def admit(self, request, digest, mode):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (request["job_id"],)).fetchone()
            if row:
                if row["digest"] != digest:
                    raise VenusExecutionError("JOB_ID_CONFLICT")
                return self.record(row), False
            if db.execute("SELECT 1 FROM jobs WHERE attempt_id=?", (request["attempt_id"],)).fetchone():
                raise VenusExecutionError("ATTEMPT_ID_CONFLICT")
            if db.execute("SELECT job_id FROM station WHERE id=1").fetchone()[0]:
                raise VenusExecutionError("STATION_RESERVED")
            db.execute("INSERT INTO jobs(job_id,attempt_id,request,digest,mode,state,diagnostic) VALUES(?,?,?,?,?,?,?)",
                       (request["job_id"], request["attempt_id"], json.dumps(request), digest, mode,
                        "accepted", "AWAITING_LOCAL_EXECUTOR"))
            db.execute("UPDATE station SET job_id=? WHERE id=1", (request["job_id"],))
            return self.record(db.execute("SELECT * FROM jobs WHERE job_id=?", (request["job_id"],)).fetchone()), True

    def prevent_dispatch(self, request, digest, mode):
        """Persist cancellation before admission so a delayed POST cannot run."""
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM jobs WHERE job_id=?', (request['job_id'],)).fetchone()
            if row is not None:
                if row['digest'] != digest or row['state'] != 'cancelled':
                    raise VenusExecutionError('JOB_ID_CONFLICT')
                return self.record(row)
            if db.execute('SELECT 1 FROM jobs WHERE attempt_id=?', (request['attempt_id'],)).fetchone():
                raise VenusExecutionError('ATTEMPT_ID_CONFLICT')
            db.execute('INSERT INTO jobs(job_id,attempt_id,request,digest,mode,state,diagnostic) VALUES(?,?,?,?,?,?,?)',
                (request['job_id'], request['attempt_id'], json.dumps(request), digest, mode, 'cancelled', 'CANCELLED_BEFORE_ADMISSION'))
            return self.record(db.execute('SELECT * FROM jobs WHERE job_id=?', (request['job_id'],)).fetchone())

    def get(self, job_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise VenusExecutionError("JOB_NOT_FOUND", 404)
            return self.record(row)

    def claim(self, job_id):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE job_id=? AND state='accepted'", (job_id,)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE jobs SET state='running', diagnostic='EXECUTOR_ENTERED' WHERE job_id=?", (row["job_id"],))
            return self.record(db.execute("SELECT * FROM jobs WHERE job_id=?", (row["job_id"],)).fetchone())

    def finish(self, job_id, outcome, diagnostic, returncode):
        if outcome not in ("completed", "rejected", "unknown"):
            raise ValueError("Invalid terminal outcome")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if row and row["state"] == "cancelled":
                return  # A late executor reply cannot undo cancellation or release a newer job.
            changed = db.execute("UPDATE jobs SET state=?,diagnostic=?,returncode=? WHERE job_id=? AND state='running'",
                                 (outcome, diagnostic, returncode, job_id)).rowcount
            if changed != 1:
                raise VenusExecutionError("JOB_TRANSITION_CONFLICT")
            if outcome in ("completed", "rejected"):
                db.execute("UPDATE station SET job_id=NULL WHERE id=1 AND job_id=?", (job_id,))

    def cancel(self, job_id):
        """Record cancellation and release its reservation after executor clearance."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise VenusExecutionError("JOB_NOT_FOUND", 404)
            if row["state"] not in ("completed", "rejected", "cancelled"):
                db.execute("INSERT INTO job_cancellations(job_id,previous_state,previous_diagnostic) VALUES(?,?,?)",
                           (job_id, row["state"], row["diagnostic"]))
                db.execute("UPDATE jobs SET state='cancelled',diagnostic='OPERATOR_CANCELLED' WHERE job_id=?", (job_id,))
                db.execute("UPDATE station SET job_id=NULL WHERE id=1 AND job_id=?", (job_id,))
            return self.record(db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone())

    def station(self):
        with self.connection() as db:
            job_id = db.execute("SELECT job_id FROM station WHERE id=1").fetchone()[0]
        job = self.get(job_id) if job_id else None
        return {"state": "isolated" if job and job["state"] == "unknown" else "busy" if job else "ready",
                "active_job_id": job_id}

