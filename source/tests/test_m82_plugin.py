"""M8.2 public stdio, local CLI and optional component checks."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager
from test_m4_mcp import initialize, request
from test_m8_usage import command, lines
from test_m8_history import token, counts

ROOT = Path(__file__).resolve().parents[1]
COUNTING = (ROOT/"tokenizer/o200k_base.tiktoken").exists()


def call(n, name, **args):
    return request(n, "tools/call", name=name, arguments=args)


class PluginTests(unittest.TestCase):

    def test_marketplace_without_optional_encoder(self):
        market=self.base/"market"
        subprocess.run([sys.executable,"-B",str(ROOT/"plugins/build_marketplace.py"),str(market)],
                       capture_output=True,check=True)
        launch=market/"plugins/p2a-skill-dispatch/launch.py"
        frames=b"\n".join([initialize(),request(None,"notifications/initialized"),
                            call(1,"get_skill_content",skill_id=self.uid)])+b"\n"
        r=subprocess.run([sys.executable,"-B","-I","-S",str(launch),"--store",str(self.store),
                          "--shared","--plugin-db",str(self.db)],input=frames,capture_output=True,timeout=8)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn(b"secret-body-42",r.stdout)
        subset=self.report()
        self.assertIsNone(subset["encoding"])
        self.assertIsNone(subset["content_tokens"])
        self.assertEqual(subset["quality"]["uncounted_calls"],1)
        self.assertEqual(subset["quality"]["coverage"],"partial")
        self.assertGreater(subset["response_bytes"],0)


    def test_project_filter_and_repeated_attachment(self):
        project=self.base/"work"
        project.mkdir()
        with Manager(self.store) as m:
            m.add_project(project)
        with Catalog(self.store,writable=True) as c:
            c.admit(self.uid,"test",project=project)
        frames=[call(n,"get_skill_content",skill_id=self.uid,attachment="references/tip.md") for n in (1,2)]
        self.exchange(*frames,options=["--plugin-db",self.db,"--project",project])
        self.assertEqual(self.report()["calls"],0)
        scoped=self.report("--project",project)
        self.assertEqual(scoped["calls"],2)
        self.assertEqual(scoped["repeated_reads"],1)
        self.assertEqual(scoped["groups"][0]["operation"],"attachment")
        self.assertNotIn(str(project).encode(),self.db.read_bytes())

    @unittest.skipUnless(__import__("os").name=="nt","Windows panel")
    def test_panel_and_cli_agree(self):
        import tkinter as tk
        from p2a.monitor_panel import open_panel
        self.exchange(call(1,"list_skill_catalog"),options=["--plugin-db",self.db])
        root=tk.Tk()
        root.withdraw()
        callbacks=[]
        root.after=lambda delay, fn:callbacks.append(fn)
        try:
            _, _, label=open_panel(root,self.db,"alpha",plugin_store=self.store)
            self.assertIn("插件调用 1",label.get())
            self.exchange(call(2,"get_skill_content",skill_id=self.uid),options=["--plugin-db",self.db])
            callbacks.pop(0)()
            self.assertIn("插件调用 2",label.get())
            if COUNTING:
                self.assertIn(f"内容 {self.report()['content_tokens']:,}",label.get())
            self.assertIn("模型实际输入未知",label.get())
        finally:
            root.destroy()


    def test_all_zero_runtime_recovery_preserves_checkpoint(self):
        state=self.base/"state"
        home=self.base/"codex"
        uid="11111111-2222-4333-8444-555555555555"
        (home/"sessions").mkdir(parents=True)
        path=home/"sessions"/f"rollout-2026-12-11T10-00-00-{uid}.jsonl"
        path.write_text(lines([{"type":"session_meta","payload":{"source":"cli","id":uid}},
                               token(1,counts(5,2,1)),token(2,counts(16,5,2))]),encoding="utf-8")
        def manage(action,*args):
            return command("monitor",action,"--state-dir",state,*args)
        def observed():
            import time
            for _ in range(35):
                usage=manage("query","--stream","desk")
                if not usage.returncode:
                    return json.loads(usage.stdout)["interval"]["total_tokens"]
                time.sleep(.1)
            self.fail("No observations")
        try:
            self.assertEqual(manage("start","--codex-home",home,"--session","desk="+uid).returncode,0)
            self.assertEqual(observed(),12)
            self.assertEqual(manage("stop").returncode,0)
            runtime=state/"runtime.json"
            runtime.write_bytes(bytes(304))
            self.assertEqual(manage("start").returncode,0)
            self.assertEqual(observed(),12)
            self.assertEqual(manage("stop").returncode,0)
            self.assertEqual(next(state.glob("runtime-invalid-*.bin")).read_bytes(),bytes(304))
            runtime.write_bytes(b"unrelated")
            self.assertNotEqual(manage("start").returncode,0)
            self.assertEqual(runtime.read_bytes(),b"unrelated")
        finally:
            manage("stop")


    def test_bounded_queue_reports_rejections(self):
        from p2a.plugin_usage import Recorder, scope_key
        with Catalog(self.store) as catalog:
            sink = Recorder(self.db,scope_key(catalog))
        event = {"tool":"search_skills","status":"empty"}
        sink.submit(event, b" " * (4 * 1024 * 1024 + 1))
        for _ in range(600):
            sink.submit(event, b'{"result":{"content":[]}}\n')
        sink.queue.shutdown()
        sink.drain()
        r = self.report()
        self.assertEqual(r["calls"],512)
        self.assertEqual(r["quality"]["queue_rejections"],89)
        self.assertEqual(r["quality"]["coverage"],"partial")

    def test_shutdown_deadline_marks_uncertain_tail(self):
        from p2a import plugin_usage
        from unittest.mock import patch
        from threading import Event
        delay = Event()
        try:
            with Catalog(self.store) as catalog, patch.object(plugin_usage.Recorder, "drain", lambda self: delay.wait(5)):
                with plugin_usage.capture(self.db, catalog) as sink:
                    sink.submit({"tool":"search_skills"},b'{}\n')
                self.assertTrue(self.report()["quality"]["write_gap_observed"])
        finally:
            delay.set()

    def test_small_cold_start_burst(self):
        frames = [call(n,"list_skill_catalog") for n in range(1,301)]
        normal = self.exchange(*frames)
        actual = self.exchange(*frames, options=["--plugin-db", self.db])
        self.assertEqual(normal, actual)
        r = self.report()
        self.assertEqual(r["calls"]+r["quality"]["queue_rejections"]+r["quality"]["write_failures"],300)
        self.assertEqual(r["calls"],300)

    def test_busy_and_foreign_databases_preserve_dispatch(self):
        frames=[call(1,"list_skill_catalog"),call(2,"get_skill_content",skill_id=self.uid)]
        normal=self.exchange(*frames)
        with self.enterContext(__import__("contextlib").closing(sqlite3.connect(self.db))) as db:
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.exchange(*frames,options=["--plugin-db",self.db]),normal)
            db.rollback()
        foreign=self.store/"manager.sqlite3"
        before=foreign.read_bytes()
        self.assertEqual(self.exchange(*frames,options=["--plugin-db",foreign]),normal)
        self.assertEqual(before,foreign.read_bytes())
        self.assertEqual(self.report()["quality"]["coverage"],"partial")
        self.assertTrue(self.report()["quality"]["write_gap_observed"])
        self.assertFalse(any(self.store.glob("*.p2a-gap-*")))


    def test_explicit_mcp_visibility_and_revocation(self):
        self.exchange(call(1,"get_skill_content",skill_id=self.uid),options=["--plugin-db",self.db])
        opts=["--usage-db",self.db,"--usage-stream","alpha"]
        frame=call(5,"get_usage_summary",plugin=True)
        self.assertTrue(json.loads(self.exchange(frame,options=opts).splitlines()[-1])["result"]["isError"])
        opts.append("--share-plugin-usage")
        data=self.exchange(frame,call(6,"get_usage_summary",plugin=True,path=str(self.db)),
                           call(7,"get_session_usage",plugin=True,stream="alpha"),options=opts)
        results=[json.loads(x)["result"] for x in data.splitlines()[1:]]
        self.assertEqual(results[0]["structuredContent"],self.report() | {"groups_truncated":False})
        self.assertTrue(results[1]["isError"] and results[2]["isError"])
        with Catalog(self.store,writable=True) as c:
            c.hold(self.uid)
        after=self.exchange(frame,options=opts)
        self.assertNotIn(self.uid.encode(),after)
        self.assertEqual(json.loads(after.splitlines()[-1])["result"]["structuredContent"]["calls"],0)


    @unittest.skipUnless(COUNTING, "offline tokenizer component not installed")
    def test_logical_text_counted_once(self):
        result = self.exchange(call(1,"list_skill_catalog",category="nonexistent"),
                               options=["--plugin-db",self.db])
        text = json.loads(result.splitlines()[1])["result"]["content"][0]["text"]
        self.assertEqual(text, '{"skills":[]}')
        r = self.report()
        self.assertEqual(r["encoding"],"o200k_base")
        self.assertEqual(r["content_tokens"],4)
        self.assertGreater(r["wire_tokens"],4)
        self.assertEqual(r["quality"]["uncounted_calls"],0)
        self.assertEqual(r["groups"][0]["content_tokens"],4)
        self.assertIsNone(r["model_input_tokens"])

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store, self.db = self.base/"skills", self.base/"usage.sqlite3"
        directory = self.base/"test-card"
        (directory/"references").mkdir(parents=True)
        (directory/"SKILL.md").write_text("---\nname: test-card\ndescription: Demo.\n---\nsecret-body-42\n", encoding="utf-8")
        (directory/"references/tip.md").write_text("secret-attachment-42", encoding="utf-8")
        with Manager(self.store) as manager, Catalog(self.store, writable=True) as catalog:
            self.uid = manager.register(directory)["skill_id"]
            manager.enable(self.uid, True)
            catalog.admit(self.uid, "test")
        self.feed = ["monitor-history", "--history-db", self.db, "--stream", "alpha"]
        self.assertEqual(command(*self.feed, input=lines([token(1, counts(20, 5, 3))])).returncode, 0)
        self.read = ["monitor-query", "--history-db", self.db, "--plugin-store", self.store]

    def exchange(self, *frames, options=()):
        data = b"\n".join([initialize(), request(None, "notifications/initialized"), *frames])+b"\n"
        p = subprocess.run([sys.executable, "-B", "-I", "-S", "-X", "utf8", str(ROOT/"main.py"),
                            "mcp", "--store", str(self.store), *map(str, options)],
                           input=data, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def report(self, *extra):
        r = command(*self.read, *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_response_accounting(self):
        frames = [call(1, "search_skills", query="secret-query-42"),
                  call(2, "get_skill_content", skill_id=self.uid),
                  call(3, "get_skill_content", skill_id=self.uid),
                  call(4, "get_skill_content", skill_id=self.uid, attachment="references/tip.md"),
                  call(5, "list_skill_catalog")]
        normal = self.exchange(*frames)
        measured = self.exchange(*frames, options=["--plugin-db", self.db])
        self.assertEqual(normal, measured)
        rows = measured.splitlines(keepends=True)[1:]
        logical = [json.loads(line)["result"]["content"][0]["text"] for line in rows]
        r = self.report()
        self.assertEqual(r["calls"], 5)
        self.assertEqual(r["repeated_reads"], 1)
        self.assertEqual(r["response_bytes"], sum(map(len, rows)))
        self.assertEqual(r["content_bytes"], sum(len(text.encode()) for text in logical))
        self.assertIsNone(r["model_input_tokens"])
        self.assertIsNone(r["subscription_consumption"])
        self.assertEqual({(g["operation"],g["skill_id"]) for g in r["groups"]},
                         {("search",None),("catalog",None),("body",self.uid),("attachment",self.uid)})
        for key in (b"secret-query-42",b"secret-body-42",b"secret-attachment-42",b"references/tip.md"):
            self.assertNotIn(key, self.db.read_bytes())
        self.assertEqual(command(*self.feed,input=lines([token(2, counts(33, 7, 4))])).returncode,0)
        self.assertEqual(self.report("--end","2000-01-01")["calls"],0)
