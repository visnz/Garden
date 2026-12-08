import test from "node:test";
import assert from "node:assert/strict";
import {splitMessage} from "../garden_web/static/message.mjs";

test("English, Chinese and independently mixed delimiters separate RP and OOC", () => {
  for (const first of ["(", "（"]) for (const second of ["(", "（"]) {
    for (const third of [")", "）"]) for (const fourth of [")", "）"]) {
      const source = first + second + "玛丽是谁？" + third + fourth;
      assert.deepEqual(splitMessage("青栗敲门。" + source), {rp: "青栗敲门。", questions: [{text: "玛丽是谁？", source}]});
    }
  }
});

test("Single parentheses stay in RP and nested text and multiple OOC questions keep their order", () => {
  assert.deepEqual(splitMessage("青栗（低声）敲门。\n((谁（上次说的）？))\n（(在哪里？）)"), {
    rp: "青栗（低声）敲门。",
    questions: [
      {text: "谁（上次说的）？", source: "((谁（上次说的）？))"},
      {text: "在哪里？", source: "（(在哪里？）)"},
    ],
  });
  assert.deepEqual(splitMessage("(( 玛丽是谁？ ))"), {
    rp: "", questions: [{text: "玛丽是谁？", source: "(( 玛丽是谁？ ))"}],
  });
});

test("Unclosed, empty and oversized questions fail before any text can be sent", () => {
  assert.throws(() => splitMessage("青栗敲门。((玛丽是谁？"), /没有闭合/);
  assert.throws(() => splitMessage("（(玛丽是谁？） )"), /相邻/);
  assert.throws(() => splitMessage("青栗敲门。（(）)"), /写下/);
  assert.throws(() => splitMessage("（（" + "字".repeat(501) + "））"), /500/);
});
