# v1.2 体验验收矩阵

本表按完整体验判定。部分机制有离线回归的行列出覆盖范围，真实模型及玩家体验分别验收。规格见 [体验驱动重构](EXPERIENCE_SPEC_v1.2.md)。

| 验收 | 当前证据及缺口 | 下一步 |
|---|---|---|
| ENTRY-01、ENTRY-UI-01 | 部分实现。static/app.js 的 openDemoPicker 支持模组、自设、确认入场。新向导桌面和手机尚待体验 | 主菜单、返回与继续游戏 |
| PERSONA-01 | 基础模拟通过。Garden.save_persona/create 保存独立源卡及本档身份，锁定玩家快照。test_greenhouse_persona_prologue_and_two_residents_survive_restart 覆盖重启 | 资源库编辑、背景与关系适配 |
| PROLOGUE-01、INIT-01、OPEN-VIEW-01 | 部分模拟通过。温室预设序章为可回放的公开地点事件，定义、角色、物件、初始记录由 WorldStore.create 一次提交 | 私有开场线索、重复提交恢复、多个开场 |
| ENTITY-01、OOC-01、VIEW-01 | 部分模拟通过。Garden.ooc、related_public_records、build_context 与 test_web 已有别名、同名、隐私和来源测试 | 跨长历史及多角色在场证据 |
| CAT-01 | 未完整实现。Garden.turn 支持同场两位独立角色各自提议，世界可生成独立环境变化，整轮一次提交 | 多人同场协商、可持续的事件后果 |
| CHECK-01 | 未实现完整 D100 检定 | 引擎掷骰、持久化分支后果及重放 |
| ACT-01、UI-ACT | 部分模拟通过。world.py 接受活动提议，近期活动可显示 | 持续时间、中断、收尾与活动页 |
| NARR-01 | 有 emergent 离线评测框架；温室跨日涌现待真实模型验证 | 多种子复用和因果审读 |
| LETTER-01、UI-LETTER | 未实现完整来信与附件事务 | 旅行、送达与物品所有权 |
| UI-STORY、UI-ASIDE、UI-01 | 部分实现。已有精选、原文和 OOC。新开档向导的移动端待验收 | 三种文字呈现和来源弹层 |
| SAVE-01 | 基础模拟通过。test_web 覆盖世界隔离、导入续玩，新温室覆盖开场与回合重启 | 扩充到长期活动、信件、检定 |
| API-01 | 用户此前确认 Sonnet 连接；分路由已有模拟回归，本轮无真实请求 | 在真实模型下验收新场景 |
| MOD-01、LIFE-01 | 部分模拟通过。definitions.definition 锁定模组和角色，支持独立生命形态；正式温室仍为草稿 | 模式差异与生命周期 |
| COLLECT-01、STYLE-01 | 部分实现。已有拾忆和叙述选项 | 事实驱动里程碑及同事件多文风验收 |
