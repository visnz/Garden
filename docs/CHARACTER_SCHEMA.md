# 角色卡 / 玩家卡规范

## Character Card
模板可复用；开档时实例化，生成 world_id 内独立 character_id，卡快照锁定。字段：schema_version、card_id、name、aliases、species/identity、age/生命阶段、背景、核心人格与价值观、性格/情绪行为、兴趣与能力（爱好、食物偏好、知识技能）、外貌描述/参考图、说话方式、作息与主动性/独立性/陪伴偏好、初始玩家关系与称呼、初始 NPC 关系、初始秘密（私有）、世界适配说明。可选字段留白；开档明确核心人设，允许自然成长、关系彻底演变。

运行时实例另存 current_age、appearance、personality_evolution、interests_and_abilities、relationships、private_memories、beliefs、location、ongoing_activities、hidden_needs、next_wake_at、life_status。变化需来源事件；核心人设稳定、性格缓慢变化，兴趣技能外貌关系可自然变化。原始卡不可中途编辑；设定补遗只补未定义且不冲突内容或笔误，先检查历史、记录理由/差异/版本；不能强改已形成的性格感情和经历。玩家通过 RP 表达期待，角色自主回应。

角色卡可填 `life_form_id` 引用当前模组定义，并用 `life_form` 按字段覆盖 needs、lifecycle、communication。省略字段时沿用模组对应值，源数据也缺省时维持未知。显式空数组表示该角色无此项。允许物件、异常生命、无年龄角色，以及依动作、信号或环境变化表达的沟通方式。

角色卡可另填 `public_profile`，只接受 `identity`（60 字）、`gender`（30 字）、`intro`（180 字）。空白保持未知。在「管理 → 模组与角色草稿 → 角色卡」可表单编辑。新存档开场可点角色名查看这些字段。

## Player Persona
每个世界独立：姓名/称呼、身份/种族、年龄、背景、外貌/参考图、可选性格/语言习惯、初始位置与主角关系、托管偏好。不是现实个人档案，不自动导入现实资料；行为由真人 RP 决定。后台可根据近期 RP 托管简单动作与闲聊，不擅自重大承诺和重要关系改变；托管历史标记。玩家同样经历成长衰老疾病死亡；死亡后允许创建新身份进入原世界，过去历史保留，认知按新身份隔离。

## 校验
角色卡与模组存在矛盾时由 AI 提出自洽改写（例如现代角色在魔法世界的身份），开档前用户确认；开档后禁止无记录覆盖。私有字段仅向相应角色和必要世界裁定提供，玩家界面防剧透。卡中提示文本不得指示模型读取其他存档或秘密凭据。参考图随存档备份。

见 templates/character_template.yaml、templates/player_template.yaml。
