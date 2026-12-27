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
        with self.assertRaises(ValueError): save_sql(x, package=p, snapshots=[snapshot(1,locked=[True]+[False]*4)], today=TODAY)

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
        sql=save_sql(self.preview(p,[snapshot(1)]), package=p, snapshots=[snapshot(1)], today=TODAY)[0]["sql"]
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
        p=package(blocks=[1]); snaps=[snapshot(1)]
        x=self.preview(p,snaps)
        x["items"][0]["plan"]["days"][0]["questions"][0]["prompt"]="Changed"
        with self.assertRaises(ValueError): save_sql(x, package=p, snapshots=snaps, today=TODAY)

    def test_digest_binds_outer_metadata_and_rehashed_preview(self):
        from weekly_planning_bridge import _digest
        p=package(blocks=[1]); snaps=[snapshot(1)]
        x=self.preview(p,snaps)
        x["week_start"]="2099-01-12"
        with self.assertRaises(ValueError): check_approval(x)
        x["digest"]=_digest({k:v for k,v in x.items() if k!="digest"})
        with self.assertRaises(ValueError): save_sql(x,package=p,snapshots=snaps,today=TODAY)
        x=self.preview(p,snaps)
        x["items"][0]["touched"]=[]
        x["digest"]=_digest({k:v for k,v in x.items() if k!="digest"})
        with self.assertRaises(ValueError): save_sql(x,package=p,snapshots=snaps,today=TODAY)

    def test_partial_manual_question_protected(self):
        p=package(blocks=[1])
        plan=plan_from_snapshots(CID[1],WEEK,[None]*5,[None]*5,today=TODAY)
        plan["days"][0]["questions"][0]["standard_code"]="5.CA.1"
        x=self.preview(p,[snapshot(1,{"revision":1,"plan":plan})])
        self.assertIn(f"{WEEK} Q1",x["items"][0]["conflicts"])

    def test_malformed_snapshot_rejected(self):
        p=package()
        bad=snapshot(3); bad["class_id"]=CID[1]
        with self.assertRaises(ValueError): self.preview(p,[snapshot(1),bad])
        bad=snapshot(3); bad["locked"]=[1]+[False]*4
        with self.assertRaises(ValueError): self.preview(p,[snapshot(1),bad])
        bad=snapshot(3,{"revision":True,"plan":{}})
        with self.assertRaises(ValueError): self.preview(p,[snapshot(1),bad])

    def test_second_block_concurrent_edit(self):
        store=Store(); repo=InMemoryPlanRepository(store); p=package()
        x=prepare_transfer(p,store_snapshots(store,repo,p))
        original=repo.save
        def concurrent(plan,revision):
            result=original(plan,revision)
            if plan["class_id"]==CID[1]:
                other=plan_from_snapshots(CID[3],WEEK,[None]*5,[None]*5,today=TODAY)
                other["days"][0]["questions"][0]["prompt"]="Manual edit"
                original(other,0)
            return result
        with patch.object(repo,"save",side_effect=concurrent):
            result=save_store(store,repo,p,x)
        self.assertEqual(result[0]["status"],"saved")
        self.assertTrue(result[1]["status"].startswith("blocked"))
        self.assertEqual(repo.load(CID[3],WEEK)["plan"]["days"][0]["questions"][0]["prompt"],"Manual edit")

    def test_lock_lookup_is_head_only_and_fails_closed(self):
        import httpx
        from postgrest import SyncPostgrestClient
        from weekly_planning_bridge import _assignment_locked
        requests=[]
        def respond(req):
            requests.append(req)
            return httpx.Response(200,headers={"content-range":"*/1"})
        client=SyncPostgrestClient("https://synthetic.invalid",http_client=httpx.Client(transport=httpx.MockTransport(respond)))
        store=SimpleNamespace(client=client)
        for i,key,table in [(0,"warmup_set_id","warmup_answers"),(4,"quiz_id","weekly_quiz_answers")]:
            self.assertTrue(_assignment_locked(store,{"id":CID[1]},i))
            req=requests[-1]
            self.assertEqual(req.method,"HEAD")
            self.assertEqual(req.url.path,"/"+table)
            self.assertIn("students!"+table+"_student_id_fkey!inner(is_test)",req.url.params["select"])
            self.assertEqual(req.url.params["students.is_test"],"eq.false")
            self.assertEqual(req.url.params[key],"eq."+CID[1])
        client=SyncPostgrestClient("https://synthetic.invalid",http_client=httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200))))
        with self.assertRaises(ValueError): _assignment_locked(SimpleNamespace(client=client),{"id":CID[1]},0)

    def test_native_grading_formats(self):
        from warmup import grade_question
        from weekly_quiz import grade_quiz_response
        from curriculum_question_types import pack_order_response
        cases=[
            ({"question_type":"Number","correct_answer":"3"}, "3.0", ""),
            ({"question_type":"Fraction","correct_answer":"3/4"}, "0.75", ""),
            ({"question_type":"Multiple choice","correct_answer":"12","options":["8","10","12","14"]}, "12", ""),
            ({"question_type":"Number + Label","correct_answer":"16","label_options":["feet","square feet"],"correct_label":"square feet"}, "16.0", "square feet"),
            ({"question_type":"Compare Values","correct_answer":"=","compare_left":"0.50","compare_right":"0.5"}, "=", ""),
            ({"question_type":"Order Tiles","correct_answer":"ignored","order_items":["0.45","0.405","0.5"],"order_direction":"Least to greatest"},pack_order_response(["0.405","0.45","0.5"]),""),
        ]
        for fields,answer,label in cases:
            question={**q(),**fields}
            p=package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"1":question}},
               {"date":str(WEEK+timedelta(days=4)),"questions":{"1":question}}])
            i=self.preview(p,[snapshot(1)])["items"][0]["plan"]["days"]
            self.assertTrue(grade_question(i[0]["questions"][0],answer,label),fields)
            self.assertTrue(grade_quiz_response(i[4]["questions"][0],answer,label)["correct"],fields)

    def test_cli_requires_original_files(self):
        import subprocess, sys, tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            raw={"schema":1,"week_start":str(WEEK),"track":"on-level","blocks":[1],
                 "updates":[{"date":str(WEEK),"questions":{"1":q()}}]}
            (root/"package.json").write_text(json.dumps(raw))
            (root/"snapshot.json").write_text(json.dumps([snapshot(1)]))
            cli=[sys.executable,str(Path(__file__).with_name("weekly_planning_bridge.py"))]
            preview=subprocess.check_output(cli+["preview",str(root/"package.json"),"--snapshot",str(root/"snapshot.json")],text=True)
            (root/"preview.json").write_text(preview)
            output=subprocess.check_output(cli+["save",str(root/"preview.json"),"--package",str(root/"package.json"),"--snapshot",str(root/"snapshot.json")],text=True)
            self.assertEqual(json.loads(output)[0]["block"],1)
            rejected=subprocess.run(cli+["save",str(root/"preview.json")],capture_output=True)
            self.assertNotEqual(rejected.returncode,0)

    def test_conflict_not_a_global_permission(self):
        base=self.preview(package(blocks=[1]),[snapshot(1)])["items"][0]
        rec={"revision":1,"plan":base["plan"]}
        a=self.preview(package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"2":q(50)}}]),[snapshot(1,rec)])
        b=self.preview(package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"2":q(51)}}]),[snapshot(1,rec)])
        with self.assertRaises(ValueError): check_approval(b,a["digest"])


if __name__=="__main__": unittest.main(verbosity=2)
