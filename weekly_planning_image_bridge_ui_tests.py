"""Real Streamlit AppTest of the staged attachment workflow, fake Storage only."""
import json
import unittest
from streamlit.testing.v1 import AppTest
from weekly_planning_bridge_tests import CID, WEEK
from weekly_planning_images import PENDING
from weekly_planning_image_bridge_tests import raw_package

APP = """
import streamlit as st
from unittest.mock import patch
from weekly_planning_bridge_tests import CID, WEEK, TODAY, snapshot
from weekly_planning_image_bridge_tests import ImageStore, img_package
from weekly_planning_bridge import prepare_transfer
from weekly_planning import InMemoryPlanRepository
from teacher_weekly_planning_ui import render_weekly_planning
if 'fixture_store' not in st.session_state:
    store = ImageStore()
    repo = InMemoryPlanRepository(store)
    p = img_package()
    if st.session_state.get('prestage', True):
        preview = prepare_transfer(p,[snapshot(2)],today=TODAY)
        repo.save(preview['items'][0]['plan'],0)
    st.session_state.fixture_store = store
    st.session_state.fixture_repo = repo
    st.session_state.weekly_planner_selection = {'day': WEEK, 'class_id':CID[2]}
    store.client.bucket.fail_upload = st.session_state.get('fail_upload', False)
with patch('teacher_weekly_planning_ui.plan_repository', return_value=st.session_state.fixture_repo), patch('indiana_question_bank.all_questions', return_value=()):
    render_weekly_planning(st.session_state.fixture_store)
"""

class ImageUI(unittest.TestCase):
    def start(self, *, fail=False, prestage=True):
        at=AppTest.from_string(APP,default_timeout=30)
        at.session_state["teacher_authed"]=True
        at.session_state["teacher_slide_only"]=False
        at.session_state["fail_upload"]=fail
        at.session_state["prestage"]=prestage
        at.run()
        self.assertFalse(at.exception)
        return at

    def widget(self,at,kind,label):
        return next(x for x in getattr(at,kind) if x.label==label)

    def record(self,at):
        return at.session_state.fixture_repo.load(CID[2],WEEK)

    def test_external_draft_auto_upload_and_edit(self):
        at=self.start()
        repo=at.session_state.fixture_repo
        store=at.session_state.fixture_store
        record=self.record(at)
        self.assertEqual(record["revision"],2)
        self.assertNotIn(PENDING,record["plan"])
        self.assertEqual(len(store.client.bucket.objects),1)
        self.assertTrue(any("Imported diagrams saved and verified" in s.value for s in at.success))
        self.assertFalse(repo.publications)
        self.assertTrue(self.widget(at,"button","Preview current week"))
        self.assertTrue(any(x.label=="Remove image" for x in at.button))
        # Existing edit/remove capability still saves the original editable question.
        self.widget(at,"button","Remove image").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(self.record(at)["revision"],3)
        self.assertEqual(self.record(at)["plan"]["days"][2]["questions"][1]["image_path"],"")
        self.assertFalse(repo.publications)

    def test_failed_upload_blocks_edit_and_publish_then_retry(self):
        at=self.start(fail=True)
        repo=at.session_state.fixture_repo
        store=at.session_state.fixture_store
        self.assertEqual(self.record(at)["revision"],1)
        self.assertIn(PENDING,self.record(at)["plan"])
        self.assertTrue(any("Imported diagrams are not ready" in e.value for e in at.error))
        self.assertFalse(any(x.label.startswith("Publish") or x.label=="Preview current week" for x in at.button))
        attempts=store.client.bucket.uploads
        at.run()
        self.assertEqual(store.client.bucket.uploads,attempts)
        store.client.bucket.fail_upload=False
        self.widget(at,"button","Retry imported attachments").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(self.record(at)["revision"],2)
        self.assertNotIn(PENDING,self.record(at)["plan"])
        self.assertFalse(repo.publications)

    def test_manual_json_fallback_automatic_attachment(self):
        at=self.start(prestage=False)
        self.widget(at,"text_area","Planning package JSON").set_value(json.dumps(raw_package())).run()
        self.assertFalse(at.exception)
        self.widget(at,"button","Save to editable drafts").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(self.record(at)["revision"],2)
        self.assertNotIn(PENDING,self.record(at)["plan"])
        self.assertFalse(at.session_state.fixture_repo.publications)

if __name__=="__main__":
    unittest.main(verbosity=2)
