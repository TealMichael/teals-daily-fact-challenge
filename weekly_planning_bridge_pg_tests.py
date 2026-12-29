"""Execute generated direct-transfer SQL in temporary local PostgreSQL only.

Optional dev-only dependency: npm install --no-save @electric-sql/pglite@0.6.4.
Runs PostgreSQL in WebAssembly memory, without sockets or credentials.
"""
import json
import subprocess
import unittest
from pathlib import Path
from weekly_planning_bridge_tests import CID, WEEK, TODAY, q, package
from weekly_planning_bridge import snapshot_sql, prepare_transfer, save_sql

class Error(RuntimeError):
    pass

class Cursor:
    def __init__(self, rows): self.rows=rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows

class LocalPostgres:
    """PGlite is a real PostgreSQL WASM engine; transport is stdin/stdout."""
    def __init__(self):
        js = """
import { PGlite } from '@electric-sql/pglite';
import { createInterface } from 'node:readline';
const db = new PGlite();
for await (const line of createInterface({input: process.stdin})) {
    try {
        const {sql, params, script} = JSON.parse(line);
        const r = script ? (await db.exec(sql))[0] : await db.query(sql, params);
        console.log(JSON.stringify({rows:r?.rows ?? []}));
    } catch (e) { console.log(JSON.stringify({error:String(e)})); }
}
await db.close();
"""
        self.proc=subprocess.Popen(["node","--input-type=module","-e",js],
            cwd=Path(__file__).parent,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    def execute(self, sql, params=(), *, script=False):
        for i in range(len(params)):
            sql=sql.replace("%s",f"${i+1}",1)
        self.proc.stdin.write(json.dumps({"sql":sql,"params":params,"script":script},default=str)+"\n")
        self.proc.stdin.flush()
        line=self.proc.stdout.readline()
        if not line: raise Error("Local PostgreSQL process stopped")
        response=json.loads(line)
        if "error" in response: raise Error(response["error"])
        return Cursor(response["rows"])
    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)
        self.proc.stdout.close()

class PostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn=LocalPostgres()
        cls.conn.execute(Path(__file__).with_name("weekly_planning_bridge_pg_fixture.sql").read_text(),script=True)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def setUp(self):
        self.conn.execute("truncate warmup_answers, weekly_quiz_answers, warmup_sets, weekly_quiz_sets, students, weekly_planning_drafts, classes")
        for i in range(1,5):
            self.conn.execute("insert into classes(class_id,class_name) values(%s,%s)",(CID[i],f"Block {i}"))

    def snapshot(self,p):
        return self.conn.execute(snapshot_sql(p)).fetchall()

    def preview(self,p):
        rows=self.snapshot(p)
        return rows,prepare_transfer(p,rows,today=TODAY)

    def statements(self,p,rows,preview,approval=None):
        return save_sql(preview,approval,package=p,snapshots=rows,today=TODAY)

    def test_full_week_and_cas(self):
        p=package(); rows,x=self.preview(p); statements=self.statements(p,rows,x)
        for statement,item in zip(statements,x["items"]):
            saved=self.conn.execute(statement["sql"]).fetchone()["saved_draft"]
            self.assertEqual(saved["plan"],item["plan"])
            self.assertEqual(saved["revision"],1)
        self.assertEqual([r["block"] for r in self.snapshot(p)],[1,3])
        self.assertEqual(self.conn.execute("select count(*) as n from weekly_planning_drafts").fetchone()["n"],2)
        self.assertIsNone(self.conn.execute(statements[0]["sql"]).fetchone()["saved_draft"])
        # Prove the existing RPC itself rejects stale expected revisions too.
        with self.assertRaises(Error):
            self.conn.execute("select public.tdfc_save_week_plan(%s,%s,0,%s::jsonb)",(CID[1],WEEK,json.dumps(x["items"][0]["plan"])))
        for table in ["warmup_sets","weekly_quiz_sets","warmup_answers","weekly_quiz_answers"]:
            self.assertEqual(self.conn.execute("select count(*) as n from "+table).fetchone()["n"],0)

    def test_advanced_and_guard(self):
        p=package("advanced"); rows,x=self.preview(p); statement=self.statements(p,rows,x)[0]["sql"]
        # A new synthetic duplicate name invalidates the preflight.
        self.conn.execute("update classes set class_name='Block 2' where class_id=%s",(CID[4],))
        self.assertIsNone(self.conn.execute(statement).fetchone()["saved_draft"])
        self.conn.execute("update classes set class_name='Block 4' where class_id=%s",(CID[4],))
        self.assertEqual(self.conn.execute(statement).fetchone()["saved_draft"]["class_id"],CID[2])
        self.assertEqual(self.conn.execute("select count(*) as n from weekly_planning_drafts").fetchone()["n"],1)

    def test_concurrent_publication_guard_and_partial_retry(self):
        p=package(); rows,x=self.preview(p); statements=self.statements(p,rows,x)
        self.conn.execute(statements[0]["sql"])
        self.conn.execute("insert into warmup_sets values(%s,%s,%s,'{}','{}')",(CID[4],CID[3],WEEK))
        self.assertIsNone(self.conn.execute(statements[1]["sql"]).fetchone()["saved_draft"])
        self.assertEqual(self.conn.execute("select count(*) as n from weekly_planning_drafts").fetchone()["n"],1)

    def test_forged_snapshot_and_started_lock(self):
        p=package(blocks=[1]); rows,x=self.preview(p)
        self.conn.execute(self.statements(p,rows,x)[0]["sql"])
        target=package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"1":q(99)}}])
        rows=self.snapshot(target)
        # Pretend existing content is empty while retaining its real revision.
        rows[0]["record"]["plan"]["days"][0]["questions"][0]={"prompt":"","correct_answer":"","question_type":"Number","standard_code":""}
        forged=prepare_transfer(target,rows,today=TODAY)
        self.assertFalse(forged["items"][0]["conflicts"])
        self.assertIsNone(self.conn.execute(self.statements(target,rows,forged)[0]["sql"]).fetchone()["saved_draft"])

        # Different block: an existing synthetically published assignment starts
        # after a replacement preview; the runtime boolean guard must reject it.
        self.conn.execute("insert into warmup_sets values(%s,%s,%s,'{}','{}')",(CID[4],CID[3],WEEK))
        target=package(blocks=[3],updates=[{"date":str(WEEK),"questions":{"1":q(99)}}])
        rows,x=self.preview(target)
        statements=self.statements(target,rows,x,x["digest"])
        self.conn.execute("insert into students values(%s,false)",(CID[2],))
        self.conn.execute("insert into warmup_answers values(%s,%s)",(CID[4],CID[2]))
        self.assertIsNone(self.conn.execute(statements[0]["sql"]).fetchone()["saved_draft"])

    def test_explicit_replacement_and_partial_slot(self):
        p=package(blocks=[1]); rows,x=self.preview(p)
        old=self.conn.execute(self.statements(p,rows,x)[0]["sql"]).fetchone()["saved_draft"]
        target=package(blocks=[1],updates=[{"date":str(WEEK),"questions":{"2":q(42)}}])
        rows,x=self.preview(target)
        with self.assertRaises(ValueError): self.statements(target,rows,x)
        result=self.conn.execute(self.statements(target,rows,x,x["digest"])[0]["sql"]).fetchone()["saved_draft"]
        self.assertEqual(result["revision"],2)
        self.assertEqual(result["plan"]["days"][0]["questions"][0],old["plan"]["days"][0]["questions"][0])
        self.assertEqual(result["plan"]["days"][1:],old["plan"]["days"][1:])

    def test_image_package_staging_and_guard(self):
        from weekly_planning_image_bridge_tests import img_package
        from weekly_planning_images import PENDING, pending_entries
        from weekly_planning_bridge import verify_transfer
        p=img_package()
        rows,preview=self.preview(p)
        statement=self.statements(p,rows,preview)[0]["sql"]
        result=self.conn.execute(statement).fetchone()["saved_draft"]
        self.assertIn(PENDING,result["plan"])
        self.assertEqual(len(pending_entries(result["plan"])),1)
        self.assertEqual(verify_transfer(preview,self.snapshot(p))[0]["pending_images"],1)
        self.assertIsNone(self.conn.execute(statement).fetchone()["saved_draft"])
        self.assertEqual(self.conn.execute("select count(*) as n from weekly_planning_drafts").fetchone()["n"],1)
        for table in ["warmup_sets","weekly_quiz_sets","warmup_answers","weekly_quiz_answers"]:
            self.assertEqual(self.conn.execute("select count(*) as n from "+table).fetchone()["n"],0)

if __name__=="__main__":
    unittest.main(verbosity=2)
