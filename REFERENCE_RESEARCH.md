# P0 参考项目调研

核查日期 2026-12-01。按下列提交抽读公开架构文档、针对性源码和许可。Garden 本轮采用自行实现的机制，引用用于保留出处。

## YuriOS

- 提交 `60e1e8d156e62c959a133b6b9ee63a10dbda4294`。仓库许可为 Apache-2.0。第三方动画、模型等条目有各自的许可记录。 [LICENSE](https://github.com/yuri-os/YuriOS/blob/60e1e8d156e62c959a133b6b9ee63a10dbda4294/LICENSE) · [第三方声明](https://github.com/yuri-os/YuriOS/blob/60e1e8d156e62c959a133b6b9ee63a10dbda4294/THIRD_PARTY_NOTICES.md)
- 调度将信号、活跃状态、预算和审计放到同一个运行闭环，单个 tick 只选择一个意图或休息。记忆索引按原始文件与行范围重建，逐条指回记忆来源。 [架构](https://github.com/yuri-os/YuriOS/blob/60e1e8d156e62c959a133b6b9ee63a10dbda4294/docs/architecture.md) · [调度循环](https://github.com/yuri-os/YuriOS/blob/60e1e8d156e62c959a133b6b9ee63a10dbda4294/yurios/mind/loop.py) · [索引重建](https://github.com/yuri-os/YuriOS/blob/60e1e8d156e62c959a133b6b9ee63a10dbda4294/yurios/app/memory/reindex.py)
- Garden 取用的机制是摘要和索引可重建、保留原始事件引用，每次评测重建固定角色卡。正式调度可在 P1 评估按任务记录信号、运行结果和成本的做法。角色卡保持 Garden 的锁定规则。

## HordeStudio

- 提交 `653329e22f315ec87d928204f8155d4548d0d6c1`。README 说明可免费运行且源码公开。该提交的根目录未找到项目级许可证。第三方声明中的 Node.js 和模型许可针对所列第三方组件，本项目只做机制参考。 [固定提交目录](https://github.com/ddkhan24/hordestudio/tree/653329e22f315ec87d928204f8155d4548d0d6c1) · [第三方声明](https://github.com/ddkhan24/hordestudio/blob/653329e22f315ec87d928204f8155d4548d0d6c1/THIRD_PARTY_NOTICES.md)
- Worlds 架构文档描述纯提案编译、权威规则事务、失败时恢复上一状态。Virtual Humans 源码按路程、现有活动、下一约定和资源限制推导出行，可因冲突延后。 [Worlds 架构](https://github.com/ddkhan24/hordestudio/blob/653329e22f315ec87d928204f8155d4548d0d6c1/docs/worlds2-architecture.md) · [旅行与活动裁定源码](https://github.com/ddkhan24/hordestudio/blob/653329e22f315ec87d928204f8155d4548d0d6c1/virtual_humans/engine/vh-world-engine.js)
- Garden 取用提案、校验、提交的顺序和有向路径的相邻检查。P0 用白名单、版本及事件 ID 演练失败时无状态提交，P1 再设计持久化事务和活动时间。

## Yuralume

- 提交 `6996b152604e83a1cf6344cd236a9b9456f47bba`。Business Source License 1.1 的附加授权允许非商业生产使用。商业生产需另行授权，每个版本首次公开分发四年后按许可证约定转为 Apache-2.0。 [LICENSE](https://github.com/Yuralume/yuralume-core/blob/6996b152604e83a1cf6344cd236a9b9456f47bba/LICENSE)
- 主动调度既接周期 tick 又接事件队列。到期任务实现按目标时间派发，带空闲降频和下一执行槽的幂等去重。项目将调度、存储、模型接入放到应用端口之后。 [架构概览](https://github.com/Yuralume/yuralume-core/blob/6996b152604e83a1cf6344cd236a9b9456f47bba/README.md) · [到期任务源码](https://github.com/Yuralume/yuralume-core/blob/6996b152604e83a1cf6344cd236a9b9456f47bba/src/kokoro_link/application/services/due_job_scheduler.py) · [主动调度源码](https://github.com/Yuralume/yuralume-core/blob/6996b152604e83a1cf6344cd236a9b9456f47bba/src/kokoro_link/application/services/proactive_scheduler.py)
- Garden 可沿用“世界、任务类型、计划时刻”的幂等思路和空闲降频。Garden 的休眠是冻结时钟，规则、库存和权限仍由程序约束。P0 仅验证固定回放和预算，不接入常驻调度。

三个项目的运行行为未在本机部署验证。以上结论以对应提交的代码和文档为准。
