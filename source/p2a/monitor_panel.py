"""Small read-only view of the same monitoring report used by CLI and MCP."""
from datetime import datetime, timezone
import sqlite3

from p2a.monitor_diagnostics import read_jsonl, summarize
from p2a.monitor_runtime import read, status
from p2a.monitor_usage import query


def _number(value, suffix=""):
    return "未知" if value is None else f"{value:,}{suffix}"


def _clock(text):
    return datetime.fromisoformat(text).astimezone().strftime("%m-%d %H:%M:%S") if text else "未知"


def _runtime_text(directory, stream):
    if directory is None:
        return ""
    try:
        summary = status(directory)
        entry = summary.get("streams", {}).get(stream, {})
        collection = {"unconfigured": "未配置", "running": "运行中", "stopped": "已停止",
                      "unavailable": "不可用", "starting": "正在启动"}.get(summary["state"], "未知")
        state = {"ready": "已连接", "waiting_source": "等待日志", "ambiguous_source": "日志来源不唯一",
                 "source_changed": "检测到日志替换或截断", "invalid_source": "日志不可用",
                 "store_unavailable": "无法写入监测库", "checkpoint_unavailable": "检查点不可用"}.get(
                     entry.get("state"), "等待采集")
        runtime = f"采集 {collection} · {state}　该流最近更新 {_clock(entry.get('last_update'))}"
    except (OSError, ValueError, TypeError, KeyError):
        runtime = "采集状态不可用"
    try:
        reading = read(directory/"quota.json")
        at = _clock(reading.get("observed_at") or reading.get("attempted_at"))
        values = []
        if reading["status"] == "observed" and reading["source"] == "account_rate_limits_read":
            for w in reading["windows"]:
                end = datetime.fromisoformat(w["reset_at"])
                duration, remaining = w["duration_minutes"], w["remaining_percent"]
                if type(duration) is int and type(remaining) is int and 0 <= remaining <= 100:
                    label = ("5 小时" if duration == 300 else "7 天" if duration == 10080 else f"{duration} 分钟")
                    if end > datetime.now(timezone.utc):
                        values.append(f"{label}余 {remaining}%（{_clock(end.isoformat())} 重置）")
                    else:
                        values.append(f"{label}已重置，当前额度未知")
        quota = "　".join(values) if values else "不可用"
        runtime += f"\nCodex 实际额度最近观测 {at}　{quota}"
    except (OSError, ValueError, TypeError, KeyError):
        runtime += "\nCodex 实际额度  未查询或不可用"
    return "\n"+runtime


def open_panel(root, db, stream, *, start=None, end=None, diagnostics=None, state_dir=None,
               plugin_store=None, project=None):
    import tkinter as tk
    from tkinter import ttk

    root.title("P2A 监测")
    root.minsize(710, 465)
    display = ttk.Frame(root, padding=16)
    display.pack(fill="both", expand=True)
    ttk.Label(display, text="Token 与运行诊断", font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w")
    metrics = tk.StringVar(root)
    ttk.Label(display, textvariable=metrics, justify="left").pack(anchor="w", pady=(8, 12))
    ttk.Label(display, text="按观测时间统计的区间用量（UTC，最近 31 个有记录日期）").pack(anchor="w")
    table = ttk.Treeview(display, columns=("day", "total", "input", "output"), show="headings", height=6)
    for key, title in (("day", "观测日期"), ("total", "总 Token"), ("input", "输入"), ("output", "输出")):
        table.heading(key, text=title)
        table.column(key, width=130, anchor="center")
    table.pack(fill="both", expand=True)
    diagnostics_text = tk.StringVar(root, "运行诊断  未选择本地样本。")
    ttk.Label(display, textvariable=diagnostics_text, justify="left").pack(anchor="w", pady=(12, 4))
    if diagnostics is None and state_dir is not None:
        diagnostics = state_dir/"diagnostics.jsonl"
    previous = None

    def refresh_diagnostics():
        nonlocal previous
        if diagnostics is None:
            return
        try:
            stat = diagnostics.stat()
            mark = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
            if mark == previous:
                return
            with diagnostics.open("r", encoding="utf-8-sig") as diagnostic_source:
                report = summarize(read_jsonl(line for line in diagnostic_source if line.endswith("\n")))
            previous = mark
            d, q = report["observed"], report["quality"]
            stamp = datetime.fromtimestamp(stat.st_mtime).strftime("%m-%d %H:%M:%S")
            diagnostics_text.set(
                f"运行诊断（独立样本）  检索 {d['searches']}　正文 {d['body_reads']}　附件 {d['attachment_reads']}\n"
                f"响应 {d['response_bytes']:,} 字节　服务端处理 {d['duration_ms']:,} ms\n"
                f"观测序号缺口 {q['missing_sequence_observed']}　已报告队列拒绝 {q['queue_rejections_observed']}　完整性未知\n"
                f"诊断文件最近变更 {stamp}")
        except (OSError, UnicodeError):
            previous = None
            diagnostics_text.set("运行诊断  无法读取所选样本。")

    def refresh_plugin():
        from p2a.catalog import Catalog, CatalogScopeError
        from p2a.skill_document import ManagerError
        from p2a.plugin_usage import report
        try:
            with Catalog(plugin_store, project=project) as catalog:
                data = report(db, catalog, start=start, end=end)
            if not data["calls"]:
                diagnostics_text.set("插件开销  区间内无可见记录，" +
                                     ("存在采集缺口" if data["quality"]["complete"] is False else "覆盖未知"))
                return
            quality = data["quality"]
            encoding = data["encoding"] or "未计数"
            diagnostics_text.set(
                f"插件调用 {data['calls']:,}　重复读取 {data['repeated_reads']:,}　"
                f"完整响应 {data['response_bytes']:,} 字节\n"
                f"内容 {_number(data['content_tokens'])} Token（{encoding} 参考值）　模型实际输入未知\n"
                f"队列拒绝 {_number(quality['queue_rejections'])}　写入失败 {_number(quality['write_failures'])}　"
                f"未计数 {quality['uncounted_calls']}　完整性{'有缺失' if quality['complete'] is False else '未知'}")
        except (OSError, ValueError, ManagerError, CatalogScopeError, sqlite3.Error):
            diagnostics_text.set("插件开销  当前目录或监测库不可用")

    def refresh():
        if plugin_store is None:
            refresh_diagnostics()
        else:
            refresh_plugin()
        runtime_text = _runtime_text(state_dir, stream)
        try:
            result = query(db, stream, start=start, end=end)
        except (ValueError, OSError, sqlite3.Error):
            result = None
        table.delete(*table.get_children())
        if result is None:
            metrics.set(f"会话 {stream}　暂无可读监测数据" + runtime_text)
        else:
            total = result["observed_cumulative"] or {}
            delta = result["interval"]
            context, quality = result["context"], result["quality"]
            hit = total.get("cache_hit_percent")
            percent = context["used_percent"]
            origin = {"root": "根会话", "child": "子会话", "unknown": "来源未知"}[result["origin"]]
            stats = "已观测，覆盖范围未知" if quality["capture_status"] == "observed" else "未观测到 Token"
            if quality["counter_discontinuity"]:
                stats = "计数出现断点，断点后用量未归并"
            context_label = "估计" if context["estimated"] else "日志快照"
            metrics.set(
                f"会话 {stream} · {origin}　累计 Token {_number(total.get('total_tokens'))}　"
                f"区间 Token {_number(delta.get('total_tokens'))}\n"
                f"区间缓存输入 {_number(delta.get('cached_input_tokens'))}　"
                f"非缓存输入 {_number(delta.get('uncached_input_tokens'))}　"
                f"输出 {_number(delta.get('output_tokens'))}　推理 {_number(delta.get('reasoning_output_tokens'))}\n"
                f"累计缓存命中率 {'未知' if hit is None else f'{hit:.1f}%'}　"
                f"上下文 {'未知' if percent is None else f'{percent:.1f}%（{context_label}）'}\n"
                f"数据覆盖 {stats}　压缩记录 {_number(result['compactions_observed'])}" + runtime_text)
            for row in result["trend"]:
                table.insert("", "end", values=(row["date"], *(_number(row[key]) for key in
                                              ("total_tokens", "input_tokens", "output_tokens"))))
        root.after(3000, refresh)
    refresh()
    return table, metrics, diagnostics_text


def show(db, stream, **options):
    import tkinter as tk

    root = tk.Tk()
    open_panel(root, db, stream, **options)
    root.mainloop()
