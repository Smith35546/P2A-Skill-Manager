"""Verify the public catalog interfaces using a local, isolated store."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager
from test_m4_mcp import ROOT, initialize, request


ATTACHMENT = "references/private-file-marker.md"
BODY = "正文隐私标记 body-private-marker"
ATTACHMENT_BODY = "附件隐私标记 attachment-private-marker"
QUERY = "inventoryquerymarker"


class M7CatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = self.root / "manager"
        self.projects = [self.root / name for name in ("项目甲", "项目乙")]
        names = ("shared-guide", "alpha-guide", "beta-guide", "pending-guide")
        self.ids = {}
        with Manager(self.store) as manager:
            for project in self.projects:
                project.mkdir()
                manager.add_project(project)
            for name in names:
                folder = self.root / name
                folder.mkdir()
                (folder / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: {QUERY} 仓库点验\n---\n{BODY}\n", encoding="utf-8")
                attachment = folder / ATTACHMENT
                attachment.parent.mkdir()
                attachment.write_text(ATTACHMENT_BODY, encoding="utf-8")
                self.ids[name] = manager.register(folder)["skill_id"]
                manager.enable(self.ids[name], True)
        with Catalog(self.store, writable=True) as catalog:
            catalog.admit(self.ids["shared-guide"], "仓库")
            for name, project in zip(names[1:3], self.projects):
                catalog.admit(self.ids[name], "仓库", project=project)

    def mcp_command(self, project=None, diagnostics=False):
        command = [sys.executable, "-I", "-S", "-B", str(ROOT / "main.py"), "mcp", "--store", str(self.store)]
        if project is not None:
            command.extend(("--project", str(project)))
        if diagnostics:
            command.append("--diagnostics")
        return command

    def exchange(self, *calls, project=None, diagnostics=False, version="2025-11-25", diagnostic_version=1):
        command = self.mcp_command(project, diagnostics)
        if diagnostic_version != 1:
            command.extend(("--diagnostics-version", str(diagnostic_version)))
        messages = [initialize(version), request(None, "notifications/initialized")]
        messages.extend(request(index, "tools/call", name=tool, arguments=arguments)
                        for index, (tool, arguments) in enumerate(calls))
        process = subprocess.run(command, input=b"\n".join(messages) + b"\n", capture_output=True, timeout=20)
        self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
        return process

    def test_mcp_diagnostics_keep_responses_unchanged_and_record_only_safe_fields(self):
        shared = self.ids["shared-guide"]
        beta = self.ids["beta-guide"]
        calls = (
            ("list_skill_catalog", {"view": "skills"}),
            ("search_skills", {"query": QUERY, "limit": 1}),
            ("search_skills", {"query": "never-match-private-marker"}),
            ("get_skill_content", {"skill_id": shared}),
            ("get_skill_content", {"skill_id": shared, "attachment": ATTACHMENT}),
            ("get_skill_content", {"skill_id": beta}),
            ("get_skill_content", {"skill_id": self.ids["pending-guide"], "attachment": ATTACHMENT}),
            ("search_skills", {"query": QUERY, "limit": 0}),
        )
        for version in ("2025-11-25", "2025-03-26"):
            with self.subTest(protocol=version):
                normal = self.exchange(*calls, project=self.projects[0], version=version)
                traced = self.exchange(*calls, project=self.projects[0], diagnostics=True, version=version)
                self.assertEqual(normal.stderr, b"")
                self.assertEqual(traced.stdout, normal.stdout)
                events = [json.loads(line) for line in traced.stderr.splitlines()]
                self.assertEqual([(event["tool"], event["status"]) for event in events], [
                    ("list_skill_catalog", "ok"), ("search_skills", "ok"), ("search_skills", "empty"),
                    ("get_skill_content", "ok"), ("get_skill_content", "ok"),
                    ("get_skill_content", "unavailable"), ("get_skill_content", "unavailable"),
                    ("search_skills", "tool_error"),
                ])
                self.assertEqual([event["response_bytes"] for event in events],
                                 [len(line) for line in traced.stdout.splitlines(keepends=True)[1:]])
                for event in events:
                    self.assertEqual(event["schema_version"], 1)
                    self.assertEqual(event["scope"], "project")
                    self.assertGreaterEqual(event["duration_ms"], 0)
                self.assertEqual(events[0]["result_count"], 2)
                self.assertEqual(events[1]["result_count"], 1)
                self.assertEqual(events[1]["candidates"][0]["evidence_fields"], ["description"])
                self.assertIn(events[1]["candidates"][0]["skill_id"], (shared, self.ids["alpha-guide"]))
                self.assertEqual(events[2]["result_count"], 0)
                self.assertEqual([events[i]["operation"] for i in (3, 4)], ["body", "attachment"])
                self.assertEqual(events[3]["skill_id"], shared)
                observed = json.dumps(events, ensure_ascii=False)
                for marker in (QUERY, BODY, ATTACHMENT, ATTACHMENT_BODY, "never-match-private-marker", beta,
                               self.ids["pending-guide"], self.root.name, self.projects[0].name):
                    self.assertNotIn(marker, observed)

    def test_opt_in_v2_stdout_matches_v1_and_local_summary_uses_stdin(self):
        calls = (
            ("search_skills", {"query": QUERY}),
            ("get_skill_content", {"skill_id": self.ids["shared-guide"]}),
            ("get_skill_content", {"skill_id": self.ids["shared-guide"], "attachment": ATTACHMENT}),
        )
        v1 = self.exchange(*calls, diagnostics=True)
        v2 = self.exchange(*calls, diagnostics=True, diagnostic_version=2)
        self.assertEqual(v1.stdout, v2.stdout)
        events = [json.loads(line) for line in v2.stderr.splitlines()]
        self.assertEqual([e["sequence"] for e in events], [1, 2, 3])
        self.assertEqual(len({e["instance_id"] for e in events}), 1)
        self.assertTrue(all(e["schema_version"] == 2 for e in events))
        second = self.exchange(*calls, diagnostics=True, diagnostic_version=2)
        self.assertNotEqual(events[0]["instance_id"], json.loads(second.stderr.splitlines()[0])["instance_id"])
        output = subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "monitor-diagnostics"],
            input=v2.stderr, capture_output=True, check=True, timeout=20)
        report = json.loads(output.stdout)
        self.assertEqual(report["observed"]["searches"], 1)
        self.assertEqual(report["observed"]["body_reads"], 1)
        self.assertEqual(report["observed"]["attachment_reads"], 1)
        self.assertEqual(report["observed"]["response_bytes"], sum(e["response_bytes"] for e in events))
        self.assertIsNone(report["token_usage"])

    def test_unread_stderr_pipe_does_not_stall_mcp_replies_or_exit(self):
        calls = [("search_skills", {"query": QUERY})] * 500
        normal = self.exchange(*calls)
        messages = [initialize(), request(None, "notifications/initialized")]
        messages.extend(request(index, "tools/call", name=name, arguments=arguments)
                        for index, (name, arguments) in enumerate(calls))
        with tempfile.TemporaryFile() as incoming, tempfile.TemporaryFile() as outgoing:
            incoming.write(b"\n".join(messages) + b"\n")
            incoming.seek(0)
            with subprocess.Popen(self.mcp_command(diagnostics=True), stdin=incoming, stdout=outgoing,
                                  stderr=subprocess.PIPE) as process:
                # Give stdout a writable destination. Leave the stderr pipe unread until exit.
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                    outgoing.seek(0)
                    completed = len(outgoing.readlines()) - 1
                    self.fail(f"MCP stalled after {completed} replies with an unread stderr pipe")
                self.assertEqual(process.returncode, 0)
                outgoing.seek(0)
                self.assertEqual(outgoing.read(), normal.stdout)

    def invoke_catalog(self, *arguments, project=None):
        command = [sys.executable, "-I", "-S", "-B", str(ROOT / "main.py"), "catalog", "--store", str(self.store),
                   *arguments]
        if project is not None:
            command.extend(("--project", str(project)))
        return subprocess.run(command, capture_output=True, timeout=20)

    def test_empty_attachment_is_an_invalid_argument_across_cli_and_mcp(self):
        skill = self.ids["shared-guide"]
        for path, expected in (("", "invalid_request"), ("references/unknown.md", "content_unavailable")):
            with self.subTest(path=path):
                result = self.exchange(("get_skill_content", {"skill_id": skill, "attachment": path}))
                mcp = json.loads(result.stdout.splitlines()[-1])["result"]
                self.assertTrue(mcp["isError"])
                message = "Tool arguments do not match the input schema" if path == "" else "Skill content is unavailable"
                self.assertEqual(mcp["content"][0]["text"], message)
                cli = self.invoke_catalog("get", skill, "--attachment", path)
                self.assertEqual((cli.returncode, cli.stdout), (2, b""))
                self.assertEqual(json.loads(cli.stderr)["code"], expected)

    def test_cli_matches_mcp_payload_and_visibility_in_each_scope(self):
        shared = self.ids["shared-guide"]
        cases = (
            (("list",), ("list_skill_catalog", {})),
            (("list", "--category", "仓库", "--limit", "1"),
             ("list_skill_catalog", {"category": "仓库", "limit": 1})),
            (("search", QUERY, "--limit", "1", "--offset", "1"),
             ("search_skills", {"query": QUERY, "limit": 1, "offset": 1})),
            (("get", shared, "--include-profile"), ("get_skill_content", {"skill_id": shared, "include_profile": True})),
            (("get", shared, "--attachment", ATTACHMENT),
             ("get_skill_content", {"skill_id": shared, "attachment": ATTACHMENT})),
        )
        scopes = ((None, None), (self.projects[0], "alpha-guide"), (self.projects[1], "beta-guide"))
        for scope, private in scopes:
            with self.subTest(scope=scope):
                replies = self.exchange(*(rpc for _, rpc in cases), project=scope).stdout.splitlines()[1:]
                for (arguments, _), reply in zip(cases, replies, strict=True):
                    cli = self.invoke_catalog(*arguments, project=scope)
                    self.assertEqual(cli.returncode, 0, cli.stderr.decode("utf-8", errors="replace"))
                    self.assertEqual(cli.stderr, b"")
                    self.assertEqual(json.loads(cli.stdout), json.loads(reply)["result"]["structuredContent"])
                expected = {shared} if private is None else {shared, self.ids[private]}
                listing = self.invoke_catalog("list", "--view", "skills", project=scope)
                self.assertEqual({row["skill_id"] for row in json.loads(listing.stdout)["skills"]}, expected)
                for hidden in set(self.ids.values()) - expected:
                    for extra in ((), ("--attachment", ATTACHMENT)):
                        cli = self.invoke_catalog("get", hidden, *extra, project=scope)
                        self.assertEqual((cli.returncode, cli.stdout), (2, b""))
                        self.assertEqual(json.loads(cli.stderr)["code"], "content_unavailable")
                        self.assertNotIn(hidden.encode("ascii"), cli.stderr)
