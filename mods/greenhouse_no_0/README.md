# 零号温室 · Greenhouse No. 0

首个重点体验模组。草稿合并了魔法手提箱家庭、统一幻想文明、蒸汽铁路、法国新艺术运动与森林魔法的方向。叙事模式和数值、正式角色卡、生命条件、开场和具体剧情留待策划确认。已有模组 ID `greenhouse_no_0` 保留，避免已有草稿引用迁移。候选成员和后续机制见 [MVP 增量设计](../../docs/MVP_HANDOFF.md)。

```powershell
python -m garden_eval validate --kind mod --file mods/greenhouse_no_0/mod.yaml --draft
```

把 `draft` 改为 `false` 并通过可开档校验后，才可绑定角色卡与玩家卡建立存档。三个示范模组继续作为独立回归数据保留。
