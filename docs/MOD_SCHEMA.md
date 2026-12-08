# 世界模组规范 v0.1

以下为建议的数据契约，P1 实现前可细化字段，但不得改变已确认玩法。一个世界仅绑定一个不可变模组快照，不支持依赖/叠加/存档内更新。YAML/Markdown 便于人类与 AI 创作；加载后校验 schema、规范化 ID、生成内容哈希；不执行模组内任意代码。

## 必要内容
- manifest：schema_version、mod_id、name、version、description、language、narrative_mode（guided / emergent_limited / emergent_free）。
- world：世界观、时代、文化、科技/魔法、社会与自然规律、氛围、日常资源；允许留白。
- constraints：硬禁则、可试探规则、合理因果、允许的特殊能力。完全自由只能试探软规则，不能越权/突破数据一致性。
- story：可选长期目标、背景冲突、叙事方向、开放线索。引导模式需有方向，非引导模式可空。
- opening：开档前预设第一幕、初始时间地点、玩家与主角初始处境，确认后锁定。开场已知的额外公开地点可列在 `opening.known_locations`。
- visual：统一画风、色彩/媒介/构图倾向、角色参考图策略。

## 可选内容
- locations：稳定 ID、名称/别名、parent_id（最多三级地区/城镇→建筑/场所→局部空间）、相邻地点/耗时、描述、可发现性。允许动态扩展、优先复用。地点图根据已知地点自动排布，无需坐标。可用 `exit_types: {destination_id: portal}` 给 `neighbors` 中的出入口标类型。普通通路为 `walk`（默认），魔法传送为 `portal`，箱内外通道为 `pocket`。魔法和箱体连接均绘虚线。
- residents：NPC 简卡（性格、身份、关系、习惯、初始地点、可见性、模拟级别）；角色卡独立存储。
- items：物品种类、用途与世界合理性。试玩可声明 `pickup: {location_id: home, quantity: 2}` 表示开场放在公开地点的可拾取存量，数量为 1–999。可选 `consumable: true` 在成功使用时扣除所用数量，普通物品使用后继续持有。物品和地点需可公开，缺省时没有可拾取存量。该配置随模组版本锁定。
- calendar：现实同步默认、timezone、time_scale、历法/季节、现实节日增删、预设节日、周期活动。
- lifecycle：成长衰老、疾病/伤害、自然/意外死亡、新生命、复活/转生、后代接任等；意外死亡默认低概率。
- time_travel：允许何种快进/回溯/循环，哪些记忆/物品/状态跨循环继承；玩家不可逆操作须确认。
- events：事件种子、积极/中性/负面倾向、危险范围、自然遗憾、NPC 自主解决资源；禁止离线惩罚与强制戏剧冲突。
- milestones：可选预设名称、触发证据条件（结构化事件/计数/事实），也允许动态生成；无刷取奖励。
- activities：旅行、学习、工作等初始活动、习惯/约定；可选。
- visibility：默认 limited，秘密/隐藏设定由世界 Agent 保管。
- narration：篇幅/密度默认、风格包建议。可选 `playfulness`（0–100，默认 50）和 `emoji`（布尔，默认关闭）。每档可在后台调整篇幅、接梗程度与 Emoji，叙事调节遵守模组约束与已确认的人设。
- character_adaptation：角色跨题材适配建议，不限制合法组合；确认前修订角色/玩家卡。
- hidden_seeds：允许开档时生成秘密，结果写入私有存档而非公开模板。

## P0 修订配置

- `narrative` 可独立配置 `tendencies` 文本标签列表，以及 `dramatic_tension` 和 `negative_event_probability`，两项各自接受 0–1 或 null。当前两项进入 Agent 上下文，确定性引擎尚未据此掷骰。
- `life_forms` 以稳定 ID 为键，每种形态配置 `needs`、`lifecycle`、`communication` 字符串数组。角色卡可以覆盖，现有模组原样可加载。
- `draft: true` 可用 `--draft` 校验并保留空白。可运行快照须通过开档校验。《零号温室》位于 `mods/greenhouse_no_0`。

## AI 创作流程
从主题和期待体验开始，逐轮提出问题；主动建议补全世界观、禁则、时间/生命机制、基本地点、角色关系、开场及画风；允许玩家坚持留白。先给差异和冲突说明，再展示可编辑模板；任何角色卡和模组只要解释自洽即可组合。确认开档前检查缺项和冲突，锁定版本。默认配置应自动补全并显示给创作者。没有故事主线不代表只随机行为。

见 templates/mod_template.yaml 以及 templates/demo_mods/ 中三个候选模组。示例非完整可玩资源，需结合角色卡和玩家卡开档验证。
