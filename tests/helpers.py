"""Shared test scaffolding: a throwaway private home, a controllable clock, fictional data."""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import scout  # noqa: E402
from scoutlib.core import ScoutError  # noqa: E402

DATA = json.loads((ROOT / "tests" / "fixtures" / "demo_data.json").read_text("utf-8"))
A, B, C, D = "demoA1b2c3", "demoB2c3d4", "demoC3d4e5", "demoD4e5f6"
T0 = "2026-03-02T10:00:00+08:00"


def data(key):
    return copy.deepcopy(DATA[key])


class Sandbox:
    """One isolated Unicorn Scout home. Every call goes through the real CLI dispatcher."""

    def __init__(self, test, init=True):
        self.test = test
        self.home = Path(tempfile.mkdtemp(prefix="scout-test-"))
        test.addCleanup(shutil.rmtree, str(self.home), True)
        saved = os.environ.get("SCOUT_NOW")
        test.addCleanup(lambda: os.environ.pop("SCOUT_NOW", None) if saved is None
                        else os.environ.__setitem__("SCOUT_NOW", saved))
        self.clock(T0)
        self.agent_job = None
        if init:
            self.run("init")
            self.configure(DATA["config"])

    # ------------------------------------------------------------ plumbing
    def clock(self, iso):
        os.environ["SCOUT_NOW"] = iso

    def run(self, argv, payload=None):
        return scout.run(argv.split() if isinstance(argv, str) else list(argv), self.home, payload)

    def fail(self, argv, code, payload=None):
        with self.test.assertRaises(ScoutError) as cm:
            self.run(argv, payload)
        self.test.assertEqual(cm.exception.code, code, cm.exception.message)
        return cm.exception

    def configure(self, patch):
        path = self.home / "config.json"
        cfg = json.loads(path.read_text("utf-8"))

        def merge(dst, src):
            for k, v in src.items():
                if isinstance(v, dict) and isinstance(dst.get(k), dict):
                    merge(dst[k], v)
                else:
                    dst[k] = v
        merge(cfg, patch)
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")

    def job(self, job_id):
        return self.run(["match", "show", "--job", job_id])["job"]

    def follow_up(self, job_id):
        rows = self.run("followup status")["follow_ups"]
        return next((r for r in rows if r["job_id"] == job_id), None)

    # ------------------------------------------------------------ stages
    def facts(self, confirmed=True):
        r = self.run("library import", data("facts"))
        if confirmed:
            self.run("library confirm --all yes")
        return r

    def jobs(self):
        """Two result pages ingested and all JDs saved. Returns the id of the URL-less posting."""
        plan = self.run("discovery plan")
        run1 = plan["searches"][0]["run_id"]
        r1 = self.run("discovery ingest --run %d" % run1, data("cards_run1"))
        self.agent_job = [i for i in r1["new_ids"] if i.startswith("h_")][0]
        self.run("discovery record --run %d --count 4" % run1)
        run2 = self.run("discovery next")["searches"][0]["run_id"]
        self.run("discovery ingest --run %d" % run2, data("cards_run2"))
        self.run("discovery record --run %d --count 5" % run2)
        for jid in (A, B, C, D, self.agent_job):
            key = "AGENT_JOB" if jid == self.agent_job else jid
            self.run("discovery save-detail", {"id": jid, "jd_text": DATA["details"][key]})
        return self.agent_job

    def matched(self):
        """facts + jobs + prefilter + evidence-bound matches for A, B, C and the URL-less job."""
        self.facts()
        self.jobs()
        self.run("match prefilter")
        matches = data("agent_matches")
        matches[-1]["job_id"] = self.agent_job
        self.run("match save", matches)
        return self

    def greet(self, key="agent_greeting_1", approve=True):
        """Draft -> (approve) -> begin-send -> finish-send sent. Returns the message id."""
        mid = self.run("outreach draft", data(key))["message_id"]
        if approve:
            self.run("outreach approve --id %d" % mid)
        self.run("outreach begin-send --id %d" % mid)
        self.run("outreach finish-send --id %d --result sent" % mid)
        return mid

    def favorite(self, job_id):
        return self.run("feedback add --type job --id %s --action favorite" % job_id)


class ScoutTest(unittest.TestCase):
    maxDiff = None

    def sandbox(self, **kw):
        return Sandbox(self, **kw)
