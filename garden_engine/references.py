"""Resolve player-written references against the save's known entities."""

import re

from .definitions import stable_name


EXPLICIT = re.compile(r"@\[([^\]\n|]+)(?:\|([a-z][a-z0-9_-]*))?\]")


def resolve_references(text, entities):
    if "@" not in text:
        return text, []
    names = {}
    labels = set()
    for id_, entity in entities.items():
        for label in [entity["name"], *entity["aliases"]]:
            names.setdefault(stable_name(label), set()).add(id_)
            labels.add(label)
    choices = "|".join(map(re.escape, sorted(labels, key=lambda label: (-len(label), label))))
    mentions = re.compile(EXPLICIT.pattern + (rf"|@({choices})(?![\w])" if choices else ""), re.IGNORECASE)
    refs = {}

    def replace(match):
        label = match[1] or match[3]
        ids = names.get(stable_name(label), set())
        if match[2] is not None:
            ids = ids & {match[2]}
        if len(ids) != 1:
            raise ValueError(f"@{label} 无法唯一指向已知词条，请从引用列表选中具体对象。")
        id_, = ids
        entity = entities[id_]
        refs[id_] = {key: entity[key] for key in ("id", "name", "kind")}
        return entity["name"]

    return mentions.sub(replace, text), list(refs.values())
