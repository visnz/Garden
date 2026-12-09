const opens = character => character === "(" || character === "（";
const closes = character => character === ")" || character === "）";
const explicitReference = String.raw`@\[([^\]\n|]+)(?:\|([a-z][a-z0-9_-]*))?\]`;

export function visibleReferences(text) {
  return text.replace(new RegExp(explicitReference, "g"), "@$1");
}

export function createItemReferenceFormatter(entities) {
  const names = new Map();
  const labels = new Set();
  const items = new Set();
  const nameKey = name => name.normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  for (const entity of entities) {
    if (entity.kind === "object") items.add(entity.id);
    for (const label of [entity.name, ...entity.aliases]) {
      const key = nameKey(label);
      if (!key) continue;
      if (!names.has(key)) names.set(key, new Set());
      names.get(key).add(entity.id);
      labels.add(label);
    }
  }
  const choices = [...labels].sort((left, right) => right.length - left.length)
    .map(label => label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  const plainReference = choices ? String.raw`|@(${choices})(?![\p{L}\p{N}_])` : "";
  const pattern = new RegExp(explicitReference + plainReference, "giu");
  return text => {
    const parts = [];
    let offset = 0;
    for (const match of text.matchAll(pattern)) {
      const [, bracketed, id, plain] = match;
      const label = bracketed ?? plain;
      const matching = names.get(nameKey(label));
      const item = id ? items.has(id) && Boolean(matching?.has(id))
        : matching?.size === 1 && items.has(matching.values().next().value);
      if (match.index > offset) parts.push({text: text.slice(offset, match.index)});
      parts.push({text: "@" + label, item});
      offset = match.index + match[0].length;
    }
    if (offset < text.length) parts.push({text: text.slice(offset)});
    return parts;
  };
}

export function splitMessage(text) {
  const questions = [];
  let rp = "";
  let outside = 0;
  let index = 0;
  while (index < text.length) {
    if (!opens(text[index]) || !opens(text[index + 1])) {
      index += 1;
      continue;
    }
    const start = index;
    rp += text.slice(outside, start);
    index += 2;
    let depth = 2;
    while (index < text.length && depth > 0) {
      if (opens(text[index])) depth += 1;
      if (closes(text[index])) depth -= 1;
      if (depth === 1 && closes(text[index]) && closes(text[index + 1])) {
        index += 2;
        depth = 0;
        break;
      }
      // At the first delimiter layer, the second closing mark must be adjacent.
      if (depth === 1) throw new Error("旁白需要用相邻的两个右括号结束。");
      index += 1;
    }
    if (depth !== 0) throw new Error("旁白的双层括号还没有闭合。");
    const question = text.slice(start + 2, index - 2).trim();
    if (!question) throw new Error("请在双层括号中写下要问旁白的内容。");
    if (Array.from(question).length > 500) throw new Error("每个旁白问题最多 500 字。");
    questions.push({text: question, source: text.slice(start, index)});
    outside = index;
  }
  return {rp: (rp + text.slice(outside)).trim(), questions};
}
