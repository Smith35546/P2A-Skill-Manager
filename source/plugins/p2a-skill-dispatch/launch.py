"""Pass explicit plugin configuration to the existing read-only MCP entrypoint."""
import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description="启动 P2A 只读 Skill 目录")
    parser.add_argument("--store", default=os.environ.get("P2A_STORE"),
                        help="现有 P2A 管理目录绝对路径，也可用 P2A_STORE")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--project", help="已登记项目绝对路径，也可用 P2A_PROJECT")
    scope.add_argument("--shared", action="store_true", help="只查询共享目录，忽略继承的 P2A_PROJECT")
    parser.add_argument("--diagnostics", action="store_true", help="将目录调用的 JSONL 诊断写入 stderr")
    parser.add_argument("--diagnostics-version", choices=("1", "2"), default="1")
    parser.add_argument("--diagnostics-file", help="操作者显式选择的本地 v2 诊断 JSONL 绝对路径")
    parser.add_argument("--usage-db", help="操作者显式选择的独立监测库绝对路径")
    parser.add_argument("--plugin-db", help="显式授权当前目录插件计数的监测库绝对路径")
    parser.add_argument("--share-plugin-usage", action="store_true")
    parser.add_argument("--usage-stream", action="append", help="操作者授权本次 MCP 进程访问的本地别名，可重复")
    args = parser.parse_args()
    project = args.project
    if project is None and not args.shared:
        project = os.environ.get("P2A_PROJECT")
    if args.store is None or not Path(args.store).is_absolute():
        parser.error("请用 --store 或 P2A_STORE 指定现有管理目录的绝对路径")
    if project is not None and not Path(project).is_absolute():
        parser.error("--project 或 P2A_PROJECT 必须是已登记项目的绝对路径")
    if args.usage_db is not None and not Path(args.usage_db).is_absolute():
        parser.error("--usage-db 必须是绝对路径")
    if args.diagnostics_file is not None and not Path(args.diagnostics_file).is_absolute():
        parser.error("--diagnostics-file 必须是绝对路径")

    runtime = Path(__file__).resolve().parent / "runtime"
    if not (runtime / "p2a" / "cli.py").is_file():
        parser.error("插件缺少 P2A 运行文件，请使用完整构建的安装包")
    sys.path.insert(0, str(runtime))
    from p2a.cli import main as run_p2a

    command = ["mcp", "--store", args.store]
    if project is not None:
        command.extend(("--project", project))
    if args.diagnostics:
        command.extend(("--diagnostics", "--diagnostics-version", args.diagnostics_version))
    if args.diagnostics_file is not None:
        command.extend(("--diagnostics-file", args.diagnostics_file))
    if args.usage_db is not None:
        command.extend(("--usage-db", args.usage_db))
    if args.plugin_db is not None:
        if not Path(args.plugin_db).is_absolute():
            parser.error("--plugin-db 必须是绝对路径")
        command.extend(("--plugin-db", args.plugin_db))
    if args.share_plugin_usage:
        command.append("--share-plugin-usage")
    for stream in args.usage_stream or ():
        command.extend(("--usage-stream", stream))
    return run_p2a(command)


if __name__ == "__main__":
    raise SystemExit(main())
