"""Stable local Skill identities and the upgrade from name-based ownership."""

from pathlib import Path
import re
from uuid import uuid4

from p2a.skill_document import ManagerError, safe_component


_SKILLS_SCHEMA = """CREATE TABLE skills(
    skill_id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL, name_key TEXT NOT NULL,
    folder TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    metadata TEXT NOT NULL, instructions TEXT NOT NULL, digest TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0, document_bytes BLOB, manifest TEXT)"""
_LEGACY_CATALOG_TRIGGERS = (
    "catalog_admission_added", "catalog_admission_rescoped", "catalog_admission_removed",
    "catalog_skill_updated", "catalog_skill_removed",
)
_SKILL_ID = re.compile(r"sk-[0-9a-f]{32}", re.IGNORECASE | re.ASCII)


def table_columns(db, table):
    return {row[1] for row in db.execute("SELECT * FROM pragma_table_info(?)", (table,))}


def new_skill_id():
    return f"sk-{uuid4().hex}"


def legacy_name_key(selector):
    # An unavailable stable ID must never select a Skill with the same name.
    return None if _SKILL_ID.fullmatch(selector) else selector.casefold()


def source_label(folder, label=None):
    if label is None:
        return Path(folder).name or "本地目录"
    if not isinstance(label, str) or not label.strip() or len(label) > 255:
        raise ManagerError("来源标签必须是 1–255 个字符的非空文本")
    safe_component(label)
    return label


def resolve_skill(db, selector):
    row = db.execute("SELECT * FROM skills WHERE skill_id=?", (selector,)).fetchone()
    if row is not None:
        return row
    rows = db.execute("SELECT * FROM skills WHERE name_key=? LIMIT 2", (legacy_name_key(selector),)).fetchall()
    if not rows:
        raise ManagerError("Skill 未注册")
    if len(rows) > 1:
        raise ManagerError("Skill 名称有歧义，请使用 Skill ID")
    return rows[0]


def _move_legacy_skills(db, columns, has_catalog):
    if has_catalog:
        for name in _LEGACY_CATALOG_TRIGGERS:
            db.execute(f"DROP TRIGGER IF EXISTS {name}")
        db.execute("DROP VIEW IF EXISTS catalog_eligible")
    db.execute("ALTER TABLE skills RENAME TO skills_legacy_identity")
    db.execute(_SKILLS_SCHEMA)
    document = "document_bytes" if "document_bytes" in columns else "NULL"
    manifest = "manifest" if "manifest" in columns else "NULL"
    legacy = db.execute(f"""SELECT name,name_key,folder,path_key,metadata,instructions,digest,enabled,
                                 {document},{manifest} FROM skills_legacy_identity ORDER BY rowid""")
    db.executemany("""INSERT INTO skills(skill_id,source,name,name_key,folder,path_key,
                         metadata,instructions,digest,enabled,document_bytes,manifest)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                   ((new_skill_id(), source_label(row[2]), *row) for row in legacy))


def ensure_skill_identity(db):
    """Upgrade the registry in the caller's active write transaction."""
    if not db.in_transaction:
        raise RuntimeError("Skill identity migration requires an active transaction")
    columns = table_columns(db, "skills")
    migrating = bool(columns) and "skill_id" not in columns
    has_catalog = migrating and bool(table_columns(db, "catalog_admissions"))
    if migrating:
        _move_legacy_skills(db, columns, has_catalog)
    elif not columns:
        db.execute(_SKILLS_SCHEMA)
    db.execute("CREATE INDEX IF NOT EXISTS skills_name_key ON skills(name_key)")

    installation_columns = table_columns(db, "project_installations")
    if installation_columns and "skill_id" not in installation_columns:
        db.execute("ALTER TABLE project_installations ADD COLUMN skill_id TEXT")
        if migrating:
            # M3 recorded the exact canonical name while names were unique.
            db.execute("""UPDATE project_installations SET skill_id=(
                SELECT skill_id FROM skills WHERE skills.name=project_installations.name)""")
        db.execute("""CREATE UNIQUE INDEX project_installations_skill_project
                      ON project_installations(skill_id, project_key)""")
    call_columns = table_columns(db, "calls")
    if call_columns and "skill_id" not in call_columns:
        # Name and digest alone cannot identify historical registrations.
        db.execute("ALTER TABLE calls ADD COLUMN skill_id TEXT")
    if has_catalog:
        db.execute("""UPDATE catalog_admissions SET skill_id=(
            SELECT skill_id FROM skills WHERE skills.name_key=catalog_admissions.skill_id)
            WHERE EXISTS (SELECT 1 FROM skills WHERE skills.name_key=catalog_admissions.skill_id)""")
        from p2a.catalog import install_catalog_schema
        install_catalog_schema(db)
    if migrating:
        db.execute("DROP TABLE skills_legacy_identity")
