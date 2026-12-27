# P2A Skill Manager 桌面版

适用于 Windows x64 和 P2A 0.8.4。桌面程序使用 Microsoft Edge 的应用窗口。双击 EXE 后，本机进程在 `127.0.0.1` 上打开临时端口。关闭应用窗口后，监听进程会在心跳超时后退出。打包版自带 Python 运行时，电脑上仍需安装 Edge。

## 下载和首次启动

[下载 Windows x64 单文件程序](https://github.com/Smith35546/P2A-Skill-Manager/releases/download/v0.8.4/P2A-Skill-Manager-0.8.4-windows-x64.exe) · [查看发布说明](https://github.com/Smith35546/P2A-Skill-Manager/releases/tag/v0.8.4) · [下载 SHA-256 校验文件](https://github.com/Smith35546/P2A-Skill-Manager/releases/download/v0.8.4/SHA256SUMS.txt)

1. 在 Release 的 **Assets** 中选择 `P2A-Skill-Manager-0.8.4-windows-x64.exe`。已有 P2A 管理库时，只需下载这个文件。将它放在桌面等方便的位置，无需安装 Python。
2. 此版本未做 Windows 代码签名。在下载目录打开 PowerShell，运行下面的命令并与发布页列出的 SHA-256 核对。如果不一致，请停止运行。校验值用于检查文件是否一致，不提供发布者身份认证。
3. 双击 EXE。确认标题为「P2A Skill Manager · 桌面版」。先核对版本、Skill 数量和来源，再打开详情。关闭窗口即可退出。

```powershell
Get-FileHash -LiteralPath '.\P2A-Skill-Manager-0.8.4-windows-x64.exe' -Algorithm SHA256
```

本版 EXE 的 SHA-256 为 `0b1d182498f7a64b739d5ce62f101dec6aa729ecaefa21122583f3c3cfc47d80`。

| 你的情况 | 下一步 |
| --- | --- |
| 已有 P2A 0.8.4 管理库 | 先看[管理库路径设置](#选择已有的管理库)，使用自己的管理目录。 |
| 只想了解调度流程 | 直接打开「调度演示」。没有管理库时，首页可能提示登记库读取失败，演示仍可使用。 |
| 第一次使用 P2A，想看到一条示例登记 | 按下方步骤新建独立示例。EXE 本身不会创建管理库。 |
| 详情只显示「仅查看」 | 缺少配套审批依据或该项不在许可范围。请保留原有审批流程，不要套用他人的审批文件。 |

## 新建示例库

仅供没有现有管理目录和桌面配置的首次使用者。**已有管理库的用户请跳过本节。** 本节需要 Python 3.13 x64 和[该版本的源码压缩包](https://github.com/Smith35546/P2A-Skill-Manager/archive/refs/tags/v0.8.4.zip)。解压到准备长期保留的目录，在能看到 `source` 和 `desktop` 两个文件夹的位置打开 PowerShell。先运行 `python --version`，确认使用的是 3.13 版本。

将下方代码块作为整体运行。管理器出现菜单后输入 `1`，在文件夹提示处直接按回车导入随附的 `p2a-add`，再输入 `0` 退出。最后的 `catalog migrate` 只用于给刚创建的示例库建立桌面版所需的目录结构。

```powershell
& {
    $store = Join-Path $env:USERPROFILE 'Documents\P2A-data\manager'
    $settings = Join-Path $env:USERPROFILE 'AppData\Local\P2A-Skill-Manager\paths.json'
    if ((Test-Path -LiteralPath $store) -or (Test-Path -LiteralPath $settings)) {
        throw '已发现管理目录或桌面版配置。请先核对已有库，停止新建示例。'
    }
    python -B -X utf8 -I -S .\source\main.py manager --store $store
    if ($LASTEXITCODE -ne 0) { throw '新建示例库失败，请停止。' }
    python -B -X utf8 -I -S .\source\main.py catalog --store $store migrate
}
```

看到 `ready` 后，打开 EXE 或在「当前登记」点击「刷新」。应能看到一条 `p2a-add` 登记，状态为「未准入」。此过程不授予动态调用资格。示例引用解压目录中的文件，请保留该目录。

## 从源码启动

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

如果管理库已在默认位置，无需另外创建配置。需要改路径时，在文件资源管理器地址栏输入 `%USERPROFILE%\AppData\Local`，在其中找到或创建 `P2A-Skill-Manager` 文件夹，用 UTF-8 保存 `paths.json`。请保留已有配置的副本，确认文件名没有附加 `.txt`。以下四个字段都要填写本机绝对路径。修改后重新启动窗口。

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
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r desktop/requirements-build.txt
.\.venv\Scripts\python.exe -B -X utf8 -I desktop/build.py
```

生成的 `desktop/dist/P2A Skill Manager.exe` 可以复制到桌面。已有同名产物时，可给构建命令追加 `--out 新目录`。构建脚本只收集所需模块、图标、版本信息、许可文件和列明的页面资源。工作区中的个人数据库、路径配置与审批文件不参与打包。

## 验证

```powershell
python -B -X utf8 -I -S desktop/tests/test_desktop.py -v
```

测试使用临时合成库，覆盖四项操作、历史保留、单项恢复、取消与重复提交、来源变更、备份缺失和本机请求边界。请求测试需要允许本机回环连接。

## 常见问题

- **登记库读取失败**。核对 `store` 是否指向包含 `manager.sqlite3` 的文件夹，而非文件本身。新建示例库时，请确认已完成目录初始化。已有旧库请先备份并核实版本，勿为消除提示直接执行示例命令。
- **历史验收或监测为空**。这些页面读取本机既有资料，EXE 不附带其他人的记录。缺少历史报告不会阻止浏览当前登记。
- **换电脑后按钮消失**。审批指纹与登记、档案和原生来源绑定。在新电脑上先核实来源及原有授权。不要复制他人的配置和审批资料。
- **更新或移除桌面版**。关闭所有桌面版窗口后更换或移除 EXE。管理库、治理材料与单项备份独立存放，请保留原件。
