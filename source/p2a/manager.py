"""Local registry of instruction snapshots. Imported directories are never on sys.path."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

from p2a.audit import ID, now, stamp, verify
from p2a.contracts import DEFAULT, digest
from p2a.project_skills import project_root
from p2a.registry_identity import ensure_skill_identity, new_skill_id, resolve_skill, source_label, table_columns
from p2a.skill_document import DOCUMENT_LIMIT, ManagerError, parse_document, read_document, read_source


# SHA-256 of the reviewed example's UTF-8 text with LF line endings.
ADDITION_DOCUMENT = "f50a22b9e2da64e5045341039306c7a86cfe7dd22ebccd37d0313ebebec1af15"


class Manager:
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.home / "manager.sqlite3")
        self.db.row_factory = sqlite3.Row
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("""CREATE TABLE IF NOT EXISTS calls(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, utc TEXT NOT NULL,
                    mode TEXT NOT NULL, input TEXT NOT NULL, status TEXT NOT NULL,
                    output TEXT, error TEXT, experiment_id TEXT, skill_id TEXT)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS projects(
                    project_key TEXT PRIMARY KEY, project TEXT NOT NULL,
                    hidden INTEGER NOT NULL DEFAULT 0, is_current INTEGER NOT NULL DEFAULT 0)""")
                self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_current_project
                    ON projects(is_current) WHERE is_current=1""")
                ensure_skill_identity(self.db)
                self.db.execute("DELETE FROM calls WHERE julianday(utc) < julianday('now', '-30 days')")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def _installation_table_exists(self):
        return self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                               "AND name='project_installations'").fetchone() is not None

    def _project_rows(self):
        projects = {}
        if self._installation_table_exists():
            for row in self.db.execute("SELECT project_key, MIN(project) AS project, COUNT(*) AS installations "
                                       "FROM project_installations GROUP BY project_key"):
                projects[row["project_key"]] = dict(project=row["project"], current=False,
                                                    installations=row["installations"])
        for row in self.db.execute("SELECT * FROM projects"):
            key = row["project_key"]
            if row["hidden"]:
                # An explicit removal also hides any implicit listing from old installs.
                projects.pop(key, None)
                continue
            count = projects.get(key, {}).get("installations", 0)
            projects[key] = dict(project=row["project"], current=bool(row["is_current"]), installations=count)
        return projects

    def _available_project_root(self, project):
        root = project_root(self, project)
        with os.scandir(root) as entries:
            next(entries, None)
        return root

    def _project_status(self, row):
        try:
            self._available_project_root(row["project"])
        except (ManagerError, OSError) as exc:
            missing = isinstance(exc, FileNotFoundError) or isinstance(exc.__cause__, FileNotFoundError)
            return dict(row, status="missing" if missing else "inaccessible",
                        message="项目目录已缺失" if missing else f"无法访问项目目录：{exc}")
        return dict(row, status="available", message=None)

    def projects(self):
        projects = self._project_rows()
        return [self._project_status(projects[key]) for key in sorted(projects)]

    def current_project(self):
        for row in self._project_rows().values():
            if row["current"]:
                return self._project_status(row)
        return None

    def add_project(self, project):
        try:
            root = self._available_project_root(project)
        except OSError as exc:
            raise ManagerError(f"无法访问项目目录：{exc}") from exc
        path = str(root)
        key = os.path.normcase(path)
        with self.db:
            self.db.execute("INSERT INTO projects(project_key,project) VALUES(?,?) "
                            "ON CONFLICT(project_key) DO UPDATE SET project=excluded.project,hidden=0", (key, path))
            return dict(self._project_rows()[key], status="available", message=None)

    def _registered_project(self, project):
        if not os.fspath(project).strip():
            raise ManagerError("请选择已登记的项目目录")
        key = os.path.normcase(os.path.abspath(project))
        row = self._project_rows().get(key)
        if row is None:
            raise ManagerError("项目目录未登记")
        return key, row

    def select_project(self, project):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if project is None:
                self.db.execute("UPDATE projects SET is_current=0 WHERE is_current=1")
                return None
            key, row = self._registered_project(project)
            checked = self._project_status(row)
            if checked["status"] != "available":
                raise ManagerError(checked["message"])
            self.db.execute("UPDATE projects SET is_current=0 WHERE is_current=1")
            self.db.execute("INSERT INTO projects(project_key,project,is_current) VALUES(?,?,1) "
                            "ON CONFLICT(project_key) DO UPDATE SET is_current=1", (key, row["project"]))
            return dict(checked, current=True)

    def remove_project(self, project):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            key, row = self._registered_project(project)
            self.db.execute("INSERT INTO projects(project_key,project,hidden) VALUES(?,?,1) "
                            "ON CONFLICT(project_key) DO UPDATE SET hidden=1,is_current=0", (key, row["project"]))

    def register(self, folder, *, source=None):
        snapshot = read_source(folder)
        name = snapshot.metadata["name"]
        skill_id = new_skill_id()
        label = source_label(snapshot.folder, source)
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO skills(skill_id,name,name_key,folder,path_key,source,metadata,instructions,digest,"
                    "document_bytes,manifest) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (skill_id, name, name.casefold(), str(snapshot.folder), os.path.normcase(str(snapshot.folder)),
                     label, json.dumps(snapshot.metadata, ensure_ascii=False), snapshot.instructions, snapshot.digest,
                     snapshot.raw, json.dumps(snapshot.manifest, ensure_ascii=False)))
        except sqlite3.IntegrityError as exc:
            raise ManagerError("文件夹已经注册") from exc
        return self.detail(skill_id)

    def skills(self, query=""):
        terms = query.casefold().split()
        rows = []
        for row in self.db.execute("SELECT skill_id,name,metadata,enabled,folder,source "
                                   "FROM skills ORDER BY name_key,folder"):
            description = json.loads(row["metadata"])["description"]
            searchable = (row["name"] + " " + description).casefold()
            if all(term in searchable for term in terms):
                rows.append(dict(skill_id=row["skill_id"], name=row["name"], description=description,
                                 enabled=bool(row["enabled"]), folder=row["folder"], source=row["source"]))
        return rows

    def detail(self, name):
        r = resolve_skill(self.db, name)
        return dict(skill_id=r["skill_id"], name=r["name"], folder=r["folder"], source=r["source"],
                    metadata=json.loads(r["metadata"]),
                    instructions=r["instructions"], enabled=bool(r["enabled"]), digest=r["digest"],
                    document_bytes=r["document_bytes"],
                    manifest=json.loads(r["manifest"]) if r["manifest"] is not None else None)

    @staticmethod
    def _source_for(skill):
        source = read_source(skill["folder"])
        if source.metadata["name"] != skill["name"]:
            raise ManagerError("源文档的 name 已改变，请恢复原名或另行注册")
        return source

    @staticmethod
    def _source_review_digest(skill, source):
        return digest(dict(skill_id=skill["skill_id"], name=skill["name"], folder=skill["folder"],
                           previous_digest=skill["digest"],
                           previous_manifest=skill["manifest"], manifest=source.manifest))

    def inspect_source(self, name):
        skill = self.detail(name)
        source = self._source_for(skill)
        previous = {item["path"]: item for item in skill["manifest"] or ()}
        latest = {item["path"]: item for item in source.manifest}
        return dict(skill_id=skill["skill_id"], source=skill["source"],
                    manifest=source.manifest, previous_manifest=skill["manifest"],
                    metadata=source.metadata, digest=source.digest,
                    review_sha256=self._source_review_digest(skill, source),
                    changed=skill["manifest"] != source.manifest,
                    added=sorted(latest.keys() - previous.keys()),
                    removed=sorted(previous.keys() - latest.keys()),
                    modified=sorted(path for path in latest.keys() & previous.keys()
                                    if latest[path] != previous[path]))

    def refresh(self, name, confirmed=False, expected_manifest=None):
        return self._refresh(name, confirmed, expected_manifest=expected_manifest)

    def refresh_reviewed(self, name, *, confirmed=False, review_sha256=None):
        if not review_sha256:
            raise ManagerError("更新登记快照前需要预览并明确确认")
        return self._refresh(name, confirmed, review_sha256=review_sha256)

    def _refresh(self, name, confirmed, *, expected_manifest=None, review_sha256=None):
        if confirmed is not True:
            raise ManagerError("更新登记快照前需要明确确认")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            skill = self.detail(name)
            source = self._source_for(skill)
            if expected_manifest is not None and source.manifest != expected_manifest:
                raise ManagerError("源文件在预览后发生变化，请重新检查")
            if review_sha256 is not None and review_sha256 != self._source_review_digest(skill, source):
                raise ManagerError("登记快照或源文件在预览后发生变化，请重新检查")
            self.db.execute("UPDATE skills SET metadata=?,instructions=?,digest=?,document_bytes=?,manifest=? "
                            "WHERE skill_id=?", (json.dumps(source.metadata, ensure_ascii=False),
                            source.instructions, source.digest, source.raw,
                            json.dumps(source.manifest, ensure_ascii=False), skill["skill_id"]))
            return self.detail(skill["skill_id"])

    def enable(self, name, enabled):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            skill = resolve_skill(self.db, name)
            self.db.execute("UPDATE skills SET enabled=? WHERE skill_id=?", (int(enabled), skill["skill_id"]))

    def unregister(self, name):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            skill_id = resolve_skill(self.db, name)["skill_id"]
            if "skill_id" in table_columns(self.db, "project_installations") and self.db.execute(
                    "SELECT 1 FROM project_installations WHERE skill_id=?", (skill_id,)).fetchone():
                raise ManagerError("仍有项目安装记录，请先卸载")
            self.db.execute("DELETE FROM skills WHERE skill_id=?", (skill_id,))

    def invoke(self, name):
        call_id = uuid.uuid4().hex
        skill = None
        problem = None
        mode = "指令接收"
        inputs = {"action": "读取已登记的指令"}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                skill = self.detail(name)
                name = skill["name"]
                if skill["digest"] == ADDITION_DOCUMENT:
                    mode, inputs = "可信加法 Mock", {"a": 2, "b": 3}
                if not skill["enabled"]:
                    raise ManagerError("Skill 已禁用")
            except ManagerError as exc:
                problem = str(exc)
            self.db.execute("INSERT INTO calls(id,name,utc,mode,input,status,error,skill_id) VALUES(?,?,?,?,?,?,?,?)",
                            (call_id, name, stamp(now()), mode, json.dumps(inputs),
                             "拒绝" if problem else "未完成", problem, skill["skill_id"] if skill is not None else None))
        if problem:
            return self.call_log(call_id)
        experiment_id = None
        output = None
        try:
            if mode == "可信加法 Mock":
                summary, code = run_addition(self.home / "audit")
                experiment_id = summary.get("experiment_id")
                if not isinstance(experiment_id, str) or not ID.fullmatch(experiment_id):
                    experiment_id = None
                    raise ManagerError("监督进程未提供实验编号：" + str(summary.get("error", "无完整回执")))
                output = verified_addition(self.home / "audit", experiment_id, summary, code)
            else:
                output = instruction_receipt(skill)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            problem = str(exc) or type(exc).__name__
        with self.db:
            self.db.execute("UPDATE calls SET status=?,output=?,error=?,experiment_id=? WHERE id=?",
                            ("失败" if problem else "成功", json.dumps(output, ensure_ascii=False),
                             problem, experiment_id, call_id))
        return self.call_log(call_id)

    def history(self):
        return [dict(r) for r in self.db.execute(
            "SELECT id,skill_id,name,utc,mode,status FROM calls ORDER BY rowid DESC")]

    def call_log(self, call_id):
        row = self.db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        if row is None:
            raise ManagerError("找不到调用日志")
        result = dict(row)
        result["input"] = json.loads(result["input"])
        result["output"] = json.loads(result["output"]) if result["output"] else None
        return result


def instruction_receipt(skill):
    """The local Mock Agent consumes the registered snapshot as inert text."""
    return {"name": skill["name"], "description": skill["metadata"]["description"][:160],
            "instruction_chars": len(skill["instructions"]), "excerpt": skill["instructions"][:160],
            "document_sha256": skill["digest"]}


def run_addition(store):
    command = [sys.executable, "-X", "utf8", "-I", "-S", str(Path(__file__).resolve().parents[1] / "main.py"),
               "run", "--case", "collaboration", "--store", str(store), "--quiet"]
    result = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=40,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not result.stdout.strip():
        raise ManagerError("未收到实验汇总：" + result.stderr.strip()[:200])
    summary = json.loads(result.stdout)
    if type(summary) is not dict:
        raise ManagerError("实验汇总格式错误")
    return summary, result.returncode


def verified_addition(store, run_id, receipt, code):
    if code or receipt.get("reason") != "completed":
        raise ManagerError("监督进程未正常完成：" + str(receipt.get("reason", code)))
    check = verify(store, run_id)
    summary = check["summary"]
    if (check.get("result_verified") is not True or check.get("publication_status") != "confirmed"
            or check.get("identity_status") != "bound_local_sessions" or summary != receipt
            or summary["manifest_hash"] != digest(DEFAULT.to_dict()) or summary["denied"] != 0
            or check["worker_outcome"] != "normal_exit"
            or type(summary["artifact"]) is not int or summary["artifact"] != 5):
        raise ManagerError("加法结果或审计核验不符合契约")
    return {"value": summary["artifact"], "verification": check["status"]}


