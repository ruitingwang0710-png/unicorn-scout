#!/usr/bin/env python3
"""Unicorn Scout CLI - one entry point for every deterministic step.

    python3 scripts/scout.py <group> <action> [--option value ...] [--file payload.json]

Output is always one JSON object: {"ok": true, ...} or {"ok": false, "error": code, ...}.
Payloads (job cards, JDs, match results, drafts, plans) are read from --file or
stdin as JSON / JSONL - never passed on the command line, so text copied from a
web page cannot be mistaken for options. Run `scout.py help` for the command list.
"""
from __future__ import annotations

import inspect
import json
import os
import shutil
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scoutlib import (company, discovery, feedback, followup, library, matching, outreach,  # noqa: E402
                      report, responses, resume, taxonomy)
from scoutlib import __version__  # noqa: E402
from scoutlib.core import ROOT, Ctx, ScoutError, home  # noqa: E402


def cmd_init(ctx, **_):
    """Create the private home (config, folders, database, seed lexicon). Safe to re-run."""
    for d in ("master-resume", "resumes", "portfolios", "outbox", "reports"):
        (ctx.home / d).mkdir(parents=True, exist_ok=True)
    cfg = ctx.home / "config.json"
    created = not cfg.exists()
    if created:
        shutil.copyfile(str(ROOT / "templates" / "config.example.json"), str(cfg))
    guard = ctx.home / ".gitignore"
    if not guard.exists():
        guard.write_text("# private data - never commit\n*\n!.gitignore\n", "utf-8")
    seeded = taxonomy.load_seed(ctx)
    return {"home": str(ctx.home), "config": str(cfg), "config_created": created, "functions_seeded": seeded,
            "next": ["edit config.json (cities, job types, hard conditions) with the user",
                     "import experience facts: library import --file facts.json",
                     "then: scout.py status"]}


COMMANDS = {
    ("init", None): cmd_init,
    ("status", None): report.cmd_status,
    ("halt", "set"): discovery.cmd_halt_set, ("halt", "clear"): discovery.cmd_halt_clear,
    ("library", "import"): library.cmd_import, ("library", "confirm"): library.cmd_confirm,
    ("library", "list"): library.cmd_list, ("library", "show"): library.cmd_show,
    ("library", "search"): library.cmd_search, ("library", "retire"): library.cmd_retire,
    ("library", "export"): library.cmd_export, ("library", "stats"): library.cmd_stats,
    ("taxonomy", "search"): taxonomy.cmd_search, ("taxonomy", "show"): taxonomy.cmd_show,
    ("taxonomy", "expand"): taxonomy.cmd_expand, ("taxonomy", "learn"): taxonomy.cmd_learn,
    ("taxonomy", "add"): taxonomy.cmd_add, ("taxonomy", "stats"): taxonomy.cmd_stats,
    ("discovery", "plan"): discovery.cmd_plan, ("discovery", "next"): discovery.cmd_next,
    ("discovery", "add"): discovery.cmd_add, ("discovery", "record"): discovery.cmd_record,
    ("discovery", "expand"): discovery.cmd_expand, ("discovery", "ingest"): discovery.cmd_ingest,
    ("discovery", "pending-detail"): discovery.cmd_pending_detail,
    ("discovery", "save-detail"): discovery.cmd_save_detail, ("discovery", "close"): discovery.cmd_close,
    ("match", "prefilter"): matching.cmd_prefilter, ("match", "packet"): matching.cmd_packet,
    ("match", "save"): matching.cmd_save, ("match", "list"): matching.cmd_list,
    ("match", "show"): matching.cmd_show, ("match", "interest"): matching.cmd_interest,
    ("company", "queue"): company.cmd_queue, ("company", "packet"): company.cmd_packet,
    ("company", "save"): company.cmd_save, ("company", "show"): company.cmd_show,
    ("company", "rule"): company.cmd_rule,
    ("outreach", "packet"): outreach.cmd_packet, ("outreach", "draft"): outreach.cmd_draft,
    ("outreach", "list"): outreach.cmd_list, ("outreach", "approve"): outreach.cmd_approve,
    ("outreach", "reject"): outreach.cmd_reject, ("outreach", "sendable"): outreach.cmd_sendable,
    ("outreach", "begin-send"): outreach.cmd_begin_send, ("outreach", "finish-send"): outreach.cmd_finish_send,
    ("outreach", "verify"): outreach.cmd_verify, ("outreach", "requeue"): outreach.cmd_requeue,
    ("outreach", "grant-add"): outreach.cmd_grant_add, ("outreach", "grant-list"): outreach.cmd_grant_list,
    ("outreach", "grant-revoke"): outreach.cmd_grant_revoke,
    ("followup", "tick"): followup.cmd_tick, ("followup", "schedule"): followup.cmd_schedule,
    ("followup", "due"): followup.cmd_due, ("followup", "packet"): followup.cmd_packet,
    ("followup", "draft"): followup.cmd_draft, ("followup", "claim"): followup.cmd_claim,
    ("followup", "complete"): followup.cmd_complete, ("followup", "cancel"): followup.cmd_cancel,
    ("followup", "status"): followup.cmd_status, ("followup", "install-schedule"): followup.cmd_install_schedule,
    ("response", "ingest"): responses.cmd_ingest, ("response", "classify"): responses.cmd_classify,
    ("response", "list"): responses.cmd_list, ("response", "checked"): responses.cmd_checked,
    ("response", "waiting"): responses.cmd_waiting,
    ("resume", "request"): resume.cmd_request, ("resume", "queue"): resume.cmd_queue,
    ("resume", "packet"): resume.cmd_packet, ("resume", "build"): resume.cmd_build,
    ("resume", "review"): resume.cmd_review, ("resume", "sent"): resume.cmd_sent,
    ("feedback", "add"): feedback.cmd_add, ("feedback", "summary"): feedback.cmd_summary,
    ("report", "jobs"): report.cmd_jobs, ("report", "history"): report.cmd_history,
}
GLOBAL_OPTS = ("file", "pretty", "home")


def _options(fn):
    return [p for p in inspect.signature(fn).parameters if p not in ("ctx", "payload", "_")]


def _help():
    lines = ["Unicorn Scout %s - commands (options in brackets; * = reads a JSON payload from --file or stdin)" % __version__, ""]
    for (group, action), fn in COMMANDS.items():
        name = group if action is None else "%s %s" % (group, action)
        star = "*" if "payload" in inspect.signature(fn).parameters else " "
        opts = " ".join("[--%s]" % o.replace("_", "-") for o in _options(fn))
        lines.append("  %-28s%s %s" % (name, star, (fn.__doc__ or "").strip().split("\n")[0]))
        if opts:
            lines.append("  %-28s  %s" % ("", opts))
    lines += ["", "Global: --file PATH (payload), --home DIR (private home; default $UNICORN_SCOUT_HOME or ./private), --pretty"]
    return "\n".join(lines)


def _parse(argv):
    words, opts, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--") and len(a) > 2:
            key = a[2:].replace("-", "_")
            if "=" in key:
                key, val = key.split("=", 1)
            elif i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 1
                val = argv[i]
            else:
                val = "yes"
            opts[key] = val
        else:
            words.append(a)
        i += 1
    return words, opts


def _payload(opts):
    if opts.get("file"):
        raw = Path(opts["file"]).expanduser().read_text("utf-8-sig")
    elif not sys.stdin.isatty():
        raw = sys.stdin.read()
    else:
        raw = ""
    raw = raw.strip()
    if not raw:
        raise ScoutError("bad_payload", "this command needs a JSON payload via --file PATH or stdin")
    try:
        return json.loads(raw)
    except ValueError:
        try:
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
        except ValueError as e:
            raise ScoutError("bad_payload", "payload is neither JSON nor JSONL: %s" % e)


def run(argv, home_dir=None, payload=None):
    """Execute one command and return its result dict (used by the CLI, tests and the demo)."""
    words, opts = _parse(argv)
    if not words or words[0] in ("help", "-h"):
        return {"ok": True, "help": _help()}
    key = (words[0], words[1] if len(words) > 1 else None)
    fn = COMMANDS.get(key) or COMMANDS.get((words[0], None) if len(words) == 1 else None)
    if not fn:
        raise ScoutError("unknown_command", "unknown command %r - run `scout.py help`" % " ".join(words[:2]))
    allowed = _options(fn)
    unknown = [k for k in opts if k not in allowed and k not in GLOBAL_OPTS]
    if unknown:
        raise ScoutError("bad_argument", "unknown option(s) %s for `%s`; allowed: %s" % (
            ", ".join("--" + u.replace("_", "-") for u in unknown), " ".join(words[:2]),
            ", ".join("--" + a.replace("_", "-") for a in allowed) or "none"))
    kwargs = {k: v for k, v in opts.items() if k in allowed}
    if "payload" in inspect.signature(fn).parameters:
        kwargs["payload"] = payload if payload is not None else _payload(opts)
    ctx = Ctx(home_dir or opts.get("home") or home())
    try:
        result = fn(ctx, **kwargs)
        ctx.conn.commit()
    except BaseException:
        ctx.conn.rollback()
        raise
    finally:
        ctx.close()
    return dict({"ok": True}, **(result or {}))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    pretty = "--pretty" in argv
    try:
        out, code = run(argv), 0
        if "help" in out:
            print(out["help"])
            return 0
    except ScoutError as e:
        out, code = dict({"ok": False, "error": e.code, "message": e.message}, **e.extra), 2
    except Exception as e:                                   # noqa: BLE001 - report, do not crash the agent loop
        if os.environ.get("SCOUT_DEBUG"):
            traceback.print_exc()
        out, code = {"ok": False, "error": "internal", "message": "%s: %s" % (type(e).__name__, e)}, 1
    print(json.dumps(out, ensure_ascii=False, indent=2 if pretty else None))
    return code


if __name__ == "__main__":
    sys.exit(main())
