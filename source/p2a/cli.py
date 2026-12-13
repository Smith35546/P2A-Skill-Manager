from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from p2a import __version__
from p2a.audit import Store, prune, verify
from p2a.contracts import DEFAULT, MAX_MESSAGE, SCENARIOS, Manifest, Rejected, canonical, decode


CATALOG_READS = {"list", "search", "get"}


def doctor():
    data = {"platform": sys.platform, "python": sys.version.split()[0],
            "mode": "transparent_host_testbench", "mock_backend_available": os.name == "nt",
            "third_party_skills_enabled": False, "real_gateway_enabled": False,
            "os_network_isolation": False, "system_changes_performed": False}
    if os.name == "nt":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            for source, target in (("EditionID", "windows_edition"), ("DisplayVersion", "windows_version"),
                                   ("CurrentBuild", "windows_build"), ("UBR", "windows_revision")):
                data[target] = winreg.QueryValueEx(key, source)[0]
        data["windows_sandbox_binary_present"] = (Path(os.environ["SystemRoot"]) / "System32" / "WindowsSandbox.exe").is_file()
        data["sandbox_edition_supported"] = not data["windows_edition"].startswith("Core")
        data["sandbox_status"] = "not_selected_not_tested"
    return data


def profile_command(db, args):
    from p2a.skill_document import ManagerError
    from p2a.skill_profiles import (PROFILE_FILE_LIMIT, check_profile_source, profile_evidence,
                                    save_profile, show_profile)

    if args.decision == "profile-evidence":
        return profile_evidence(db, args.skill_id, args.reference)
    if args.decision == "profile-show":
        return show_profile(db, args.skill_id)
    if args.decision == "profile-check-source":
        return check_profile_source(db, args.skill_id)
    with args.file.open("rb") as stream:
        raw = stream.read(PROFILE_FILE_LIMIT + 1)
    if len(raw) > PROFILE_FILE_LIMIT:
        raise ManagerError("档案文件超过 64 KiB")
    try:
        fields = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ManagerError("档案文件须为 UTF-8 JSON") from exc
    return save_profile(db, args.skill_id, fields, reference_paths=args.reference,
                        expected_hash=args.expected_hash)


def catalog_query(catalog, args):
    if args.decision == "get":
        skill = catalog.get_skill_content(args.skill_id, attachment=args.attachment, include_profile=args.include_profile)
        return None if skill is None else {"skill": skill}
    page = {"offset": args.offset}
    if args.limit is not None:
        page["limit"] = args.limit
    if args.decision == "search":
        return catalog.search_skills(args.query, category=args.category, page=True, **page)
    view = args.view or ("skills" if args.category is not None else "categories")
    if view == "skills":
        return catalog.list_skill_catalog(args.category, page=True, **page)
    if args.category is not None:
        from p2a.skill_document import ManagerError
        raise ManagerError("分类筛选仅适用于 Skill 列表")
    return catalog.list_categories(**page)


def catalog_read_error(code, message, **details):
    print(canonical({"ok": False, "code": code, "message": message, **details}), file=sys.stderr)
    return 2


def read_catalog(args):
    from p2a.catalog import AmbiguousSkill, Catalog, CatalogScopeError
    from p2a.skill_document import ManagerError

    try:
        registry = Catalog(args.store, project=args.project)
    except CatalogScopeError:
        return catalog_read_error("scope_unavailable", "项目作用域不可用")
    except (ManagerError, OSError, sqlite3.Error):
        return catalog_read_error("catalog_unavailable", "无法访问 P2A 调度目录数据")
    try:
        with registry:
            result = catalog_query(registry, args)
    except CatalogScopeError:
        return catalog_read_error("scope_unavailable", "项目作用域不可用")
    except AmbiguousSkill as exc:
        return catalog_read_error("ambiguous_skill", "Skill 名称有歧义，请使用可见候选 ID", candidates=exc.candidates)
    except ManagerError as exc:
        return catalog_read_error("invalid_request", str(exc))
    except (OSError, sqlite3.Error):
        return catalog_read_error("catalog_unavailable", "无法访问 P2A 调度目录数据")
    if result is None:
        return catalog_read_error("content_unavailable", "Skill 内容不可用")
    print(canonical(result))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="P2A 透明宿主测试台：只运行内置可信 Mock；不提供安全沙箱。")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="只读检查系统与运行能力")
    commands.add_parser("menu", help="打开中文操作菜单")
    manager = commands.add_parser("manager", help="打开中文 Skill 管理器")
    manager.add_argument("--store", type=Path, default=Path(__file__).resolve().parents[1] / "runtime" / "manager")
    catalog = commands.add_parser("catalog", help="查看或明确调整 Skill 调度资格")
    catalog.add_argument("--store", type=Path, required=True)
    decisions = catalog.add_subparsers(dest="decision", required=True)
    listing = decisions.add_parser("list", help="分页查看已准入且当前作用域可见的 Skill 或分类")
    listing.add_argument("--view", choices=("categories", "skills"))
    search = decisions.add_parser("search", help="检索当前作用域可见的 Skill")
    search.add_argument("query")
    content = decisions.add_parser("get", help="读取可见 Skill 的正文或登记附件")
    content.add_argument("skill_id")
    content.add_argument("--attachment")
    content.add_argument("--include-profile", action="store_true")
    for reader in (listing, search, content):
        reader.add_argument("--project", help="绑定到已登记项目，省略时只查询共享条目")
    for paged in (listing, search):
        paged.add_argument("--category")
        paged.add_argument("--limit", type=int)
        paged.add_argument("--offset", type=int, default=0)
    decisions.add_parser("migrate", help="保留旧记录并建立稳定 Skill ID")
    decisions.add_parser("status", help="查看现有登记的调度资格")
    admit = decisions.add_parser("admit", help="确认纳入一个 Skill 并指定分类")
    admit.add_argument("skill_id")
    admit.add_argument("--category", required=True)
    scope = admit.add_mutually_exclusive_group(required=True)
    scope.add_argument("--global", dest="global_scope", action="store_true", help="在跨项目目录中纳入该 Skill")
    scope.add_argument("--project", help="只在指定已登记项目中纳入该 Skill")
    hold = decisions.add_parser("hold", help="从动态调度范围移出一个 Skill")
    hold.add_argument("skill_id")
    for operation, description in (
        ("profile-evidence", "查看能力档案所依据的已确认正文和所选参考"),
        ("profile-set", "创建或修改能力档案"),
        ("profile-show", "查看完整能力档案与状态"),
        ("profile-check-source", "主动核对磁盘来源与确认快照"),
    ):
        profile = decisions.add_parser(operation, help=description)
        profile.add_argument("skill_id")
        if operation in ("profile-evidence", "profile-set"):
            profile.add_argument("--reference", action="append", default=[], help="档案依据的登记文本附件相对路径")
        if operation == "profile-set":
            profile.add_argument("--file", type=Path, required=True)
            profile.add_argument("--expected-hash", required=True)
    mcp = commands.add_parser("mcp", help="启动只读的 Skill 查询服务（stdio）")
    mcp.add_argument("--store", type=Path, required=True)
    mcp.add_argument("--project", help="绑定到指定已登记项目，省略时只查询全局条目")
    mcp.add_argument("--diagnostics", action="store_true", help="将目录调用的 JSONL 诊断写入 stderr")
    mcp.add_argument("--diagnostics-version", type=int, choices=(1, 2), default=1,
                     help="诊断输出格式；使用 --diagnostics 开启")
    mcp.add_argument("--diagnostics-file", type=Path, help="本地独立 JSONL 文件，显式开启 v2 文件诊断")
    mcp.add_argument("--plugin-db", type=Path, help="显式采集当前目录的插件开销到已有监测库")
    mcp.add_argument("--share-plugin-usage", action="store_true", help="允许读取授权监测库中的当前目录插件开销")
    mcp.add_argument("--usage-db", type=Path, help="只读监测库；与 --usage-stream 同时显式配置")
    mcp.add_argument("--usage-stream", action="append", help="授权当前 MCP 进程查询指定监测流，可重复")
    commands.add_parser("monitor-diagnostics", help="只读汇总 stdin 中的 v2 诊断 JSONL")
    history = commands.add_parser("monitor-history", help="导入显式提供的单会话 JSONL，保存历史检查点")
    history.add_argument("--history-db", type=Path, required=True, help="监测专用 SQLite，不使用 Skill 中央库")
    history.add_argument("--stream", required=True, help="同一会话和同一事件流始终复用同一本地别名")
    history.add_argument("--origin", choices=("root", "child", "unknown"), default="unknown")
    feed = commands.add_parser("monitor-feed", help="增量导入 Context Monitor 的脱敏输出")
    feed.add_argument("--feed", type=Path, required=True)
    feed.add_argument("--history-db", type=Path, required=True)
    feed.add_argument("--stream", required=True)
    feed.add_argument("--origin", choices=("root", "child", "unknown"), default="unknown")
    feed.add_argument("--watch", action="store_true", help="每 3 秒读取追加记录，按 Ctrl+C 退出")
    usage = commands.add_parser("monitor-query", help="只读查询一个显式选择的本地监测流")
    usage.add_argument("--history-db", type=Path, required=True)
    choice = usage.add_mutually_exclusive_group(required=True)
    choice.add_argument("--stream")
    choice.add_argument("--plugin-store", type=Path, help="读取本地指定 Skill 目录的插件统计")
    usage.add_argument("--project", type=Path)
    usage.add_argument("--start", help="UTC 起日，YYYY-MM-DD")
    usage.add_argument("--end", help="UTC 截止日，不含当日")
    panel = commands.add_parser("monitor-panel", help="打开使用同一统计口径的本地只读窗口")
    panel.add_argument("--history-db", type=Path, required=True)
    panel.add_argument("--stream", required=True)
    panel.add_argument("--plugin-store", type=Path, help="显示指定目录的插件开销")
    panel.add_argument("--project", type=Path)
    panel.add_argument("--start")
    panel.add_argument("--end")
    panel.add_argument("--diagnostics-file", type=Path, help="可选本地 v2 诊断文件，不与会话归并")
    quota = commands.add_parser("monitor-quota", help="主动读取 Codex 账户额度，不调用模型")
    quota.add_argument("--codex-exe", required=True, type=Path, help="显式指定受信任的 Codex 程序绝对路径")
    commands.add_parser("monitor-snapshot", help="只读解析 stdin 中显式选择的 Context Monitor 快照")
    monitoring = commands.add_parser("monitor", help="统一启动、停止和查询本地监测")
    monitor_actions = monitoring.add_subparsers(dest="monitor_action", required=True)
    for action in ("start", "stop", "status", "query", "panel", "quota", "_worker"):
        managed = monitor_actions.add_parser(action)
        managed.add_argument("--state-dir", type=Path)
        if action == "start":
            managed.add_argument("--session", action="append", help="首次授权时指定 别名=会话UUID，可重复")
            managed.add_argument("--current", metavar="ALIAS", help="授权 CODEX_THREAD_ID 指定的当前会话")
            managed.add_argument("--codex-home", type=Path)
            managed.add_argument("--panel", action="store_true")
            managed.add_argument("--diagnostics-file", type=Path)
        if action in ("query", "panel"):
            managed.add_argument("--stream")
            managed.add_argument("--start")
            managed.add_argument("--end")
        if action == "query":
            managed.add_argument("--aggregate", action="store_true")
        if action == "panel":
            managed.add_argument("--diagnostics-file", type=Path)
        if action in ("start", "panel"):
            managed.add_argument("--plugin-store", type=Path)
            managed.add_argument("--project", type=Path)
        if action == "quota":
            managed.add_argument("--codex-exe", required=True, type=Path)
        if action == "_worker":
            managed.add_argument("--generation", required=True)
    run = commands.add_parser("run", help="运行内置 Mock，逐步显示监督事件")
    options = run.add_mutually_exclusive_group()
    options.add_argument("--case", choices=sorted(SCENARIOS), default=None)
    options.add_argument("--manifest", type=Path)
    run.add_argument("--store", type=Path, required=True)
    run.add_argument("--quiet", action="store_true", help="仅输出汇总，不显示逐步事件")
    for name in ("verify", "cleanup"):
        cmd = commands.add_parser(name, help="核验记录" if name == "verify" else "按 7/30 天规则清理到期记录")
        cmd.add_argument("--store", type=Path, required=True)
        if name == "verify":
            cmd.add_argument("experiment_id")
    args = parser.parse_args(argv)
    if args.command == "monitor":
        from p2a.monitor_runtime import run_cli
        return run_cli(args)
    if args.command == "monitor-panel":
        try:
            from tkinter import TclError
        except ImportError:
            print("此 Python 安装未提供 Tk 界面。", file=sys.stderr)
            return 2
        from p2a.monitor_panel import show
        try:
            show(args.history_db, args.stream, start=args.start, end=args.end, diagnostics=args.diagnostics_file,
                 plugin_store=args.plugin_store, project=args.project)
        except TclError:
            print("无法打开监测窗口。", file=sys.stderr)
            return 2
        return 0
    if args.command == "monitor-feed":
        import sqlite3
        from time import sleep
        from p2a.monitor_feed import poll
        previous = None
        try:
            while True:
                report = poll(args.feed, args.history_db, args.stream, args.origin)
                if report != previous:
                    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
                if not args.watch:
                    return 0
                previous = report
                sleep(3)
        except KeyboardInterrupt:
            return 0
        except (ValueError, OSError, sqlite3.Error, RecursionError):
            print(canonical({"error": "invalid_or_replaced_monitor_feed"}), file=sys.stderr)
            return 2
    if args.command == "monitor-query":
        import sqlite3
        from p2a.monitor_usage import query
        try:
            if args.plugin_store:
                from p2a.catalog import Catalog, CatalogScopeError
                from p2a.skill_document import ManagerError
                from p2a.plugin_usage import report as plugin_report
                try:
                    with Catalog(args.plugin_store, project=args.project) as catalog:
                        report = plugin_report(args.history_db, catalog, start=args.start, end=args.end)
                except (ManagerError, CatalogScopeError):
                    raise ValueError("Unavailable catalog scope") from None
            else:
                report = query(args.history_db, args.stream, start=args.start, end=args.end)
            if report is None:
                raise ValueError("Monitoring stream unavailable")
        except (ValueError, OSError, sqlite3.Error):
            print(canonical({"error": "usage_unavailable_or_invalid_request"}), file=sys.stderr)
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "monitor-history":
        import sqlite3
        from p2a.monitor_history import ingest, jsonl
        try:
            report = ingest(args.history_db, args.stream, args.origin, jsonl(sys.stdin))
        except (ValueError, OSError, sqlite3.Error):
            print("无法导入监测历史；请检查独立数据库、会话别名和批次。", file=sys.stderr)
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "monitor-quota":
        from p2a.monitor_quota import QuotaUnavailable, read_codex
        try:
            report = read_codex(args.codex_exe)
        except QuotaUnavailable as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "monitor-snapshot":
        from p2a.monitor_snapshot import project
        try:
            raw = sys.stdin.read(65_537)
            if len(raw) > 65_536:
                raise ValueError("Snapshot too large")
            row = json.loads(raw)
            report = project(row)
        except (ValueError, RecursionError):
            print("无法读取 Context Monitor JSON 快照。", file=sys.stderr)
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "monitor-diagnostics":
        from p2a.monitor_diagnostics import read_jsonl, summarize
        print(json.dumps(summarize(read_jsonl(sys.stdin)), ensure_ascii=False, indent=2))
        return 0
    if args.command == "catalog" and args.decision in CATALOG_READS:
        return read_catalog(args)
    if args.command in ("catalog", "mcp"):
        from p2a.catalog import Catalog
        from p2a.skill_document import ManagerError

        try:
            if args.command == "mcp":
                from p2a.catalog_mcp import serve
                from p2a.monitor_history import STREAM
                if (args.usage_db is None) != (args.usage_stream is None) or (
                    args.usage_stream is not None and
                    (len(args.usage_stream) > 32 or not all(STREAM.fullmatch(stream) for stream in args.usage_stream))
                ):
                    parser.error("监测查询需同时指定 --usage-db 和有效的 --usage-stream")
                usage_options = (args.usage_db.absolute(), tuple(dict.fromkeys(args.usage_stream))) if args.usage_db else None
                if args.share_plugin_usage and not usage_options:
                    parser.error("插件汇总需显式配置只读监测库及授权流")
                serve(args.store, project=args.project, diagnostics=args.diagnostics,
                      diagnostics_version=args.diagnostics_version, diagnostics_file=args.diagnostics_file,
                      usage=usage_options, plugin_db=args.plugin_db, share_plugin_usage=args.share_plugin_usage)
            else:
                with Catalog(args.store, writable=args.decision in ("migrate", "admit", "hold", "profile-set")) as registry:
                    if args.decision == "status":
                        result = {"skills": registry.decisions()}
                    elif args.decision == "migrate":
                        result = {"status": "ready", "registered": len(registry.decisions())}
                    elif args.decision == "admit":
                        result = registry.admit(args.skill_id, args.category, project=args.project)
                        if args.global_scope:
                            result["scope"] = "global"
                    elif args.decision == "hold":
                        result = registry.hold(args.skill_id)
                    else:
                        result = profile_command(registry.db, args)
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except ManagerError as exc:
            print(str(exc), file=sys.stderr)
        except (OSError, sqlite3.Error):
            print("无法访问 P2A 调度目录数据。请确认 --store 指向已有管理目录。", file=sys.stderr)
        return 2
    try:
        if args.command == "manager":
            from p2a.manager_console import menu as manager_menu
            return manager_menu(args.store)
        if args.command == "menu":
            from p2a.console import menu
            return menu()
        if args.command == "doctor":
            result = doctor()
        elif args.command == "run":
            if os.name != "nt":
                raise Rejected("windows_required_no_fallback")
            if args.manifest:
                with args.manifest.open("rb") as stream:
                    raw = stream.read(MAX_MESSAGE + 1)
                manifest = Manifest.parse(decode(raw.decode("utf-8")))
            else:
                manifest = replace(DEFAULT, scenario=args.case or "collaboration")
            command = [sys.executable, "-X", "utf8", "-I", "-S", str(Path(__file__).with_name("supervisor.py")),
                       "--store", str(args.store.resolve()), "--parent-pid", str(os.getpid())]
            if not args.quiet:
                command.append("--trace")
            process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                process.stdin.write((canonical(manifest.to_dict()) + "\n").encode("ascii"))
                process.stdin.close()
                return process.wait()
            except KeyboardInterrupt:
                # Do not kill Supervisor: exiting this controller lets it revoke,
                # terminate its Job and write terminal audit records itself.
                print(canonical({"status": "controller_stopping", "cleanup": "supervisor_parent_watch"}))
                return 130
        elif args.command == "verify":
            if not args.store.is_dir():
                raise Rejected("store_not_found")
            result = verify(args.store, args.experiment_id)
        else:
            if not args.store.is_dir():
                raise Rejected("store_not_found")
            with Store(args.store) as store:
                result = {"removed": prune(store), "retention_days": {"logs": 7, "evidence": 30}}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == 'verify':
            return 0 if result.get('result_verified') is True and result.get('publication_status') == 'confirmed' else 2
        return 0
    except (Rejected, OSError, ValueError, KeyError, TypeError) as exc:
        # No arbitrary filesystem names, payloads or provider secrets in errors.
        message = str(exc) if isinstance(exc, Rejected) else "operation_failed_closed"
        print(canonical({"error": message, **({'verification_status': 'unverified'} if args.command == 'verify' else {})}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
