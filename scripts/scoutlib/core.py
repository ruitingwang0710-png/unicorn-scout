"""core: paths, config, time, errors, SQLite schema, state machines.

Everything here is deterministic and stdlib-only. All timestamps are stored
as ISO-8601 strings in Asia/Shanghai (+08:00); China has no DST, so a fixed
offset is exact and needs no tzdata.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CST = dt.timezone(dt.timedelta(hours=8), "Asia/Shanghai")
SCHEMA_VERSION = 1


class ScoutError(Exception):
    """A refusal the caller can act on. `code` is stable; `message` is for humans."""

    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code, self.message, self.extra = code, message, extra


# ---------------------------------------------------------------- time
def parse_ts(value):
    d = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(
        str(value).strip().replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=CST)
    return d.astimezone(CST).replace(microsecond=0)


def now():
    """Current time in CST. SCOUT_NOW overrides it (tests, demo, replay)."""
    v = os.environ.get("SCOUT_NOW")
    return parse_ts(v) if v else dt.datetime.now(CST).replace(microsecond=0)


def ts(d=None):
    return (d or now()).astimezone(CST).isoformat(timespec="seconds")


# ---------------------------------------------------------------- json
def jd(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def jl(text, default=None):
    if text in (None, ""):
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def as_int(value, default=None):
    if value is None or value is True or value == "":      # `1 == True` in Python: test identity, not equality
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ScoutError("bad_argument", "expected an integer, got %r" % (value,))


def as_bool(value):
    return str(value).strip().lower() in ("1", "true", "yes", "y", "是")


# ---------------------------------------------------------------- paths / config
def home():
    h = os.environ.get("UNICORN_SCOUT_HOME")
    return Path(h).expanduser() if h else ROOT / "private"


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load_config(h):
    base = json.loads((ROOT / "templates" / "config.example.json").read_text("utf-8"))
    p = Path(h) / "config.json"
    if p.exists():
        try:
            _merge(base, json.loads(p.read_text("utf-8")))
        except ValueError as e:
            raise ScoutError("bad_config", "config.json is not valid JSON: %s" % e)
    return base


# ---------------------------------------------------------------- schema
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

-- Master Resume Library: the only source of facts about the user.
CREATE TABLE IF NOT EXISTS facts(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, org TEXT, role TEXT,
  start_date TEXT, end_date TEXT, status TEXT NOT NULL, parent_id TEXT,
  body TEXT NOT NULL, source TEXT NOT NULL,
  confirmed INTEGER NOT NULL DEFAULT 0, retired INTEGER NOT NULL DEFAULT 0,
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS fact_revisions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id TEXT, snapshot TEXT, replaced_at TEXT);

-- Job-function lexicon: title <-> function <-> duties/skills <-> related functions.
CREATE TABLE IF NOT EXISTS functions(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT, duties TEXT, skills TEXT,
  related TEXT, weight REAL NOT NULL DEFAULT 1.0, source TEXT);
CREATE TABLE IF NOT EXISTS titles(
  title_norm TEXT PRIMARY KEY, title TEXT NOT NULL, function_id TEXT NOT NULL,
  source TEXT, weight REAL NOT NULL DEFAULT 1.0, seen INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS search_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, keyword TEXT NOT NULL, city TEXT, function_id TEXT,
  source TEXT, parent_id INTEGER, status TEXT NOT NULL DEFAULT 'planned',
  result_count INTEGER, new_count INTEGER NOT NULL DEFAULT 0, note TEXT,
  created_at TEXT, finished_at TEXT);

CREATE TABLE IF NOT EXISTS companies(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_norm TEXT UNIQUE,
  industry TEXT, size TEXT, stage TEXT, research TEXT, score REAL, coverage REAL,
  rule TEXT, rule_reason TEXT, researched_at TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, url TEXT, title TEXT, company_id INTEGER, company TEXT,
  salary_raw TEXT, salary_min REAL, salary_max REAL, salary_unit TEXT, salary_months INTEGER,
  city TEXT, district TEXT, experience_req TEXT, degree_req TEXT, job_type TEXT, tags TEXT,
  recruiter_name TEXT, recruiter_title TEXT, recruiter_active TEXT,
  jd_text TEXT, jd_hash TEXT, jd_fetched_at TEXT, dup_key TEXT, dup_of TEXT,
  stage TEXT NOT NULL DEFAULT 'discovered',
  prefilter_status TEXT, hard_checks TEXT, missing_info TEXT,
  function_id TEXT, score REAL, tier TEXT, tier_reason TEXT, core_duties TEXT,
  app_status TEXT NOT NULL DEFAULT 'not_contacted', closed INTEGER NOT NULL DEFAULT 0,
  interest_level TEXT NOT NULL DEFAULT 'normal',
  first_contact_at TEXT, last_recruiter_reply_at TEXT, last_checked_at TEXT,
  follow_up_eligible_at TEXT, scheduled_follow_up_at TEXT, follow_up_message TEXT,
  follow_up_count INTEGER NOT NULL DEFAULT 0,
  follow_up_status TEXT NOT NULL DEFAULT 'none', cancellation_reason TEXT,
  follow_up_attempts INTEGER NOT NULL DEFAULT 0,
  follow_up_next_attempt_at TEXT, follow_up_claimed_at TEXT,
  first_seen_at TEXT, last_seen_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS jobs_stage ON jobs(stage);
CREATE INDEX IF NOT EXISTS jobs_dup ON jobs(dup_key);
CREATE TABLE IF NOT EXISTS job_sources(
  job_id TEXT NOT NULL, run_id INTEGER NOT NULL, PRIMARY KEY(job_id, run_id));

-- Append-only: the newest row per job is the current match.
CREATE TABLE IF NOT EXISTS matches(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, jd_hash TEXT,
  payload TEXT, score REAL, tier TEXT, created_at TEXT);

-- Every outgoing draft and every incoming recruiter reply.
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, direction TEXT NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, original_text TEXT, fact_ids TEXT, basis TEXT,
  status TEXT NOT NULL, category TEXT, mode TEXT, grant_id INTEGER,
  text_hash TEXT, note TEXT, created_at TEXT, approved_at TEXT, sent_at TEXT, received_at TEXT);
CREATE INDEX IF NOT EXISTS messages_job ON messages(job_id);

-- Authorized Mode: a grant is the user's own words plus a bounded scope.
CREATE TABLE IF NOT EXISTS grants(
  id INTEGER PRIMARY KEY AUTOINCREMENT, statement TEXT NOT NULL, scope TEXT NOT NULL,
  kinds TEXT NOT NULL, max_sends INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0,
  expires_at TEXT NOT NULL, revoked_at TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS resumes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, version INTEGER NOT NULL,
  lang TEXT, trigger TEXT, plan TEXT, docx_path TEXT, pdf_path TEXT, mapping_path TEXT,
  changes_path TEXT, status TEXT NOT NULL, review_note TEXT,
  created_at TEXT, reviewed_at TEXT, sent_at TEXT);

-- Preference learning lives here, never in `facts`.
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY AUTOINCREMENT, target_type TEXT, target_id TEXT, action TEXT,
  reason TEXT, note TEXT, payload TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS learned(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, entity TEXT, entity_id TEXT,
  field TEXT, old TEXT, new TEXT, actor TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS events_entity ON events(entity, entity_id);
"""

# ---------------------------------------------------------------- state machines
TRANSITIONS = {
    "jobs.app_status": {
        "not_contacted": {"drafted", "contacted", "withdrawn"},
        "drafted": {"approved", "contacted", "not_contacted", "withdrawn"},
        "approved": {"contacted", "drafted", "not_contacted", "withdrawn"},
        "contacted": {"replied", "resume_requested", "interviewing", "rejected", "withdrawn"},
        "replied": {"resume_requested", "resume_sent", "interviewing", "offer", "rejected", "withdrawn"},
        "resume_requested": {"resume_sent", "interviewing", "offer", "rejected", "withdrawn"},
        "resume_sent": {"interviewing", "offer", "rejected", "withdrawn"},
        "interviewing": {"offer", "rejected", "withdrawn"},
        "offer": {"rejected", "withdrawn"},
        "rejected": set(),
        "withdrawn": set(),
    },
    "jobs.follow_up_status": {
        "none": {"scheduled"},
        "scheduled": {"due", "cancelled"},
        "due": {"awaiting_review", "sending", "cancelled"},
        "awaiting_review": {"due", "sending", "cancelled"},
        "sending": {"sent", "retry_wait", "needs_verify", "failed"},
        "retry_wait": {"due", "failed", "cancelled"},
        "needs_verify": {"sent", "retry_wait", "failed", "cancelled"},
        "cancelled": {"scheduled"},
        "sent": set(),
        "failed": set(),
    },
    "messages.status": {
        "draft": {"approved", "sending", "rejected", "superseded"},
        "approved": {"sending", "rejected", "superseded"},
        "sending": {"sent", "failed", "needs_verify"},
        "needs_verify": {"sent", "failed"},
        "failed": {"approved", "draft", "rejected", "superseded"},
        "sent": set(), "rejected": set(), "superseded": set(), "received": set(),
    },
    "resumes.status": {
        "requested": {"pending_human_review", "cancelled"},
        "pending_human_review": {"approved", "rejected", "superseded"},
        "approved": {"sent", "superseded"},
        "rejected": set(), "superseded": set(), "sent": set(), "cancelled": set(),
    },
}

INTEREST_LEVELS = ("favorite", "high_priority", "normal", "not_interested")
TIERS = ("recommended", "potential", "pending", "excluded")
_MISSING = object()


def connect(h):
    h = Path(h)
    h.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(h / "scout.db"), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version',?)",
                 (str(SCHEMA_VERSION),))
    conn.commit()
    return conn


class Ctx:
    """One open workspace: private home directory, database handle, merged config."""

    def __init__(self, h=None):
        self.home = Path(h) if h else home()
        self.conn = connect(self.home)
        self.cfg = load_config(self.home)

    # -- sql helpers
    def q(self, sql, *args):
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql, *args):
        return self.conn.execute(sql, args).fetchone()

    def x(self, sql, *args):
        return self.conn.execute(sql, args)

    def close(self):
        self.conn.close()

    # -- lookups
    def job(self, job_id):
        row = self.one("SELECT * FROM jobs WHERE id=?", str(job_id or ""))
        if not row:
            raise ScoutError("not_found", "no job with id %r" % (job_id,))
        return row

    def meta(self, key, value=_MISSING):
        if value is _MISSING:
            row = self.one("SELECT value FROM meta WHERE key=?", key)
            return row["value"] if row else None
        self.x("INSERT INTO meta(key,value) VALUES(?,?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value)
        return value

    # -- audit trail + guarded transitions
    def event(self, entity, entity_id, field, old, new, actor="agent", note=None):
        self.x("INSERT INTO events(ts,entity,entity_id,field,old,new,actor,note) "
               "VALUES(?,?,?,?,?,?,?,?)", ts(), entity, str(entity_id), field,
               None if old is None else str(old), None if new is None else str(new), actor, note)

    def set_state(self, table, entity_id, field, new, actor="agent", note=None, strict=True):
        """Move `table.field` to `new` if the state machine allows it.

        Returns True when the state changed. With strict=False an illegal move is
        ignored (used for reply-driven nudges); with strict=True it raises.
        """
        row = self.one("SELECT %s AS v FROM %s WHERE id=?" % (field, table), entity_id)
        if not row:
            raise ScoutError("not_found", "no %s row with id %r" % (table, entity_id))
        old = row["v"]
        if old == new:
            return False
        if new not in TRANSITIONS["%s.%s" % (table, field)].get(old, set()):
            if strict:
                raise ScoutError("bad_transition", "%s.%s cannot go %s -> %s"
                                 % (table, field, old, new), current=old, requested=new)
            return False
        self.x("UPDATE %s SET %s=? WHERE id=?" % (table, field), new, entity_id)
        self.event(table, entity_id, field, old, new, actor, note)
        return True
