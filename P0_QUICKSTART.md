# Garden P0 快速运行

在 Garden 项目根目录执行。Python 3.11 以上，只有 YAML 检查需要 PyYAML。已有依赖时可以直接执行离线命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m garden_eval validate
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 无密钥复跑

```powershell
python -m garden_eval run --mock --out reports/new-screen
python -m garden_eval run --suite long --mock --models ds-flash,qwen-flash,ds-flash+qwen-flash,qwen-flash+ds-flash --out reports/new-long
python -m garden_eval run --suite open --mock --models ds-flash,qwen-flash,ds-flash+qwen-flash,qwen-flash+ds-flash --out reports/new-open
python -m garden_eval prompts
python -m garden_eval resume --out reports/new-long
python -m garden_eval report --out reports/new-long
python -m garden_eval plan
```

新运行须指定一个新目录。评测保存 SQLite 账本、匿名 HTML 和 Markdown、RP 原文、原始请求/响应 JSONL、待填评分 CSV、版本和校验值。把 `report.html`、`report.md`、`rp_samples.md`、`scores.csv`、`manifest.json` 和 `raw/` 一起交给盲评者。含模型身份的 `model_mapping.json`、`ledger.sqlite3` 和 `reproduce.md` 留在本地。盲评时费用、供应商参数与模型表现可能提供身份线索。

## 评测和账本

- 筛选覆盖 R01–R05、W01–W05 和 W07，W03 的两种模式分别运行。W06/W08 使用本地故障回归和 L03 唤醒回放。长线通过 L01–L03 固定日期、玩家日程、输入种子和独立状态，先运行同模型双角色，再运行指定的混合组合。七天是一套最多 44 次首发的联动，包括 2 次阶段摘要。Mock 是脚本响应，Token 是合成样本。
- 每次模型调用前在 SQLite 按事务登记预留。超时保留估算费用并写失败，避免重发可能已扣费的请求。进程若在请求登记之后、响应入账之前中止，恢复会停在状态未知的请求。先核对供应商账单与原账本。已登账响应会原样回放，恢复时校验代码、配置和用例哈希。日志保留脱敏的错误字符串和可用的用量字段。
- 长线状态机只完整覆盖本轮测试数据。文本层自动检查用固定语句和引用 ID 捕捉典型泄露、越权或漂移。人工须检查隐含泄露、自然度和长线趣味。完整备份恢复、长期使用下的世界调度和文本选择仍属后续阶段。

## 配置及未来管理员接口

- `profiles.json` 是可提交的配置样式，`profiles.local.json` 可保存本地提供方配置。调用形如 `python -m garden_eval --config profiles.local.json list`。供应商配置地址、地域与 API Key 的环境变量名称，模型 profile 配置 ID、输出能力、计价来源、限额和默认参数。CNY 的档位数组采用 `[最大输入 Token, 输入价, 输出价, 隐式缓存命中价或 null]`。计价单位为每百万 Token。
- 接入自定义供应商时，复制配置并增加独立 provider 和 model 条目，API Key 使用独立的环境变量名。出站目标支持 HTTPS，以及本机回环 HTTP。价格、模型和地域配对需按供应商文档配置。兼容接口通过 `garden_eval.profiles.validate_profiles` 校验，未来管理员面板可直接复用这个无网络入口；凭据解析留在服务器端。
- 真实阶段可在项目目录使用 gitignore 覆盖的 `.env`，或从环境变量读取；`.env.example` 只列变量名。先复核 [公开价格与费用计划](PROVIDER_NOTES.md)。正式调用以运行当天核对后的配置和用户明确批准的预算为准。

自定义接口可指定 `output_limit_field`，支持 `max_tokens` 或 `max_completion_tokens`。Mock 可注入响应函数。P1 存档仅保存模型路由的 profile 别名。

## P1 本地存档

```powershell
python -m garden_engine --db data/garden.sqlite3 --owner local list
python -m garden_engine --db data/garden.sqlite3 --owner local --help
```

`create` 需要完整模组、角色卡和玩家卡，以及模组初始时刻或显式的带时区 `--start`。支持状态、时钟、休眠、归档、模型路由、导出和恢复。写入命令需要 `--version` 和 `--event-id`。备份含私有事件，所有权由本地可信操作者或未来认证层绑定。
