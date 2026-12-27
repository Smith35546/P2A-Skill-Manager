"""Create a new library in isolation. Never start Manager on an existing library."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import csv
import json
import os
import re
import secrets
import sqlite3
import sys
from tempfile import TemporaryDirectory
import threading
import time

import panel
from locations import Locations, missing
from p2a import __version__
from p2a.catalog import Catalog, EXCLUDED_IDS, _catalog_needs_install
from p2a.manager import ADDITION_DOCUMENT, Manager
from p2a.skill_document import local_folder, read_source
from p2a.skill_profiles import save_profile, snapshot_hash

SHAPE = "fb97cb6f81d6ad91a5bd0df78f047c9072aa8a281b435220c0a4c797e009c3bc"
ACTIONS = {"disable":("enabled",False), "enable":("enabled",True),
           "hold":("approved",False), "restore":("approved",True)}
INVERSE = {"disable":"enable", "enable":"disable", "hold":"restore", "restore":"hold"}
REGISTRY = """SELECT s.*,p.profile_json,p.profile_source_hash,p.reference_paths
              FROM skills s JOIN skill_profiles p USING(skill_id) WHERE s.skill_id=?"""
STALE = "预览已过期或记录有变，请刷新后重新预览。"


class Blocked(ValueError):
    """A fixed, user-readable refusal. Never include file contents in these errors."""


def require(condition, message):
    if not condition:
        raise Blocked(message)


def digest(path):
    with path.open("rb") as f:
        return sha256(f.read()).hexdigest()


def local(path):
    require(path.is_absolute() and path.resolve()==path and ".." not in path.parts and
            (not path.is_file() or path.stat().st_nlink==1), "文件路径已改变或包含链接，操作已停止。")
    return path


def structure(db):
    ddl = [tuple(r) for r in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name")]
    require(__version__=="0.8.4" and sha256(json.dumps(ddl).encode()).hexdigest()==SHAPE
            and db.execute("PRAGMA user_version").fetchone()[0]==0
            and db.execute("PRAGMA journal_mode").fetchone()[0]=="delete"
            and not _catalog_needs_install(db), "管理库与已验收的 0.8.4 结构不符，禁止迁移。")
    return db.execute("PRAGMA schema_version").fetchone()[0]


def reviewed(paths):
    # Optional write access is pinned to the reviewed registration, profile and original category.
    # A governance label alone cannot grant or reinstate access.
    if not paths.approvals.is_file() or not (paths.ledger/"P2A-中央库.csv").is_file():
        return {}
    pins = json.loads(paths.approvals.read_text("utf-8-sig"))
    require(isinstance(pins,dict),"本机审批文件格式不正确。")
    with (paths.ledger/"P2A-中央库.csv").open(encoding="utf-8-sig",newline="") as f:
        return {r["稳定 ID"]:(pins[r["稳定 ID"]],r["正式分类"]) for r in csv.DictReader(f)
                if r["稳定 ID"] in pins and r["准入"]=="已批准" and r["触发"]=="按需"
                and r["源作用域"]==r["动态范围"]=="全局共享"
                and r["上游限制"] in ("未见 D/F","本地单文件，无 D/F")}


def registration(db, key, approval, verify_files=False):
    r = db.execute(REGISTRY,(key,)).fetchone()
    require(r and r["name_key"] not in EXCLUDED_IDS and r["enabled"] in (0,1), "登记缺失或已排除。")
    pin,category = approval
    fields = tuple(r[k] for k in r.keys() if k!="enabled")
    require(sha256(repr(fields+(category,)).encode()).hexdigest()==pin and
            snapshot_hash(r["digest"],r["manifest"],r["reference_paths"])==r["profile_source_hash"],
            "登记、能力档案或原分类已变化，需重新复核。")
    if verify_files:
        # The reviewed manifest includes agents/openai.yaml when present. Compare the entire
        # package, including SKILL.md front matter, before allowing any change.
        try:
            source = read_source(r["folder"])
        except (ValueError,OSError):
            raise Blocked("原生来源暂不可读，请先复核来源。") from None
        require(source.raw==r["document_bytes"] and source.digest==r["digest"]
                and source.manifest==json.loads(r["manifest"]) and source.folder==Path(r["folder"])
                and not source.metadata.get("disable-model-invocation"),
                "原生正文、附件或调用限制有变化，需重新复核。")
    return r


def binding(db,key,category):
    row = db.execute("SELECT entry_id,category,scope_project,scope_identity FROM catalog_admissions "
                     "WHERE skill_id=?",(key,)).fetchone()
    require(row is None or tuple(row)[1:]==(category,"",None),
            "分类或作用域与原批准不符，不允许跨范围变更。")
    return row[0] if row else None


def shared(db):
    return {r[0] for r in db.execute("SELECT skill_id FROM catalog_eligible WHERE scope_project=''")}


def flags(enabled, approved):
    return dict(enabled=bool(enabled),approved=bool(approved),visible=bool(enabled and approved))


def transition(before, action):
    require(action in ACTIONS, "仅支持登记启停和原范围准入操作。")
    field,new = ACTIONS[action]
    require(before[field]!=new, "当前已是该状态，请刷新。")
    return flags(new if field=="enabled" else before["enabled"],
                 new if field=="approved" else before["approved"])


def build_example(draft, destination):
    """Only a fresh, unpublished directory may run the core startup logic."""
    here = Path(__file__).resolve().parent
    assets = here if getattr(sys,"frozen",False) else here.parent/"source"
    example = Path("examples/skills/p2a-add")
    folder = draft/example
    folder.mkdir(parents=True)
    (folder/"SKILL.md").write_bytes((assets/example/"SKILL.md").read_bytes())
    with Manager(draft) as manager:
        skill = manager.register(folder,source="P2A 内置示例")
        require(skill["digest"]==ADDITION_DOCUMENT and not skill["enabled"], "示例核验失败，已停止建库。")
        key = skill["skill_id"]
        # The whole directory moves together. Bind only this new row to its final location.
        final = str(destination/example)
        with manager.db:
            manager.db.execute("UPDATE skills SET folder=?,path_key=? WHERE skill_id=?",
                               (final,os.path.normcase(final),key))
    with Catalog(draft,writable=True) as catalog:
        structure(catalog.db)
        save_profile(catalog.db,key,{"summary":"内置加法示例，用于了解 Skill 登记和准入状态。",
                     "limitations":["建库不会运行示例，也不会授予动态调用权限。"]},
                     expected_hash=snapshot_hash(skill["digest"],skill["manifest"],[]))
        require(catalog.db.execute("PRAGMA integrity_check").fetchone()[0]=="ok" and
                catalog.decisions()[0]["state"]=="pending" and not catalog.list_skill_catalog(),
                "新库完整性或准入状态核验失败。")
    return key


class Management:
    def __init__(self, paths=None):
        self.live = paths is None
        self.paths = paths or Locations.read()
        self.store = local(self.paths.store)
        self.backups = self.paths.backups
        self.file = self.store/"manager.sqlite3"
        self.lock = threading.Lock()
        self.pending = None
        self.first_run = self._new_location()
        self.setup_offered = False

    def _new_location(self):
        config = self.paths.default_config
        return config is not None and missing(config) and missing(local(self.store))

    def initialize(self, *, confirmed):
        with self.lock:
            require(confirmed is True, "请先确认新建本机管理库。")
            conflict = "管理目录或配置已变化。请刷新或重新打开，已有数据不会被覆盖。"
            require(self.setup_offered and self._new_location(), conflict)
            self.setup_offered = False
            self.store.parent.mkdir(parents=True,exist_ok=True)
            parent = local_folder(self.store.parent)
            with TemporaryDirectory(dir=parent,prefix=".p2a-") as temp:
                draft = Path(temp)/"manager"
                key = build_example(draft,self.store)
                require(self._new_location(), conflict)
                try:
                    # Windows rename fails if another window already published the directory.
                    draft.rename(self.store)
                except FileExistsError:
                    raise Blocked(conflict) from None
            self.first_run = False
            return {"id":key}

    def _check_path(self):
        require(local(self.file).is_file() and not any(self.store.glob("manager.sqlite3-*")),
                "数据库不存在或正在写入，请稍后刷新。")

    def library(self):
        with self.lock:
            self.first_run = self.first_run and self._new_location()
            self.setup_offered = self.first_run
            if self.first_run:
                return dict(setup={"file":str(self.file)},skills=[],ledger=False,
                            version=__version__,asof=panel.stamp())
            data = panel.library(self.store,self.paths.ledger)
            for r in data["skills"]:
                r["manage"] = {"actions":[], "reason":"仅开放已复核的按需共享能力。", "history":[]}
            try:
                self._check_path()
                allowed = reviewed(self.paths)
                with Catalog(self.store,writable=False) as c:
                    c.db.execute("BEGIN")
                    structure(c.db)
                    for r in data["skills"]:
                        key = r["id"]
                        if key not in allowed:
                            if r["trigger"]=="显式":
                                r["manage"]["reason"]="显式触发项保持原有授权，本窗口仅供查看。"
                            elif r["status"]=="未准入":
                                r["manage"]["reason"]="这项 Skill 尚未准入。新增准入需另行审核。"
                            elif r["status"]!="已批准":
                                r["manage"]["reason"]="既有暂缓或待审核项不开放恢复。请保留原有审批流程。"
                            continue
                        try:
                            current,entry,history = self._current(c.db,key,allowed[key])
                            require((r["enabled"],r["status"]=="已批准",r["visible"])==
                                    (bool(current["enabled"]),entry is not None,bool(current["enabled"] and entry is not None)),STALE)
                            if entry is None:
                                r["status"]="暂缓"
                            summaries = [{k:h[k] for k in ("revision","at","action","before","after","fromBackup")}
                                         for h in reversed(history)]
                            r["manage"] = dict(actions=["disable" if r["enabled"] else "enable",
                                                        "hold" if entry is not None else "restore"],
                                               reason="",history=summaries,category=allowed[key][1])
                        except Blocked as e:
                            r["manage"]["reason"]=str(e)
                        except panel.READ_ERRORS:
                            r["manage"]["reason"]="本项备份记录不可读，请先核查。"
            except (Blocked,*panel.READ_ERRORS) as e:
                for r in data["skills"]:
                    r["manage"]=dict(actions=[],history=[],reason=str(e) if isinstance(e,Blocked)
                                     else "缺少有效的治理依据，仅可查看。")
            return data

    def _current(self,db,key,approval,verify=False):
        row = registration(db,key,approval,verify)
        entry = binding(db,key,approval[1])
        history=self._history(key,approval[1])
        if history:
            last=history[-1]
            require(last["after"]==flags(row["enabled"],entry is not None) and last["entryAfter"]==entry,
                    "当前登记与上次结果不一致，需先核对外部变更。")
        if entry is None:
            prior=next((h for h in reversed(history) if h["action"] in ("hold","restore")),None)
            require(prior and prior["action"]=="hold" and prior["before"]["approved"]
                    and prior["entryBefore"] is not None,
                    "没有本窗口的暂停记录，不允许新增准入。")
            if verify:
                self._check_backup(prior,approval)
        return row,entry,history

    def _check_backup(self,record,approval):
        key=record["id"]
        folder=local(self.backups/key/record["revision"])
        dbfile=local(folder/"manager.sqlite3")
        require(dbfile.is_file() and not any(folder.glob("manager.sqlite3-*")) and
                digest(dbfile)==record["sha256"],"备份缺失或指纹不一致，禁止恢复。")
        with Catalog(folder,writable=False) as c:
            c.db.execute("BEGIN")
            structure(c.db)
            row=registration(c.db,key,approval)
            entry=binding(c.db,key,approval[1])
            require(entry==record["entryBefore"] and flags(row["enabled"],entry is not None)==record["before"]
                    and (key in shared(c.db))==record["before"]["visible"]
                    and c.db.execute("PRAGMA integrity_check").fetchone()[0]=="ok",
                    "备份与原登记或准入依据不符，禁止恢复。")

    def _history(self,key,category):
        root=local(self.backups/key)
        if not root.exists():
            return []
        records=[]
        for folder in sorted(root.iterdir()):
            if folder.name.startswith("failed-"):
                continue
            require(folder.name==f"{len(records)+1:06d}", "备份编号不连续，请先核查。")
            file=local(folder/"change.json")
            require(file.is_file(),"有未完成的操作记录，请先核对备份和当前库。")
            row=json.loads(file.read_text("utf-8"))
            require(row["id"]==key and row["scope"]=="全局共享" and row["category"]==category
                    and row["action"] in ACTIONS and transition(row["before"],row["action"])==row["after"],
                    "备份记录与登记不符，已停止。")
            records.append(dict(row,revision=folder.name))
        return records

    def _plan(self,db,key,action):
        require(isinstance(key,str) and re.fullmatch(r"sk-[0-9a-f]{32}",key)
                and isinstance(action,str) and (action in ACTIONS or action=="undo"), "请选择有效的单项操作。")
        approval = reviewed(self.paths).get(key)
        require(approval, "该项不在已复核的按需共享能力范围内。")
        cookie = structure(db)
        row,entry,history = self._current(db,key,approval,True)
        before = flags(row["enabled"],entry is not None)
        request,revision = action,None
        if request=="undo":
            require(history,"本项尚无可用的变更前备份。")
            last=history[-1]
            if last["action"]!="hold":  # A held item's proof was verified in _current.
                self._check_backup(last,approval)
            action=INVERSE[last["action"]]
            revision=last["revision"]
        after = transition(before,action)
        require(not revision or after==last["before"],"该备份无法通过一次操作恢复。")
        visible = shared(db)
        require((key in visible)==before["visible"], "可见目录与登记不一致，已停止。")
        plan = dict(id=key,request=request,action=action,fromBackup=revision,
                    name=row["name"],source=row["source"],scope="全局共享",
                    category=approval[1],before=before,after=after,visibleBefore=len(visible),
                    visibleAfter=len(visible)+int(after["visible"])-int(before["visible"]))
        return plan,(cookie,entry,len(history),digest(self.file))

    def preview(self,key,action):
        with self.lock:
            self.pending = None
            self._check_path()
            with Catalog(self.store,writable=False) as c:
                c.db.execute("BEGIN")
                plan,basis = self._plan(c.db,key,action)
            ref = secrets.token_urlsafe(18)
            self.pending = (ref,time.monotonic(),plan,basis)
            return dict(plan,preview=ref)

    def cancel(self,ref):
        with self.lock:
            if self.pending and self.pending[0]==ref:
                self.pending = None

    def apply(self,key,action,ref,*,confirmed=False):
        with self.lock:
            pending,self.pending = self.pending,None
            require(confirmed is True and pending and pending[0]==ref
                    and time.monotonic()-pending[1]<180 and pending[2]["id"]==key
                    and pending[2]["request"]==action, "请重新预览并明确确认本次操作。")
            self._check_path()
            return self._commit(pending)

    def _commit(self,pending):
        ref,_,plan,basis = pending
        key,action = plan["id"],plan["action"]
        archive = None
        committed = False
        original = None

        def before_write(db):
            nonlocal archive,original
            # BEGIN IMMEDIATE is now held by the deployed method. Other writers cannot
            # replace the decision between this check, the backup and the change.
            require(self._plan(db,key,plan["request"])==(plan,basis),STALE)
            original = protected(db,key)
            verify_index(db)
            folder = local(self.backups/key/f"{basis[2]+1:06d}")
            folder.mkdir(parents=True,exist_ok=False)
            archive = folder
            backup(self.store,archive,db)
            db.set_authorizer(restrict_writes(action))

        try:
            with closing(sqlite3.connect(self.file.as_uri()+"?mode=rw",uri=True,timeout=2)) as db:
                db.row_factory = sqlite3.Row
                db.create_function("casefold",1,str.casefold,deterministic=True)
                with db:
                    step = SingleStep(db,before_write)
                    if action in ("enable","disable"):
                        Switch(step).enable(key,action=="enable")
                    elif action=="hold":
                        Admission(step).hold(key)
                    elif action=="restore":
                        Admission(step).admit(key,plan["category"],project=None)
                    else:
                        raise Blocked("未知操作。")
                    db.set_authorizer(None)
                    require(archive and db.in_transaction and protected(db,key)==original,
                            "检测到无关记录变化，已取消操作。")
                    entry = verify_result(db,plan,basis,self.paths)
                    verify_index(db)
                    require(db.execute("PRAGMA integrity_check").fetchone()[0]=="ok","完整性核对未通过。")
                    log = {k:plan[k] for k in ("id","action","category","scope","before","after","fromBackup")}
                    log.update(at=panel.stamp(),entryBefore=basis[1],entryAfter=entry,
                               sha256=digest(archive/"manager.sqlite3"))
                    with (archive/"pending.json").open("x",encoding="utf8") as f:
                        json.dump(log,f,ensure_ascii=False,indent=2)
                        f.flush()
                        os.fsync(f.fileno())
                committed = True
            (archive/"pending.json").rename(archive/"change.json")
            with Catalog(self.store,writable=False) as c:
                c.db.execute("BEGIN")
                require(verify_result(c.db,plan,basis,self.paths)==entry,"读回记录已发生变化。")
            return dict(plan,preview=ref,verified=True,backup=archive.name)
        except (Blocked,*panel.READ_ERRORS) as e:
            if committed:
                raise Blocked("操作已提交，但未完成备份登记或读回核对。请刷新并检查单项记录，勿重复提交。") from e
            if archive and archive.is_dir():
                archive.rename(archive.with_name("failed-"+secrets.token_hex(8)))
            raise


def protected(db,key=None):
    """Compare all unrelated business rows. The digest is never written to the UI log."""
    signature=sha256()
    for table in ("skills","skill_profiles","catalog_admissions","projects","calls"):
        skip = key and table in ("skills","catalog_admissions")
        query = "SELECT * FROM "+table+(" WHERE skill_id<>?" if skip else "")+" ORDER BY rowid"
        for r in db.execute(query,(key,) if skip else ()):
            signature.update(repr((table,tuple(r))).encode())
    return signature.digest()


def verify_index(db):
    indexed = {tuple(r) for r in db.execute("SELECT rowid,name FROM catalog_fts")}
    expected = {tuple(r) for r in db.execute("SELECT entry_id,name FROM catalog_eligible")}
    require(indexed==expected, "索引和目录可见性不一致，请先核查。")


def verify_result(db,plan,basis,paths):
    key = plan["id"]
    require(structure(db)==basis[0],"检测到结构变化。")
    current = registration(db,key,reviewed(paths)[key])
    entry = binding(db,key,plan["category"])
    visible = shared(db)
    require(flags(current["enabled"],entry is not None)==plan["after"] and
            (key in visible)==plan["after"]["visible"] and len(visible)==plan["visibleAfter"]
            and (plan["action"] not in ("enable","disable") or entry==basis[1]),
            "目录读回与预览不符。")
    return entry


def backup(store,archive,db):
    # A second reader can back up the snapshot under the RESERVED lock in DELETE mode.
    # Running backup on the writer's own open transaction would deadlock.
    dest=local(archive/"manager.sqlite3")
    with Catalog(store,writable=False) as old, closing(sqlite3.connect(dest)) as copy:
        old.db.backup(copy)
        structure(copy)
        require(copy.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
                and copy.execute("PRAGMA foreign_key_check").fetchone() is None
                and protected(copy)==protected(db), "备份未通过完整性或内容校验，未写入。")


def restrict_writes(action):
    def check(code,table,column,database,trigger):
        if (code in (sqlite3.SQLITE_READ,sqlite3.SQLITE_SELECT,sqlite3.SQLITE_FUNCTION)
                or code==sqlite3.SQLITE_PRAGMA and table=="data_version" and column is None
                or code==sqlite3.SQLITE_TRANSACTION and table=="ROLLBACK"):
            return sqlite3.SQLITE_OK
        if database=="main" and code in (sqlite3.SQLITE_INSERT,sqlite3.SQLITE_UPDATE,sqlite3.SQLITE_DELETE):
            if (table or "").startswith("catalog_fts"):
                return sqlite3.SQLITE_OK
            if (action in ("enable","disable") and table=="skills" and column=="enabled"
                    and code==sqlite3.SQLITE_UPDATE):
                return sqlite3.SQLITE_OK
            if table=="catalog_admissions" and (action=="hold" and code==sqlite3.SQLITE_DELETE
                    or action=="restore" and code in (sqlite3.SQLITE_INSERT,sqlite3.SQLITE_UPDATE)):
                # The native admit statement is an upsert. A missing binding is checked
                # under the write lock before it can run.
                return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return check


class SingleStep:
    """Bind one stock method to the caller's commit boundary. Only the outer 'with db'
    commits, after checking history, identity, registration, admission and visibility."""
    def __init__(self,db,prepare):
        self.db,self.prepare = db,prepare

    def __enter__(self):
        return self

    def __exit__(self,*args):
        return False

    def execute(self,sql,*args):
        if self.prepare is None:
            return self.db.execute(sql,*args)
        require(sql=="BEGIN IMMEDIATE","原生操作入口发生变化，已停止。")
        cursor=self.db.execute(sql,*args)
        self.prepare(self.db)
        self.prepare=None
        return cursor


class Switch(Manager):
    # Binding just the native enable method avoids Manager.__init__ migration and 30-day cleanup.
    def __init__(self,step):
        self.db=step


class Admission(Catalog):
    # The caller has opened an existing, guarded connection. Never install catalog schema.
    def __init__(self,step):
        self.db=step
        self.writable=True
