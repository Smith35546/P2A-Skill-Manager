"""Only synthetic data and temporary paths. Run with Python 3.13 on Windows."""
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
import csv
import json
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

APP=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(APP),str(APP.parent/"source")]


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config=self.root/"paths.json"

    def test_new_user_sees_the_destination_before_creating_a_disabled_example(self):
        from locations import Locations
        from management import Blocked,Management
        from p2a.catalog import Catalog
        from p2a.manager import Manager
        paths=Locations.defaults(self.root)
        ops=Management(paths)
        db=paths.store/"manager.sqlite3"
        self.assertEqual(ops.library()["setup"]["file"],str(db))
        for rejected in (False,1,"true"):
            with self.assertRaises(Blocked):
                ops.initialize(confirmed=rejected)
        self.assertEqual(list(self.root.iterdir()),[])
        result=ops.initialize(confirmed=True)
        reopened=Management(paths)
        data=reopened.library()
        self.assertNotIn("setup",data)
        row,=data["skills"]
        self.assertEqual((row["id"],row["name"],row["enabled"],row["status"],row["visible"]),
                         (result["id"],"p2a-add",False,"未准入",False))
        self.assertEqual(row["manage"]["actions"],[])
        with self.assertRaises(Blocked):
            reopened.preview(row["id"],"enable")
        with Catalog(paths.store,writable=False) as catalog:
            self.assertEqual(catalog.list_skill_catalog(),[])
        with Manager(paths.store) as manager:
            self.assertFalse(manager.inspect_source(row["id"])["changed"])
            self.assertTrue(Path(manager.detail(row["id"])["folder"]).is_relative_to(paths.store))
        self.assertFalse(any(p.exists() for p in (paths.ledger,paths.approvals,paths.backups)))

    def test_setup_requires_a_current_offer_and_leaves_existing_files_alone(self):
        from locations import Locations
        from management import Blocked,Management
        paths=Locations.defaults(self.root)
        ops=Management(paths)
        with self.assertRaises(Blocked):
            ops.initialize(confirmed=True)
        ops.library()
        paths.default_config.parent.mkdir(parents=True)
        paths.default_config.write_bytes(b"{}")
        with self.assertRaises(Blocked):
            ops.initialize(confirmed=True)
        self.assertFalse(paths.store.exists())
        self.assertEqual(paths.default_config.read_bytes(),b"{}")
        elsewhere=Locations.defaults(self.root/"other")
        stale=Management(elsewhere)
        stale.library()
        elsewhere.store.mkdir(parents=True)
        db=elsewhere.store/"manager.sqlite3"
        db.write_bytes(b"unreadable or older database")
        for window in (stale,Management(elsewhere)):
            with self.assertRaises(Blocked):
                window.initialize(confirmed=True)
        self.assertEqual(db.read_bytes(),b"unreadable or older database")
        self.assertEqual(list(elsewhere.store.iterdir()),[db])

    def test_two_windows_publish_only_one_complete_library(self):
        from locations import Locations
        from management import Blocked,Management
        paths=Locations.defaults(self.root/"新用户")
        windows=[Management(paths),Management(paths)]
        start=threading.Barrier(2,timeout=5)
        def create(window):
            window.library()
            start.wait()
            try:
                return window.initialize(confirmed=True)["id"]
            except Blocked:
                return None
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(create,windows))
        self.assertEqual(results.count(None),1)
        file=paths.store/"manager.sqlite3"
        before=sha256(file.read_bytes()).digest()
        for window in (*windows,Management(paths)):
            row,=window.library()["skills"]
            self.assertIn(row["id"],results)
            with self.assertRaises(Blocked):
                window.initialize(confirmed=True)
        self.assertEqual(list(paths.store.parent.iterdir()),[paths.store])
        self.assertEqual(sha256(file.read_bytes()).digest(),before)

    def test_local_data_is_separate_from_the_bundle(self):
        from locations import Locations
        settings={name:str(self.root/value) for name,value in (
            ("store","data"),("ledger","review"),("approvals","approved.json"),("backups","backups"))}
        self.config.write_text(json.dumps(settings),"utf-8")
        source=Locations.read(self.config)
        self.assertEqual(source.store,self.root/"data")
        self.assertEqual(source.approvals,self.root/"approved.json")
        self.assertEqual(source.ledger,self.root/"review")
        self.assertEqual(source.backups,self.root/"backups")
        self.assertEqual(list(self.root.iterdir()),[self.config])
        from management import Blocked,Management
        with self.assertRaises(Blocked):
            Management(source).initialize(confirmed=True)
        self.assertFalse(source.store.exists())
        for bad in ("../another-store",".",r"\\server\share\files"):
            self.config.write_text(json.dumps(dict(settings,store=bad)),"utf-8")
            with self.assertRaises(ValueError):
                Locations.read(self.config)


    def create_registry(self):
        from locations import Locations
        from p2a.manager import Manager
        from p2a.catalog import Catalog
        from p2a.skill_profiles import save_profile,snapshot_hash
        paths=Locations(self.root/"store",self.root/"governance",self.root/"approved.json",
                        self.root/"backups")
        folder=self.root/"example"
        folder.mkdir()
        (folder/"SKILL.md").write_text("---\nname: sample\ndescription: simple test\n---\nSynthetic test.", "utf-8")
        with Manager(paths.store) as manager:
            key=manager.register(folder,source="example")["skill_id"]
            manager.enable(key,True)
            skill=manager.detail(key)
        with Catalog(paths.store,writable=True) as editor:
            editor.admit(key,"测试")
            save_profile(editor.db,key,{"summary":"测试档案"},
                         expected_hash=snapshot_hash(skill["digest"],skill["manifest"],[]))
            editor.db.execute("INSERT INTO calls(id,name,utc,mode,input,status) "
                              "VALUES('sample','sample','2000-01-01','test','{}','ok')")
            editor.db.commit()
        return paths,key

    def test_existing_database_without_local_approvals_is_read_only(self):
        from management import Management,Blocked
        paths,key=self.create_registry()
        ops=Management(paths)
        file=paths.store/"manager.sqlite3"
        before=sha256(file.read_bytes()).digest()
        row=ops.library()["skills"][0]
        self.assertEqual(row["name"],"sample")
        self.assertTrue(row["visible"])
        self.assertEqual(row["manage"]["actions"],[])
        with self.assertRaises(Blocked):
            ops.preview(key,"disable")
        self.assertEqual(sha256(file.read_bytes()).digest(),before)
        self.assertFalse(paths.backups.exists())


    def reviewed_registry(self):
        from p2a.catalog import Catalog
        paths,key=self.create_registry()
        paths.ledger.mkdir()
        record={"稳定 ID":key,"准入":"已批准","触发":"按需","源作用域":"全局共享",
                "动态范围":"全局共享","上游限制":"未见 D/F","正式分类":"测试"}
        with (paths.ledger/"P2A-中央库.csv").open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=record.keys())
            writer.writeheader()
            writer.writerow(record)
        with Catalog(paths.store,writable=False) as c:
            fields=c.db.execute("""SELECT s.skill_id,s.name,s.name_key,s.folder,s.path_key,s.source,
                                  s.metadata,s.instructions,s.digest,s.document_bytes,s.manifest,
                                  p.profile_json,p.profile_source_hash,p.reference_paths,a.category
                                  FROM skills AS s JOIN skill_profiles AS p USING(skill_id)
                                  JOIN catalog_admissions AS a USING(skill_id) WHERE s.skill_id=?""",(key,)).fetchone()
        paths.approvals.write_text(json.dumps({key:sha256(repr(tuple(fields)).encode()).hexdigest()}),"utf8")
        return paths,key

    def test_four_operations_and_recovery_keep_history_in_the_selected_store(self):
        from management import Management,Blocked
        from p2a.catalog import Catalog
        paths,key=self.reviewed_registry()
        ops=Management(paths)
        plan=ops.preview(key,"disable")
        ops.cancel(plan["preview"])
        with self.assertRaises(Blocked):
            ops.apply(key,"disable",plan["preview"],confirmed=True)
        self.assertFalse(paths.backups.exists())
        for i,(action,enabled,approved,visible) in enumerate((
                ("disable",False,True,False),("enable",True,True,True),("hold",True,False,False),
                ("restore",True,True,True),("undo",True,False,False)),1):
            ops=Management(paths)
            preview=ops.preview(key,action)
            self.assertEqual(preview["after"],dict(enabled=enabled,approved=approved,visible=visible))
            result=ops.apply(key,action,preview["preview"],confirmed=True)
            self.assertTrue(result["verified"])
            with self.assertRaises(Blocked):
                ops.apply(key,action,preview["preview"],confirmed=True)
            after=ops.library()["skills"][0]
            self.assertEqual(after["enabled"],enabled)
            self.assertEqual(after["status"],"已批准" if approved else "暂缓")
            with Catalog(paths.store,writable=False) as c:
                self.assertEqual([item["skill_id"] for item in c.list_skill_catalog()],[key] if visible else [])
                self.assertEqual(c.db.execute("SELECT id FROM calls").fetchone()[0],"sample")
            self.assertEqual(len(list(paths.backups.rglob("manager.sqlite3"))),i)


    def test_native_source_drift_and_missing_backup_prevent_changes(self):
        from management import Management,Blocked
        paths,key=self.reviewed_registry()
        ops=Management(paths)
        data=paths.store/"manager.sqlite3"
        policy=self.root/"example/agents/openai.yaml"
        policy.parent.mkdir()
        before=sha256(data.read_bytes()).digest()
        plan=ops.preview(key,"disable")
        policy.write_text("policy:\n  allow_implicit_invocation: false\n","utf8")
        with self.assertRaises(Blocked):
            ops.apply(key,"disable",plan["preview"],confirmed=True)
        self.assertEqual(sha256(data.read_bytes()).digest(),before)
        policy.rename(self.root/"changed-policy.yaml")
        plan=ops.preview(key,"hold")
        ops.apply(key,"hold",plan["preview"],confirmed=True)
        point=paths.backups/key/"000001"/"manager.sqlite3"
        point.rename(point.with_suffix(".absent"))
        for action in ("restore","undo"):
            with self.assertRaises(Blocked):
                ops.preview(key,action)
        self.assertFalse(ops.library()["skills"][0]["visible"])

    def serve(self,server):
        srv=self.enterContext(server)
        thread=threading.Thread(target=srv.serve_forever,kwargs={"poll_interval":0.05},daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(srv.shutdown)
        def request(endpoint,data=None,origin=srv.origin):
            conn=HTTPConnection("127.0.0.1",srv.server_port,timeout=4)
            try:
                headers={"Content-Type":"application/json","Origin":origin,"Sec-Fetch-Site":"same-origin"}
                body=json.dumps(data) if data is not None else None
                conn.request("POST" if body else "GET",srv.prefix+endpoint,body,headers)
                response=conn.getresponse()
                return response.status,response.read()
            finally:
                conn.close()
        return request

    @unittest.skipUnless(sys.platform=="win32","Windows Edge app launch")
    def test_edge_exit_without_a_page_request_reopens_the_same_url_only_once(self):
        from desktop import open_window
        from formal import make_management
        from locations import Locations
        from management import Management
        # A closing Edge process can accept --app, exit successfully and never load the page.
        # Exercise the actual loopback window, substituting only the external Edge launcher.
        for loaded,expected in ((False,2),(True,1)):
            with self.subTest(loaded=loaded),patch("subprocess.Popen") as launch:
                launch.return_value.poll.return_value=0
                server=make_management(Management(Locations.defaults(self.root)))
                server.timeout=0.1
                server.until=time.monotonic()+7
                thread=threading.Thread(target=open_window,args=(lambda:server,),daemon=True)
                thread.start()
                if loaded:
                    conn=HTTPConnection("127.0.0.1",server.server_port,timeout=3)
                    try:
                        conn.request("GET",server.prefix)
                        self.assertEqual(conn.getresponse().status,200)
                    finally:
                        conn.close()
                thread.join(timeout=9)
                self.assertFalse(thread.is_alive())
                self.assertEqual(launch.call_count,expected)
                for call in launch.call_args_list:
                    self.assertEqual(call.args[0][1],"--app="+server.origin+server.prefix)
                self.assertEqual(list(self.root.iterdir()),[])

    def test_initialize_is_local_confirmed_and_never_accepts_a_path(self):
        from formal import make_management
        from desktop import make_server
        from locations import Locations
        from management import Management
        paths=Locations.defaults(self.root)
        request=self.serve(make_management(Management(paths)))
        create={"confirmed":True}
        self.assertEqual(self.serve(make_server(paths))("api/initialize",create)[0],405)
        self.assertIn("setup",json.loads(request("api/library")[1]))
        self.assertEqual(request("api/initialize",create,"null")[0],403)
        self.assertEqual(request("api/initialize",dict(create,path="other"))[0],400)
        self.assertEqual(request("api/initialize",{"confirmed":False})[0],409)
        self.assertFalse(paths.store.exists())
        status,body=request("api/initialize",create)
        self.assertEqual(status,200)
        key=json.loads(body)["id"]
        self.assertEqual(request("api/initialize",create)[0],409)
        self.assertEqual(request("api/preview",{"id":key,"action":"enable"})[0],409)
        row,=json.loads(request("api/library")[1])["skills"]
        self.assertEqual((row["id"],row["enabled"],row["visible"]),(key,False,False))

    def test_local_preview_requires_confirmation_and_never_takes_a_path(self):
        from formal import make_management
        from management import Management
        paths,key=self.reviewed_registry()
        request=self.serve(make_management(Management(paths)))
        operation={"id":key,"action":"disable"}
        self.assertEqual(request("api/preview",operation,"null")[0],403)
        self.assertEqual(request("api/preview",dict(operation,path="other"))[0],400)
        self.assertEqual(request("approved.json")[0],404)
        self.assertEqual(request("paths.json")[0],404)
        self.assertEqual(json.loads(request("api/history")[1])["data"],{})
        ref=json.loads(request("api/preview",operation)[1])["preview"]
        self.assertEqual(request("api/cancel",dict(preview=ref))[0],200)
        self.assertEqual(request("api/apply",dict(operation,confirmed=True,preview=ref))[0],409)
        listing=json.loads(request("api/library")[1])
        self.assertTrue(listing["skills"][0]["enabled"])
        self.assertFalse(paths.backups.exists())


if __name__=="__main__":
    unittest.main()
