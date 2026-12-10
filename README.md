# Garden · 箱庭

Garden 是一个本地运行的第三人称文字角色扮演游戏。玩家进入可持续演化的模组世界，以文字行动、与角色互动，并从故事中逐步认识人物、地点和物品。运行中的世界能自行推进。你可以随时让存档休眠，回来再玩。

当前版本提供 Windows 本地网页、三个试玩模组、离线 Mock、模型配置和匿名评测工具。

## 在 Windows 上开始

在本仓库根目录打开 PowerShell。需要 Python 3.11 或以上，初次安装依赖可能需要联网。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\Set-Garden-Password.cmd
.\Start-Garden.cmd
```

设置至少 12 字符的本地主人密码。浏览器打开 [Garden 本地页面](http://127.0.0.1:8765/)，点击「主人登录」，再从「创建试玩存档」选择 **窗边的猫猫**、**风铃小镇** 或 **远方的旅人**。新档继承最近测试通过的已保存文字档位，未设过则使用 Mock。双击 `Stop-Garden.cmd` 可停止服务。

- 底部统一输入框用 Enter 发送、Shift+Enter 换行。连续发出的 RP 会合并成一回合。用 `((给点灵感))` 向旁白提问，也可混用全角和半角圆括号。
- 桌面右栏可查人物、已知地点与物品。手机端从「查阅资料」打开。背包只记录剧情中实际取得的物品和数量。
- 顶部「全局管理 → 模型接入」分为「文字」和「图片」。游玩页「存档设置」为当前存档单独设置角色／世界模型、文风和 Emoji，「回合调试」查看当前档调用。
- 顶部「人设卡」编辑自设和角色卡，开档时选择自设。顶部「模组」可复制内置案例、编辑开场与时间模式、替换预设角色和导入导出模组包。
- 「下载备份」导出包含历史的存档 ZIP。恢复会创建独立存档。Windows 通过 DPAPI 保护 API Key；Linux 保存在私有数据目录中仅 Garden 服务用户可访问的文件里。单存档 ZIP 不含 API Key。
- 访客只能查看主人选择公开的动态，并发送限流的即时 Emoji。服务和测试邀请都绑定本机回环地址。
- **零号温室**有独立的可玩案例和创作草稿。案例的模组、预设角色和默认玩家卡随 Git 版本管理。网页创建的副本和角色卡保存在本机资源库，可导出模组包另行保存或提交到 Git。见 [零号温室](mods/greenhouse_no_0/README.md)。

修改代码后双击 `Restart-Garden.cmd` 即可重启。已有浏览器标签页时可以运行 `.\Restart-Garden.cmd -NoBrowser` 后刷新。主人登录在 12 小时有效期内可以跨服务重启继续使用。

如果旧目录的 Garden 正在使用 8765 端口，在新目录执行 `.\Start-Garden.cmd -Port 8766` 以打开独立实例。重启和停止脚本均接受 `-Port 8766`。

详细的开档、接入、背包和恢复步骤见 [本地试玩说明](docs/MVP_QUICKSTART.md)。

## 文档与验证

| 文档 | 内容 |
| --- | --- |
| [开发指南](docs/DEVELOPMENT.md) | 目录、调用链、存档与回归命令 |
| [当前进度](docs/DEVELOPMENT_STATUS.md) · [试玩验证报告](docs/MVP_TEST_REPORT.md) · [变更记录](docs/CHANGELOG.md) | 当前可用功能、验收和历史实测 |
| [游戏设计](docs/DESIGN.md) · [路线图](docs/ROADMAP.md) · [决策记录](docs/DECISIONS.md) | 已确认设计、待定机制和开发范围 |
| [技术架构](docs/ARCHITECTURE.md) · [Agent Prompt](docs/AGENT_PROMPTS.md) · [存档格式](docs/SAVE_FORMAT.md) | Agent 职责、持久化和程序校验 |
| [世界模组](docs/MOD_SCHEMA.md) · [角色及玩家卡](docs/CHARACTER_SCHEMA.md) · [文风包](docs/STYLE_SCHEMA.md) | 模组作者使用的格式 |
| [模型评测规范](docs/MODEL_EVAL.md) · [离线评测快速运行](docs/P0_QUICKSTART.md) | 固定及开放七天评测、匿名 HTML、RP 和 Token 报告 |
| [协作约定](AGENTS.md) · [许可证](LICENSE) | 开发协作和 GPL 许可证 |

本地数据默认位于 `data/local_mvp/`，离线报告可输出到 `reports/`。两者均由 Git 忽略。原项目迁移到新目录时，可用网页的 ZIP 导出与导入转移试玩存档。
