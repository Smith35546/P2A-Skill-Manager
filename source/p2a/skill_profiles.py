"""Structured descriptions tied to a confirmed Skill snapshot, not its live source."""
from __future__ import annotations

import json

from p2a.catalog_attachments import read_text_attachment, text_attachments
from p2a.contracts import digest
from p2a.registry_identity import resolve_skill
from p2a.skill_document import ManagerError, control_chars, read_source


TEXT_FIELDS = ("summary", "scope", "expected_output")
LIST_FIELDS = ("capabilities", "when_to_use", "when_not_to_use", "limitations", "dependencies", "tags")
PROFILE_FIELDS = TEXT_FIELDS + LIST_FIELDS
PROFILE_FILE_LIMIT = 64 * 1024


def ensure_profile_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS skill_profiles(
        skill_id TEXT PRIMARY KEY NOT NULL,
        profile_json TEXT NOT NULL,
        profile_source_hash TEXT NOT NULL,
        reference_paths TEXT NOT NULL)""")


def _as_list(value):
    return json.loads(value) if isinstance(value, str) else (value or [])


def snapshot_hash(document_digest, manifest, reference_paths):
    """Hash the confirmed document and the particular resources the profile uses."""
    resources = {item["path"]: item["sha256"] for item in _as_list(manifest)}
    references = sorted(set(_as_list(reference_paths)))
    return digest({"document": document_digest, "raw_document": resources.get("SKILL.md"),
                   "references": [(path, resources.get(path)) for path in references]})


def _checked_text(value, limit, field):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or control_chars(value):
        raise ManagerError(f"档案字段 {field} 需要最多 {limit} 字符的有效文本")
    return value.strip()


def _profile_fields(fields):
    if not isinstance(fields, dict) or fields.keys() - set(PROFILE_FIELDS):
        raise ManagerError("档案 JSON 包含未知字段或格式无效")
    result = {}
    for key in PROFILE_FIELDS:
        value = fields.get(key)
        if value is None:
            result[key] = None
        elif key in TEXT_FIELDS:
            result[key] = _checked_text(value, 1000, key)
        else:
            if not isinstance(value, list) or len(value) > 16:
                raise ManagerError(f"档案字段 {key} 需要最多 16 项的文本列表")
            result[key] = [_checked_text(item, 480, key) for item in value]
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > PROFILE_FILE_LIMIT:
        raise ManagerError("档案内容超过 64 KiB")
    return result


def _reference_entries(skill, reference_paths):
    available = {item["path"]: item for item in text_attachments(_as_list(skill["manifest"]))}
    if any(path not in available for path in reference_paths):
        raise ManagerError("参考文件须来自已确认登记的文本附件清单")
    return [available[path] for path in sorted(set(reference_paths))]


def profile_evidence(db, selector, reference_paths=()):
    """Show the approved text on which a person can base a profile."""
    skill = resolve_skill(db, selector)
    entries = _reference_entries(skill, reference_paths)
    references = [read_text_attachment(skill["folder"], entry) for entry in entries]
    return {"skill_id": skill["skill_id"], "name": skill["name"], "source": skill["source"],
            "instructions": skill["instructions"], "references": references,
            "profile_source_hash": snapshot_hash(skill["digest"], skill["manifest"], reference_paths)}


def save_profile(db, selector, fields, *, reference_paths=(), expected_hash):
    data = _profile_fields(fields)
    with db:
        db.execute("BEGIN IMMEDIATE")
        skill = resolve_skill(db, selector)
        _reference_entries(skill, reference_paths)
        reviewed = snapshot_hash(skill["digest"], skill["manifest"], reference_paths)
        if expected_hash != reviewed:
            raise ManagerError("已确认登记快照与档案预览不符，请重新核对正文与参考文件")
        db.execute("""INSERT INTO skill_profiles(skill_id,profile_json,profile_source_hash,reference_paths)
            VALUES(?,?,?,?) ON CONFLICT(skill_id) DO UPDATE SET profile_json=excluded.profile_json,
            profile_source_hash=excluded.profile_source_hash, reference_paths=excluded.reference_paths""",
                   (skill["skill_id"], json.dumps(data, ensure_ascii=False), reviewed,
                    json.dumps(sorted(set(reference_paths)), ensure_ascii=False)))
        return show_profile(db, skill["skill_id"])


def show_profile(db, selector):
    skill = resolve_skill(db, selector)
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='skill_profiles'").fetchone():
        return {"skill_id": skill["skill_id"], "profile_status": "missing", "profile": None}
    row = db.execute("SELECT * FROM skill_profiles WHERE skill_id=?", (skill["skill_id"],)).fetchone()
    if row is None:
        return {"skill_id": skill["skill_id"], "profile_status": "missing", "profile": None}
    category = db.execute("SELECT category FROM catalog_admissions WHERE skill_id=?", (skill["skill_id"],)).fetchone()
    current = snapshot_hash(skill["digest"], skill["manifest"], row["reference_paths"])
    return {"skill_id": skill["skill_id"], "profile_status": "fresh" if current == row["profile_source_hash"] else "stale",
            "registered_source_hash": current, "profile": {
                "skill_id": skill["skill_id"], "name": skill["name"], "source": skill["source"],
                "category": category["category"] if category is not None else None,
                **json.loads(row["profile_json"]), "profile_source_hash": row["profile_source_hash"],
                "reference_paths": json.loads(row["reference_paths"]),
            }}


def check_profile_source(db, selector):
    """Compare the live source only on explicit local request."""
    skill = resolve_skill(db, selector)
    status = show_profile(db, skill["skill_id"])
    profile = status["profile"]
    paths = profile["reference_paths"] if profile else []
    current = snapshot_hash(skill["digest"], skill["manifest"], paths)
    live = read_source(skill["folder"])
    status.update(
        registered_source_hash=current,
        disk_source_hash=snapshot_hash(live.digest, live.manifest, paths),
        disk_source_changed=live.digest != skill["digest"] or live.manifest != _as_list(skill["manifest"]),
    )
    return status
