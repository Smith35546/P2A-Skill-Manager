# P2A Skill Manager 桌面版

适用于 Windows x64 和 P2A 0.8.4。桌面程序使用 Microsoft Edge 的应用窗口。双击 EXE 后，本机进程在 `127.0.0.1` 上打开临时端口。关闭应用窗口后，监听进程会在心跳超时后退出。打包版自带 Python 运行时，电脑上仍需安装 Edge。

## 快速开始

已有 Python 3.13 x64 时，可以先在仓库根目录直接启动。

```powershell
python -B -X utf8 -I -S desktop/formal.py
```

如果只需要浏览，用 `desktop/desktop.py` 启动只读窗口。此入口拒绝所有写请求。

- **Skill 库与验收**显示当前登记、准入和目录可见性。点击名称查看详情。同名项请核对来源和稳定 ID。历史验收依赖用户自己的历史报告。
- **运行监测**读取 P2A 已有的本机统计，不启用采集、读取原始对话或新增监测授权。
- **调度演示**使用本地静态示例，不执行 Skill 或发送 MCP 请求。

## 选择已有的管理库

默认读取 `%USERPROFILE%\Documents\P2A-data\manager\manager.sqlite3`。命令行管理器未指定 `--store` 时通常使用仓库中的 `source/runtime/manager`。如果采用了自定义管理库，请先核对原管理器显示的数据目录，再设置桌面版。桌面版不创建、迁移或清理管理库。

可在 `%USERPROFILE%\AppData\Local\P2A-Skill-Manager\paths.json` 指定以下四个本机绝对路径。示例中的目录需替换为实际位置。修改后重新启动窗口。

```json
{
  "store": "D:/P2A-data/manager",
  "ledger": "D:/P2A-data/governance",
  "approvals": "D:/P2A-data/governance/approved.json",
  "backups": "D:/P2A-data/desktop-backups"
}
```

| 字段 | 含义 |
| --- | --- |
| `store` | 已有的 `manager.sqlite3` 所在目录。 |
| `ledger` | 可选治理材料所在目录。支持既有格式的 `P2A-中央库.csv` 及 `P2A-分类与验收.html`。历史页面只提取数据。 |
| `approvals` | 对应本机已审核能力的指纹文件。它绑定已复核的登记、档案和原分类。 |
| `backups` | 本机专用恢复目录。管理同一数据库的窗口需使用同一份审批依据和恢复目录。 |

未提供配置文件时，后三项默认使用配置目录下的 `governance`、`approved.json` 和 `backups`。没有配套的审批指纹和台账时，只能浏览现有登记。仓库不附带真实授权文件。请勿把测试数据当作批准依据，也不要将个人配置、管理库、审批材料、会话记录或备份提交到仓库。

## 单项变更和恢复

仅支持已审核、按需调用的全局共享能力。详情中显示符合当前状态的操作。点击后先预览来源、稳定 ID、分类、作用域及共享目录可见性的变化。取消不写库，预览有效期为 3 分钟。

| 操作 | 作用 |
| --- | --- |
| 启用登记、禁用登记 | 保留原准入关系。已有项目副本和原生文件不受影响。 |
| 暂停准入 | 移除动态准入关系，保留登记状态和恢复依据。 |
| 恢复准入 | 仅允许根据该窗口体系留下的暂停记录和原备份恢复原分类及共享范围。不会新增准入。登记若仍禁用，目录仍不可见。 |

明确确认后，程序核对登记、原生文件和附件清单，在写锁内重验预览，创建 SQLite 一致性备份并验证内容。随后调用 0.8.4 的单项方法，提交前核对结构、历史、其他业务记录、目录和索引，提交后再次读回。遇到结构不兼容、来源漂移、限制变化、失效预览或不完整的恢复依据时停止。

在详情展开「备份与恢复」，可以恢复该项最近一次操作前的业务状态。恢复也需要预览和确认，并产生新的备份。原生恢复准入可能分配新的内部准入行号，稳定 ID 保持不变。请保管完整备份目录，其中包含原库数据。程序不会自动覆盖整库。提交结果不明时先刷新核对，避免重复提交。

## 构建 Windows 单文件程序

在 Windows x64 上使用 Python 3.13 x64 和隔离的构建环境。在仓库根目录运行以下命令。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r desktop/requirements-build.txt
.\.venv\Scripts\python.exe -B -X utf8 -I desktop/build.py
```

生成的 `desktop/dist/P2A Skill Manager.exe` 可以复制到桌面。已有同名产物时，可给构建命令追加 `--out 新目录`。构建脚本只收集所需模块、图标、版本信息、许可文件和列明的页面资源。工作区中的个人数据库、路径配置与审批文件不参与打包。

## 验证

```powershell
python -B -X utf8 -I -S desktop/tests/test_desktop.py -v
```

测试使用临时合成库，覆盖四项操作、历史保留、单项恢复、取消与重复提交、来源变更、备份缺失和本机请求边界。请求测试需要允许本机回环连接。
