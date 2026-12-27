"""Real Streamlit AppTest sessions, synthetic in-memory store only."""
import json
import unittest
from streamlit.testing.v1 import AppTest
from weekly_planning_bridge_tests import CID, WEEK, q

APP = """
import streamlit as st
from weekly_planning_bridge_tests import Store, WEEK
from teacher_weekly_planning_ui import render_weekly_planning
from unittest.mock import patch
if 'fixture_store' not in st.session_state:
    st.session_state.fixture_store = Store()
    st.session_state.weekly_planner_selection = {'day': WEEK}
with patch("indiana_question_bank.all_questions", return_value=()):
    render_weekly_planning(st.session_state.fixture_store)
"""

def payload(n=10, track="on-level"):
    return json.dumps({"schema":1,"week_start":str(WEEK),"track":track,
                       "updates":[{"date":str(WEEK),"questions":{"1":q(n)}}]})

class UI(unittest.TestCase):
    def start(self, auth=True, slide=False):
        at=AppTest.from_string(APP, default_timeout=30)
        at.session_state["teacher_authed"]=auth
        at.session_state["teacher_slide_only"]=slide
        at.run()
        self.assertFalse(at.exception)
        return at

    def widget(self, at, kind, label):
        return next(x for x in getattr(at,kind) if x.label==label)

    def repo(self,at):
        return at.session_state.fixture_store._weekly_plan_repository

    def test_authentication(self):
        for auth, slide in [(False,False),(False,True),(True,True)]:
            at=self.start(auth,slide)
            self.assertFalse(at.text_area)
            self.assertTrue(any("Sign in" in w.value for w in at.warning))

    def test_paste_replace_and_refresh(self):
        at=self.start()
        raw=self.widget(at,"text_area","Planning package JSON")
        raw.set_value("invalid JSON").run()
        self.assertTrue(any("Cannot preview" in e.value for e in at.error))
        self.widget(at,"text_area","Planning package JSON").set_value(payload()).run()
        self.assertFalse(at.exception)
        self.widget(at,"button","Save to editable drafts").click().run()
        self.assertFalse(at.exception)
        repo=self.repo(at)
        for block in [1,3]:
            self.assertEqual(repo.load(CID[block],WEEK)["plan"]["days"][0]["questions"][0]["prompt"],q(10)["prompt"])
        self.assertIsNone(repo.load(CID[2],WEEK))
        self.assertFalse(repo.publications)
        key=f"weekly_planner::{CID[1]}::{WEEK}"
        self.assertEqual(at.session_state[key]["revision"],1)
        self.widget(at,"text_area","Planning package JSON").set_value(payload(20)).run()
        self.assertTrue(self.widget(at,"button","Save to editable drafts").disabled)
        self.widget(at,"checkbox","Replace only the listed existing content").check().run()
        self.assertFalse(self.widget(at,"button","Save to editable drafts").disabled)
        self.widget(at,"button","Save to editable drafts").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(repo.load(CID[1],WEEK)["revision"],2)
        # Direct external edit while the page is already open.
        record=repo.load(CID[1],WEEK)
        record["plan"]["days"][0]["questions"][0]["prompt"]="Synthetic external revision"
        repo.save(record["plan"],2)
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state[key]["revision"],3)
        self.assertEqual(at.session_state[key]["plan"]["days"][0]["questions"][0]["prompt"],"Synthetic external revision")
        self.assertFalse(repo.publications)

    def test_manual_edit_and_concurrent_local_work(self):
        at=self.start()
        self.widget(at,"text_area","Planning package JSON").set_value(payload()).run()
        self.widget(at,"button","Save to editable drafts").click().run()
        repo=self.repo(at)
        def prompt():
            return next(w for w in at.text_area if "::q0_0::" in str(w.key) and w.key.endswith("::prompt"))
        prompt().set_value("Synthetic teacher edit").run()
        self.assertFalse(at.exception)
        self.assertEqual(repo.load(CID[1],WEEK)["plan"]["days"][0]["questions"][0]["prompt"],"Synthetic teacher edit")
        self.assertEqual(repo.load(CID[3],WEEK)["plan"]["days"][0]["questions"][0]["prompt"],q(10)["prompt"])
        current=repo.load(CID[1],WEEK)
        current["plan"]["days"][0]["questions"][0]["prompt"]="Synthetic external edit wins CAS"
        repo.save(current["plan"],current["revision"])
        prompt().set_value("Synthetic unsaved local edit").run()
        self.assertFalse(at.exception)
        key=f"weekly_planner::{CID[1]}::{WEEK}"
        self.assertTrue(at.session_state[key]["save_error"])
        self.assertEqual(at.session_state[key]["plan"]["days"][0]["questions"][0]["prompt"],"Synthetic unsaved local edit")
        self.assertEqual(repo.load(CID[1],WEEK)["plan"]["days"][0]["questions"][0]["prompt"],"Synthetic external edit wins CAS")
        self.assertTrue(any("Draft not saved" in error.value for error in at.error))
        self.assertFalse(repo.publications)

    def test_file_import(self):
        at=self.start()
        uploader=self.widget(at,"file_uploader","Or choose a JSON package")
        uploader.upload("synthetic.json",payload(30,"advanced").encode(),"application/json").run()
        self.assertFalse(at.exception)
        self.widget(at,"button","Save to editable drafts").click().run()
        self.assertFalse(at.exception)
        repo=self.repo(at)
        self.assertEqual(repo.load(CID[2],WEEK)["revision"],1)
        self.assertIsNone(repo.load(CID[1],WEEK))
        self.assertFalse(repo.publications)

if __name__=="__main__":
    unittest.main(verbosity=2)
