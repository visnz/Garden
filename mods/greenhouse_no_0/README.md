# 零号温室 · Greenhouse No. 0

魔法手提箱家庭、蒸汽铁路、法国新艺术运动与森林魔法。`mod.yaml` 是保留的创作草稿，正式剧情和角色留待定稿。候选成员见 [MVP 增量设计](../../docs/MVP_HANDOFF.md)。

当前网页上的「零号温室 · 测试模组」读取 [可玩案例模组](playtest/mod.yaml)、[预设角色卡](playtest/characters/) 和 [默认玩家卡](playtest/player.yaml)。这些文件随 Garden 仓库版本管理，可直接修改。重启服务后可用新开档验证。

在网页「模组」复制案例，再到「人设卡」复制并改写布偶猫。回到模组副本，替换预设角色引用并编辑开场中对应的描述。模组包随附当前引用的角色卡，导入会建立可继续编辑的独立副本。新存档锁定开局时选定的版本。

```powershell
python -m garden_eval validate --kind mod --file mods/greenhouse_no_0/mod.yaml --draft
python -m garden_eval validate --kind mod --file mods/greenhouse_no_0/playtest/mod.yaml
```

创作草稿可在完成设定并通过开档校验后绑定角色卡与玩家卡。
