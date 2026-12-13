"""Chinese terminal UI for the local Skill registry."""
import json
from pathlib import Path
import sqlite3

from p2a.audit import read_chain, verify
from p2a.manager import ADDITION_DOCUMENT, Manager, ManagerError
from p2a.project_skills import (
    install, install_plan, installation_status, installations, uninstall, update, update_plan,
)


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "skills" / "p2a-add"
PROJECT_STATES = {"available": "可用", "missing": "目录不存在", "inaccessible": "目录不可访问"}
INSTALL_STATES = {
    "uninstalled": "未安装",
    "consistent": "已安装且与登记版本一致",
    "update_available": "已安装但存在可用更新",
    "externally_modified": "已安装副本被外部修改",
    "files_missing": "安装文件缺失",
    "unknown": "安装状态无法确认",
}


def choose(rows, prompt):
    raw = input(prompt).strip()
    if not raw:
        return None
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 9 or not 1 <= int(raw) <= len(rows):
        raise ManagerError("请输入列表内的编号")
    return rows[int(raw) - 1]


def show_call(call):
    print(f"调用编号：{call['id']}　时间（UTC）：{call['utc']}\nSkill：{call['name']}　方式：{call['mode']}")
    if call["skill_id"] is not None:
        print("Skill ID：" + call["skill_id"])
    print("输入：" + json.dumps(call["input"], ensure_ascii=False))
    print("调用状态：" + call["status"])
    if call["output"] is not None:
        print("返回：" + json.dumps(call["output"], ensure_ascii=False))
    if call["error"]:
        print("原因：" + call["error"])
    if call["experiment_id"]:
        print("实验编号：" + call["experiment_id"])


def show_history(manager):
    rows = manager.history()
    if not rows:
        print("暂无调用日志。")
        return
    for i, row in enumerate(rows, 1):
        print(f"{i}. {row['utc']}  {row['name']}  {row['mode']}  {row['status']}")
    row = choose(rows, "查看哪条日志？输入编号，回车返回：")
    if not row:
        return
    call = manager.call_log(row["id"])
    show_call(call)
    run_id = call["experiment_id"]
    if run_id:
        root = manager.home / "audit"
        print(f"监督日志：{root / 'logs' / (run_id + '.jsonl')}")
        result = verify(root, run_id)
        print("当前审计核验：" + result["status"])
        if result.get("result_verified") is True:
            events, _ = read_chain(root / "logs" / (run_id + ".jsonl"), run_id)
            for event in events:
                op = event["details"].get("op", "")
                print(f"  {event['sequence']:2}  {event['kind']}  {op}")


def show_manifest(manifest):
    if manifest is None:
        print("资源清单尚未登记。可用 10 检查并建立清单。")
        return
    print(f"资源清单（{len(manifest)} 个文件）")
    for item in manifest:
        print(f"  {item['path']}  {item['size']} 字节  SHA-256 {item['sha256']}")


def project_document_exists(row):
    try:
        return (Path(row["destination"]) / "SKILL.md").is_file()
    except OSError:
        return None


def show_changes(changes, labels):
    for key, label in labels:
        if changes[key]:
            print(f"{label}：" + "、".join(changes[key]))


def show_installations(manager, rows):
    if not rows:
        print("暂无项目安装记录。")
        return
    for i, row in enumerate(rows, 1):
        document = {True: "存在", False: "未找到", None: "无法确认"}[project_document_exists(row)]
        print(f"  {i}. {row['name']}  {row['destination']}  "
              f"（受管记录：{len(row['files'])} 个文件，当前 SKILL.md：{document}）")
        if row["skill_id"] is None:
            print("     旧安装记录无法绑定到已登记的 Skill")
            continue
        status = installation_status(manager, row["skill_id"], row["project"])
        print("     " + INSTALL_STATES[status["status"]])
        if status.get("reason"):
            print("     " + status["reason"])
        show_changes(status, (("missing", "缺失"), ("modified", "外部修改"), ("extra", "非受管项")))


def show_projects(rows):
    if not rows:
        print("暂无登记项目。可用 11 输入目录并切换。")
    for i, row in enumerate(rows, 1):
        marker = " ← 当前项目" if row["current"] else ""
        state = PROJECT_STATES[row["status"]]
        print(f"  {i}. [{state}] {row['project']}  受管副本 {row['installations']} 个{marker}")
        if row.get("message"):
            print("     " + row["message"])


def select_project(manager):
    rows = manager.projects()
    show_projects(rows)
    entry = input("项目编号或目录（回车清除当前选择）：").strip().strip('"')
    if not entry:
        manager.select_project(None)
        return
    if entry.isascii() and entry.isdecimal():
        if len(entry) > 9 or not 1 <= int(entry) <= len(rows):
            raise ManagerError("请输入列表内的编号")
        project = rows[int(entry) - 1]["project"]
    else:
        project = manager.add_project(entry)["project"]
    print("当前项目：" + manager.select_project(project)["project"])


def manage_projects(manager):
    rows = manager.projects()
    show_projects(rows)
    op = input("1 登记项目  2 查看某项目的受管 Skill  3 移出项目列表  回车返回：").strip()
    if op == "1":
        folder = input("项目目录（回车返回）：").strip().strip('"')
        if folder:
            row = manager.add_project(folder)
            print(f"已登记项目：{row['project']}（{PROJECT_STATES[row['status']]}）")
    elif op in ("2", "3") and rows:
        row = choose(rows, "项目编号（回车返回）：")
        if row is None:
            return
        if op == "2":
            show_installations(manager, [record for record in installations(manager)
                                         if Path(record["project"]) == Path(row["project"])])
        elif input(f"将 {row['project']} 移出列表并保留文件及安装记录？输入“是”确认：").strip() == "是":
            manager.remove_project(row["project"])
            print("已移出项目列表。")


def check_source(manager, selected):
    preview = manager.inspect_source(selected)
    show_manifest(preview["manifest"])
    if not preview["changed"]:
        print("来源与登记快照一致。")
        return
    if preview["previous_manifest"] is None:
        print("此登记来自 M1，确认后将保存当前来源的文件清单和原始文档。")
    if "SKILL.md" in preview["added"] or "SKILL.md" in preview["modified"]:
        print("当前来源元数据：" + json.dumps(preview["metadata"], ensure_ascii=False))
    show_changes(preview, (("added", "新增"), ("removed", "移除"), ("modified", "修改")))
    if input("采用上面检查的来源更新登记快照？输入“是”确认：").strip() != "是":
        return
    manager.refresh_reviewed(selected, confirmed=True, review_sha256=preview["review_sha256"])
    print("已更新登记快照。")


def install_selected(manager, selected, project):
    if project is None:
        print("请先用 11 选择项目文件夹。")
        return
    plan = install_plan(manager, selected, project)
    print(f"安装来源：{plan['source']}\n安装位置：{plan['destination']}")
    show_manifest(plan["files"])
    print("安装预览 SHA-256：" + plan["review_sha256"])
    if input("安装上述文件？输入“是”确认：").strip() != "是":
        return
    install(manager, selected, project, confirmed=True, review_sha256=plan["review_sha256"])
    print("已安装到所选项目。")


def uninstall_selected(manager, selected):
    rows = installations(manager, selected)
    show_installations(manager, rows)
    if not rows:
        return
    row = choose(rows, "卸载哪个项目中的 Skill？输入编号，回车返回：")
    if row is None:
        return
    print("卸载位置：" + row["destination"])
    show_manifest(row["files"])
    if input("卸载该项目中的受管文件？输入“是”确认：").strip() != "是":
        return
    result = uninstall(manager, selected, row["project"], confirmed=True,
                       installation_id=row["installation_id"])
    for key, label in (("removed", "已移除"), ("preserved", "已保留"),
                       ("missing", "已缺失"), ("blocked", "待处理")):
        if result[key]:
            print(f"{label}：" + "、".join(result[key]))
    if "SKILL.md" in result["preserved"]:
        print("已保留项目中的 SKILL.md，Codex 仍可能发现该 Skill。")
    print("卸载尚待处理。" if result["blocked"] else "卸载完成。")


def update_selected(manager, selected, project):
    if project is None:
        print("请先用 11 选择项目文件夹。")
        return
    plan = update_plan(manager, selected, project)
    print("更新位置：" + plan["destination"])
    labels = (("added", "新增"), ("changed", "修改"), ("removed", "移除"))
    show_changes(plan, labels)
    print("更新预览 SHA-256：" + plan["review_sha256"])
    if input("仅更新上面所选项目中的受管副本？输入“是”确认：").strip() != "是":
        return
    result = update(manager, selected, project, confirmed=True, review_sha256=plan["review_sha256"])
    print("已更新所选项目：" + result["destination"])
    show_changes(result, (("added", "已新增"), ("changed", "已修改"), ("removed", "已移除")))
    if result.get("cleanup_retained"):
        print("部分临时文件需检查，已保留：" + result["cleanup_retained"])


def menu(store):
    print("P2A M4.2 · 本地 Skill 管理器\n兼容 P2A M2.1 管理数据")
    print("数据目录：" + str(Path(store).resolve()))
    selected = None
    selected_name = None
    query = ""
    try:
        with Manager(store) as manager:
            while True:
                rows = manager.skills(query)
                current = manager.current_project()
                project = current["project"] if current else None
                project_label = f"{project}（{PROJECT_STATES[current['status']]}）" if current else "未选择"
                print(f"\n当前 Skill：{selected_name or '未选择'}　项目：{project_label}")
                print(f"已登记 Skill（搜索：{query}）" if query else "已登记 Skill")
                for i, row in enumerate(rows, 1):
                    state = "已启用" if row["enabled"] else "已禁用"
                    marker = " ←" if row["skill_id"] == selected else ""
                    description = " ".join(row["description"].split())
                    if project is not None:
                        status = installation_status(manager, row["skill_id"], project)["status"]
                        state += " ｜ " + INSTALL_STATES[status]
                    print(f"  {i}. [{state}] {row['name']}  {description}{marker}\n"
                          f"     来源：{row['source']}  {row['folder']}")
                if not rows:
                    print("  搜索无匹配项。" if query else "  暂无。用 1 导入本地文件夹或随附示例。")
                print("项目  11 选择项目  15 项目管理  12 安装  16 更新项目副本  13 安装记录  14 卸载")
                print("Skill  1 导入  2 选择  3 详情  9 搜索  10 检查来源更新  4 启用  7 禁用  8 取消注册")
                print("Mock  5 测试  6 日志  0 退出")
                op = input("操作：").strip()
                try:
                    if op == "0":
                        return 0
                    if op == "1":
                        folder = input("文件夹（回车导入随附加法示例）：").strip().strip('"')
                        row = manager.register(folder or EXAMPLE)
                        selected, selected_name = row["skill_id"], row["name"]
                        print("已注册并选中：" + selected_name)
                    elif op == "2":
                        row = choose(rows, "Skill 编号（回车返回）：")
                        if row:
                            selected, selected_name = row["skill_id"], row["name"]
                    elif op == "6":
                        show_history(manager)
                    elif op == "9":
                        query = input("名称或描述中的关键词（回车清除）：").strip()
                    elif op == "11":
                        select_project(manager)
                    elif op == "15":
                        manage_projects(manager)
                    elif op == "13":
                        show_installations(manager, installations(manager))
                    elif op not in ("3", "4", "5", "7", "8", "10", "12", "14", "16"):
                        print("请输入菜单中的数字。")
                    elif selected is None:
                        print("请先用 2 选择一个 Skill。")
                    elif op == "3":
                        skill = manager.detail(selected)
                        state = "已启用" if skill["enabled"] else "已禁用"
                        print(f"P2A 登记状态：已登记\nP2A 启用状态：{state}")
                        print(f"Skill ID：{skill['skill_id']}\n来源：{skill['source']}")
                        print(f"文件夹：{skill['folder']}\n元数据：{json.dumps(skill['metadata'], ensure_ascii=False)}")
                        print("指令正文：\n" + skill["instructions"])
                        show_manifest(skill["manifest"])
                        print("Codex 项目受管副本：")
                        show_installations(manager, installations(manager, selected))
                    elif op in ("4", "7"):
                        manager.enable(selected, op == "4")
                        print("已启用。" if op == "4" else "已禁用。")
                        if op == "7":
                            records = installations(manager, selected)
                            if any(project_document_exists(row) for row in records):
                                print("该 Skill 已在 P2A 中禁用，但仍存在已安装的 Codex 项目副本。"
                                      "若希望 Codex 不再发现它，请进入项目安装记录并确认卸载。")
                            if records:
                                print("仍有项目安装记录。用 13 查看，用 14 确认卸载。")
                    elif op == "5":
                        if manager.detail(selected)["digest"] == ADDITION_DOCUMENT:
                            print("测试输入：a = 2，b = 3（可信加法 Mock）", flush=True)
                        else:
                            print("测试输入：读取登记的指令快照并返回回执。", flush=True)
                        show_call(manager.invoke(selected))
                    elif op == "10":
                        check_source(manager, selected)
                    elif op == "12":
                        install_selected(manager, selected, project)
                    elif op == "14":
                        uninstall_selected(manager, selected)
                    elif op == "16":
                        update_selected(manager, selected, project)
                    elif input(f"仅取消注册 {selected_name}？输入“是”确认：").strip() == "是":
                        manager.unregister(selected)
                        selected = selected_name = None
                        print("已取消注册，保留原文件。")
                except (ValueError, OSError, sqlite3.Error) as exc:
                    print("操作未完成：" + str(exc))
    except (KeyboardInterrupt, EOFError):
        print("\n已退出。")
        return 0
    except (ManagerError, OSError, sqlite3.Error) as exc:
        print("管理数据不可用：" + str(exc))
        return 2

