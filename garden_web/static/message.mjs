const opens = character => character === "(" || character === "（";
const closes = character => character === ")" || character === "）";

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
