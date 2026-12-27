"""Synthetic offline regression tests; no network, credentials or student records."""
import json
import unittest
from copy import deepcopy
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from weekly_planning_bridge import (parse_package, prepare_transfer, check_approval,
                                    snapshot_sql, save_sql, save_store, store_snapshots)
from weekly_planning import plan_from_snapshots, validate_plan, InMemoryPlanRepository

WEEK = date(2099, 1, 5)
assert WEEK.weekday() == 0
TODAY = WEEK - timedelta(days=1)
CID = {i: f"00000000-0000-4000-8000-{i:012d}" for i in range(1,5)}


def q(n=1):
    return {"prompt": f"Synthetic: {n} + 1", "correct_answer": str(n+1),
            "question_type": "Number", "standard_code": "5.CA.1"}


def package(track="on-level", blocks=None, updates=None):
    d = {"schema": 1, "week_start": str(WEEK), "track": track,
         "updates": updates if updates is not None else [
             {"date": str(WEEK+timedelta(days=i)), "questions": {
                 str(j):q(i*5+j) for j in range(1,6 if i==4 else 3)}} for i in range(5)]}
    if blocks is not None:
        d["blocks"]=blocks
    return parse_package(json.dumps(d))


def snapshot(block, record=None, published=None, locked=None):
    return {"block": block, "class_id": CID[block], "record": record,
            "published": published or [None]*5, "prior": [None]*5, "locked": locked or [False]*5}


class Store:
    def __init__(self):
        self.classes = [SimpleNamespace(class_id=CID[i], class_name=f"Block {i}") for i in range(1,5)]
    def list_classes(self): return self.classes
    def get_warmup_set(self,*a): return None
    def get_weekly_quiz_set(self,*a): return None


class Tests(unittest.TestCase):
    def preview(self,p,s): return prepare_transfer(p,s,today=TODAY)

    def test_full_week_and_block_independence(self):
        p=package(); x=self.preview(p,[snapshot(1),snapshot(3)])
        self.assertEqual([len(i["changes"]) for i in x["items"]],[13,13])
        self.assertEqual([i["block"] for i in x["items"]],[1,3])
        for i in x["items"]: validate_plan(i["plan"])
        x["items"][0]["plan"]["days"][0]["questions"][0]["prompt"]="Edited"
        self.assertNotEqual(x["items"][0]["plan"]["days"][0],x["items"][1]["plan"]["days"][0])

    def test_advanced_only(self):
        self.assertEqual(package("advanced")["blocks"],[2])
        for wrong in ([1],[4],[1,3]):
            with self.assertRaises(ValueError): package("advanced",wrong)

    def test_replay_and_targeted_conflict(self):
        base=self.preview(package(blocks=[1]),[snapshot(1)])["items"][0]
        record={"revision":1,"plan":base["plan"]}
        same=self.preview(package(blocks=[1]),[snapshot(1,record)])
        self.assertFalse(same["items"][0]["changes"])
        update=package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"2":q(999)}}])
        x=self.preview(update,[snapshot(1,record)])
        i=x["items"][0]
        self.assertEqual(i["conflicts"],[f"{WEEK} Q2"])
        self.assertEqual(i["plan"]["days"][0]["questions"][0],record["plan"]["days"][0]["questions"][0])
        self.assertEqual(i["plan"]["days"][1:],record["plan"]["days"][1:])
        with self.assertRaises(ValueError): check_approval(x)
        check_approval(x,x["digest"])

    def test_past_and_started_rejected(self):
        p=package(blocks=[1])
        x=prepare_transfer(p,[snapshot(1)],today=WEEK+timedelta(days=1))
        self.assertTrue(x["items"][0]["blockers"])
        x=self.preview(p,[snapshot(1,locked=[True]+[False]*4)])
        with self.assertRaises(ValueError): save_sql(x)

    def test_stale_baseline(self):
        record={"revision":1,"plan":plan_from_snapshots(CID[1],WEEK,[None]*5,[None]*5,today=TODAY)}
        pub=[{"id":"synthetic","questions":[q(),q()]}]+[None]*4
        x=self.preview(package(blocks=[1]),[snapshot(1,record,pub)])
        self.assertTrue(x["items"][0]["blockers"])

    def test_disabled_day_and_partial_week(self):
        p=package(blocks=[1],updates=[{"date":str(WEEK),"enabled":False}])
        x=self.preview(p,[snapshot(1)])["items"][0]
        self.assertFalse(x["plan"]["days"][0]["enabled"])
        record={"revision":1,"plan":x["plan"]}
        p=package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"1":q()}}])
        self.assertTrue(self.preview(p,[snapshot(1,record)])["items"][0]["blockers"])

    def test_invalid_content_and_injection(self):
        bad=q(); bad["correct_answer"]="not a number"
        with self.assertRaises(ValueError): package(updates=[{"date":str(WEEK),"questions":{"1":bad}}])
        bad=q(); bad["student_id"]="not allowed"
        with self.assertRaises(ValueError): package(updates=[{"date":str(WEEK),"questions":{"1":bad}}])
        bad=q(); bad["prompt"]="Synthetic '); DROP TABLE students; --"
        p=package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"1":bad}}])
        sql=save_sql(self.preview(p,[snapshot(1)]))[0]["sql"]
        self.assertNotIn("DROP TABLE",sql)
        self.assertIn("tdfc_save_week_plan",sql)
        self.assertNotIn("tdfc_publish_week_plan",sql)
        self.assertNotIn("Block 4",snapshot_sql(p))

    def test_save_recheck_and_readback(self):
        store=Store(); repo=InMemoryPlanRepository(store)
        p=package()
        x=prepare_transfer(p,store_snapshots(store,repo,p))
        result=save_store(store,repo,p,x)
        self.assertEqual([r["status"] for r in result],["saved","saved"])
        self.assertIsNone(repo.load(CID[4],WEEK))
        fresh=prepare_transfer(p,store_snapshots(store,repo,p))
        self.assertFalse(any(i["changes"] for i in fresh["items"]))
        with self.assertRaises(ValueError): save_store(store,repo,p,x)

    def test_digest_tampering(self):
        x=self.preview(package(blocks=[1]),[snapshot(1)])
        x["items"][0]["plan"]["days"][0]["questions"][0]["prompt"]="Changed"
        with self.assertRaises(ValueError): save_sql(x)

    def test_conflict_not_a_global_permission(self):
        base=self.preview(package(blocks=[1]),[snapshot(1)])["items"][0]
        rec={"revision":1,"plan":base["plan"]}
        a=self.preview(package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"2":q(50)}}]),[snapshot(1,rec)])
        b=self.preview(package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"2":q(51)}}]),[snapshot(1,rec)])
        with self.assertRaises(ValueError): check_approval(b,a["digest"])


if __name__=="__main__": unittest.main(verbosity=2)
