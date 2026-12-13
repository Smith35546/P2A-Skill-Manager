"""Explicit admissions and a read-only search interface for registered Skill snapshots."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3

from p2a.catalog_attachments import read_text_attachment, text_attachments
from p2a.project_skills import _directory_id, _project_key, project_root
from p2a.registry_identity import ensure_skill_identity, legacy_name_key, resolve_skill, table_columns
from p2a.skill_document import ManagerError, control_chars
from p2a.skill_profiles import ensure_profile_schema, snapshot_hash


EXCLUDED_IDS = ("stop-that-shit", "stop-that-shit:stop-that-shit", "p2a-skill-routing",
                "p2a-skill-dispatch:p2a-skill-routing")
MAX_ID_LENGTH = 240  # Legacy Skill names can expand under Unicode casefold.
MAX_CATEGORY_LENGTH = 80
MAX_QUERY_LENGTH = 1024
MAX_LIMIT = 100
MAX_OFFSET = 2**63 - 1
DEFAULT_SEARCH_LIMIT = 3
MAX_SEARCH_LIMIT = 5
MAX_SEARCH_BYTES = 8 * 1024
_NO_SEARCH_MATCH = ("No matching skills found. Rephrase the query once only if a materially different "
                    "search could help. Otherwise, stop searching and proceed with the native workflow.")

_EXCLUDED_SQL = ", ".join(f"'{name}'" for name in EXCLUDED_IDS)
_ADMISSIONS = """CREATE TABLE catalog_admissions(
    entry_id INTEGER PRIMARY KEY,
    skill_id TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    scope_project TEXT,
    scope_identity TEXT)"""
_SEARCH_COLUMNS = ("name", "description", "category", "summary", "capabilities", "scope", "when_to_use",
                   "tags", "instructions")
_SEARCH_SQL = ", ".join(_SEARCH_COLUMNS)
_INDEX_ROWS = f"INSERT INTO catalog_fts(rowid, {_SEARCH_SQL}) SELECT entry_id, {_SEARCH_SQL} FROM catalog_searchable"
_ELIGIBLE = f"""CREATE VIEW catalog_eligible AS
    SELECT a.entry_id, s.skill_id, s.name, s.name_key, s.source, a.category, a.scope_project, a.scope_identity,
           json_extract(s.metadata, '$.description') AS description, s.digest, s.manifest, s.instructions,
           p.profile_json, p.profile_source_hash, p.reference_paths
    FROM catalog_admissions AS a JOIN skills AS s ON s.skill_id=a.skill_id
    LEFT JOIN skill_profiles AS p ON p.skill_id=s.skill_id
    WHERE s.enabled=1 AND (a.scope_project='' OR (a.scope_project IS NOT NULL AND a.scope_identity IS NOT NULL))
          AND s.name_key NOT IN ({_EXCLUDED_SQL})"""
# Profile fields are explicitly selected. Registered instructions contribute only without a profile.
_POSITIVE_FIELDS = ("summary", "capabilities", "scope", "when_to_use", "tags")
_PROFILE_SEARCH_SQL = ", ".join(
    f"(SELECT group_concat(value, char(10)) FROM json_each(profile_json, '$.{field}') "
    f"WHERE type='text') AS {field}" for field in _POSITIVE_FIELDS)
_SEARCHABLE = f"""CREATE VIEW catalog_searchable AS
    SELECT entry_id, name, description, category, {_PROFILE_SEARCH_SQL},
           CASE WHEN profile_json IS NULL THEN instructions END AS instructions
    FROM catalog_eligible"""
_VISIBLE = f"""WITH visible AS (
    SELECT * FROM catalog_eligible WHERE name_key NOT IN ({_EXCLUDED_SQL})
    AND (scope_project='' OR (scope_project=? AND scope_identity=?))) """
_FIELDS = "entry.skill_id, entry.name, entry.source, entry.category, entry.description, entry.digest"
_PROFILE_FIELDS = "entry.profile_json, entry.profile_source_hash, entry.reference_paths, entry.manifest"
_CATEGORY_FILTER = "(? IS NULL OR entry.category=?)"
_CATALOG_ORDER = "entry.name_key, entry.source, entry.skill_id"
_STALE_WARNING = "调度档案基于较早的登记快照，请核对最新 Skill 正文与附件。"
_QUERY_PART = re.compile(r"[a-zA-Z0-9]+|[\u3400-\u9fff]+")
_QUERY_FILLER = frozenset(
    "and are can could for from have help how into need of one our please some "
    "that the their them these this those to use want was we were what when where which who will with would you your".split()
)
_TERM_EQUIVALENTS = {"源码": "代码"}
_EVIDENCE_FIELDS = ("name", "summary", "capabilities", "tags", "when_to_use", "description",
                    "scope", "category", "instructions")
_EVIDENCE_COLUMNS = ", ".join(f"catalog_fts.{field} AS evidence_{field}" for field in _EVIDENCE_FIELDS)
_CONTEXT_FIELDS = {"category", "instructions"}


def _schema_object(db, name, kind="table"):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type=? AND name=?", (kind, name)).fetchone() is not None


def _has_catalog(db):
    return _schema_object(db, "catalog_searchable", "view")


def _catalog_needs_install(db):
    view = db.execute("SELECT sql FROM sqlite_schema WHERE type='view' AND name='catalog_eligible'").fetchone()
    return view is None or view[0] != _ELIGIBLE or not _has_catalog(db)


def _sync_trigger(name, event, table, remove=None, insert=None):
    drop_sql = f"DELETE FROM catalog_fts WHERE {remove};" if remove is not None else ""
    add_sql = f"{_INDEX_ROWS} WHERE {insert};" if insert is not None else ""
    return f"CREATE TRIGGER {name} AFTER {event} ON {table} BEGIN {drop_sql} {add_sql} END"


def _install_exclusion_triggers(db):
    for event in ("INSERT", "UPDATE OF skill_id"):
        name = f"catalog_exclude_{event.split()[0].lower()}"
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
        db.execute(f"""CREATE TRIGGER {name} BEFORE {event} ON catalog_admissions
            WHEN EXISTS(SELECT 1 FROM skills WHERE skill_id=new.skill_id AND name_key IN ({_EXCLUDED_SQL}))
            BEGIN SELECT RAISE(ABORT, 'Excluded Skill'); END""")


def install_catalog_schema(db):
    """Install the catalog or update its exclusions in the caller's transaction."""
    if not _catalog_needs_install(db):
        return
    if _has_catalog(db):
        if not db.in_transaction:
            raise RuntimeError("Catalog exclusion migration requires an active transaction")
        db.execute("DROP VIEW catalog_eligible")
        db.execute(_ELIGIBLE)
        _install_exclusion_triggers(db)
        db.execute(f"""DELETE FROM catalog_fts WHERE rowid IN (
            SELECT a.entry_id FROM catalog_admissions a JOIN skills s USING(skill_id)
            WHERE s.name_key IN ({_EXCLUDED_SQL}))""")
        return
    ensure_profile_schema(db)
    if _schema_object(db, "catalog_admissions"):
        columns = {row[1] for row in db.execute("PRAGMA table_info(catalog_admissions)")}
        for column in ("scope_project", "scope_identity"):
            if column not in columns:
                # M4 admissions without a bound scope require explicit confirmation.
                db.execute(f"ALTER TABLE catalog_admissions ADD COLUMN {column} TEXT")
    else:
        db.execute(_ADMISSIONS)
    for name in ("catalog_admission_added", "catalog_admission_rescoped", "catalog_admission_removed",
                 "catalog_skill_updated", "catalog_skill_removed"):
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
    db.execute("DROP VIEW IF EXISTS catalog_eligible")
    db.execute("DROP TABLE IF EXISTS catalog_fts")
    db.execute(_ELIGIBLE)
    db.execute(_SEARCHABLE)
    db.execute(f"CREATE VIRTUAL TABLE catalog_fts USING fts5({_SEARCH_SQL}, tokenize='trigram')")
    db.execute("INSERT INTO catalog_fts(catalog_fts, rank) VALUES('secure-delete', 1)")

    _install_exclusion_triggers(db)
    for event, suffix, remove, insert in (
        ("INSERT", "added", None, "entry_id=new.entry_id"),
        ("UPDATE", "rescoped", "rowid=old.entry_id", "entry_id=new.entry_id"),
        ("DELETE", "removed", "rowid=old.entry_id", None),
    ):
        db.execute(_sync_trigger(f"catalog_admission_{suffix}", event, "catalog_admissions", remove, insert))
    lookup = "rowid=(SELECT entry_id FROM catalog_admissions WHERE skill_id=old.skill_id)"
    db.execute(_sync_trigger("catalog_skill_updated", "UPDATE", "skills", lookup, "entry_id IN "
                             "(SELECT entry_id FROM catalog_admissions WHERE skill_id=new.skill_id)"))
    db.execute("""CREATE TRIGGER catalog_skill_removed AFTER DELETE ON skills BEGIN
        DELETE FROM catalog_admissions WHERE skill_id=old.skill_id;
        DELETE FROM skill_profiles WHERE skill_id=old.skill_id;
    END""")
    for event, key in (("INSERT", "new"), ("UPDATE", "new"), ("DELETE", "old")):
        by_skill = f"(SELECT entry_id FROM catalog_admissions WHERE skill_id={key}.skill_id)"
        db.execute(_sync_trigger(f"catalog_profile_{event.lower()}", event, "skill_profiles",
                                 f"rowid={by_skill}", f"entry_id={by_skill}"))
    db.execute(_INDEX_ROWS)


class CatalogScopeError(ManagerError):
    """The explicitly selected project cannot be used for this catalog."""


class AmbiguousSkill(ManagerError):
    """A legacy name resolved to multiple Skills in the visible scope."""

    def __init__(self, candidates):
        super().__init__("Skill 名称有歧义，请使用 Skill ID")
        self.candidates = [dict(row) for row in candidates]


def _checked_text(value, field, max_length, *, multiline=False):
    if multiline and isinstance(value, str) and len(value) <= max_length:
        value = value.replace("\r\n", "\n")
    if (not isinstance(value, str) or not value.strip() or len(value) > max_length
            or control_chars(value) or (not multiline and any(char in value for char in "\n\t"))):
        raise ManagerError(f"{field} 必须是 1–{max_length} 个字符的非空文本")
    return value.strip()


def _checked_id(skill_id):
    return _checked_text(skill_id, "Skill ID", MAX_ID_LENGTH)


def _checked_category(category):
    return _checked_text(category, "分类", MAX_CATEGORY_LENGTH)


def _checked_page(limit, offset, *, maximum=MAX_LIMIT):
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ManagerError(f"数量上限必须是 1–{maximum} 的整数")
    if type(offset) is not int or not 0 <= offset <= MAX_OFFSET:
        raise ManagerError(f"偏移量必须是 0–{MAX_OFFSET} 的整数")


def _page_result(rows, key, limit, offset):
    result = {key: [dict(row) for row in rows[:limit]]}
    if len(rows) > limit:
        result["next_offset"] = offset + limit
    return result


def _decision(row, *, show_global=True):
    row = dict(row)
    project = row.pop("scope_project", None)
    if row["name"].casefold() in EXCLUDED_IDS:
        state = "excluded"
    else:
        state = "pending" if project is None else "admitted"
    result = dict(row, enabled=bool(row["enabled"]), state=state)
    if project:
        result.update(scope="project", project=project)
    elif project == "" and show_global:
        result["scope"] = "global"
    elif project is None and state == "pending" and row["category"] is not None:
        result["scope"] = "unconfirmed"
    return result


def _preview(value, limit=180):
    line = " ".join(value.split())
    if len(line) <= limit:
        return line, False
    return line[:limit - 1] + "…", True


def _profile_status(row):
    if row["profile_json"] is None:
        return {"profile_status": "missing"}
    current = snapshot_hash(row["digest"], row["manifest"], row["reference_paths"])
    if current == row["profile_source_hash"]:
        return {"profile_status": "fresh"}
    return {"profile_status": "stale", "warning": _STALE_WARNING}


def _identity_fields(row):
    return {key: row[key] for key in ("skill_id", "name", "source", "category")}


def _search_card(row, reason):
    profile = json.loads(row["profile_json"]) if row["profile_json"] is not None else {}
    summary, summary_truncated = _preview(profile.get("summary") or row["description"])
    result = dict(_identity_fields(row), summary=summary)
    result["match_reason"] = reason
    truncated = ["summary"] if summary_truncated else []
    result.update(_profile_status(row), digest=row["digest"])
    if row["profile_json"] is None:
        result["match_basis"] = "unconfirmed_text"
    for key in ("capabilities", "when_to_use", "when_not_to_use", "limitations", "dependencies"):
        items = profile.get(key)
        if items:
            previews = [_preview(item, 90) for item in items[:2]]
            result[key] = [text for text, _ in previews]
            if len(items) > 2 or any(shortened for _, shortened in previews):
                truncated.append(key)
    if truncated:
        result["truncated_fields"] = truncated
    return result


def _search_result(matches, limit, offset):
    result = {"skills": []}
    if not matches and offset == 0:
        result["message"] = _NO_SEARCH_MATCH
    for row, reason in matches[:limit]:
        result["skills"].append(_search_card(row, reason))
        candidate_page = dict(result, next_offset=offset + len(result["skills"]))
        if len(json.dumps(candidate_page, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_SEARCH_BYTES:
            result["skills"].pop()
            break
    if len(matches) > len(result["skills"]):
        result["next_offset"] = offset + len(result["skills"])
    return result


def _fts_term(term):
    return '"' + term.replace('"', '""') + '"'


def _evidence(row):
    return [(field, (row[f"evidence_{field}"] or "").casefold()) for field in _EVIDENCE_FIELDS]


def _reason(hits):
    return "; ".join(f"{field}: {_preview(term, 40)[0]}" for field, term in hits[:2])


def _literal_reason(row, tokens):
    hits = [(field, token.casefold()) for field, value in _evidence(row)
            for token in tokens if token.casefold() in value]
    return _reason(hits)


def _positive_literal_terms(row, terms):
    positive = [value for field, value in _evidence(row) if field not in _CONTEXT_FIELDS]
    return {term for term in terms if any(term in value for value in positive)}


def _word_forms(word):
    """Match common plural endings without equating domain terms."""
    yield word
    if len(word) < 3 or not word.isalpha():
        return
    if len(word) >= 5 and word.endswith("ies"):
        yield word[:-3] + "y"
    elif len(word) >= 5 and word.endswith(("ches", "shes", "xes", "zes", "sses")):
        yield word[:-2]
    elif len(word) >= 5 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        yield word[:-1]
    elif word.endswith("y") and word[-2] not in "aeiou":
        yield word[:-1] + "ies"
    elif word.endswith(("ch", "sh", "x", "z", "ss")):
        yield word + "es"
    else:
        yield word + "s"


def _query_terms(query):
    """Find searchable spans in prose while keeping literal query syntax strict."""
    original = query.split()
    if any(char in query for char in '"%_\\') or {"AND", "OR", "NOT", "NEAR"}.intersection(original):
        return (), ()
    if query.isascii() and len(original) < 2:
        return (), ()
    parts = list(_QUERY_PART.finditer(query))
    if len(parts) < 2 and (not parts or parts[0][0].isascii()):
        return (), ()
    terms = []
    short_han = []
    normalized = False
    min_han = 2 if any(part[0].isascii() and len(part[0]) >= 3 for part in parts) else 3
    for part in parts:
        value = part[0].casefold()
        start, end = part.span()
        if value.isascii():
            if value not in _QUERY_FILLER and (len(value) >= 3 or part[0].isupper()):
                terms.append((start, end, value, False))
        elif len(value) == 2:
            short_han.append((start, end))
            terms.append((start, end, value, True))
            if value in _TERM_EQUIVALENTS:
                normalized = True
                terms.append((start, end, _TERM_EQUIVALENTS[value], True))
        else:
            for first in range(len(value) - min_han + 1):
                for last in range(first + min_han, min(first + 8, len(value)) + 1):
                    terms.append((start + first, start + last, value[first:last], True))
    return terms, short_han if normalized else ()


def _supplement_evidence(row, terms, required):
    values = [(field, text, set(_QUERY_PART.findall(text))) for field, text in _evidence(row)]
    hits = []
    for start, end, term, han in terms:
        forms = () if han else tuple(_word_forms(term))
        for field, value, words in values:
            matched = (term if term in value else None) if han else next(
                (form for form in forms if form in words), None)
            if matched:
                hits.append((start, end, field, term, matched, han))
                break
    # A prose fragment contributes once even if its shorter shingles also match.
    chosen = []
    occupied = set()
    seen = set()
    for start, end, field, term, matched, han in sorted(hits, key=lambda hit: -(hit[1] - hit[0])):
        span = set(range(start, end))
        if term not in seen and not occupied.intersection(span):
            chosen.append((field, matched, han))
            occupied.update(span)
            seen.add(term)
    if not all(set(range(start, end)) <= occupied for start, end in required):
        return None
    if not chosen:
        return None
    strong = any((han and len(term) >= 4 and field not in _CONTEXT_FIELDS)
                 or (len(term) >= 3 and field == "name" and term == row["name"].casefold())
                 for field, term, han in chosen)
    if len(chosen) < 2 and not strong:
        return None
    if all(field in _CONTEXT_FIELDS for field, _, _ in chosen):
        return None
    score = sum(len(term) if han else 3 for _, term, han in chosen)
    return strong, score, _reason([(field, term) for field, term, _ in chosen])


def _full_profile(row):
    if row["profile_json"] is None:
        return None
    return dict(json.loads(row["profile_json"]), **_identity_fields(row),
                profile_source_hash=row["profile_source_hash"], reference_paths=json.loads(row["reference_paths"]))


class Catalog:
    def __init__(self, store, *, writable=False, project=None):
        self.home = Path(store).resolve()
        path = self.home / "manager.sqlite3"
        if not path.is_file():
            raise ManagerError("管理数据库不存在")
        mode = "rw" if writable else "ro"
        self.db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("casefold", 1, str.casefold, deterministic=True)
        self.writable = writable
        self._project_key = None
        self._project_identity = None
        try:
            if project is not None:
                root, identity = self._resolve_project(project)
                self._project_key = _project_key(root)
                self._project_identity = identity
            if writable and _catalog_needs_install(self.db):
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    ensure_skill_identity(self.db)
                    install_catalog_schema(self.db)
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def _has_table(self, name):
        return _schema_object(self.db, name)

    def _registered_project_path(self, key):
        if self._has_table("projects"):
            row = self.db.execute("SELECT project, hidden FROM projects WHERE project_key=?", (key,)).fetchone()
            if row is not None:
                return None if row["hidden"] else row["project"]
        if self._has_table("project_installations"):
            return self.db.execute(
                "SELECT MIN(project) FROM project_installations WHERE project_key=?", (key,)).fetchone()[0]
        return None

    def _resolve_project(self, project, *, registered_key=None):
        try:
            key = registered_key
            if key is None:
                key = _project_key(project_root(self, project))
            registered_path = self._registered_project_path(key)
            if registered_path is None:
                raise CatalogScopeError("项目目录未登记或已隐藏")
            root = project_root(self, registered_path)
            if _project_key(root) != key:
                raise CatalogScopeError("项目目录与登记路径不符")
            with os.scandir(root) as entries:
                next(entries, None)
            return root, json.dumps(_directory_id(root.stat()))
        except CatalogScopeError:
            raise
        except (ManagerError, OSError, TypeError) as exc:
            raise CatalogScopeError("项目目录缺失或无法访问") from exc

    @contextmanager
    def _visible_snapshot(self):
        # Check the local registry and read eligible rows in the same SQLite snapshot.
        with self.db:
            self.db.execute("BEGIN")
            if self._project_key is not None:
                _, identity = self._resolve_project(None, registered_key=self._project_key)
                if identity != self._project_identity:
                    raise CatalogScopeError("项目目录身份已改变")
            yield _has_catalog(self.db)

    def _select_visible(self, statement, parameters):
        return self.db.execute(
            _VISIBLE + statement, (self._project_key, self._project_identity, *parameters)).fetchall()

    def _visible_rows(self, statement, parameters):
        with self._visible_snapshot() as ready:
            if not ready:
                return []
            return self._select_visible(statement, parameters)

    def list_skill_catalog(self, category=None, limit=50, *, offset=0, page=False):
        category = None if category is None else _checked_category(category)
        _checked_page(limit, offset)
        rows = self._visible_rows(
            "SELECT entry.skill_id, entry.name, entry.source, entry.category, entry.description "
            f"FROM visible AS entry WHERE {_CATEGORY_FILTER} "
            f"ORDER BY {_CATALOG_ORDER} LIMIT ? OFFSET ?", (category, category, limit + bool(page), offset))
        cards = [dict(_identity_fields(row), summary=_preview(row["description"])[0]) for row in rows]
        result = _page_result(cards, "skills", limit, offset)
        return result if page else result["skills"]

    def search_skills(self, query, category=None, limit=DEFAULT_SEARCH_LIMIT, *, offset=0, page=False):
        tokens = _checked_text(query, "查询", MAX_QUERY_LENGTH, multiline=True).split()
        category = None if category is None else _checked_category(category)
        if type(limit) is int:
            limit = min(limit, MAX_SEARCH_LIMIT)
        _checked_page(limit, offset, maximum=MAX_SEARCH_LIMIT)
        indexed = [_fts_term(token) for token in tokens if len(token) >= 3]
        short = {token.casefold() for token in tokens if len(token) < 3}
        conditions = [_CATEGORY_FILTER]
        parameters = [category, category]
        order = _CATALOG_ORDER
        if indexed:
            conditions.append("catalog_fts MATCH ?")
            parameters.append(" AND ".join(indexed))
            order = "catalog_fts.rank, " + order
        if short:
            # Trigrams cannot find one- or two-character literals.
            text_match = " OR ".join(f"instr(casefold(COALESCE(catalog_fts.{column}, '')), term.value)"
                                     for column in _SEARCH_COLUMNS)
            conditions.append(
                f"NOT EXISTS (SELECT 1 FROM json_each(?) AS term WHERE NOT ({text_match}))")
            parameters.append(json.dumps(sorted(short)))
        select = (f"SELECT {_FIELDS}, {_PROFILE_FIELDS}, {_EVIDENCE_COLUMNS} FROM visible AS entry "
                  "JOIN catalog_fts ON catalog_fts.rowid=entry.entry_id")
        strict = f"{select} WHERE {' AND '.join(conditions)}"
        ordered = f"{strict} ORDER BY entry.name_key=? DESC, {order}"
        ordered_parameters = (*parameters, " ".join(tokens).casefold())
        terms, required = _query_terms(query)
        literal_terms = {token.casefold() for token in tokens}
        size = limit + bool(page)
        matches = []
        with self._visible_snapshot() as ready:
            if ready:
                if terms:
                    rows = self._select_visible(ordered, ordered_parameters)
                    matches = [(row, _literal_reason(row, tokens)) for row in rows]
                    # A literal hit supported by body or category alone on a query term
                    # cannot block a candidate that corroborates that term in positive fields.
                    gap = literal_terms.difference(*(_positive_literal_terms(row, literal_terms) for row in rows))
                    if not rows or gap:
                        gap_forms = {form for term in gap for form in _word_forms(term)}
                        gap_forms.update(_TERM_EQUIVALENTS[term] for term in gap if term in _TERM_EQUIVALENTS)
                        combined = self._supplement_search(terms, required, select, category,
                                                           gap_forms if rows else ())
                        supplemented = {row["skill_id"] for row, _ in combined}
                        combined.extend(match for match in matches if match[0]["skill_id"] not in supplemented)
                        matches = combined
                    matches = matches[offset:offset + size]
                else:
                    rows = self._select_visible(f"{ordered} LIMIT ? OFFSET ?", (*ordered_parameters, size, offset))
                    matches = [(row, _literal_reason(row, tokens)) for row in rows]
        result = _search_result(matches, limit, offset)
        return result if page else result["skills"]

    def _supplement_search(self, terms, required, select, category, gap_forms):
        probes = sorted({form for start, end, term, han in terms if not han or end - start <= 3
                         for form in ((term,) if han else _word_forms(term))})
        indexed = " OR ".join(_fts_term(term) for term in probes if len(term) >= 3)
        short = json.dumps([term for term in probes if len(term) < 3], ensure_ascii=False)
        short_match = " OR ".join(f"instr(casefold(COALESCE(catalog_fts.{field}, '')), value)"
                                  for field in _EVIDENCE_FIELDS)
        rows = self._select_visible(
            f"{select} WHERE {_CATEGORY_FILTER} AND "
            "(catalog_fts.rowid IN (SELECT rowid FROM catalog_fts WHERE catalog_fts MATCH ?) "
            f"OR EXISTS (SELECT 1 FROM json_each(?) WHERE {short_match})) ORDER BY {_CATALOG_ORDER}",
            (category, category, indexed or '""', short),
        )
        scored = []
        for row in rows:
            if gap_forms and not _positive_literal_terms(row, gap_forms):
                continue
            evidence = _supplement_evidence(row, terms, required)
            if evidence:
                strong, score, reason = evidence
                scored.append((strong, score, row, reason))
        scored.sort(key=lambda match: match[:2], reverse=True)
        anchored = any(strong for strong, _, _, _ in scored)
        return [(row, reason) for strong, _, row, reason in scored if strong or not anchored]

    def list_categories(self, limit=50, *, offset=0):
        _checked_page(limit, offset)
        rows = self._visible_rows(
            "SELECT category, count(*) AS count FROM visible GROUP BY category ORDER BY category LIMIT ? OFFSET ?",
            (limit + 1, offset))
        return _page_result(rows, "categories", limit, offset)

    def get_skill_content(self, skill_id, *, attachment=None, include_profile=False):
        skill_id = _checked_id(skill_id)
        if attachment is not None and (not isinstance(attachment, str) or not attachment):
            raise ManagerError("附件路径必须是非空文本")
        if type(include_profile) is not bool:
            raise ManagerError("include_profile 必须为布尔值")
        with self._visible_snapshot() as ready:
            if not ready:
                return None
            matches = self._select_visible(
                "SELECT skill_id, source FROM visible WHERE skill_id=? OR name_key=? "
                "ORDER BY skill_id != ?, source, skill_id", (skill_id, legacy_name_key(skill_id), skill_id))
            if not matches:
                return None
            selected_id = matches[0]["skill_id"]
            if selected_id != skill_id and len(matches) > 1:
                raise AmbiguousSkill(matches)
            row, = self._select_visible(
                f"SELECT {_FIELDS}, {_PROFILE_FIELDS}, entry.instructions, s.folder FROM visible AS entry "
                "JOIN skills AS s ON s.skill_id=entry.skill_id WHERE entry.skill_id=?", (selected_id,))
        manifest = row["manifest"]
        attachments = text_attachments(json.loads(manifest) if manifest is not None else None)
        profile = dict(_profile_status(row), profile=_full_profile(row)) if include_profile else {}
        if attachment is not None:
            entry = next((entry for entry in attachments if entry["path"] == attachment), None)
            if entry is None:
                return None
            try:
                return dict(skill_id=selected_id, attachment=read_text_attachment(row["folder"], entry), **profile)
            except (ManagerError, OSError):
                return None
        content = dict(_identity_fields(row), description=row["description"], digest=row["digest"],
                       instructions=row["instructions"], **_profile_status(row))
        content.update(profile)
        content["metadata"] = {"name": content["name"], "description": content["description"]}
        if attachments:
            content["attachments"] = attachments
        return content

    def decisions(self):
        identity = "skill_id" in table_columns(self.db, "skills")
        key = "s.skill_id" if identity else "s.name_key"
        source = ", s.source" if identity else ""
        fields = f"{key} AS skill_id, s.name, s.enabled{source}"
        admission = table_columns(self.db, "catalog_admissions")
        if admission:
            scope = "a.scope_project" if "scope_project" in admission else "NULL AS scope_project"
            query = (f"SELECT {fields}, a.category, {scope} "
                     f"FROM skills AS s LEFT JOIN catalog_admissions AS a ON a.skill_id={key}")
        else:
            query = f"SELECT {fields}, NULL AS category FROM skills AS s"
        rows = self.db.execute(query + " ORDER BY s.name_key, skill_id")
        return [_decision(row) for row in rows]

    def _require_writable(self):
        if not self.writable:
            raise ManagerError("当前技能目录为只读")

    def admit(self, skill_id, category, *, project=None):
        self._require_writable()
        skill_id = _checked_id(skill_id)
        category = _checked_category(category)
        if skill_id.casefold() in EXCLUDED_IDS:
            raise ManagerError("该 Skill 已排除，不能加入目录")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = resolve_skill(self.db, skill_id)
            if row["name_key"] in EXCLUDED_IDS:
                raise ManagerError("该 Skill 已排除，不能加入目录")
            root, identity = self._resolve_project(project) if project is not None else (None, None)
            self.db.execute(
                "INSERT INTO catalog_admissions(skill_id, category, scope_project, scope_identity) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(skill_id) DO UPDATE SET category=excluded.category, "
                "scope_project=excluded.scope_project, scope_identity=excluded.scope_identity",
                (row["skill_id"], category, "" if root is None else _project_key(root), identity))
            decision = {key: row[key] for key in ("skill_id", "name", "source", "enabled")}
            return _decision(dict(decision, category=category, scope_project="" if root is None else str(root)),
                             show_global=False)

    def hold(self, skill_id):
        self._require_writable()
        skill_id = _checked_id(skill_id)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = resolve_skill(self.db, skill_id)
            self.db.execute("DELETE FROM catalog_admissions WHERE skill_id=?", (row["skill_id"],))
            decision = {key: row[key] for key in ("skill_id", "name", "source", "enabled")}
            return _decision(dict(decision, category=None))
