"""Synthetic offline image-transfer regressions (no credentials or network)."""
import base64
from copy import deepcopy
from datetime import timedelta
from io import BytesIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from question_images import (BUCKET, upload_question_image, upload_verified_bridge_image,
                             RETENTION_DAYS)
from weekly_planning import InMemoryPlanRepository, validate_plan, SupabasePlanRepository
from weekly_planning_bulk import preview_targets
from weekly_planning_bridge import (parse_package, prepare_transfer, save_sql, save_store,
                                    materialize_images, retire_past_images, verify_transfer)
from weekly_planning_images import PENDING, pending_entries, MAX_IMAGE_BYTES
from weekly_planning_bridge_tests import CID, WEEK, TODAY, Store, q, package, snapshot


def png(seed=0):
    image = Image.new("RGB", (500, 260), "white")
    draw = ImageDraw.Draw(image)
    for i in range(4):
        y = 30 + i * 60
        draw.text((10, y-10), chr(65+i), fill="black")
        draw.line((50, y, 470, y), fill="black", width=3)
        x = 120 + (seed % 4) * 60
        draw.ellipse((x-7, y-7, x+7, y+7), fill="navy" if i % 2 == 0 else "white", outline="navy", width=3)
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def raw_package(*, seed=0, block=2, day=2, slot=2, image=None, schema=2):
    question = q(42)
    question["image"] = {"data_base64": base64.b64encode(png(seed)).decode(), "alt": "Four synthetic diagrams"} if image is None else image
    return {"schema": schema, "track": "advanced" if block==2 else "on-level", "blocks": [block],
            "week_start": str(WEEK), "updates": [{"date": str(WEEK+timedelta(days=day)), "questions": {str(slot):question}}]}


def img_package(**kwargs):
    return parse_package(json.dumps(raw_package(**kwargs)))


class FakeBucket:
    def __init__(self):
        self.objects = {}
        self.uploads = self.downloads = 0
        self.fail_upload = self.fail_download = self.fail_signed = self.corrupt = False
        self.after_upload = None
    def upload(self, path, data, file_options):
        self.uploads += 1
        assert file_options == {"content-type":"image/webp","upsert":"false"}
        if self.fail_upload or path in self.objects:
            raise RuntimeError("synthetic upload or duplicate error")
        self.objects[path] = bytes(data)
        if self.after_upload:
            self.after_upload()
    def download(self, path):
        self.downloads += 1
        if self.fail_download: raise RuntimeError("synthetic read error")
        return b"bad" if self.corrupt else self.objects[path]
    def create_signed_url(self, path, seconds):
        if self.fail_signed or path not in self.objects:
            raise RuntimeError("synthetic sign error")
        return {"signedURL": "https://example.invalid/image.webp"}
    def remove(self, paths):
        for path in paths: self.objects.pop(path,None)


class FakeQuery:
    def __init__(self, client):
        self.client = client
        self.path = None
        self.row = None
    def select(self, fields):
        assert fields == "storage_path,question_date,expires_on"
        return self
    def eq(self, field, path):
        assert field == "storage_path"
        self.path = path
        return self
    def limit(self, limit):
        assert limit == 2
        return self
    def insert(self, row):
        self.row = deepcopy(row)
        return self
    def execute(self):
        if self.row:
            if self.client.fail_metadata:
                raise RuntimeError("synthetic metadata error")
            path = self.row["storage_path"]
            if path in self.client.rows:
                raise RuntimeError("duplicate")
            self.client.rows[path] = self.row
            return SimpleNamespace(data=[self.row])
        return SimpleNamespace(data=[deepcopy(self.client.rows[self.path])] if self.path in self.client.rows else [])


class FakeClient:
    def __init__(self):
        self.bucket = FakeBucket()
        self.rows = {}
        self.fail_metadata = False
        self.storage = SimpleNamespace(from_=self.from_bucket)
    def from_bucket(self, name):
        assert name == BUCKET
        return self.bucket
    def table(self, name):
        # No queries of student records are allowed by this test double.
        assert name == "question_images"
        return FakeQuery(self)


class ImageStore(Store):
    def __init__(self):
        super().__init__()
        self.client = FakeClient()


class ImageBridge(unittest.TestCase):
    def staged(self, p=None):
        p = p or img_package()
        block = p["blocks"][0]
        store = ImageStore()
        repo = InMemoryPlanRepository(store)
        preview = prepare_transfer(p, [snapshot(block)], today=TODAY)
        record = repo.save(preview["items"][0]["plan"], 0)
        return store, repo, record, preview

    def test_validated_staging_and_verification(self):
        p = img_package()
        store, repo, record, pr = self.staged(p)
        plan = record["plan"]
        [(i,j,path,data)] = pending_entries(plan)
        self.assertEqual((i,j),(2,1))
        self.assertEqual(plan["days"][i]["questions"][j]["image_path"], path)
        self.assertEqual(plan["days"][i]["questions"][j]["image_alt"], "Four synthetic diagrams")
        self.assertEqual(len(store.client.bucket.objects),0)
        self.assertEqual(verify_transfer(pr,[snapshot(2,record)]),[{"block":2,"status":"saved","revision":1,"pending_images":1}])
        self.assertIn("tdfc_save_week_plan",save_sql(pr,package=p,snapshots=[snapshot(2)],today=TODAY)[0]["sql"])
        self.assertFalse(prepare_transfer(p,[snapshot(2,record)],today=TODAY)["items"][0]["changes"])
        self.assertFalse(repo.publications)
        self.assertNotIn("data_base64", json.dumps(plan["days"]))

    def test_two_diagrams_same_week_and_targeted_replacement(self):
        raw=raw_package()
        raw["updates"].append(raw_package(day=4,slot=2,seed=1)["updates"][0])
        p=parse_package(json.dumps(raw))
        _,_,record,pr=self.staged(p)
        self.assertEqual(len(pending_entries(record["plan"])),2)
        old=deepcopy(record["plan"])
        new=img_package(day=2,slot=2,seed=3)
        changed=prepare_transfer(new,[snapshot(2,record)],today=TODAY)
        item=changed["items"][0]
        self.assertEqual(item["conflicts"],[str(WEEK+timedelta(days=2))+" Q2"])
        self.assertEqual(item["plan"]["days"][4],old["days"][4])
        self.assertEqual(len(pending_entries(item["plan"])),2)
        with self.assertRaises(ValueError):save_sql(changed,package=new,snapshots=[snapshot(2,record)],today=TODAY)
        self.assertTrue(save_sql(changed,changed["digest"],package=new,snapshots=[snapshot(2,record)],today=TODAY))

    def test_text_target_preserves_other_pending_and_explicitly_replaces_image(self):
        _,_,record,_=self.staged()
        other=package("advanced",updates=[{"date":str(WEEK),"questions":{"1":q(8)}}])
        new=prepare_transfer(other,[snapshot(2,record)],today=TODAY)["items"][0]["plan"]
        self.assertEqual(new[PENDING],record["plan"][PENDING])
        self.assertEqual(new["days"][2],record["plan"]["days"][2])
        replace=package("advanced",updates=[{"date":str(WEEK+timedelta(days=2)),"questions":{"2":q(42)}}])
        item=prepare_transfer(replace,[snapshot(2,record)],today=TODAY)["items"][0]
        self.assertTrue(item["conflicts"])
        self.assertNotIn(PENDING,item["plan"])
        self.assertEqual(item["plan"]["days"][2]["questions"][1]["image_path"],"")

    def test_reject_paths_malformed_checksums_and_formats(self):
        for raw in (raw_package(schema=1), raw_package(image={"data_base64":"***","alt":"bad"}),
                    raw_package(image={"data_base64":base64.b64encode(b"<svg/>").decode(),"alt":"bad"}),
                    raw_package(image={"data_base64":base64.b64encode(png()).decode(),"alt":"","url":"http://invalid"})):
            with self.subTest(raw=raw["schema"]),self.assertRaises(ValueError):parse_package(json.dumps(raw))
        for field in ("image_path","bank_image_path","pending_question_images"):
            raw=raw_package()
            raw["updates"][0]["questions"]["2"][field]="untrusted"
            with self.assertRaises(ValueError):parse_package(json.dumps(raw))
        _,_,record,_=self.staged()
        for mode in ("hash","path","orphan","size"):
            plan=deepcopy(record["plan"])
            path=next(iter(plan[PENDING]))
            if mode=="hash":plan[PENDING][path]["sha256"]="0"*64
            elif mode=="path":
                plan[PENDING]["arbitrary"]=plan[PENDING].pop(path)
                plan["days"][2]["questions"][1]["image_path"]="arbitrary"
            elif mode=="orphan":plan["days"][2]["questions"][1]["image_path"]=""
            else:plan[PENDING][path]["data_base64"]="A"*(MAX_IMAGE_BYTES*2)
            with self.subTest(mode=mode),self.assertRaises(ValueError):pending_entries(plan)

    def test_materialization_no_publish_reuse_verified_bytes_and_expiry(self):
        p=img_package()
        store,repo,record,pr=self.staged(p)
        entries=pending_entries(record["plan"])
        i,j,path,data=entries[0]
        saved=materialize_images(store,repo,record,today=TODAY)
        self.assertEqual(saved["revision"],2)
        self.assertNotIn(PENDING,saved["plan"])
        self.assertEqual(saved["plan"]["days"],record["plan"]["days"])
        self.assertEqual(store.client.bucket.objects[path],data)
        self.assertEqual(store.client.rows[path]["expires_on"],str(WEEK+timedelta(days=i+RETENTION_DAYS)))
        self.assertEqual(verify_transfer(pr,[snapshot(2,saved)])[0]["images_processed_by_app"],True)
        self.assertFalse(prepare_transfer(p,[snapshot(2,saved)],today=TODAY)["items"][0]["changes"])
        # Repeat the storage operation: no overwrite, exact read-back.
        upload_verified_bridge_image(store,path,data,question_date=WEEK+timedelta(days=i),kind="igniter",slot=j+1)
        self.assertEqual(len(store.client.bucket.objects),1)
        self.assertEqual(len(store.client.rows),1)
        self.assertFalse(repo.publications)

    def test_failed_upload_readback_and_metadata_remain_pending(self):
        for attr,owner in (("fail_upload","bucket"),("fail_download","bucket"),("fail_signed","bucket"),("corrupt","bucket"),("fail_metadata","client")):
            with self.subTest(attr=attr):
                store,repo,record,_=self.staged()
                subject=store.client if owner=="client" else store.client.bucket
                setattr(subject,attr,True)
                with self.assertRaises(ValueError):materialize_images(store,repo,record,today=TODAY)
                self.assertEqual(repo.load(CID[2],WEEK),record)
                self.assertFalse(repo.publications)
                if attr=="fail_metadata":self.assertFalse(store.client.bucket.objects)
                setattr(subject,attr,False)
                saved=materialize_images(store,repo,record,today=TODAY)
                self.assertNotIn(PENDING,saved["plan"])
                self.assertEqual(len(store.client.bucket.objects),1)
                self.assertEqual(len(store.client.rows),1)

    def test_stale_concurrent_locked_and_past_block(self):
        store,repo,record,_=self.staged()
        other=deepcopy(record["plan"])
        other["days"][0]["questions"][0]["prompt"]="Synthetic teacher edit"
        repo.save(other,1)
        with self.assertRaises(ValueError):materialize_images(store,repo,record,today=TODAY)
        self.assertFalse(store.client.bucket.objects)
        store,repo,record,_=self.staged()
        def concurrent():
            p=deepcopy(record["plan"])
            p["days"][0]["questions"][0]["prompt"]="Concurrent synthetic edit"
            repo.save(p,1)
        store.client.bucket.after_upload=concurrent
        with self.assertRaises(ValueError):materialize_images(store,repo,record,today=TODAY)
        self.assertEqual(repo.load(CID[2],WEEK)["revision"],2)
        self.assertIn(PENDING,repo.load(CID[2],WEEK)["plan"])
        self.assertEqual(len(store.client.rows),1)
        store,repo,record,_=self.staged()
        with patch("weekly_planning_bridge.load_published_week",return_value=[None,None,{"id":"changed"},None,None]):
            with self.assertRaises(ValueError):materialize_images(store,repo,record,today=TODAY)
        self.assertFalse(store.client.bucket.objects)
        with self.assertRaises(ValueError):materialize_images(store,repo,record,today=WEEK+timedelta(days=3))
        retired=retire_past_images(repo,record,today=WEEK+timedelta(days=3))
        self.assertNotIn(PENDING,retired["plan"])
        self.assertEqual(retired["plan"]["days"],record["plan"]["days"])


    def test_on_level_independent_blocks_and_holiday_protection(self):
        raw=raw_package(block=1)
        raw["blocks"]=[1,3]
        raw["updates"].insert(0,{"date":str(WEEK),"enabled":False})
        p=parse_package(json.dumps(raw))
        store=ImageStore()
        repo=InMemoryPlanRepository(store)
        preview=prepare_transfer(p,[snapshot(1),snapshot(3)],today=TODAY)
        for item in preview["items"]:
            repo.save(item["plan"],0)
            self.assertFalse(item["plan"]["days"][0]["enabled"])
        first=repo.load(CID[1],WEEK)
        second=repo.load(CID[3],WEEK)
        saved1=materialize_images(store,repo,first,today=TODAY)
        self.assertEqual(repo.load(CID[3],WEEK),second)
        saved3=materialize_images(store,repo,second,today=TODAY)
        self.assertFalse(saved1["plan"]["days"][0]["enabled"])
        self.assertFalse(saved3["plan"]["days"][0]["enabled"])
        self.assertEqual(len(store.client.rows),1)
        self.assertEqual(len(store.client.bucket.objects),1)
        self.assertIsNone(repo.load(CID[2],WEEK))
        self.assertIsNone(repo.load(CID[4],WEEK))
        self.assertFalse(repo.publications)

    def test_corrupt_existing_storage_never_overwritten(self):
        store,repo,record,_=self.staged()
        _,_,path,_=pending_entries(record["plan"])[0]
        store.client.bucket.objects[path]=b"wrong contents"
        with self.assertRaises(ValueError):materialize_images(store,repo,record,today=TODAY)
        self.assertEqual(store.client.bucket.objects[path],b"wrong contents")
        self.assertEqual(repo.load(CID[2],WEEK),record)

    def test_sql_payload_limit_and_unconfirmed_changed_record(self):
        p=img_package()
        _,_,record,preview=self.staged(p)
        with patch("weekly_planning_bridge.MAX_SQL_BYTES",100):
            with self.assertRaises(ValueError):save_sql(preview,package=p,snapshots=[snapshot(2)],today=TODAY)
        changed=deepcopy(record)
        changed["plan"]["days"][2]["questions"][1]["correct_answer"]="99"
        self.assertEqual(verify_transfer(preview,[snapshot(2,changed)])[0]["status"],"unconfirmed")
    def test_publish_guards_and_manual_upload(self):
        store,repo,record,_=self.staged()
        with self.assertRaises(ValueError):validate_plan(record["plan"])
        with self.assertRaises(ValueError):repo.publish(record["plan"],1,"synthetic-id")
        with self.assertRaises(ValueError):preview_targets(store,repo,record["plan"],[CID[2]])
        self.assertFalse(store.client.bucket.objects)
        # The old manual upload path still stores normalized, expiring images.
        img=upload_question_image(store,BytesIO(png()),question_date=WEEK,kind="igniter",slot=1)
        self.assertTrue(img.startswith(str(WEEK)+"/igniter/q1-"))
        self.assertEqual(len(store.client.bucket.objects),1)
        self.assertEqual(store.client.rows[img]["expires_on"],str(WEEK+timedelta(days=7)))

if __name__=="__main__":
    unittest.main(verbosity=2)
