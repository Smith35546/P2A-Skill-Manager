# P2A Skill Manager

**让 Skill 更好管理，让 Codex 按任务读取需要的内容。**

[七页交互图解](https://new-site-lsd3gkz.lofty-mole-1104.chatgpt.site/) · [管理器使用手册](source/README.md) · [Codex 接入指南](source/docs/M5.1-Codex安装配置与卸载.md) · [已知限制](https://new-site-lsd3gkz.lofty-mole-1104.chatgpt.site/limits.html)

P2A 0.8.4 是一套运行在 Windows 本机的 Skill 管理器和 Codex 插件。假设你在两个项目里使用同一个 Skill，今天只想让其中一个项目试用新版。你可以先查看来源变化，再单独更新这个项目的副本。另一个项目继续使用原来的版本。

| 使用场景 | 操作方式 |
| --- | --- |
| 想让某个项目固定使用一份 Skill | 登记并启用 Skill，预览文件清单，再安装到项目的 `.agents/skills/`。 |
| 目录很大，想按任务查找 | 设置准入范围，通过插件或直接 MCP 连接检索候选项，按需读取正文和附件。 |
| 想了解返回内容占了多少上下文 | 可选开启[插件专项监测](source/docs/M8.2-插件专项监测.md)，按日期、目录和 Skill 查看统计。采集与查询分别授权，默认关闭。 |

## Windows 桌面版

[下载 Windows x64 桌面版 v0.8.4](https://github.com/Smith35546/P2A-Skill-Manager/releases/download/v0.8.4/P2A-Skill-Manager-0.8.4-windows-x64.exe) · [发布说明与校验文件](https://github.com/Smith35546/P2A-Skill-Manager/releases/tag/v0.8.4) · [首次使用指南](desktop/README.md#下载和首次启动)

双击 EXE 即可启动，需要 Microsoft Edge。阅读已有管理库无需另装 Python。下载包不包含个人配置、数据库或审批资料。第一次使用时可以先打开「调度演示」，或按照[示例库说明](desktop/README.md#新建示例库)建立自己的第一条登记。

在[桌面版](desktop/README.md)查看 Skill 库、历史验收、运行监测和调度演示。已具备本机审批依据的共享能力，可在详情里预览并确认启用、禁用、暂停准入和恢复准入。每次写入前都会校验备份，支持恢复最近一次单项操作。

使用 Python 3.13 x64 和 Microsoft Edge，在仓库根目录运行 `python -B -X utf8 -I -S desktop/formal.py`。请先按[管理库路径说明](desktop/README.md#选择已有的管理库)核对数据目录，也可[构建 Windows 单文件程序](desktop/README.md#构建-windows-单文件程序)。仓库不携带个人审批文件，缺少配套审核材料时只提供查看功能。

## 用一个示例跑通管理器

准备 Windows x64 和 Python 3.13 x64。在 PowerShell 中运行以下命令，或下载仓库后双击 `source/启动Skill管理器.cmd`。

```powershell
git clone https://github.com/Smith35546/P2A-Skill-Manager.git
cd P2A-Skill-Manager
python -X utf8 -I -S source/main.py manager
```

1. 导入 [p2a-receipt](source/examples/skills/p2a-receipt) 所在文件夹。查看详情，核对正文后启用。
2. 用「11 选择项目」指定一个测试项目，用「12 安装」预览目标路径并确认。
3. 从该项目开启新的 Codex 会话，输入 `$p2a-receipt 品名茶盏，共 23 只，破损 4 只，请按 Skill 格式给出回执`。
4. 预期得到 `榆纹·玖｜茶盏｜完好=19只｜破损=4只`。试用结束后，通过「14 卸载」检查并移除受管副本。

管理器里停用 Skill 后，已安装的项目副本仍可能被 Codex 发现。动态目录的可见范围和本地副本分别管理。插件能检索到条目，也不能保证模型会在每次会话中选用它。

## 构建插件与运行测试

在仓库根目录执行。构建时请指定一个尚不存在的输出目录。

```powershell
python -B -X utf8 -I -S source/plugins/build_marketplace.py ../P2A-marketplace --with-tokenizer
python -B -X utf8 -I -S source/run_tests.py --scratch .test-scratch
```

省略 `--with-tokenizer` 可构建精简版。构建完成后，按[安装与卸载说明](source/docs/M5.1-Codex安装配置与卸载.md)配置本机路径和项目范围。仓库只提供示例 Skill 和配置模板，管理库、个人目录和会话记录由使用者在本地管理。

## 项目结构

- [source/p2a](source/p2a) 包含管理器、调度目录及 MCP 服务。[source/plugins](source/plugins) 提供插件入口和市场构建脚本。
- [source/docs](source/docs) 收录安装和监测说明。[source/tests](source/tests) 包含回归测试和测试样本。
- [website](website) 包含七页静态介绍、流程图和交互示例。可在仓库根目录运行 `python -m http.server 8000 --bind 127.0.0.1 --directory website`，然后打开 [本地预览](http://127.0.0.1:8000/)。

## 参考与致谢

感谢以下项目的作者与维护者分享实现思路。

- [Workflow-skill-router](https://github.com/eric861129/Workflow-skill-router) 帮助我们区分主任务与辅助任务所需的 Skill。
- [skills-manager](https://github.com/xingkongliang/skills-manager) 为命令行输出和错误提示提供了参考。
- [skillroute](https://github.com/jestatsio/skillroute) 启发了调度诊断条件的设计。
- [cc-switch](https://github.com/farion1231/cc-switch) 为增量读取日志和去重提供了思路。
- [codex-bailong-desktop-pet](https://github.com/Wunsch2048/codex-bailong-desktop-pet) 为核对会话用量统计提供了参考。

离线计数使用 [OpenAI tiktoken](https://github.com/openai/tiktoken)。仓库随附适用于 CPython 3.13、Windows x64 的 0.12.0 组件及词表，保留了该组件的 [MIT 许可证](source/tokenizer/tiktoken-0.12.0.dist-info/licenses/LICENSE)。
