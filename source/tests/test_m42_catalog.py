"""Verify scope-safe identity and bounded, profile-backed catalog searches."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from p2a.catalog import AmbiguousSkill, Catalog, MAX_SEARCH_BYTES
from p2a.manager import Manager, ManagerError
from p2a.skill_profiles import save_profile, snapshot_hash


class M42CatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.store = self.root / "manager"
        self.manager = self.enterContext(Manager(self.store))
        self.editor = self.enterContext(Catalog(self.store, writable=True))
        self.reader = self.enterContext(Catalog(self.store))

    def skill(self, name, label, *, body="Approved instructions.", description="Registered description.",
              category="办公", admit=True, enabled=True, project=None):
        folder = self.root / f"source-{len(self.manager.skills())}"
        folder.mkdir()
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n",
                                         encoding="utf-8")
        skill = self.manager.register(folder, source=label)
        skill_id = skill["skill_id"]
        self.manager.enable(skill_id, enabled)
        if admit:
            self.editor.admit(skill_id, category, project=project)
        return skill_id, folder

    def profile(self, skill_id, **fields):
        skill = self.manager.detail(skill_id)
        review = snapshot_hash(skill["digest"], skill["manifest"], [])
        return save_profile(self.editor.db, skill_id, fields, expected_hash=review)

    def test_legacy_name_ambiguity_contains_only_visible_sources(self):
        project = self.root / "Project"
        other = self.root / "Other"
        for directory in (project, other):
            directory.mkdir()
            self.manager.add_project(directory)
        first, _ = self.skill("receipt", "A", body="Common search alpha.")
        second, _ = self.skill("receipt", "B", body="Common search beta.", project=project)
        disabled, _ = self.skill("receipt", "Hidden disabled", enabled=False)
        pending, _ = self.skill("receipt", "Hidden pending", admit=False)
        third, _ = self.skill("receipt", "C", body="Common search gamma.", project=other)

        self.assertEqual(self.reader.get_skill_content("RECEIPT")["skill_id"], first)
        self.assertEqual(self.reader.get_skill_content(first)["source"], "A")
        with Catalog(self.store, project=project) as scoped:
            for attachment in (None, "references/guide.md"):
                with self.assertRaises(AmbiguousSkill) as caught:
                    scoped.get_skill_content("RECEIPT", attachment=attachment)
                self.assertEqual(caught.exception.candidates,
                                 [{"skill_id": first, "source": "A"}, {"skill_id": second, "source": "B"}])
            self.assertEqual(scoped.get_skill_content(second)["instructions"], "Common search beta.")
            self.assertEqual({row["skill_id"] for row in scoped.search_skills("common search")}, {first, second})
            for unavailable in (disabled, pending, third):
                self.assertIsNone(scoped.get_skill_content(unavailable))
        self.assertEqual(self.reader.list_categories(), {"categories": [{"category": "办公", "count": 1}]})
        self.skill(first, "Name collides with ID")
        self.assertEqual(self.reader.get_skill_content(first)["name"], "receipt")
        self.manager.enable(first, False)
        self.assertIsNone(self.reader.get_skill_content(first))
        self.assertIsNone(self.reader.get_skill_content(first.upper()))
        self.manager.unregister(first)
        self.assertIsNone(self.reader.get_skill_content(first))
        with self.assertRaises(ManagerError):
            self.manager.detail(first)

    def test_search_uses_positive_profile_fields_and_labels_text_only_fallback(self):
        main, _ = self.skill("receipts", "Workshop", body="Profiled-body-only-token")
        fallback, _ = self.skill("notes", "Other", body="Legacy-body-only-token")
        self.profile(main, summary="季度财务", capabilities=["分拣 receipts"], scope="Archive management",
                     when_to_use=["核对凭证"], tags=["Shelf"], when_not_to_use=["blockedphrase", "拒绝"],
                     limitations=["limitationphrase", "限"], dependencies=["dependencyphrase"],
                     expected_output="output-only")
        for query in ("Archive 分拣 Shelf", "季度 核对 Archive", "receipts Shelf 办公"):
            with self.subTest(query=query):
                row, = self.reader.search_skills(query)
                self.assertEqual(row["skill_id"], main)
                self.assertEqual(row["profile_status"], "fresh")
                self.assertEqual(row["capabilities"], ["分拣 receipts"])
                self.assertEqual(row["when_to_use"], ["核对凭证"])
                self.assertEqual(row["limitations"], ["limitationphrase", "限"])
                self.assertEqual(row["dependencies"], ["dependencyphrase"])
                self.assertNotIn("profile", row)
        for query in ("blockedphrase", "limitationphrase", "dependencyphrase", "output-only", "拒绝", "限",
                      "Archive blockedphrase", "Profiled-body-only-token", "Workshop"):
            with self.subTest(query=query):
                self.assertEqual(self.reader.search_skills(query), [])
        row, = self.reader.search_skills("Legacy-body-only-token")
        self.assertEqual((row["skill_id"], row["profile_status"], row["match_basis"]),
                         (fallback, "missing", "unconfirmed_text"))
        self.assertEqual(self.reader.list_skill_catalog("办公")[1],
                         {"skill_id": main, "name": "receipts", "source": "Workshop", "category": "办公",
                          "summary": "Registered description."})
        self.assertNotIn("profile", self.reader.get_skill_content(main))
        self.assertEqual(self.reader.get_skill_content(main, include_profile=True)["profile"]["when_not_to_use"],
                         ["blockedphrase", "拒绝"])
        self.assertIsNone(self.reader.get_skill_content(fallback, include_profile=True)["profile"])

    def test_exact_short_skill_name_precedes_incidental_short_token(self):
        self.skill("app-practices", "A", description="pr release annotations")
        skill_id, _ = self.skill("pr", "B", description="Write a pull request body.")
        found = self.reader.search_skills("PR")
        self.assertEqual(found[0]["skill_id"], skill_id)
        self.assertEqual({row["name"] for row in found}, {"pr", "app-practices"})
        self.assertIn("pr", found[0]["match_reason"])

    def test_prose_search_supplements_a_literal_hit_supported_only_by_body(self):
        self.skill("meeting-notes", "Local", description="记录会议安排", body="议题待定：审查 Python 源码。")
        approved, _ = self.skill("code-review", "Local", description="代码审查")
        self.profile(approved, capabilities=["审查代码变更"])
        query = "审查 Python 源码"
        first = self.reader.search_skills(query, limit=1, page=True)
        self.assertEqual(first["skills"][0]["skill_id"], approved)
        next_page = self.reader.search_skills(query, limit=1, offset=first["next_offset"], page=True)
        self.assertNotEqual(next_page["skills"][0]["skill_id"], approved)
        self.assertNotIn("next_offset", next_page)
        literal, = self.reader.search_skills("meeting-notes")
        self.assertEqual(literal["name"], "meeting-notes")

    def test_two_literal_terms_do_not_block_a_better_capability_match(self):
        literal, _ = self.skill("meeting-notes", "Local", description="记录 Python 审查会议安排",
                                body="议题待定：审查 Python 源码。")
        capability, _ = self.skill("code-review", "Local", description="代码审查")
        self.profile(capability, capabilities=["审查代码变更"])
        self.skill("debug-python", "Local", description="定位 Python 源码运行故障")
        query = "审查 Python 源码"
        full = self.reader.search_skills(query, limit=5, page=True)
        self.assertEqual([row["skill_id"] for row in full["skills"]], [capability, literal])
        first = self.reader.search_skills(query, limit=1, page=True)
        second = self.reader.search_skills(query, limit=1, offset=first["next_offset"], page=True)
        self.assertEqual(first["skills"] + second["skills"], full["skills"])
        self.assertNotIn("next_offset", second)
        with Catalog(self.store) as reopened:
            self.assertEqual(reopened.search_skills(query, limit=5, page=True), full)

    def test_format_anchor_filters_procedural_overlap_in_fallback(self):
        pdf, _ = self.skill("pdf", "Local", description="处理 PDF 表单及文档。")
        self.skill("word-edit", "Local", description="编辑 Word 文档并逐页检查渲染。")
        self.profile(pdf, when_not_to_use=["不适用于非 PDF 文件。"])
        found = self.reader.search_skills("处理 PDF 表单并逐页渲染")
        self.assertEqual([row["skill_id"] for row in found], [pdf])
        self.assertEqual(found[0]["when_not_to_use"], ["不适用于非 PDF 文件。"])

    def test_english_plural_variants_can_supply_missing_positive_evidence(self):
        postgresql, _ = self.skill("pg-design", "Local", description="Review database queries and index design.")
        self.skill("travel-guide", "Local", description="An index of travel destinations.")
        result = self.reader.search_skills("advise on indexes and query layout")
        self.assertEqual([row["skill_id"] for row in result], [postgresql])

    def test_search_size_and_count_limits_keep_all_matching_pages(self):
        matching = set()
        for index in range(6):
            skill_id, _ = self.skill(f"candidate-{index}", f"source {index}", body="searchable fixture")
            matching.add(skill_id)
        self.skill("unrelated", "Other", body="another fixture")
        self.assertEqual(len(self.reader.search_skills("searchable")), 3)
        self.assertEqual(len(self.reader.search_skills("searchable", limit=5)), 5)
        self.assertEqual(self.reader.search_skills("searchable", limit=10),
                         self.reader.search_skills("searchable", limit=5))
        long = "🧾" * 469
        for skill_id in matching:
            self.profile(skill_id, summary=long, capabilities=[f"searchable {long}", long],
                         when_to_use=[long, long], limitations=[long, long], dependencies=[long, long])

        offset = 0
        seen = []
        while True:
            page = self.reader.search_skills("searchable", limit=5, offset=offset, page=True)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode("utf-8")), MAX_SEARCH_BYTES)
            ids = [row["skill_id"] for row in page["skills"]]
            self.assertTrue(ids)
            seen.extend(ids)
            if "next_offset" not in page:
                break
            self.assertEqual(page["next_offset"], offset + len(ids))
            offset = page["next_offset"]
        self.assertCountEqual(seen, matching)

    def test_negative_context_is_visible_truncated_and_never_indexed(self):
        profile_ids = set()
        long = "🧾" * 180
        for index in range(5):
            skill_id, _ = self.skill(f"brief-{index}", "本地")
            profile_ids.add(skill_id)
            self.profile(skill_id, summary="findbrief " + long, capabilities=[long, long],
                         when_to_use=[long, long], when_not_to_use=["noindex " + long, long, "额外限制"],
                         limitations=[long, long], dependencies=[long, long])
        self.assertEqual(self.reader.search_skills("noindex"), [])
        self.assertEqual(self.reader.search_skills("额外限制"), [])
        self.assertEqual(self.reader.search_skills("findbrief noindex"), [])
        offset = 0
        seen = []
        while True:
            page = self.reader.search_skills("findbrief", limit=5, offset=offset, page=True)
            encoded = json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.assertLessEqual(len(encoded), MAX_SEARCH_BYTES)
            self.assertTrue(page["skills"])
            for card in page["skills"]:
                self.assertEqual(card["truncated_fields"], [
                    "summary", "capabilities", "when_to_use", "when_not_to_use", "limitations", "dependencies",
                ])
                self.assertEqual(len(card["summary"]), 180)
                self.assertEqual(len(card["when_not_to_use"]), 2)
                self.assertEqual(len(card["when_not_to_use"][0]), 90)
                self.assertTrue(card["when_not_to_use"][0].startswith("noindex "))
                self.assertTrue(card["when_not_to_use"][0].endswith("…"))
                seen.append(card["skill_id"])
            if "next_offset" not in page:
                break
            self.assertEqual(page["next_offset"], offset + len(page["skills"]))
            offset = page["next_offset"]
        self.assertCountEqual(seen, profile_ids)

    def test_profile_updates_and_registered_refresh_are_visible_without_reopening(self):
        skill_id, folder = self.skill("receiving", "Local", body="Original registered body.")
        self.profile(skill_id, summary="Original profile keyword")
        content = self.reader.get_skill_content(skill_id, include_profile=True)
        self.assertEqual(content["profile_status"], "fresh")
        doc = folder / "SKILL.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("Original registered body.", "Confirmed replacement."),
                       encoding="utf-8")
        self.assertEqual(self.reader.get_skill_content(skill_id)["profile_status"], "fresh")
        reviewed = self.manager.inspect_source(skill_id)
        self.manager.refresh_reviewed(skill_id, confirmed=True, review_sha256=reviewed["review_sha256"])
        stale, = self.reader.search_skills("Original profile keyword")
        self.assertEqual(stale["profile_status"], "stale")
        self.assertIn("warning", stale)
        self.assertEqual(self.reader.get_skill_content(skill_id)["instructions"], "Confirmed replacement.")
        self.profile(skill_id, summary="Replacement profile terms")
        self.assertEqual(self.reader.search_skills("Original profile keyword"), [])
        updated, = self.reader.search_skills("Replacement profile terms")
        self.assertEqual(updated["profile_status"], "fresh")
        self.manager.unregister(skill_id)
        self.assertEqual(self.reader.search_skills("Replacement profile terms"), [])
        self.assertEqual(self.editor.db.execute("SELECT COUNT(*) FROM skill_profiles").fetchone()[0], 0)

    def test_admission_constraint_uses_excluded_names_even_with_opaque_id(self):
        excluded, _ = self.skill("stop-that-shit", "Local", admit=False)
        safe, _ = self.skill("approved", "Local")
        with self.assertRaises(sqlite3.IntegrityError), self.editor.db:
            self.editor.db.execute("INSERT INTO catalog_admissions(skill_id, category, scope_project) VALUES(?,?,?)",
                                   (excluded, "办公", ""))
        with self.assertRaises(sqlite3.IntegrityError), self.editor.db:
            self.editor.db.execute("UPDATE catalog_admissions SET skill_id=? WHERE skill_id=?", (excluded, safe))
        self.assertIsNone(self.reader.get_skill_content(excluded))
        self.assertEqual([row["name"] for row in self.editor.db.execute("SELECT name FROM catalog_fts")], ["approved"])

    def test_routing_entrypoint_cannot_be_published_by_its_generated_id(self):
        short = "p2a-skill-routing"
        qualified = "p2a-skill-dispatch:p2a-skill-routing"
        original, _ = self.skill(short, "Bundled", admit=False)
        legacy, _ = self.skill("legacy-qualified-routing", "Old package", admit=False)
        # Legacy registries could store a host-qualified name. Keep its real generated ID.
        with self.manager.db:
            self.manager.db.execute("UPDATE skills SET name=?, name_key=? WHERE skill_id=?",
                                    (qualified, qualified, legacy))
        for skill_id in (original, legacy):
            with self.subTest(skill_id=skill_id), self.assertRaisesRegex(ManagerError, "排除"):
                self.editor.admit(skill_id, "办公")

    def test_old_routing_admission_is_hidden_before_and_after_writable_upgrade(self):
        name = "p2a-skill-routing"
        qualified = "p2a-skill-dispatch:p2a-skill-routing"
        router, folder = self.skill(name, "Bundled", body="routingprobe", admit=False)
        safe, _ = self.skill("approved", "Local", body="routingprobe", admit=False)
        project = self.root / "Scope"
        project.mkdir()
        self.manager.add_project(project)
        self.editor.admit(safe, "Scoped", project=project)
        attachment = folder / "references/guide.md"
        attachment.parent.mkdir()
        attachment.write_text("Routing entry point.", encoding="utf-8")
        review = self.manager.inspect_source(router)
        self.manager.refresh_reviewed(router, confirmed=True, review_sha256=review["review_sha256"])
        # Reproduce the 0.5.6 view and admission triggers without modifying the parser.
        with self.editor.db:
            self.editor.db.execute("BEGIN IMMEDIATE")
            for object_type, object_name in (
                ("view", "catalog_eligible"), ("trigger", "catalog_exclude_insert"),
                ("trigger", "catalog_exclude_update"),
            ):
                sql, = self.editor.db.execute("SELECT sql FROM sqlite_schema WHERE name=?", (object_name,)).fetchone()
                self.editor.db.execute(f"DROP {object_type} {object_name}")
                self.editor.db.execute(sql.replace(f", '{name}'", "").replace(f", '{qualified}'", ""))
            self.editor.db.execute("INSERT INTO catalog_admissions(skill_id, category, scope_project) VALUES(?,?,?)",
                                   (router, "Legacy", ""))
        rows_before = list(map(tuple, self.editor.db.execute("SELECT * FROM catalog_admissions ORDER BY entry_id")))
        self.assertEqual(self.editor.db.execute("SELECT count(*) FROM catalog_fts WHERE name=?", (name,)).fetchone()[0], 1)

        def visible_checks():
            self.assertEqual(self.reader.search_skills("routingprobe"), [])
            self.assertEqual(self.reader.list_skill_catalog(), [])
            self.assertEqual(self.reader.list_categories(), {"categories": []})
            self.assertIsNone(self.reader.get_skill_content(router))
            self.assertIsNone(self.reader.get_skill_content(router, attachment="references/guide.md"))
            with Catalog(self.store, project=project) as scoped:
                self.assertEqual([r["skill_id"] for r in scoped.search_skills("routingprobe")], [safe])

        visible_checks()
        for _ in range(2):
            with Catalog(self.store, writable=True) as upgrade:
                self.assertEqual(upgrade.db.execute("SELECT count(*) FROM catalog_fts WHERE name=?", (name,)).fetchone()[0], 0)
                self.assertEqual(list(map(tuple, upgrade.db.execute(
                    "SELECT * FROM catalog_admissions ORDER BY entry_id"))), rows_before)
            visible_checks()
