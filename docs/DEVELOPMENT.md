# Garden 开发指南

Garden 当前维护 Windows 本地试玩、可重放的世界引擎和离线模型评测。先按 [本地试玩说明](MVP_QUICKSTART.md) 建一个 Mock 存档。接手设计或改玩法时，按 [协作约定](../AGENTS.md) 核对 [设计](DESIGN.md)、[决策](DECISIONS.md) 和 [路线图](ROADMAP.md)。

## 代码入口

| 目录或文件 | 职责 |
| --- | --- |
| `garden_web/__main__.py`、`garden_web/static/` | Python 标准库 HTTP 服务与原生 HTML、CSS、JavaScript 界面 |
| `garden_web/game.py`、`garden_web/queue.py` | RP、OOC、运行态推进、背包与资料读写、待处理 RP 合并和恢复 |
| `garden_web/access.py`、`garden_web/runtime.py` | 本机登录、访客授权、模型配置、凭据、调用与用量 |
| `garden_engine/` | 定义锁定、Prompt 构建、提案验证、SQLite 事件持久化和备份 |
| `garden_eval/` | 通用模型适配器、测试用例、评测账本和匿名报告 |
| `templates/`、`mods/` | 数据模板、三个可开档样例和零号温室草稿 |
| `tests/` | Python 单元与 HTTP 回归、Node 输入解析回归 |

运行依赖是 Python 3.11+ 和项目固定的 PyYAML。Node.js 用于前端回归。启动服务的 Windows 脚本由仓库根目录执行。开发时也可在单独的端口及目录运行，便于保留原来的试玩会话。

```powershell
python -m garden_web --port 8766 --data data/dev-smoke --set-owner-password
python -m garden_web --port 8766 --data data/dev-smoke --no-scheduler
```

## 一轮 RP 如何提交

1. 浏览器拆分统一输入框的 RP 与双层括号 OOC。服务按同一存档和模型路由合并连续的待处理 RP，SQLite 保留队列及撤回所需原文。世界可按自己的时间间隔离线推进。
2. Context Builder 从锁定的模组、角色与玩家卡以及授权历史重建分层 Prompt。角色层接收文风和该存档的叙事偏好。世界裁定读取结构化提案。角色可见记忆区分亲历、被转述和公开背景。
3. 角色与世界调用按存档档位执行，程序检查版本、来源、可见性和数量，再用事务提交合法结果。已完成回合的重复送达返回既有记录。剧情、设定和背包以提交后的事件重放为准。
4. 已知身份类 OOC 由本机资料答复。开放问题只路由世界 Agent，并使用玩家已知资料。回合调试记录实际供应商、模型、Token、缓存命中和入档结果。公开访客响应由独立的服务端视图过滤。

修改 Prompt 时应同步检查 [Prompt 文档](AGENT_PROMPTS.md)、`garden_engine/prompt_book.json` 的版本和对应输出契约。修改事件或存档格式时，覆盖旧事件回放、隔离、重复提交、状态版本冲突和 ZIP 恢复。

## 回归与评测

在仓库根目录、已装好项目依赖的 Python 环境运行。

```powershell
python -m unittest discover -s tests -q
node --test tests/test_web_message.mjs
python -m garden_eval validate
python -m unittest discover -s tests -p test_web.py -k three_demo -v
python -m garden_eval run --suite open --mock --out reports/dev-open
```

三模组 HTTP 回归分别开档、推进一小时、将备份导入独立数据库、唤醒并续玩。开放七天的评测输出目录须是新目录。报告包含匿名 HTML、RP 原文、Token 和费用统计。Mock 用量由测试桩生成。固定套件及断点重放见 [离线评测快速运行](P0_QUICKSTART.md)。

## 本地数据和发布

- `profiles.json` 与样例 YAML 可以随源码维护。真实 Web 凭据通过管理页写入本机 DPAPI 存储，CLI 可用独立环境变量或被忽略的本机配置。
- 默认数据目录是 `data/local_mvp/`。主人密码、会话、模型设置和存档各有自己的生命周期。旧存档若要迁到另一个 checkout，使用 ZIP 导出和导入，接入凭据通过新 checkout 的管理页配置。
- 公共仓库保留通用设计、模板、代码、测试和脱敏验收结果。私人交接、真实试玩原文、调用用量账本、用户数据与生成报告留在本地。变更该范围前检查待提交清单。
- 每个阶段更新 [开发状态](DEVELOPMENT_STATUS.md) 和相关 [决策](DECISIONS.md)。记录验证环境、复跑命令，以及 Mock 与真实供应商分别覆盖了什么。

## 开发边界

- 接梗／电波程度、回复篇幅和 Emoji 已作为存档级设置进入叙事 Prompt。跨语言、冷门梗与误解后的自然澄清仍是待验证设计方向。评估候选方案先复用当前回合语境，记录额外延迟和调用成本。
- Mock 可验证功能和隔离。既有 DeepSeek 单回合验证覆盖手动提交。新版角色记忆、旁白质量和长线叙事仍需要单独的真实试玩证据。
- 当前的可玩范围以三个回归模组为主。零号温室的正式角色、开场以及检定、完整纪事册和远程访客均见路线图。


## 2026-12-08 · 全服调试日志

主人可在「随身资料 → 诊断日志」复制或下载最近 120 条全服记录，也可按需展开明细。导出 JSON 含格式版本、导出时间和诊断条目。服务事件和关键 HTTP 请求写入本机 server_log.sqlite3，模型调用沿用 usage.sqlite3。按回合 ID 对照请求、模型返回、结构化输出诊断和入档结果。常规成功轮询不写日志。只保存固定诊断字段和用量，用户正文、模型原始输出、密钥及请求正文无日志副本。排查旧问题时，历史调用仅有当时已记录的元数据。
