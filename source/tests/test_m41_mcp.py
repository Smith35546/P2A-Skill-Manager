"""Verify M4.1 catalog behavior over the public stdio entry point."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from p2a.catalog import Catalog, MAX_OFFSET, MAX_SEARCH_BYTES
from p2a.catalog_mcp import _Session
from p2a.manager import Manager
from p2a.skill_profiles import profile_evidence, save_profile
from test_m4_mcp import ROOT, initialize, request


ATTACHMENT = "references/format.md"
ATTACHMENT_TEXT = "# 盘点单\n按货位记录差额。\n"


class M41McpTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = self.root / "store"
        self.project_a = self.root / "项目甲"
        self.project_b = self.root / "项目乙"
        self.ids = {}
        with Manager(self.store) as manager:
            for project in (self.project_a, self.project_b):
                project.mkdir()
                manager.add_project(project)
            manager.select_project(self.project_b)
            for name in ("global-guide", "project-a-guide", "project-b-guide"):
                source = self.root / name
                source.mkdir()
                (source / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: 库存点验指南\n---\n记录盘点差额。\n",
                    encoding="utf-8", newline="\n")
                if name != "global-guide":
                    attachment = source / ATTACHMENT
                    attachment.parent.mkdir()
                    attachment.write_bytes(ATTACHMENT_TEXT.encode("utf-8"))
                self.ids[name] = manager.register(source)["skill_id"]
                manager.enable(self.ids[name], True)
        with Catalog(self.store, writable=True) as catalog:
            catalog.admit("global-guide", "a-common")
            catalog.admit("project-a-guide", "b-project-a", project=self.project_a)
            catalog.admit("project-b-guide", "c-project-b", project=self.project_b)

    def command(self, project):
        command = [sys.executable, "-I", "-S", "-B", str(ROOT / "main.py"), "mcp", "--store", str(self.store)]
        if project is not None:
            command.extend(("--project", str(project)))
        return command

    def exchange(self, *calls, project=None, version="2025-11-25"):
        messages = [initialize(version), request(None, "notifications/initialized")]
        messages.extend(request(index, "tools/call", name=name, arguments=arguments)
                        for index, (name, arguments) in enumerate(calls))
        process = subprocess.run(self.command(project), input=b"\n".join(messages) + b"\n",
                                 capture_output=True, timeout=20)
        self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(process.stderr, b"")
        handshake, *replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(handshake["id"], "init")
        self.assertEqual([reply["id"] for reply in replies], list(range(len(calls))))
        return [reply["result"] for reply in replies]

    def payload(self, result):
        payload = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), payload)
        return payload

    def test_pages_keep_order_and_only_return_continuation_when_more_exists(self):
        calls = (
            ("list_skill_catalog", {"view": "skills"}, "skills"),
            ("search_skills", {"query": "点验"}, "skills"),
            ("list_skill_catalog", {"view": "categories"}, "categories"),
        )
        for tool, arguments, key in calls:
            with self.subTest(tool=tool, key=key):
                first, last, empty, full = self.exchange(
                    (tool, dict(arguments, limit=1)), (tool, dict(arguments, limit=1, offset=1)),
                    (tool, dict(arguments, offset=2)), (tool, arguments), project=self.project_a)
                first_page = self.payload(first)
                last_page = self.payload(last)
                self.assertEqual(set(first_page), {key, "next_offset"})
                self.assertEqual(first_page["next_offset"], 1)
                self.assertEqual(set(last_page), {key})
                self.assertEqual(self.payload(empty), {key: []})
                combined = first_page[key] + last_page[key]
                self.assertEqual(combined, self.payload(full)[key])
                if key == "categories":
                    self.assertEqual(combined, [{"category": "a-common", "count": 1},
                                                {"category": "b-project-a", "count": 1}])
                else:
                    self.assertEqual([entry["skill_id"] for entry in combined],
                                     [self.ids["global-guide"], self.ids["project-a-guide"]])
        legacy, = self.exchange(("list_skill_catalog", {"view": "categories"}), version="2025-03-26")
        self.assertEqual(set(legacy), {"content"})
        self.assertEqual(json.loads(legacy["content"][0]["text"]),
                         {"categories": [{"category": "a-common", "count": 1}]})

    def test_startup_scope_isolated_for_search_content_and_attachments(self):
        for project, visible, hidden in (
            (None, None, "project-b-guide"),
            (self.project_a, "project-a-guide", "project-b-guide"),
            (self.project_b, "project-b-guide", "project-a-guide"),
        ):
            with self.subTest(project=project):
                listing, search, get_global, hidden_content, hidden_attachment, injection = self.exchange(
                    ("list_skill_catalog", {"view": "skills"}),
                    ("search_skills", {"query": "点验"}),
                    ("get_skill_content", {"skill_id": "global-guide"}),
                    ("get_skill_content", {"skill_id": self.ids[hidden]}),
                    ("get_skill_content", {"skill_id": hidden, "attachment": ATTACHMENT}),
                    ("search_skills", {"query": "点验", "project": str(self.project_b)}), project=project)
                expected = ["global-guide"] if visible is None else ["global-guide", visible]
                for result in (listing, search):
                    self.assertEqual([entry["skill_id"] for entry in self.payload(result)["skills"]],
                                     [self.ids[name] for name in expected])
                self.assertEqual(self.payload(get_global)["skill"]["skill_id"], self.ids["global-guide"])
                self.assertEqual(hidden_content, hidden_attachment)
                self.assertTrue(hidden_content["isError"])
                self.assertTrue(injection["isError"])
                serialized = json.dumps([listing, search, hidden_content, hidden_attachment, injection], ensure_ascii=False)
                self.assertNotIn(hidden, serialized)
                self.assertNotIn(str(self.root).replace("\\", "\\\\"), serialized)

    def test_attachment_content_is_manifest_bound_and_generic_on_failure(self):
        skill = {"skill_id": self.ids["project-a-guide"]}
        document, content, traversal, absolute, uncatalogued = self.exchange(
            ("get_skill_content", skill),
            ("get_skill_content", dict(skill, attachment=ATTACHMENT)),
            ("get_skill_content", dict(skill, attachment="references/../SKILL.md")),
            ("get_skill_content", dict(skill, attachment=str(self.root / "project-a-guide" / ATTACHMENT))),
            ("get_skill_content", dict(skill, attachment="references/unknown.md")), project=self.project_a)
        raw = ATTACHMENT_TEXT.encode("utf-8")
        entry = {"path": ATTACHMENT, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        self.assertEqual(self.payload(document)["skill"]["attachments"], [entry])
        self.assertEqual(self.payload(content), {"skill": dict(skill, attachment=dict(entry, text=ATTACHMENT_TEXT))})
        self.assertTrue(traversal["isError"])
        self.assertEqual(traversal, absolute)
        self.assertEqual(traversal, uncatalogued)
        (self.root / "project-a-guide" / ATTACHMENT).write_bytes(b"changed attachment")
        stale, = self.exchange(("get_skill_content", dict(skill, attachment=ATTACHMENT)), project=self.project_a)
        self.assertEqual(stale, traversal)

    def test_invalid_tool_arguments_are_rejected(self):
        calls = (
            ("list_skill_catalog", {"view": "all"}),
            ("list_skill_catalog", {"view": False}),
            ("list_skill_catalog", {"view": "categories", "category": "a-common"}),
            ("list_skill_catalog", {"offset": -1}),
            ("list_skill_catalog", {"offset": MAX_OFFSET + 1}),
            ("list_skill_catalog", {"project": str(self.project_a)}),
            ("search_skills", {"query": "点验", "offset": True}),
            ("search_skills", {"query": "点验", "offset": 0.0}),
            ("get_skill_content", {"skill_id": "global-guide", "attachment": []}),
            ("get_skill_content", {"skill_id": "global-guide", "project": str(self.project_b)}),
        )
        results = self.exchange(*calls, project=self.project_a)
        for call, result in zip(calls, results):
            with self.subTest(call=call):
                self.assertTrue(result["isError"])
                self.assertNotIn("structuredContent", result)

    def test_search_schema_and_stdio_accept_and_cap_large_positive_limits(self):
        with Manager(self.store) as manager, Catalog(self.store, writable=True) as catalog:
            for number in range(6):
                name = f"limit-fixture-{number}"
                source = self.root / name
                source.mkdir()
                (source / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: 兼容点验\n---\n点验。\n", encoding="utf-8")
                skill_id = manager.register(source)["skill_id"]
                manager.enable(skill_id, True)
                catalog.admit(skill_id, "a-common")
        process = subprocess.run(self.command(None), input=b"\n".join([
            initialize("2025-11-25"), request(None, "notifications/initialized"),
            request(1, "tools/list")]) + b"\n", capture_output=True, timeout=20, check=True)
        tools = json.loads(process.stdout.splitlines()[-1])["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools},
                         {"list_skill_catalog", "search_skills", "get_skill_content"})
        search = next(tool for tool in tools if tool["name"] == "search_skills")
        self.assertIn("match_reason", search["description"])
        self.assertIn("positive evidence", search["inputSchema"]["properties"]["query"]["description"])
        self.assertIn("text-only", search["inputSchema"]["properties"]["query"]["description"])
        by_name = {tool["name"]: tool["inputSchema"]["properties"]["limit"]
                   for tool in tools if "limit" in tool["inputSchema"]["properties"]}
        search_limit = by_name["search_skills"]
        self.assertEqual(search_limit["type"], "integer")
        self.assertEqual(search_limit["minimum"], 1)
        self.assertEqual(search_limit["default"], 3)
        self.assertNotIn("maximum", search_limit)
        self.assertEqual(by_name["list_skill_catalog"]["maximum"], 100)
        query = {"query": "点验"}
        valid = [{}, *[{"limit": value} for value in (1, 2, 3, 4, 5, 8, 10, 10**25)]]
        invalid = [{"limit": value} for value in (0, -1, True, False, 2.5, 8.0, "8", None, [], {})]
        replies = self.exchange(*[("search_skills", dict(query, **args)) for args in valid + invalid])
        pages = [self.payload(result) for result in replies[:len(valid)]]
        self.assertEqual([len(page["skills"]) for page in pages], [3, 1, 2, 3, 4, 5, 5, 5, 5])
        self.assertEqual(pages[5:], [pages[5]] * 4)
        self.assertTrue(all(card["match_reason"] for page in pages for card in page["skills"]))
        self.assertTrue(all(result["isError"] and "structuredContent" not in result
                            for result in replies[len(valid):]))

    def test_unicode_candidate_budget_and_wire_payload_in_each_protocol(self):
        long = "🧾" * 180
        with Catalog(self.store, writable=True) as editor:
            for skill_id in self.ids.values():
                fields = {"summary": f"点验 {long}", "capabilities": [long, long],
                          "when_to_use": [long, long], "when_not_to_use": [long, long],
                          "limitations": [long, long], "dependencies": [long, long]}
                evidence = profile_evidence(editor.db, skill_id)
                save_profile(editor.db, skill_id, fields, expected_hash=evidence["profile_source_hash"])
        payloads = []
        for version in ("2025-11-25", "2025-06-18", "2025-03-26"):
            message = request(1, "tools/call", name="search_skills", arguments={"query": "点验", "limit": 5})
            process = subprocess.run(self.command(self.project_a), input=b"\n".join([
                initialize(version), request(None, "notifications/initialized"), message]) + b"\n",
                capture_output=True, timeout=20, check=True)
            reply = process.stdout.splitlines(keepends=True)[-1]
            response = json.loads(reply)["result"]
            page = json.loads(response["content"][0]["text"])
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                                 MAX_SEARCH_BYTES)
            self.assertGreater(len(reply), MAX_SEARCH_BYTES)
            if version == "2025-03-26":
                self.assertNotIn("structuredContent", response)
            else:
                self.assertEqual(response["structuredContent"], page)
            self.assertEqual(len(page["skills"]), 1)
            self.assertEqual(page["next_offset"], 1)
            self.assertTrue(all(card["match_reason"] for card in page["skills"]))
            payloads.append(page)
        self.assertEqual(payloads, [payloads[0]] * 3)

    def test_no_matches_get_advice_but_exhausted_pages_keep_existing_shape(self):
        hint = ("No matching skills found. Rephrase the query once only if a materially different search "
                "could help. Otherwise, stop searching and proceed with the native workflow.")
        missing = ("search_skills", {"query": "missing-catalog-fixture"})
        empty, exhausted, invalid = self.exchange(missing, ("search_skills", {"query": "点验", "offset": 1}),
                                                  ("search_skills", {"query": "missing", "limit": 0}))
        self.assertFalse(empty.get("isError", False))
        self.assertEqual(self.payload(empty), {"skills": [], "message": hint})
        self.assertEqual(self.payload(exhausted), {"skills": []})
        self.assertTrue(invalid["isError"])
        legacy, = self.exchange(missing, version="2025-03-26")
        self.assertEqual(json.loads(legacy["content"][0]["text"]), {"skills": [], "message": hint})

    def test_invalid_startup_project_fails_closed(self):
        unregistered = self.root / "unregistered-project"
        unregistered.mkdir()
        before = {entry.name: entry.read_bytes() for entry in self.store.iterdir()}
        for project in (unregistered, ""):
            with self.subTest(project=project):
                process = subprocess.run(self.command(project), cwd=self.project_a, input=initialize() + b"\n",
                                         capture_output=True, timeout=20)
                self.assertEqual(process.returncode, 2)
                self.assertEqual(process.stdout, b"")
                self.assertNotIn(str(self.root), process.stderr.decode("utf-8", errors="replace"))
                self.assertEqual({entry.name: entry.read_bytes() for entry in self.store.iterdir()}, before)
                self.assertEqual(list(self.project_a.iterdir()), [])

    def test_bound_project_removed_during_session_reports_unavailable_scope(self):
        with Catalog(self.store, project=self.project_a) as catalog:
            session = _Session(catalog)
            session.handle(initialize())
            session.handle(request(None, "notifications/initialized"))
            call = request(1, "tools/call", name="list_skill_catalog")
            self.assertIn("result", session.handle(call))
            with Manager(self.store) as manager:
                manager.remove_project(self.project_a)
            self.assertEqual(session.handle(call), {
                "jsonrpc": "2.0", "id": 1,
                "error": {"code": -32603, "message": "Catalog project scope is unavailable"},
            })
