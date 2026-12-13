"""Verify profile lifecycle and the progressive read contract through the actual CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager
from test_m4_mcp import ROOT, initialize, request


REFERENCE = "references/template.md"


class M42ProfileTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = self.root / "manager"
        self.project = self.root / "warehouse"
        self.project.mkdir()
        with Manager(self.store) as manager:
            manager.add_project(self.project)

    def skill(self, folder, name, *, source, publish=True, project=None):
        package = self.root / folder
        reference = package / REFERENCE
        reference.parent.mkdir(parents=True)
        reference.write_text("固定仓库模板。", encoding="utf-8")
        (package / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: 交接\n---\n适用仓库交接，使用登记模板。\n",
            encoding="utf-8")
        with Manager(self.store) as manager:
            skill_id = manager.register(package, source=source)["skill_id"]
            manager.enable(skill_id, True)
        if publish:
            with Catalog(self.store, writable=True) as catalog:
                catalog.admit(skill_id, "规范", project=project)
        return skill_id, reference

    def command(self, mode, *arguments, input=None):
        return subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", str(ROOT / "main.py"),
                               mode, "--store", str(self.store), *arguments],
                              input=input, capture_output=True, timeout=25)

    def profile(self, *arguments, success=True):
        result = self.command("catalog", *arguments)
        self.assertEqual(result.returncode, 0 if success else 2, result.stderr.decode())
        return json.loads(result.stdout) if success else result.stderr.decode()

    def exchange(self, *calls):
        messages = [initialize(), request(None, "notifications/initialized")]
        messages += [request(i, "tools/call", name=name, arguments=arguments)
                     for i, (name, arguments) in enumerate(calls)]
        result = self.command("mcp", input=b"\n".join(messages) + b"\n")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stderr, b"")
        return [row["result"] for row in map(json.loads, result.stdout.splitlines()) if row["id"] != "init"]

    def test_profile_confirmation_depends_on_registered_reference_not_unreviewed_disk(self):
        skill_id, path = self.skill("warehouse-handbook", "handoff", source="仓库规范")
        self.assertEqual(self.profile("profile-show", skill_id)["profile_status"], "missing")
        evidence = self.profile("profile-evidence", skill_id, "--reference", REFERENCE)
        self.assertEqual(evidence["references"][0]["text"], "固定仓库模板。")
        source_hash = evidence["profile_source_hash"]
        data = self.root / "profile.json"
        data.write_text(json.dumps({"summary": "按模板写仓库交接", "capabilities": ["仓库交接"]},
                                   ensure_ascii=False), encoding="utf-8")
        args = ["profile-set", skill_id, "--reference", REFERENCE, "--file", str(data)]
        profile = self.profile(*args, "--expected-hash", source_hash)
        self.assertEqual(profile["profile_status"], "fresh")
        self.assertIsNone(profile["profile"]["dependencies"])
        path.write_text("修订仓库模板。", encoding="utf-8")
        observed = self.profile("profile-check-source", skill_id)
        self.assertTrue(observed["disk_source_changed"])
        self.assertNotEqual(observed["disk_source_hash"], observed["registered_source_hash"])
        self.assertEqual(observed["profile_status"], "fresh")
        self.profile("profile-evidence", skill_id, "--reference", REFERENCE, success=False)
        with Manager(self.store) as manager:
            review = manager.inspect_source(skill_id)
            manager.refresh_reviewed(skill_id, confirmed=True, review_sha256=review["review_sha256"])
        self.assertEqual(self.profile("profile-show", skill_id)["profile_status"], "stale")
        self.assertIn("快照", self.profile(*args, "--expected-hash", source_hash, success=False))
        approved = self.profile("profile-evidence", skill_id, "--reference", REFERENCE)
        self.assertEqual(approved["references"][0]["text"], "修订仓库模板。")
        self.assertNotEqual(approved["profile_source_hash"], source_hash)
        self.assertEqual(self.profile(*args, "--expected-hash", approved["profile_source_hash"])["profile_status"],
                         "fresh")

    def test_stdio_profiles_are_opt_in_and_name_ambiguity_only_lists_visible_origins(self):
        first, _ = self.skill("storage", "handoff", source="仓库", project=None)
        hidden, _ = self.skill("other-project", "handoff", source="只在项目", project=self.project)
        before = self.exchange(("get_skill_content", {"skill_id": "HANDOFF", "include_profile": True}))[0]
        self.assertEqual(before["structuredContent"]["skill"]["skill_id"], first)
        self.assertEqual(before["structuredContent"]["skill"]["profile_status"], "missing")
        self.assertIsNone(before["structuredContent"]["skill"]["profile"])
        second, _ = self.skill("office", "handoff", source="办公", project=None)
        with Catalog(self.store, writable=True) as catalog:
            from p2a.skill_profiles import profile_evidence, save_profile
            evidence = profile_evidence(catalog.db, first, [REFERENCE])
            save_profile(catalog.db, first, {"summary": "盘点模板"},
                         reference_paths=[REFERENCE], expected_hash=evidence["profile_source_hash"])
        ambiguous, detail, full, attachment, invisible, invalid = self.exchange(
            ("get_skill_content", {"skill_id": "handoff"}),
            ("get_skill_content", {"skill_id": first}),
            ("get_skill_content", {"skill_id": first, "include_profile": True}),
            ("get_skill_content", {"skill_id": first, "attachment": REFERENCE, "include_profile": True}),
            ("get_skill_content", {"skill_id": hidden, "include_profile": True}),
            ("get_skill_content", {"skill_id": first, "include_profile": "true"}),
        )
        self.assertTrue(ambiguous["isError"])
        options = ambiguous["structuredContent"]["candidates"]
        self.assertEqual({(row["skill_id"], row["source"]) for row in options}, {(first, "仓库"), (second, "办公")})
        self.assertNotIn("profile", detail["structuredContent"]["skill"])
        explicit = full["structuredContent"]["skill"]
        self.assertEqual(explicit["profile_status"], "fresh")
        self.assertEqual(explicit["profile"]["summary"], "盘点模板")
        self.assertIsNone(explicit["profile"]["dependencies"])
        self.assertEqual(attachment["structuredContent"]["skill"]["attachment"]["text"], "固定仓库模板。")
        self.assertEqual(attachment["structuredContent"]["skill"]["profile"], explicit["profile"])
        self.assertTrue(invisible["isError"])
        self.assertTrue(invalid["isError"])
