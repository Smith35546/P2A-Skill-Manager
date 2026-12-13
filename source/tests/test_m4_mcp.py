"""Exercise the catalog MCP using the normal stdio subprocess entry point."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager


ROOT = Path(__file__).resolve().parents[1]


def request(request_id, method, **params):
    message = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params:
        message["params"] = params
    return json.dumps(message, ensure_ascii=False).encode("utf-8")


def initialize(version="2025-11-25"):
    return request("init", "initialize", protocolVersion=version, capabilities={},
                   clientInfo={"name": "test-client", "version": "1.0"})


class M4McpTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = self.root / "管理库"

    def exchange(self, *messages):
        process = subprocess.run([
            sys.executable, "-I", "-S", "-B", str(ROOT / "main.py"), "mcp", "--store", str(self.store),
        ], input=b"\n".join(messages) + b"\n", capture_output=True, timeout=20)
        self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(process.stderr, b"")
        replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertTrue(all(reply["jsonrpc"] == "2.0" for reply in replies))
        return replies

    def skill(self, name, description, instructions):
        folder = self.root / name
        folder.mkdir()
        document = folder / "SKILL.md"
        document.write_bytes((f"---\nname: {name}\ndescription: {description}\n---\n"
                              f"{instructions}\n").encode("utf-8"))
        return folder

    def test_only_published_catalog_is_available_through_stdio(self):
        published = self.skill("inventory-guide", "仓库点验指南", "读取已核对的记录。")
        private = self.skill("private-guide", "仓库点验草稿", "不得公开的草稿。")
        with Manager(self.store) as manager:
            for folder in (published, private):
                manager.register(folder)
                manager.enable(folder.name, True)
        with Catalog(self.store, writable=True) as catalog:
            catalog.admit(published.name, "仓库")
        before = {entry.name: entry.read_bytes() for entry in self.store.iterdir()}

        replies = self.exchange(
            initialize(), request(None, "notifications/initialized"),
            request(1, "tools/list"),
            request(2, "tools/call", name="list_skill_catalog", arguments={"category": "仓库"}),
            request(3, "tools/call", name="search_skills", arguments={"query": "点验", "category": "仓库"}),
            request(4, "tools/call", name="get_skill_content", arguments={"skill_id": published.name}),
            request(5, "tools/call", name="get_skill_content", arguments={"skill_id": private.name}),
            request(6, "tools/call", name="get_skill_content", arguments={"path": str(private)}),
            request(7, "tools/call", name="always_on", arguments={}),
            request(8, "resources/read", uri=(private / "SKILL.md").as_uri()),
        )
        self.assertEqual([reply["id"] for reply in replies], ["init", *range(1, 9)])
        handshake, discover, listing, search, content, hidden, path, write, resource = replies
        self.assertEqual(handshake["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(handshake["result"]["capabilities"], {"tools": {"listChanged": False}})
        tools = discover["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools],
                         ["list_skill_catalog", "search_skills", "get_skill_content"])
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in tools))
        for reply in (listing, search, content):
            result = reply["result"]
            self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        row, = listing["result"]["structuredContent"]["skills"]
        found, = search["result"]["structuredContent"]["skills"]
        self.assertEqual(row["skill_id"], found["skill_id"])
        self.assertEqual(found["profile_status"], "missing")
        self.assertEqual(row["name"], published.name)
        self.assertNotIn("instructions", row)
        self.assertIn("读取已核对的记录。", content["result"]["structuredContent"]["skill"]["instructions"])
        self.assertTrue(hidden["result"]["isError"])
        self.assertTrue(path["result"]["isError"])
        self.assertEqual(write["error"]["code"], -32602)
        self.assertEqual(resource["error"]["code"], -32601)
        serialized = json.dumps(replies, ensure_ascii=False)
        for sensitive in (str(self.root).replace("\\", "\\\\"), private.name, "不得公开的草稿。"):
            self.assertNotIn(sensitive, serialized)
        self.assertEqual({entry.name: entry.read_bytes() for entry in self.store.iterdir()}, before)

    def test_handshake_failures_and_old_database_are_read_only(self):
        with Manager(self.store):
            pass
        database = self.store / "manager.sqlite3"
        before = database.read_bytes()
        replies = self.exchange(
            b"\xff", b"[]", request(1, "ping"), request(2, "tools/list"),
            request(3, "initialize", protocolVersion="2025-03-26"),
            initialize("2025-03-26"), request(4, "tools/list"), request(None, "notifications/initialized"),
            request(None, "unknown/notification"),
            request(5, "tools/call", name="list_skill_catalog"),
            request(6, "tools/call", name="search_skills", arguments={}),
            request(7, "tools/call", name="list_skill_catalog", arguments={"limit": True}),
            request(8, "tools/call", name="list_skill_catalog", arguments={"limit": 101}),
            request(9, "tools/list", cursor="invalid"),
        )
        self.assertEqual([reply["id"] for reply in replies], [None, None, 1, 2, 3, "init", *range(4, 10)])
        invalid_json, invalid_request, ping, not_initialized, incomplete, init, not_ready, empty, *errors = replies
        self.assertEqual(invalid_json["error"]["code"], -32700)
        self.assertEqual(invalid_request["error"]["code"], -32600)
        self.assertEqual(ping["result"], {})
        self.assertEqual(not_initialized["error"]["code"], -32002)
        self.assertEqual(incomplete["error"]["code"], -32602)
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(not_ready["error"]["code"], -32002)
        self.assertEqual(empty["result"], {"content": [{"type": "text", "text": '{"categories":[]}'}]})
        self.assertTrue(all(reply["result"]["isError"] for reply in errors[:3]))
        self.assertEqual(errors[3]["error"]["code"], -32602)
        fallback, = self.exchange(initialize("unsupported-client-version"))
        self.assertEqual(fallback["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(database.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
