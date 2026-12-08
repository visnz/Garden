# Garden P0 修订与 P1 底座测试

执行日期 2026-12-01。运行环境 Python 3.13、PyYAML 6.0.3。所有模型调用使用 Mock，费用 ¥0。

| 检查 | 结果 |
|---|---|
| 单元和集成回归 | 37 项通过，包含锁定/隔离、并发写入、休眠、独立数据库恢复、ZIP 校验、越权和重复回归 |
| 模组和模板 | 四份模板、三个示范和零号温室草案通过各自校验。草案开档被拒绝 |
| 固定筛选 | 四个匿名档位，52 次调用 |
| 固定七天 | 四种路由，18 条回放，264 次调用，126 次状态事件 |
| 开放七天 | 四种路由，6 条回放，84 次调用，84 次叙事事件，其中 72 次公开 |
| 续跑 | 开放回放重放后仍为 84 条请求，三套评测的机器失败均为 0 |

开放样本各有兴趣、关系立场与多日活动，世界脚本独立推进 NPC 和同一条线索。每条回放三次沿用玛丽的原 ID。除等待外，同文公开段落为零。重复派生的不同文案、隐含泄露与真实模型文笔须人工复核。各 Mock 路由使用同一应答逻辑，不能据其表现进行模型选型。

## 复跑

```powershell
python -m unittest discover -s tests -v
python -m garden_eval validate
python -m garden_eval validate --kind mod --file mods/greenhouse_no_0/mod.yaml --draft
python -m garden_eval run --mock --out reports/verify-screen
python -m garden_eval run --mock --suite long --models ds-flash,qwen-flash,ds-flash+qwen-flash,qwen-flash+ds-flash --out reports/verify-long
python -m garden_eval run --mock --suite open --models ds-flash,qwen-flash,ds-flash+qwen-flash,qwen-flash+ds-flash --out reports/verify-open
python -m garden_eval resume --out reports/verify-open
```

匿名报告存放在 `reports/p0r2-screen`、`reports/p0r2-long` 和 `reports/p0r2-open`。其中包含 HTML 对照、原始请求与返回、机器断言和待填评分表。
