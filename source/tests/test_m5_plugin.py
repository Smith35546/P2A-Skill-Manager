"""Validate the built plugin's entrypoint against actual scoped SQLite data."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager


SOURCE = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-B", "-X", "utf8", "-I", "-S"]


class M5PluginTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "项目 A"
        self.project.mkdir()
        self.store = self.root / "管理库 A"
        self.ids = {}
        with Manager(self.store) as manager, Catalog(self.store, writable=True) as catalog:
            manager.add_project(self.project)
            for name, project in (("m5-private", self.project), ("m5-shared", None)):
                package = self.root / name
                package.mkdir()
                (package / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: M5 test.\n---\nApproved instructions.\n", encoding="utf-8")
                if project:
                    guide = package / "references/guide.md"
                    guide.parent.mkdir()
                    guide.write_text("Approved project-only attachment.", encoding="utf-8")
                skill_id = manager.register(package)["skill_id"]
                self.ids[name] = skill_id
                manager.enable(skill_id, True)
                catalog.admit(skill_id, "test", project=project)
        market = self.root / "market"
        self.market = market
        subprocess.run([*PYTHON, str(SOURCE / "plugins/build_marketplace.py"), str(market)],
                       check=True, capture_output=True, timeout=20)
        self.plugin = market / "plugins/p2a-skill-dispatch"
        manifest = json.loads((self.plugin / ".codex-plugin/plugin.json").read_bytes())
        self.server = json.loads((self.plugin / manifest["mcpServers"]).read_bytes())["mcpServers"]["p2a_skill_catalog"]

    def run_plugin(self, values, args=(), *, tool="list_skill_catalog", arguments=None, standalone=False):
        request = [
            {"jsonrpc": "2.0", "method": "initialize", "id": 0, "params": {
                "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "tools/list", "id": 1},
            {"jsonrpc": "2.0", "method": "tools/call", "id": 2, "params": {
                "name": tool, "arguments": arguments if arguments is not None else {"view": "skills"}}},
        ]
        env = {name: value for name, value in os.environ.items()
               if name.casefold() in {"systemroot", "windir", "path", "userprofile", "home", "temp", "tmp"}}
        command = [*PYTHON, "launch.py"] if standalone else [self.server["command"], *self.server["args"]]
        return subprocess.run([*command, *map(str, args)],
                              cwd=self.plugin / self.server["cwd"], env=dict(env, **values),
                              input="".join(json.dumps(line) + "\n" for line in request),
                              encoding="utf-8", capture_output=True, timeout=20)

    def skills(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = {row["id"]: row["result"] for row in map(json.loads, result.stdout.splitlines())}
        self.assertEqual({tool["name"] for tool in rows[1]["tools"]},
                         {"list_skill_catalog", "search_skills", "get_skill_content"})
        return {skill["name"] for skill in rows[2]["structuredContent"]["skills"]}

    def test_environment_binding_and_shared_only_without_project(self):
        env = {"P2A_STORE": str(self.store)}
        self.assertEqual(self.skills(self.run_plugin(dict(env, P2A_PROJECT=str(self.project)), standalone=True)),
                         {"m5-private", "m5-shared"})
        self.assertEqual(self.skills(self.run_plugin(env, standalone=True)), {"m5-shared"})

    def test_explicit_shared_ignores_inherited_project_and_conflicts_with_project_argument(self):
        for inherited in (str(self.project), "invalid"):
            with self.subTest(inherited=inherited):
                env = {"P2A_STORE": str(self.store), "P2A_PROJECT": inherited}
                self.assertEqual(self.skills(self.run_plugin(env, ("--shared",), standalone=True)), {"m5-shared"})
        env = {"P2A_STORE": str(self.store)}
        conflict = self.run_plugin(env, ("--shared", "--project", self.project), standalone=True)
        self.assertEqual(conflict.returncode, 2)
        self.assertEqual(conflict.stdout, "")

    def test_marketplace_metadata_copied_runtime_and_active_launcher_agree(self):
        market = json.loads((self.market / ".agents/plugins/marketplace.json").read_bytes())
        manifest = json.loads((self.plugin / ".codex-plugin/plugin.json").read_bytes())
        self.assertEqual(market["version"], manifest["version"])
        program = subprocess.run([*PYTHON, str(SOURCE / "main.py"), "--version"],
                                 check=True, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(program.stdout.strip(), manifest["version"])
        entry, = market["plugins"]
        self.assertEqual(entry["name"], manifest["name"])
        self.assertEqual(self.market / entry["source"]["path"], self.plugin)
        self.assertIn("launch.py", self.server["args"])
        digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        for name in ("catalog.py", "catalog_mcp.py"):
            self.assertEqual(digest(self.plugin / "runtime/p2a" / name), digest(SOURCE / "p2a" / name))
        result = self.run_plugin({"P2A_STORE": str(self.store)},
                                 tool="search_skills", arguments={"query": "m5-shared"})
        self.assertEqual(result.returncode, 0, result.stderr)
        handshake, _, reply = map(json.loads, result.stdout.splitlines())
        self.assertEqual(handshake["result"]["serverInfo"]["version"], manifest["version"])
        response = reply["result"]["structuredContent"]
        card, = response["skills"]
        self.assertEqual(card["name"], "m5-shared")
        self.assertIn("m5-shared", card["match_reason"])

    def test_explicit_args_override_environment(self):
        env = {"P2A_STORE": "invalid", "P2A_PROJECT": str(self.root)}
        self.assertEqual(self.skills(self.run_plugin(env, ("--store", self.store, "--project", self.project),
                                                     standalone=True)),
                         {"m5-private", "m5-shared"})

    def test_invalid_paths_fail_instead_of_falling_back(self):
        for env, hint in (
            ({}, "--store"),
            ({"P2A_STORE": "."}, "--store"),
            ({"P2A_STORE": str(self.root / "missing")}, "不存在"),
            ({"P2A_STORE": str(self.store), "P2A_PROJECT": ""}, "--project"),
            ({"P2A_STORE": str(self.store), "P2A_PROJECT": str(self.root)}, "项目"),
        ):
            with self.subTest(env=env):
                result = self.run_plugin(env, standalone=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn(hint, result.stderr)

    def test_published_mcp_entry_is_shared_even_with_inherited_project(self):
        for project in (str(self.project), "invalid", ""):
            with self.subTest(inherited_project=project):
                env = {"P2A_STORE": str(self.store), "P2A_PROJECT": project}
                self.assertEqual(self.skills(self.run_plugin(env)), {"m5-shared"})
                search = self.run_plugin(env, tool="search_skills", arguments={"query": "m5-private"})
                self.assertEqual(self.skills(search), set())
                for arguments in ({"skill_id": self.ids["m5-private"]},
                                  {"skill_id": self.ids["m5-private"], "attachment": "references/guide.md"}):
                    response = self.run_plugin(env, tool="get_skill_content", arguments=arguments)
                    self.assertEqual(response.returncode, 0, response.stderr)
                    self.assertTrue(json.loads(response.stdout.splitlines()[-1])["result"]["isError"])
        self.assertNotIn("P2A_PROJECT", self.server["env_vars"])
        self.assertIn("--shared", self.server["args"])

    def test_market_launcher_diagnostics_are_opt_in_and_preserve_shared_scope(self):
        env = {"P2A_STORE": str(self.store), "P2A_PROJECT": str(self.project)}
        normal = self.run_plugin(env)
        traced = self.run_plugin(env, ("--diagnostics",))
        self.assertEqual(normal.stderr, "")
        self.assertEqual(self.skills(traced), {"m5-shared"})
        self.assertEqual(traced.stdout, normal.stdout)
        event = json.loads(traced.stderr)
        self.assertEqual((event["scope"], event["result_count"]), ("shared", 1))
        self.assertNotIn(self.ids["m5-private"], traced.stderr)

    def test_marketplace_checksum_covers_every_file_except_itself(self):
        manifest = self.market / "SHA256SUMS.txt"
        self.assertTrue(manifest.is_file())
        entries = [line.split("  ", 1) for line in manifest.read_text(encoding="utf-8").splitlines()]
        actual = {name: digest for digest, name in entries}
        expected = {path.relative_to(self.market).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in self.market.rglob("*") if path.is_file() and path != manifest}
        self.assertNotIn(manifest.name, actual)
        self.assertEqual(len(entries), len(expected))
        self.assertEqual(actual, expected)
