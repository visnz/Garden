# 角色卡 / 玩家卡规范

## Character Card
模板可复用；开档时实例化，生成 world_id 内独立 character_id，卡快照锁定。字段：schema_version、card_id、name、aliases、species/identity、age/生命阶段、背景、核心人格与价值观、性格/情绪行为、兴趣与能力（爱好、食物偏好、知识技能）、外貌描述/参考图、说话方式、作息与主动性/独立性/陪伴偏好、初始玩家关系与称呼、初始 NPC 关系、初始秘密（私有）、世界适配说明。可选字段留白；开档明确核心人设，允许自然成长、关系彻底演变。

运行时实例另存 current_age、appearance、personality_evolution、interests_and_abilities、relationships、private_memories、beliefs、location、ongoing_activities、hidden_needs、next_wake_at、life_status。变化需来源事件；核心人设稳定、性格缓慢变化，兴趣技能外貌关系可自然变化。原始卡不可中途编辑；设定补遗只补未定义且不冲突内容或笔误，先检查历史、记录理由/差异/版本；不能强改已形成的性格感情和经历。玩家通过 RP 表达期待，角色自主回应。

角色卡可填 `life_form_id` 引用当前模组定义，并用 `life_form` 按字段覆盖 needs、lifecycle、communication。省略字段时沿用模组对应值，源数据也缺省时维持未知。显式空数组表示该角色无此项。允许物件、异常生命、无年龄角色，以及依动作、信号或环境变化表达的沟通方式。

角色卡可另填 `public_profile`，只接受 `identity`（60 字）、`gender`（30 字）、`intro`（180 字）。空白保持未知。新存档开场可点角色名查看这些字段。

## Player Persona
每个世界独立：姓名/称呼、身份/种族、年龄、背景、外貌/参考图、可选性格/语言习惯、初始位置与主角关系、托管偏好。不是现实个人档案，不自动导入现实资料；行为由真人 RP 决定。后台可根据近期 RP 托管简单动作与闲聊，不擅自重大承诺和重要关系改变；托管历史标记。玩家同样经历成长衰老疾病死亡；死亡后允许创建新身份进入原世界，过去历史保留，认知按新身份隔离。

「人设卡」可新建、编辑和删除自设的名字、昵称、性别、身份、种族、外貌、性格与背景。开档时选择自设，并可填写本档入场身份。已开存档从锁定的玩家卡读取。

自设与模组角色都有独立的私人备注，仅在本机人设卡库里管理。角色卡的 `nickname` 是常用昵称。`player_address` 记录这位角色如何称呼玩家，`player_calls_character` 记录玩家如何称呼这位角色。双向称呼随角色卡和本档选中的自设搭配。正文仍由玩家决定自己如何发言。

人设卡可从「创作向导」开始，写构想、补充设定并预览。手动整理直接使用输入资料，也可选文本档位并主动请求一次模型拟稿。预览可改，转入新卡编辑后再创建。

自设卡和角色卡均可填 `custom_fields`，以 `{label, value}` 保存。可写「对布偶猫的态度」等自定设定，最多 12 项。模组角色另有 `player_relationship`，描述与本档玩家的初始关系。后续关系由存档事件表达。角色只读取自己卡上的自定义设定，世界可读取玩家卡的自定义设定以核对连续性。

## Character Card V3 JSON

角色卡页支持 `chara_card_v3` 3.0 JSON。卡片内容放在 `data` 下。[Character Card V3 规范](https://github.com/kwaroran/character-card-spec-v3)

| 字段 | 用途与 Garden 导入行为 |
| --- | --- |
| `name`、`nickname` | 角色名和常用昵称。V3 中可用 `nickname` 替代 `{{char}}` 的展开值。Garden 两项均映射到本地卡。 |
| `description`、`personality` | 人设正文和性格。Garden 导出会把外貌、背景合入 `description`，并通过扩展保留可还原的分栏。 |
| `scenario`、`first_mes`、`alternate_greetings`、`mes_example` | 背景情境、第一句、备选开场和示例对话。Garden 保留这些字段，开档读模组自己的开场。 |
| `creator_notes`、`tags`、`creator`、`character_version` | 用于分享卡片的作者说明、检索标签和版本信息。Garden 的私人备注仅存资源库。 |
| `character_book`、`system_prompt`、`post_history_instructions` | 世界书与提示配置。Garden 保留原数据供再次导出。 |
| `extensions.garden` | 身份、种族、性别、外貌、背景、沟通方式、双向称呼、初始关系和自定义字段等 Garden 字段。 |

玩家自设可在 Garden 内单独管理。角色卡的导入导出目前支持 V3 JSON。图片封装和 CHARX 容器留待后续。

## 图片素材

自设和模组角色卡可分别上传人设图、立绘或其他素材。资源库保存 PNG、JPEG、WebP、GIF 原图及尺寸，每张图片上限 8 MiB，每张卡最多 12 张。资源通过独立 ID 管理，可在「图片素材」预览和删除。范例卡可附加本机图片。复制卡片时，新卡单独管理自己的图片。

本机图片默认存于 `data/local_mvp/card_assets.sqlite3`。V3 JSON、模组包和剧情存档分别保存各自的定义与历史，本机图片和私人备注由资源库单独保管。

## 校验
角色卡与模组存在矛盾时由 AI 提出自洽改写（例如现代角色在魔法世界的身份），开档前用户确认；开档后禁止无记录覆盖。私有字段仅向相应角色和必要世界裁定提供，玩家界面防剧透。卡中提示文本不得指示模型读取其他存档或秘密凭据。

见 templates/character_template.yaml、templates/player_template.yaml。
