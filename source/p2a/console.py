"""Small transparent console menu, using the same tested command-line entry."""
import json
from pathlib import Path
import subprocess
import sys


def menu():
    from p2a import __version__
    from p2a.cli import doctor
    root = Path(__file__).resolve().parents[1]
    store = root / "runtime"
    cases = {"1": "collaboration", "2": "permission_probe", "3": "worker_crash"}
    print(f"P2A 透明宿主测试台 v{__version__}\n仅运行内置可信 Mock，无真实模型、无第三方 Skill。")
    print("这不是安全沙箱；程序不修改系统防火墙或安装服务。")
    while True:
        print("\n1. Agent 与 Skill 协作演示（2 + 3）\n2. 越权请求拒绝演示\n3. 异常退出与撤销演示\n4. 查看本机条件\n5. 打开 M2 Skill 管理器\n0. 退出")
        try:
            selection = input("请选择：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return 0
        if selection == "0":
            return 0
        if selection == "5":
            from p2a.manager_console import menu as manager_menu
            manager_menu(store / "manager")
            continue
        if selection == "4":
            value = doctor()
            print(f"系统：{value.get('windows_edition', value['platform'])}；Python：{value['python']}")
            print("运行方式：普通宿主进程 + Windows Job 资源限制。系统级断网：未启用。")
            print("Windows Sandbox：本版本不使用。真实模型入口：关闭。")
            continue
        if selection not in cases:
            print("请输入菜单中的数字。")
            continue
        command = [sys.executable, "-X", "utf8", "-I", "-S", str(root / "main.py"), "run", "--case", cases[selection],
                   "--store", str(store)]
        # Supervisor trace is streamed to the screen; stdout holds the final summary.
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE, text=True, encoding="utf-8", timeout=20)
            summary = json.loads(result.stdout)
            if "experiment_id" not in summary:
                print("本次未能运行，请检查保存目录是否仍被另一轮实验占用。")
                continue
            print(f"\n结果：{summary['reason']}；允许 {summary['allowed']} 次，拒绝 {summary['denied']} 次。")
            if summary["artifact"] is not None:
                print(f"协作结果：{summary['artifact']}")
            print(f"本轮权限：已撤销；进程已清空：{'是' if summary['worker_tree_empty'] else '否'}。")
            print(f"记录编号：{summary['experiment_id']}\n记录目录：{store}")
        except KeyboardInterrupt:
            print("已请求停止；监督进程负责结束本轮和保存结果。")
            return 130
        except (ValueError, subprocess.TimeoutExpired):
            print("未收到完整结果，不能认定本轮成功；请检查记录。")


if __name__ == "__main__":
    raise SystemExit(menu())
