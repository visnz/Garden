import {createItemReferenceFormatter, splitMessage, visibleReferences} from "./message.mjs";

const $ = id => document.getElementById(id);
const state = {token: "", owner: false, worlds: [], demos: [], save: null, shared: null, settings: null,
  view: "featured", collection: "directory", catalog: null, detail: null, ooc: [],
  collectionPrefs: null, marks: new Map(), markStamp: "", relativeTime: false,
  busy: false, guestView: null, guestStamp: null, guestDirectoryStamp: null, publicWorlds: [],
  inspiration: null,
  invitationEntry: false, inviteUntil: 0, inviteLink: ""};
const labels = {active: "运行中", sleeping: "休眠中", archived: "已归档"};
let modelDraftVerified = false;
const wallTime = {hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"};
let displayTimezone;
let timeFormat;
let turnTimeFormat;
let dayFormat;
let dateKeyFormat;

function setDisplayTimezone(timezone = "Asia/Shanghai") {
  if (timezone === displayTimezone) return;
  timeFormat = new Intl.DateTimeFormat("zh-CN", {month: "long", day: "numeric", ...wallTime, timeZone: timezone});
  turnTimeFormat = new Intl.DateTimeFormat("zh-CN", {...wallTime, timeZone: timezone});
  dayFormat = new Intl.DateTimeFormat("zh-CN", {month: "long", day: "numeric", timeZone: timezone});
  dateKeyFormat = new Intl.DateTimeFormat("zh-CN", {year: "numeric", month: "numeric", day: "numeric", timeZone: timezone});
  displayTimezone = timezone;
  $("display-timezone").value = timezone;
}

setDisplayTimezone();
const narrowScreen = window.matchMedia("(max-width:720px)");
const relativeFormat = new Intl.RelativeTimeFormat("zh-CN");
const publicFields = {identity: "身份", gender: "性别", intro: "简介"};
const providerNames = {mock: "离线 Mock", deepseek: "DeepSeek API", bailian: "阿里云百炼 API", custom: "自定义 API"};
const providerName = id => state.settings?.providers[id]?.label ?? providerNames[id] ?? id;
const roleNames = {character: "角色", support: "同场角色", world: "世界"};
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const replyHighlight = typeof Highlight === "function" && globalThis.CSS?.highlights ? new Highlight() : null;
const replyCharacters = typeof Intl.Segmenter === "function" ? new Intl.Segmenter("zh") : null;
const liveReveals = new Map();
let revealRows = [];
let revealFrame = 0;
let storyCatchingUp = false;
if (replyHighlight) CSS.highlights.set("garden-unrevealed", replyHighlight);
const bubblePalette = [
  ["冰蓝", "#eaf5ff"], ["雾紫", "#f0ebf8"], ["薄荷", "#e8f3ef"], ["浅杏", "#faf0e3"],
  ["淡粉", "#faedf2"], ["浅湖", "#e6f3f5"], ["浅青", "#ecf2e7"], ["云灰", "#eef0f5"],
];
const bubbleHex = /^#[0-9a-f]{6}$/i;
let bubbleEditor = null;

function readPref(storage, key) {
  try {
    return JSON.parse(window[storage].getItem(key));
  } catch {
    return null;
  }
}

function writePref(storage, key, value) {
  try {
    window[storage].setItem(key, JSON.stringify(value));
  } catch {
    // Preferences still work for the open page when storage is unavailable.
  }
}

state.relativeTime = readPref("localStorage", "garden-relative-time") === true;
$("relative-time").setAttribute("aria-pressed", String(state.relativeTime));
$("confirm-model-calls").checked = readPref("localStorage", "garden-confirm-model-calls") === true;
$("confirm-model-calls").addEventListener("change", event => {
  writePref("localStorage", "garden-confirm-model-calls", event.currentTarget.checked);
});

let hintTarget = null;
let hintPinned = false;

function hideHint() {
  $("row-hint").hidden = true;
  hintTarget?.removeAttribute("aria-describedby");
  hintTarget = null;
  hintPinned = false;
}

function showHint(target, lines, pin = false) {
  if (hintTarget !== target) hideHint();
  const hint = $("row-hint");
  const container = target.closest("dialog") ?? document.body;
  if (hint.parentElement !== container) container.append(hint);
  hint.replaceChildren(...(typeof lines === "function" ? lines() : lines).map(line => element("p", line)));
  hintTarget = target;
  hintPinned = pin;
  target.setAttribute("aria-describedby", hint.id);
  hint.hidden = false;
  const box = target.getBoundingClientRect();
  const x = Math.max(8, Math.min(box.left, document.documentElement.clientWidth - hint.offsetWidth - 8));
  const y = box.bottom + 6 + hint.offsetHeight < window.innerHeight
    ? box.bottom + 6 : Math.max(8, box.top - hint.offsetHeight - 6);
  hint.style.left = x + "px";
  hint.style.top = y + "px";
}

function bindHint(button, lines) {
  button.addEventListener("pointerenter", event => {
    if (event.pointerType === "mouse" && !hintPinned) showHint(button, lines);
  });
  button.addEventListener("pointerleave", () => {
    if (hintTarget === button && !hintPinned && document.activeElement !== button) hideHint();
  });
  button.addEventListener("focus", () => showHint(button, lines));
  button.addEventListener("blur", () => { if (hintTarget === button) hideHint(); });
  button.addEventListener("click", () => {
    if (hintTarget === button && hintPinned) hideHint();
    else showHint(button, lines, true);
  });
}

document.addEventListener("pointerdown", event => {
  if (hintTarget && !hintTarget.contains(event.target)) hideHint();
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && hintTarget) {
    event.preventDefault();
    hideHint();
  }
});
document.addEventListener("scroll", () => { if (hintTarget) hideHint(); }, true);
window.addEventListener("resize", hideHint);
for (const button of document.querySelectorAll("[data-info]")) bindHint(button, button.dataset.info.split("\n"));
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("close", () => { if (dialog.contains(hintTarget)) hideHint(); });
}

function syncViewport() {
  const viewport = window.visualViewport;
  const composing = narrowScreen.matches && $("composer").contains(document.activeElement);
  if (composing && viewport?.scale === 1) {
    document.body.style.setProperty("--play-height", Math.round(viewport.height) + "px");
  } else {
    document.body.style.removeProperty("--play-height");
  }
  document.body.classList.toggle("keyboard-open", Boolean(composing && viewport &&
    window.innerHeight - viewport.height > 100));
}

function reachLatest() {
  const reader = $("story-scroll");
  reader.scrollTop = reader.scrollHeight;
}

function element(name, value, className) {
  const node = document.createElement(name);
  if (value) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function notice(message, error = false, transient = !$("admin").hidden) {
  const target = $("notifications");
  if (target.lastElementChild?.firstElementChild.textContent === message) return;
  const card = element("div", "", "notification notice" + (error ? " error" : ""));
  const dismiss = element("button", "×");
  dismiss.type = "button";
  dismiss.setAttribute("aria-label", "关闭通知");
  card.append(element("p", message), dismiss);
  target.append(card);
  $("clear-notifications").hidden = false;
  target.scrollTop = target.scrollHeight;
  const remove = () => {
    card.remove();
    $("clear-notifications").hidden = !target.children.length;
  };
  if (transient) window.setTimeout(remove, 5500);
  dismiss.addEventListener("click", remove);
}

$("clear-notifications").addEventListener("click", () => {
  $("notifications").replaceChildren();
  $("clear-notifications").hidden = true;
});

async function api(path, body, options = {}, refreshed = false) {
  const token = state.token;
  let response, result;
  try {
    response = await fetch("/api/" + path, body === undefined ? {} : {
      method: "POST", headers: {"Content-Type": "application/json", "X-Garden-Token": token},
      body: JSON.stringify(body),
    });
    result = await response.json();
  } catch (error) {
    if (error instanceof TypeError) throw new Error("暂时连不上 Garden，可能正在重启。稍等片刻再试。");
    throw error;
  }
  if (response.status === 403 && result.code === "stale_token" && body !== undefined && !refreshed) {
    const initial = await api("init");
    if (state.owner && !initial.owner) throw new Error("本机登录已过期。请先重新登录，或复制草稿后刷新页面。");
    if (initial.token && initial.token !== token) {
      state.token = initial.token;
      // This response is sent before any operation is dispatched, so the request is safe to repeat once.
      return api(path, body, options, true);
    }
  }
  if (!response.ok) {
    if (response.status === 401 && state.owner && !options.preserveDraft) window.location.reload();
    throw Object.assign(new Error(result.error ?? "请求失败"), {status: response.status});
  }
  return result;
}

async function operation(button, action) {
  if (state.busy) return;
  state.busy = true;
  if (button) button.disabled = true;
  try {
    await action();
  } catch (error) {
    notice(error.message, true);
  } finally {
    state.busy = false;
    if (button) button.disabled = false;
    updateControls();
  }
}

function formatTime(value) {
  return timeFormat.format(new Date(value));
}

function liveClock(save) {
  const base = new Date(save.clock).getTime();
  const anchor = new Date(save.wall_anchor).getTime();
  const elapsed = Number.isFinite(anchor) && save.lifecycle === "active"
    ? Math.max(0, Math.floor(Date.now() / 1000) - Math.floor(anchor / 1000)) : 0;
  return base + elapsed * 1000;
}

function storyTime(when, now) {
  if (!state.relativeTime) return turnTimeFormat.format(when);
  const elapsed = Math.max(0, Math.floor((now - when.getTime()) / 1000));
  if (elapsed === 0) return "刚刚";
  if (elapsed < 60) return relativeFormat.format(-elapsed, "second");
  if (elapsed < 3600) return relativeFormat.format(-Math.floor(elapsed / 60), "minute");
  if (elapsed < 86400) return relativeFormat.format(-Math.floor(elapsed / 3600), "hour");
  return relativeFormat.format(-Math.floor(elapsed / 86400), "day");
}

function updateClock() {
  const save = state.save;
  if (!save || $("play").hidden) return;
  const now = liveClock(save);
  const display = formatTime(now) + " · " + labels[save.lifecycle];
  if ($("clock").textContent !== display) $("clock").textContent = display;
  if (!state.relativeTime) return;
  const realNow = Date.now();
  for (const time of $("story-scroll").querySelectorAll("time")) {
    const value = storyTime(new Date(time.dateTime), time.dataset.messageAt ? realNow : now);
    if (time.textContent !== value) time.textContent = value;
  }
}

function updateControls() {
  $("save-model").disabled = state.busy || !modelDraftVerified;
  updateDefaultModelButton();
  const save = state.save;
  const inactive = !save || save.lifecycle !== "active";
  $("save-settings").disabled = !save || state.busy;
  $("advance").disabled = inactive || state.busy;
  $("action-inspiration-toggle").disabled = !save || state.busy;
  $("action-inspiration-generate").disabled = !save || state.busy || Boolean(state.inspiration?.loading);
  const suggestions = save?.npc_suggestions?.length ?? 0;
  $("npc-review").hidden = !suggestions || save.lifecycle === "archived";
  $("npc-review").textContent = suggestions ? `建卡建议 ${suggestions}` : "建卡建议";
  $("send").disabled = !save || state.busy || !$("message").value.trim();
  $("send-new-topic").hidden = !save?.pending?.some(item => !item.error);
  $("send-new-topic").disabled = $("send").disabled;
  $("write-note").disabled = $("send").disabled;
  $("message").readOnly = state.busy;
  $("lifecycle").disabled = !save || save.lifecycle === "archived" || state.busy;
  $("delete-world").disabled = !save || save.lifecycle === "active" || state.busy;
  $("delete-world").title = save?.lifecycle === "active" ? "请先休眠再删除存档" : "";
  $("lifecycle").textContent = save?.lifecycle === "sleeping" ? "唤醒存档" : save?.lifecycle === "archived" ? "已归档" : "休眠存档";
  const shared = state.worlds.find(world => world.world === state.shared);
  $("shared-world").textContent = state.publicWorlds.length
    ? `已开放 ${state.publicWorlds.length} 个存档` : "尚未开放存档。";
  const shareWorld = $("share-world").value;
  const published = state.publicWorlds.includes(shareWorld);
  $("share-current").disabled = !shareWorld || published || state.busy;
  $("stop-sharing").hidden = !published;
  $("stop-sharing").disabled = state.busy;
  const activeInvite = state.inviteUntil > Date.now();
  $("create-invite").textContent = activeInvite ? "重新生成本机测试邀请" : "生成本机测试邀请";
  $("create-invite").disabled = !shared || state.busy;
  $("revoke-invite").hidden = !activeInvite;
  $("invite-link-row").hidden = !activeInvite || !state.inviteLink;
  $("invite-link").value = activeInvite ? state.inviteLink : "";
  $("invite-status").textContent = activeInvite
    ? "本机邀请有效至 " + formatTime(state.inviteUntil)
    : "本机测试邀请有效期为 24 小时。";
}

function clearInvitation() {
  state.inviteUntil = 0;
  state.inviteLink = "";
}

function saveTag(id) {
  return id.split("-").pop().slice(0, 4);
}

function renderWorlds() {
  $("world-list").replaceChildren(...state.worlds.map(world => {
    const button = element("button", world.name);
    button.append(element("small", `#${saveTag(world.world)} · ${labels[world.lifecycle]}`));
    button.setAttribute("aria-current", String(state.save?.world === world.world));
    button.title = world.world;
    button.addEventListener("click", () => operation(button, () => choose(world.world)));
    return button;
  }));
  const picker = $("share-world");
  const chosen = picker.value || state.shared;
  picker.replaceChildren(...state.worlds.map(world => {
    const label = `${world.name} #${saveTag(world.world)}`;
    return new Option(state.publicWorlds.includes(world.world) ? label + "（已公开）" : label, world.world);
  }));
  if (state.worlds.some(world => world.world === chosen)) picker.value = chosen;
}

function storyEvents(save) {
  return state.view === "featured" ? (save.featured.length ? save.featured : save.history.slice(-4)) : save.history;
}

function queueLiveReplies(previous, save) {
  if (!replyHighlight || reducedMotion.matches || document.hidden || $("play").hidden || storyCatchingUp
      || save.lifecycle !== "active" || save.version <= previous.version) return;
  const tail = previous.history.at(-1)?.id;
  const start = tail ? save.history.findIndex(event => event.id === tail) + 1 : 0;
  if (tail && !start) return;
  const visible = new Set(storyEvents(save).map(event => event.id));
  const now = performance.now();
  let next = now;
  for (const [id, reveal] of liveReveals) {
    if (reveal.end <= now) liveReveals.delete(id);
    else next = Math.max(next, reveal.end + 130);
  }
  for (const event of save.history.slice(start)) {
    if (!visible.has(event.id) || event.kind === "rp" || event.speaker_id === "player" || liveReveals.has(event.id)) continue;
    const text = visibleReferences(event.text);
    if (!text.trim()) continue;
    const offsets = [0];
    for (const segment of replyCharacters ? replyCharacters.segment(text) : text) {
      offsets.push(offsets.at(-1) + (segment.segment ?? segment).length);
    }
    const duration = Math.min(4800, Math.max(260, (offsets.length - 1) * 27));
    liveReveals.set(event.id, {start: next, end: next + duration, offsets});
    next += duration + 130;
  }
}

function detachLiveReplies() {
  if (revealFrame) cancelAnimationFrame(revealFrame);
  revealFrame = 0;
  replyHighlight?.clear();
  revealRows = [];
}

function finishLiveReplies() {
  const reader = $("story-scroll");
  const following = revealRows.some(item => item.row.hidden)
    && reader.scrollHeight - reader.scrollTop - reader.clientHeight < 48;
  for (const item of revealRows) item.row.hidden = false;
  detachLiveReplies();
  liveReveals.clear();
  if (following) reachLatest();
}

function attachLiveReply(row, paragraph, id) {
  const reveal = liveReveals.get(id);
  if (!reveal || reveal.end <= performance.now() || !paragraph.firstChild) return;
  const range = document.createRange();
  range.selectNodeContents(paragraph);
  const text = paragraph.firstChild;
  row.hidden = reveal.start > performance.now();
  replyHighlight.add(range);
  revealRows.push({row, text, range, id, reveal, count: 0});
}

function paintLiveReplies(now) {
  revealFrame = 0;
  const reader = $("story-scroll");
  let following;
  revealRows = revealRows.filter(item => {
    const {row, text, range, id, reveal} = item;
    if (now < reveal.start) return true;
    if (row.hidden) {
      following ??= reader.scrollHeight - reader.scrollTop - reader.clientHeight < 48;
      row.hidden = false;
    }
    if (now >= reveal.end) {
      replyHighlight.delete(range);
      liveReveals.delete(id);
      return false;
    }
    const count = Math.max(1, Math.floor((now - reveal.start) / (reveal.end - reveal.start) * (reveal.offsets.length - 1)));
    if (count !== item.count) {
      range.setStart(text, reveal.offsets[count]);
      item.count = count;
    }
    return true;
  });
  if (following) reachLatest();
  if (revealRows.length) revealFrame = requestAnimationFrame(paintLiveReplies);
}

reducedMotion.addEventListener("change", event => { if (event.matches) finishLiveReplies(); });
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    storyCatchingUp = true;
    finishLiveReplies();
  }
});

function renderStory(scroll = "preserve") {
  const save = state.save;
  const reader = $("story-scroll");
  if (reader.contains(hintTarget)) hideHint();
  const heightBefore = reader.scrollHeight;
  const topBefore = reader.scrollTop;
  const following = heightBefore - topBefore - reader.clientHeight < 48;
  $("empty").hidden = Boolean(save);
  $("story").hidden = !save;
  $("save-actions").hidden = !save;
  if (!save) return;
  $("title").textContent = save.name;
  $("cast").textContent = save.characters.join("、");
  renderSceneStatus(save);
  const {character, world} = save.routes;
  $("route-caption").textContent = character === "mock" && world === "mock"
    ? "离线演示 · Mock" : "互动模型 · 角色 " + character + " ／ 世界 " + world;
  updateClock();
  $("export").href = "/api/export?world=" + encodeURIComponent(save.world);
  $("export").setAttribute("title", "备份包含仅管理员可读的私有资料");
  $("screenplay").href = "/api/screenplay?world=" + encodeURIComponent(save.world);
  $("screenplay").setAttribute("title", "公开视角的 Markdown 剧本：对话、旁白、场景转换与物品变动");
  $("screenplay-full").href = "/api/screenplay?full=1&world=" + encodeURIComponent(save.world);
  $("screenplay-full").setAttribute("title", "另含角色私下反应、世界暗线和后台调度标记");
  for (const view of ["featured", "history"]) {
    const tab = $(view + "-tab");
    tab.classList.toggle("active", state.view === view);
    tab.setAttribute("aria-pressed", String(state.view === view));
  }
  $("older").hidden = state.view !== "history" || !save.older;
  const events = storyEvents(save);
  detachLiveReplies();
  const entries = [];
  const anchored = new Map();
  const notes = new Map();
  for (const note of save.notes ?? []) {
    if (!notes.has(note.after)) notes.set(note.after, []);
    notes.get(note.after).push(noteRow(note));
  }
  const visible = new Set(events.map(event => event.id));
  for (const turn of state.ooc) {
    const anchor = visible.has(turn.after) || !turn.after ? turn.after : events.at(-1)?.id;
    if (!anchored.has(anchor)) anchored.set(anchor, []);
    anchored.get(anchor).push(renderOoc(turn));
  }
  entries.push(...(anchored.get(undefined) ?? []));
  let day = "";
  for (const event of events) {
    const date = new Date(event.clock);
    const localDay = dateKeyFormat.format(date);
    if (localDay !== day) {
      entries.push(element("li", dayFormat.format(date), "journal-day"));
      day = localDay;
    }
    entries.push(recordRow(event, true), ...(notes.get(event.id) ?? []), ...(anchored.get(event.id) ?? []));
  }
  const showOpening = state.view === "history" ? !save.older : save.authored_module;
  if (!save.opening_recorded && (showOpening || !events.length)) {
    const opening = element("li", "", "entry entry-opening");
    const meta = element("div", "", "entry-meta");
    meta.append(element("strong", "开场"), noteButton("opening"));
    opening.append(meta, element("p", save.opening));
    entries.unshift(opening, ...(notes.get("opening") ?? []));
  }
  $("entries").replaceChildren(...entries);
  if (revealRows.length) paintLiveReplies(performance.now());
  renderPending(save.pending);
  if (scroll === "prepend") {
    reader.scrollTop = topBefore + reader.scrollHeight - heightBefore;
  } else if (scroll === "latest" || following) {
    reachLatest();
  } else {
    reader.scrollTop = topBefore;
  }
  updateControls();
}

function recordRow(event, compactTime = false) {
  const isWorld = event.speaker_id ? event.speaker_id === "world" : event.speaker === "世界";
  const category = event.kind === "rp" ? "player" : isWorld ? "world" : "character";
  const row = element("li", "", "entry entry-" + category);
  if (compactTime && category !== "world") {
    const color = speakerColor(category === "player" ? "player" : event.speaker_id);
    if (color) paintBubble(row, color);
  }
  const time = event.message_at ? messageTime(event.message_at, event.kind === "rp" ? "发送时间" : "回应时间", compactTime)
    : element("time", compactTime ? storyTime(new Date(event.clock), liveClock(state.save)) : formatTime(event.clock));
  if (!event.message_at) {
    time.dateTime = event.clock;
    time.title = formatTime(event.clock);
  }
  const meta = element("div", "", "entry-meta");
  meta.append(element("strong", event.speaker), time);
  if (compactTime) {
    appendCallMark(meta, event.id, false, state.save.call_marks?.[event.id]);
    meta.append(noteButton(event.id, event.clock));
  }
  const paragraph = compactTime && category === "player" ? rpParagraph(event.text)
    : element("p", visibleReferences(event.text));
  row.append(meta, paragraph);
  if (compactTime) attachLiveReply(row, paragraph, event.id);
  return row;
}

function messageTime(value, label, compact = true) {
  const time = element("time", compact ? storyTime(new Date(value), Date.now()) : formatTime(value));
  time.dateTime = value;
  time.dataset.messageAt = "true";
  time.title = label + " " + formatTime(value);
  return time;
}

function noteRow(note) {
  const row = element("li", "", "entry entry-note");
  const meta = element("div", "", "entry-meta");
  const time = element("time", storyTime(new Date(note.clock), liveClock(state.save)));
  time.dateTime = note.clock;
  const remove = element("button", "删除", "quiet note-action");
  remove.type = "button";
  remove.setAttribute("aria-label", "删除这条原话");
  remove.addEventListener("click", () => operation(remove, async () => {
    const save = await api("remove-note", {world: state.save.world, target: note.id});
    assignNoteSave(save);
  }));
  meta.append(element("strong", "原话"), time, remove);
  row.append(meta, element("p", note.text));
  return row;
}

function noteButton(after, clock) {
  const button = element("button", "补写", "quiet note-action");
  button.type = "button";
  button.addEventListener("click", () => {
    if (state.busy) return;
    $("note-time").textContent = clock ? formatTime(clock) : "开场之后";
    $("note-text").value = "";
    $("note-error").hidden = true;
    $("note-dialog").dataset.after = after;
    $("note-dialog").showModal();
    $("note-text").focus();
  });
  return button;
}

function assignNoteSave(save, scroll) {
  const previous = state.save;
  if (previous.world === save.world) {
    const known = new Set(save.history.map(event => event.id));
    const loaded = previous.history.filter(event => !known.has(event.id));
    if (loaded.length) {
      save.history.unshift(...loaded);
      save.older = previous.older;
    }
  }
  state.view = "history";
  toggleDebug(false);
  toggleCollection(false);
  assignSave(save, scroll);
}

function appendCallMark(container, id, showFailure = false, calls = state.marks.get(id)) {
  if (!calls?.length) {
    if (showFailure) {
      const dot = element("span", "", "call-marker failure-dot");
      dot.setAttribute("aria-hidden", "true");
      container.append(dot);
    }
    return;
  }
  const simulated = calls.every(call => call.profile === "mock");
  const button = element("button", "", simulated ? "call-marker mock-marker" : "call-marker");
  button.type = "button";
  button.setAttribute("aria-label", simulated ? "查看 Mock 模拟 Token" : "查看真实模型 Token");
  bindHint(button, calls.map(call => [
    roleNames[call.role], call.profile === "mock" ? "离线 Mock · 模拟估算" : providerName(call.provider),
    call.profile !== "mock" && (call.model_id ?? call.profile),
    call.http_status && "HTTP " + call.http_status,
    call.outcome === "ok" ? "已返回" : call.outcome === "error" ? "失败" : "等待返回",
    call.input != null && `输入 ${call.input} Token`,
    call.output != null && `输出 ${call.output} Token`,
    call.input == null && call.output == null && call.outcome && "未返回 Token 用量",
    call.profile !== "mock" && call.cache != null && `输入缓存命中 ${call.cache} Token`,
  ].filter(Boolean).join(" · ")));
  container.append(button);
}

let lastMarkRequest = 0;
async function refreshMarks(save) {
  const serial = ++lastMarkRequest;
  try {
    const params = new URLSearchParams({world: save.world});
    const {turns} = await api("trace?" + params);
    if (serial !== lastMarkRequest || state.save?.world !== save.world) return;
    renderTrace(save, turns);
    const marks = new Map();
    for (const turn of turns) {
      const real = turn.calls.filter(call => call.profile !== "mock");
      if (real.length && (turn.event_id || turn.job)) marks.set(turn.event_id || turn.job, real);
      for (const call of real) if (call.event_id) marks.set(call.event_id, [call]);
    }
    const stamp = JSON.stringify([...marks]);
    if (stamp === state.markStamp) return;
    state.marks = marks;
    state.markStamp = stamp;
    if (!$("play").hidden) renderStory();
  } catch {
    // Keep the last set of marks until the trace endpoint can be reached.
  }
}

function renderOoc(turn) {
  const {question, response} = turn;
  const row = element("li", "", "entry entry-ooc");
  const heading = element("div", "", "entry-meta");
  heading.append(element("strong", "旁白 · OOC"));
  if (response?.call_id) appendCallMark(heading, response.call_id);
  const actions = element("div", "", "ooc-actions");
  const toggle = element("button", "", "quiet ooc-action");
  const remove = element("button", "删除", "quiet ooc-action");
  toggle.type = remove.type = "button";
  remove.setAttribute("aria-label", "删除这条旁白问答");
  const answer = element("div", "", "ooc-answer");
  const sync = () => {
    answer.hidden = Boolean(turn.collapsed);
    toggle.textContent = turn.collapsed ? "展开" : "收起";
    toggle.setAttribute("aria-expanded", String(!turn.collapsed));
  };
  toggle.addEventListener("click", () => {
    turn.collapsed = !turn.collapsed;
    sync();
  });
  remove.addEventListener("click", () => {
    const index = state.ooc.indexOf(turn);
    if (index !== -1) state.ooc.splice(index, 1);
    renderStory();
  });
  sync();
  actions.append(toggle, remove);
  heading.append(actions);
  row.append(heading, element("p", question, "ooc-question"), answer);
  if (!response) {
    answer.append(element("p", "旁白正在回答…", "muted"));
    return row;
  }
  if (response.note) answer.append(element("p", response.note, "ooc-note muted"));
  answer.append(element("p", response.reply, response.failed ? "pending-error" : ""));
  if (response.sources?.length) {
    const sources = element("details", "", "ooc-sources");
    sources.append(element("summary", "查看关联原文"));
    for (const source of response.sources) {
      sources.append(element("p", source.speaker + " · " + source.text));
    }
    answer.append(sources);
  }
  return row;
}

function rpParagraph(text) {
  const format = state.catalog?.world === state.save?.world ? state.catalog?.formatItemReferences : null;
  if (!format || !text.includes("@")) return element("p", visibleReferences(text));
  const paragraph = element("p");
  paragraph.append(...format(text).map(part => part.item ? element("span", part.text, "item-reference") : part.text));
  return paragraph;
}

function renderPending(pending = []) {
  $("pending").replaceChildren(...pending.map(item => {
    const row = element("li", "", "entry entry-player entry-pending");
    paintBubble(row, speakerColor("player"));
    const body = element("div", "", "pending-body");
    if (item.message_at) {
      const meta = element("div", "", "entry-meta");
      meta.append(messageTime(item.message_at, "发送时间"));
      body.append(meta);
    }
    const phrase = rpParagraph(item.text);
    if (item.running) phrase.setAttribute("aria-busy", "true");
    body.append(phrase);
    if (item.error) {
      const outcome = element("span", "", "pending-outcome");
      appendCallMark(outcome, item.call_job ?? item.job, true);
      outcome.append(element("span", item.error, "pending-error"));
      phrase.append(" ", outcome);
      if (item.hint) body.append(element("p", item.hint, "recovery-hint"));
    } else {
      appendCallMark(phrase, item.call_job ?? item.job);
    }
    row.append(body);
    if (!item.running) {
      const label = item.error ? "重试" : "撤回并编辑";
      const edit = element("button", item.error ? label : "↶", item.error ? "quiet" : "quiet recall-message");
      edit.setAttribute("aria-label", label);
      edit.title = label;
      edit.addEventListener("click", () => operation(edit, async () => {
        if ($("message").value.trim()) {
          notice("输入框还有草稿，请先处理现有文字。");
          return;
        }
        const result = await api("discard-rp", {world: state.save.world, job: item.job});
        assignSave(result);
        $("message").value = result.recovered_text ?? item.text;
        updateMessageHint();
        $("message").focus();
        if (item.error) notice([item.error, item.hint].filter(Boolean).join("\n"), true);
      }));
      if (item.error) {
        const actions = element("div", "", "pending-actions");
        const record = element("button", "只记原话", "quiet");
        record.disabled = state.save.lifecycle !== "active";
        record.addEventListener("click", () => operation(record, async () => {
          const result = await api("record-failed-rp", {world: state.save.world, job: item.job});
          assignNoteSave(result, "latest");
        }));
        actions.append(edit, record);
        body.append(actions);
      } else {
        row.append(edit);
      }
    }
    return row;
  }));
}

function toggleCollection(open) {
  if (open) toggleDebug(false);
  const toggle = $("collection-toggle");
  $("play-space").dataset.collectionOpen = String(open);
  toggle.setAttribute("aria-expanded", String(open));
  toggle.textContent = open ? "返回故事" : "查阅资料";
  if (!open && $("collection").contains(document.activeElement)) {
    $("message").focus({preventScroll: true});
  }
}

function toggleDebug(open) {
  const toggle = $("debug-toggle");
  $("play-space").dataset.debugOpen = String(open);
  $("story-debug").hidden = !open;
  toggle.setAttribute("aria-expanded", String(open));
  toggle.textContent = open ? "关闭调试" : "回合调试";
  if (open) {
    toggleCollection(false);
    if ($("story-debug-list").dataset.world !== state.save?.world) {
      $("story-debug-list").replaceChildren();
    }
    loadTrace().catch(error => notice(error.message, true));
  }
}

async function refreshCollection(save) {
  const params = new URLSearchParams({world: save.world});
  try {
    const data = await api("directory?" + params);
    if (state.save?.world !== save.world || state.save.version !== save.version) return;
    const next = {world: save.world, version: save.version, entities: data.entities ?? [],
      places: data.places, inventory: data.inventory ?? []};
    const old = state.catalog;
    const entitiesChanged = old?.world !== save.world || JSON.stringify(old.entities) !== JSON.stringify(next.entities);
    const changed = entitiesChanged || ["places", "inventory"]
      .some(key => JSON.stringify(old[key]) !== JSON.stringify(next[key]));
    next.formatItemReferences = entitiesChanged ? createItemReferenceFormatter(next.entities) : old.formatItemReferences;
    state.catalog = next;
    if (entitiesChanged && !$("play").hidden) renderStory();
    if (state.detail) {
      const previous = state.detail;
      params.set("entry", previous.entity.id);
      const fresh = await api("directory?" + params);
      if (state.detail !== previous || state.save?.world !== save.world || state.save.version !== save.version) return;
      if (JSON.stringify(fresh) !== JSON.stringify(previous)) {
        const expanded = $("items").querySelector(".item-evidence")?.open;
        state.detail = fresh;
        renderCollection(false);
        const evidence = $("items").querySelector(".item-evidence");
        if (evidence && expanded) evidence.open = true;
      }
    } else if (changed) renderCollection(false);
  } catch {
    if (state.save?.world === save.world && !state.catalog) {
      $("collection-scroll").querySelector("section:not([hidden])")
        .replaceChildren(element("p", "暂时无法读取随身资料。", "muted"));
    }
  }
}

function loadCollectionPrefs(world) {
  const key = "garden-list:" + world;
  const settings = readPref("localStorage", key);
  const hidden = readPref("sessionStorage", key);
  return {
    key,
    pins: new Set(Array.isArray(settings?.pins) ? settings.pins : []),
    removed: new Set(Array.isArray(settings?.removed) ? settings.removed : []),
    hidden: new Set(Array.isArray(hidden) ? hidden : []),
    bubbleColors: new Map(Object.entries(settings?.bubbleColors ?? {}).filter(([, color]) =>
      typeof color === "string" && bubbleHex.test(color))),
  };
}

function saveCollectionPrefs(prefs) {
  writePref("localStorage", prefs.key, {
    pins: [...prefs.pins], removed: [...prefs.removed], bubbleColors: Object.fromEntries(prefs.bubbleColors),
  });
}

function defaultSpeakerColor(id) {
  if (id === "player") return bubblePalette[0][1];
  const index = state.save?.character_ids?.indexOf(id) ?? -1;
  if (index >= 0) return bubblePalette[1 + index % (bubblePalette.length - 1)][1];
  if (!state.catalog?.entities.some(entry => entry.id === id && entry.kind === "npc")) return null;
  const hueIndex = [...id].reduce((hash, letter) => (31 * hash + letter.charCodeAt(0)) >>> 0, 0);
  return bubblePalette[1 + hueIndex % (bubblePalette.length - 1)][1];
}

function speakerColor(id) {
  const fallback = defaultSpeakerColor(id);
  return fallback ? (state.collectionPrefs?.bubbleColors.get(id) ?? fallback) : null;
}

function paintBubble(row, color) {
  const channels = color.match(/[0-9a-f]{2}/gi).map(part => parseInt(part, 16) / 255)
    .map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
  const light = channels[0] * .2126 + channels[1] * .7152 + channels[2] * .0722;
  row.classList.add("colored-bubble");
  row.classList.toggle("dark-bubble", light < .18);
  row.style.setProperty("--bubble-bg", color);
  row.style.setProperty("--bubble-ink", light >= .33 ? "var(--ink)" : light >= .18 ? "#080b0f" : "#fff");
}

function previewBubble(color) {
  $("bubble-color").value = color;
  paintBubble($("bubble-preview"), color);
  for (const choice of $("bubble-swatches").children) {
    choice.setAttribute("aria-pressed", String(choice.value === color));
  }
}

function editBubble(entry) {
  bubbleEditor = {world: state.save.world, id: entry.id};
  $("bubble-person").textContent = entry.name;
  previewBubble(speakerColor(entry.id));
  $("bubble-dialog").showModal();
}

function saveBubbleColor(color) {
  if (bubbleEditor?.world !== state.save?.world) return;
  const id = bubbleEditor.id;
  const prefs = state.collectionPrefs;
  previewBubble(color);
  if (color === defaultSpeakerColor(id)) prefs.bubbleColors.delete(id);
  else prefs.bubbleColors.set(id, color);
  saveCollectionPrefs(prefs);
  renderStory();
  renderCollection(false);
}

$("bubble-swatches").replaceChildren(...bubblePalette.map(([name, color]) => {
  const choice = element("button", "", "bubble-swatch");
  choice.type = "button";
  choice.value = color;
  choice.style.setProperty("--bubble-bg", color);
  choice.setAttribute("aria-label", name);
  choice.title = name;
  choice.addEventListener("click", () => saveBubbleColor(color));
  return choice;
}));
$("bubble-color").addEventListener("input", event => previewBubble(event.currentTarget.value));
$("bubble-color").addEventListener("change", event => saveBubbleColor(event.currentTarget.value));
$("bubble-default").addEventListener("click", () => saveBubbleColor(defaultSpeakerColor(bubbleEditor.id)));
$("bubble-dialog").addEventListener("close", () => {
  if (bubbleEditor?.world !== state.save?.world) return;
  const id = bubbleEditor.id;
  $("directory").querySelector('[data-collection-id="' + CSS.escape(id) + '"] .bubble-swatch')?.focus();
});

function updateCollectionPref(action, entry) {
  const prefs = state.collectionPrefs;
  if (action === "pin") {
    if (prefs.pins.has(entry)) prefs.pins.delete(entry);
    else prefs.pins.add(entry);
  } else if (action === "hide") {
    prefs.hidden.add(entry);
  } else if (action === "remove") {
    prefs.hidden.delete(entry);
    prefs.removed.add(entry);
  } else {
    prefs.hidden.delete(entry);
    prefs.removed.delete(entry);
  }
  writePref("sessionStorage", prefs.key, [...prefs.hidden]);
  saveCollectionPrefs(prefs);
  renderCollection(false);
  const selector = '[data-collection-id="' + CSS.escape(entry) + '"] summary';
  const updated = $("collection-scroll").querySelector(selector);
  (updated ?? $("collection-management").querySelector("summary")).focus({preventScroll: true});
}

function currentList(entries) {
  const {pins, hidden, removed} = state.collectionPrefs;
  return entries.filter(entry => !hidden.has(entry.id) && !removed.has(entry.id))
    .sort((a, b) => Number(pins.has(b.id)) - Number(pins.has(a.id)));
}

function renderCollectionManagement() {
  const management = $("collection-management");
  const pane = $("collection-managed");
  const groups = [];
  if (state.catalog && state.collection !== "items") {
    const prefs = state.collectionPrefs;
    for (const [title, affected] of [["临时隐藏", prefs.hidden], ["已移出", prefs.removed]]) {
      const inSection = state.collection === "map" ? entry => entry.kind === "location" : isPerson;
      const entries = state.catalog.entities.filter(entry => inSection(entry) && affected.has(entry.id));
      if (!entries.length) continue;
      const list = element("ul", "", "managed-list");
      for (const entry of entries) {
        const row = element("li", "");
        const restore = element("button", "恢复", "quiet");
        restore.setAttribute("aria-label", "恢复 " + entry.name);
        restore.addEventListener("click", () => updateCollectionPref("restore", entry.id));
        row.append(element("span", entry.name), restore);
        list.append(row);
      }
      groups.push(element("strong", title), list);
    }
  }
  management.hidden = !groups.length;
  pane.replaceChildren(...groups);
}

function compactEntry(entry, place) {
  const row = element("li", "", "compact-entry");
  row.dataset.collectionId = entry.id;
  const pin = state.collectionPrefs.pins.has(entry.id);
  const lines = place ? [
    place.current && "当前位置",
    place.parent && "位于 " + place.parent,
    place.present.length && place.present.join("、") + " 在这里",
    ...(place.connectionLines ?? []),
  ].filter(Boolean) : Object.entries(publicFields).flatMap(([name, label]) =>
    entry.public_profile?.[name] ? [label + " · " + entry.public_profile[name]] : []);
  const name = element(lines.length ? "button" : "span", entry.name, "compact-name");
  if (lines.length) bindHint(name, lines);
  if (pin) {
    const indicator = element("span", "↑", "pin-mark");
    indicator.setAttribute("aria-label", "已置顶");
    name.append(indicator);
  }
  const menu = element("details", "", "entry-menu");
  menu.setAttribute("name", "garden-collection-menus");
  const summary = element("summary", "⋯");
  summary.setAttribute("aria-label", entry.name + "的显示选项");
  const actions = element("div", "", "entry-actions");
  for (const [action, label] of [["pin", pin ? "取消置顶" : "置顶"], ["hide", "临时隐藏"], ["remove", "移出列表"]]) {
    const button = element("button", label, "quiet");
    button.addEventListener("click", () => updateCollectionPref(action, entry.id));
    actions.append(button);
  }
  if (place?.reachable && state.save.lifecycle === "active") {
    const go = element("button", "前往", "secondary");
    go.type = "button";
    go.setAttribute("aria-label", "前往 " + place.name);
    go.addEventListener("click", () => operation(go, async () => {
      const {world, version} = state.save;
      const result = await api("move-player", {world, version, target: place.id});
      state.view = "history";
      assignSave(result, "latest");
    }));
    actions.prepend(go);
  }
  menu.append(summary, actions);
  const color = place ? null : speakerColor(entry.id);
  if (color) {
    const title = element("div", "", "person-title");
    const change = element("button", "", "bubble-swatch person-swatch");
    change.type = "button";
    change.style.setProperty("--bubble-bg", color);
    change.setAttribute("aria-label", "更改 " + entry.name + " 的气泡颜色");
    change.title = "气泡颜色";
    change.addEventListener("click", () => editBubble(entry));
    title.append(change, name);
    row.append(title, menu);
  } else {
    row.append(name, menu);
  }
  return row;
}

function isPerson(entry) {
  return ["npc", "character", "player"].includes(entry.kind);
}

function showPeople(panel) {
  const groups = [];
  const suggestions = state.save.npc_suggestions ?? [];
  if (suggestions.length && state.save.lifecycle !== "archived") {
    const review = element("section", "", "npc-review-group");
    const title = element("h2", "建卡建议");
    title.tabIndex = -1;
    review.append(title);
    for (const suggestion of suggestions) review.append(npcReviewCard(suggestion));
    groups.push(review);
  }
  const list = element("ul", "", "compact-list");
  for (const entry of currentList(state.catalog.entities.filter(isPerson))) {
    list.append(compactEntry(entry));
  }
  groups.push(list.children.length ? list : element("p", "暂无显示的人物。", "muted"));
  panel.replaceChildren(...groups);
}

function npcReviewCard(suggestion) {
  const card = element("article", "", "npc-review-card");
  const actions = element("div", "", "npc-review-actions");
  for (const [approved, label] of [[true, "建卡"], [false, "略过"]]) {
    const button = element("button", label, approved ? "secondary" : "quiet");
    button.type = "button";
    button.setAttribute("aria-label", approved ? `为${suggestion.name}建卡` : `略过${suggestion.name}的建卡建议`);
    button.addEventListener("click", () => operation(button, async () => {
      const save = await api("npc-card", {world: state.save.world, candidate: suggestion.id, approved});
      assignSave(save);
      renderCollection(false);
      if (approved) notice(`已为${suggestion.name}建卡。`);
    }));
    actions.append(button);
  }
  card.append(element("h3", suggestion.name), element("p", suggestion.description), actions);
  return card;
}

function renderCollection(resetScroll = true) {
  mapObserver.disconnect();
  if ($("collection").contains(hintTarget)) hideHint();
  for (const section of ["directory", "map", "items"]) {
    const active = section === state.collection;
    $(section).hidden = !active;
    $(section + "-tab").classList.toggle("active", active);
    $(section + "-tab").setAttribute("aria-pressed", String(active));
  }
  const panel = $(state.collection);
  if (!state.catalog) {
    panel.replaceChildren(element("p", "正在读取随身资料。", "muted"));
  } else if (state.detail) {
    showEntityDetail(panel, state.detail);
  } else if (state.collection === "map") {
    showMap(panel, state.catalog.places);
  } else if (state.collection === "items") {
    showItems(panel, state.catalog.entities, state.catalog.inventory);
  } else {
    showPeople(panel);
  }
  renderCollectionManagement();
  if (resetScroll) $("collection-scroll").scrollTop = 0;
}

function showItems(panel, entries, inventory) {
  const carried = new Map(inventory.map(item => [item.id, item.quantity]));
  const sections = [
    ["背包", "背包是空的。", carried],
    ["见过的物品", "见过但未持有的物品会列在这里。"],
  ];
  const contents = [];
  for (const [name, empty, quantities] of sections) {
    const list = element("ul", "", "entity-list");
    if (quantities) list.classList.add("inventory-list");
    for (const entry of entries.filter(item => item.kind === "object" && carried.has(item.id) === Boolean(quantities))) {
      const button = element("button", entry.name, "secondary");
      if (quantities) button.append(element("span", "×" + quantities.get(entry.id), "item-count"));
      button.addEventListener("click", () => operation(button, async () => {
        const params = new URLSearchParams({world: state.save.world, entry: entry.id});
        state.detail = await api("directory?" + params);
        renderCollection();
        panel.querySelector("h2")?.focus({preventScroll: true});
      }));
      const item = element("li");
      item.append(button);
      list.append(item);
    }
    if (list.children.length || empty) {
      const section = element("section", "", "directory-group");
      section.append(element("h2", name), list.children.length ? list : element("p", empty, "muted"));
      contents.push(section);
    }
  }
  panel.replaceChildren(...(contents.length ? contents : [element("p", "暂无已获知的词条。", "muted")]));
}

function showEntityDetail(panel, detail) {
  const back = element("button", state.collection === "items" ? "返回物品" : "返回词条", "quiet");
  back.addEventListener("click", () => {
    state.detail = null;
    renderCollection();
    $(state.collection + "-tab").focus({preventScroll: true});
  });
  const title = element("h2", detail.entity.name);
  title.tabIndex = -1;
  const content = [back, title, element("p", detail.identity)];
  if (detail.item_access) {
    const {held, nearby} = detail.item_access;
    content.push(element("p", `背包 ${held} · 同场可拾取 ${nearby}`, "muted"));
    const reference = element("button", "引用到输入框", "secondary");
    reference.type = "button";
    reference.addEventListener("click", () => insertReference(detail.entity));
    content.push(reference);
  }
  if (detail.illustrated) {
    const preview = element("img", "", "illustration-preview");
    preview.src = illustrationURL(state.save.world, detail.entity.id);
    preview.alt = detail.entity.name + "的插画";
    preview.loading = "lazy";
    preview.width = 600;
    preview.height = 300;
    content.splice(2, 0, preview);
  }
  if (detail.entity.aliases.length) {
    content.push(element("p", "别名 " + detail.entity.aliases.join("、"), "muted"));
  }
  if (detail.sources.length) {
    const records = element("ol", "", "entries");
    records.setAttribute("aria-label", "关联原文");
    records.append(...detail.sources.map(record => recordRow(record)));
    const evidence = element("details", "", "item-evidence");
    evidence.append(element("summary", "查看关联原文"), records);
    content.push(evidence);
  } else {
    content.push(element("p", "暂无关联的公开记录。", "muted"));
  }
  panel.replaceChildren(...content);
}

function showMap(panel, places) {
  if (!Array.isArray(places)) {
    panel.replaceChildren(element("p", "当前服务未返回地点图，请重启 Garden 后刷新页面。", "muted"));
    return;
  }
  const visible = currentList(places);
  if (!visible.length) {
    panel.replaceChildren(element("p", "暂无显示的地点。", "muted"));
    return;
  }
  const byId = new Map(visible.map(place => [place.id, place]));
  const neighbors = new Map(visible.map(place => [place.id, new Set()]));
  const edges = [];
  for (const place of visible) {
    for (const link of place.links ?? []) {
      if (!byId.has(link.to)) continue;
      const reverse = byId.get(link.to).links?.filter(item => item.to === place.id) ?? [];
      const back = reverse.some(item => item.kind === link.kind);
      neighbors.get(place.id).add(link.to);
      neighbors.get(link.to).add(place.id);
      if (!back || place.id < link.to) edges.push({from: place.id, to: link.to, kind: link.kind,
        directed: !back, offset: !back && reverse.length ? 3 : 0});
    }
  }
  const legend = element("button", "i", "info-button map-info");
  legend.type = "button";
  legend.setAttribute("aria-label", "地图连线说明");
  bindHint(legend, ["头像 · 在场人物，沿用人物配色", "实线 · 普通通路", "虚线 · 传送 / 箱内外通道", "箭头 · 单向连接"]);
  const map = element("div", "", "map-components");
  const unplaced = new Set(visible.map(place => place.id));
  const current = visible.find(place => place.current)?.id;
  while (unplaced.size) {
    const root = unplaced.has(current) ? current : unplaced.values().next().value;
    const ranks = [[root]];
    unplaced.delete(root);
    for (let i = 0; i < ranks.length; i++) {
      const next = [];
      for (const id of ranks[i]) {
        for (const neighbor of neighbors.get(id)) if (unplaced.delete(neighbor)) next.push(neighbor);
      }
      if (next.length) ranks.push(next);
    }
    map.append(drawMapComponent(ranks, byId, edges));
  }
  panel.replaceChildren(legend, map);
}

const mapConnectionNames = {walk: "普通通路", portal: "魔法传送", pocket: "箱内外通道"};
const mapDrawings = new WeakMap();
const mapObserver = new ResizeObserver(entries => {
  for (const {target} of entries) mapDrawings.get(target)?.();
});

function drawMapComponent(ranks, places, edges) {
  const component = element("div", "", "map-component");
  const canvas = element("canvas", "", "map-connections");
  canvas.setAttribute("aria-hidden", "true");
  const nodes = element("ul", "", "map-nodes");
  nodes.setAttribute("aria-label", "地点与通路");
  const cards = new Map();
  for (const rank of ranks) {
    for (let i = 0; i < rank.length; i += 2) {
      const pair = rank.slice(i, i + 2);
      for (const id of pair) {
        const place = places.get(id);
        const from = (place.links ?? []).filter(link => places.has(link.to)).map(link =>
          mapConnectionNames[link.kind] + " · " + places.get(link.to).name);
        const incoming = edges.filter(edge => edge.directed && edge.to === id && places.has(edge.from)).map(edge =>
          "来自 " + places.get(edge.from).name + " · " + mapConnectionNames[edge.kind]);
        const card = compactEntry(place, {...place, connectionLines: [...from, ...incoming]});
        card.classList.toggle("map-current", Boolean(place.current));
        card.classList.toggle("map-single", pair.length === 1);
        if (place.occupants?.length) card.append(mapOccupants(place.occupants));
        nodes.append(card);
        cards.set(id, card);
      }
    }
  }
  component.append(canvas, nodes);
  mapDrawings.set(nodes, () => drawMapConnections(canvas, cards, edges));
  mapObserver.observe(nodes);
  return component;
}

function mapOccupants(occupants) {
  const list = element("ul", "", "map-occupants");
  list.setAttribute("aria-label", "在场人物");
  for (const person of occupants) {
    const marker = element("li", "", "map-occupant");
    marker.dataset.personId = person.id;
    const avatar = element("span", "", "map-avatar");
    avatar.setAttribute("aria-hidden", "true");
    paintBubble(avatar, speakerColor(person.id) ?? bubblePalette[0][1]);
    marker.append(avatar, element("span", person.name));
    list.append(marker);
  }
  return list;
}

function drawMapConnections(canvas, cards, edges) {
  const {left, top, width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  canvas.width = Math.ceil(width * 2);
  canvas.height = Math.ceil(Math.min(height * 2, 8192));
  const context = canvas.getContext("2d");
  if (!context) return;
  const positions = new Map();
  for (const [id, card] of cards) {
    const rect = card.getBoundingClientRect();
    positions.set(id, {x: rect.left - left + rect.width / 2, y: rect.top - top + rect.height / 2,
      halfWidth: rect.width / 2, halfHeight: rect.height / 2});
  }
  context.scale(canvas.width / width, canvas.height / height);
  context.lineWidth = 2;
  for (const edge of edges) {
    const start = positions.get(edge.from), end = positions.get(edge.to);
    if (!start || !end) continue;
    const angle = Math.atan2(end.y - start.y, end.x - start.x);
    const offsetX = -Math.sin(angle) * edge.offset, offsetY = Math.cos(angle) * edge.offset;
    context.strokeStyle = edge.kind === "walk" ? "#537b9b" : "#8062a0";
    context.setLineDash(edge.kind === "walk" ? [] : [5, 4]);
    context.beginPath();
    context.moveTo(start.x + offsetX, start.y + offsetY);
    context.lineTo(end.x + offsetX, end.y + offsetY);
    context.stroke();
    if (edge.directed) {
      const inset = Math.min(end.halfWidth / Math.abs(Math.cos(angle)), end.halfHeight / Math.abs(Math.sin(angle))) + 2;
      const x = end.x + offsetX - Math.cos(angle) * inset, y = end.y + offsetY - Math.sin(angle) * inset;
      context.setLineDash([]);
      context.beginPath();
      context.moveTo(x - 8 * Math.cos(angle - .5), y - 8 * Math.sin(angle - .5));
      context.lineTo(x, y);
      context.lineTo(x - 8 * Math.cos(angle + .5), y - 8 * Math.sin(angle + .5));
      context.stroke();
    }
  }
}

const personaFields = ["name", "nickname", "gender", "identity", "species", "appearance", "personality", "background", "notes"];
const addressFields = ["player_address", "player_calls_character"];
const extendedCardFields = [...personaFields, "player_relationship", "intimacy_response", ...addressFields, "speech_style", "communication"];

function cardLabel(card) {
  return card.nickname && card.nickname !== card.name ? card.name + "（" + card.nickname + "）" : card.name;
}

function readCardFields(form, fields) {
  return Object.fromEntries(fields.map(name => [name, form.elements.namedItem(name).value.trim()]));
}

function openDemoPicker(preferred = "") {
  const choices = preferred === "draft" ? [{name: "当前 YAML 草稿", mod_id: "draft"}, ...state.demos] : state.demos;
  if (!choices.length) {
    notice("当前服务没有返回试玩模组，请重启 Garden 后刷新页面。", true);
    return;
  }
  $("entry-module").replaceChildren(...choices.map(d => new Option(d.name + (d.builtin ? " · 范例模组" : ""), d.mod_id)));
  if (choices.some(d => d.mod_id === preferred)) $("entry-module").value = preferred;
  renderPersonas("");
  $("entry-status").textContent = "";
  $("persona-editor").open = false;
  $("demo-dialog").showModal();
}

function renderPersonas(selected) {
  $("entry-persona").replaceChildren(new Option("使用模组预设身份", ""),
    ...state.personas.map(p => new Option(cardLabel(p) + (p.identity ? " · " + p.identity : ""), p.id)));
  $("entry-persona").value = selected;
  renderEntryDefaultCard();
  renderEntryPersona();
}

function renderEntryDefaultCard() {
  const id = $("entry-module").value;
  const module = library?.modules.find(module => module.id === id);
  const demo = state.demos.find(demo => demo.mod_id === id);
  const ref = module ? module.player_card_id : demo?.player_card_id;
  const preset = library ? moduleCardOptions().find(card => card.id === ref)
    : state.personas.find(card => cardReference(card, "self") === ref) ?? demo?.player_card;
  $("entry-persona").options[0].textContent = preset ? "使用模组预设 · " + cardLabel(preset) : "使用模组预设身份";
}

function renderEntryPersona() {
  const selected = state.personas.find(persona => persona.id === $("entry-persona").value);
  $("entry-adaptation").value = "";
  $("adaptation-row").hidden = !selected;
  const details = $("entry-persona-details");
  const labels = {gender: "性别", species: "种族", appearance: "外貌", personality: "性格", background: "背景"};
  const rows = Object.entries(labels).flatMap(([field, label]) => selected?.[field]
    ? [element("dt", label), element("dd", selected[field])] : []);
  details.replaceChildren(...rows);
  details.hidden = !rows.length;
}

bindHint($("demo-info"), () => [state.demos.find(d => d.mod_id === $("entry-module").value)?.description].filter(Boolean));
$("entry-persona").addEventListener("change", renderEntryPersona);
$("entry-module").addEventListener("change", renderEntryDefaultCard);
submit("entry-persona-form", async () => {
  const form = $("entry-persona-form");
  try {
    const persona = await api("personas", readCardFields(form, personaFields));
    state.personas.push(persona);
    if (library) {
      library.personas.push(persona);
      library.card_options.push({id: cardReference(persona, "self"), name: persona.name, nickname: persona.nickname,
        kind: "self", builtin: false});
      renderCardPicker();
      renderModuleCast();
    }
    renderPersonas(persona.id);
    form.reset();
    $("persona-editor").open = false;
    $("entry-status").textContent = "自设卡已保存。";
  } catch (error) { $("entry-status").textContent = error.message; }
});
click("entry-confirm", async () => {
  try {
    await create($("entry-module").value, $("entry-persona").value || null, $("entry-adaptation").value);
    $("demo-dialog").close();
  } catch (error) { $("entry-status").textContent = error.message; }
});

function assignSave(save, scroll, reveal = false) {
  if (state.save?.world !== save.world || state.save.version !== save.version) {
    state.inspiration = null;
    $("action-inspiration-generate").textContent = "生成灵感";
    $("action-inspiration-text").textContent = "";
    $("action-inspiration-note").hidden = true;
    toggleInspiration(false);
  }
  if (state.save?.world !== save.world) {
    state.autoInspirationClock = null;
    $("story-debug-list").replaceChildren();
    finishLiveReplies();
  } else {
    save.call_marks = {...state.save.call_marks, ...save.call_marks};
    if (save.lifecycle !== "active") finishLiveReplies();
    else if (reveal) queueLiveReplies(state.save, save);
  }
  state.save = save;
  if (save.inspiration?.text && save.inspiration.clock !== state.autoInspirationClock) {
    state.autoInspirationClock = save.inspiration.clock;
    state.inspiration = {reply: save.inspiration.text};
    const text = $("action-inspiration-text");
    renderInspirationDrafts(save.inspiration.text);
    text.classList.remove("hint-error");
    $("action-inspiration-note").hidden = true;
    $("action-inspiration-generate").textContent = "换一批";
    toggleInspiration(true);
  }
  renderBackgroundUsage(save.background);
  for (const world of state.worlds) {
    if (world.world === save.world) world.lifecycle = save.lifecycle;
  }
  renderWorlds();
  renderStory(scroll);
  refreshMarks(save);
  if (state.catalog?.world !== save.world || state.catalog?.version !== save.version) {
    refreshCollection(save);
  }
}

function assignLatestSave(save, reveal = false) {
  const previous = state.save;
  if (previous?.world !== save.world || previous.version > save.version) return;
  const known = new Set(save.history.map(event => event.id));
  const earlier = previous.history.filter(event => !known.has(event.id));
  if (earlier.length) {
    save.history.unshift(...earlier);
    save.older = previous.older;
  }
  assignSave(save, undefined, reveal);
}

async function choose(world) {
  finishLiveReplies();
  const save = await api("save?world=" + encodeURIComponent(world));
  storyCatchingUp = false;
  state.ooc = [];
  state.marks = new Map();
  state.markStamp = "";
  state.collectionPrefs = loadCollectionPrefs(world);
  $("collection-management").open = false;
  state.catalog = null;
  state.detail = null;
  state.collection = "directory";
  state.view = "featured";
  $("message").value = "";
  updateMessageHint();
  toggleCollection(false);
  renderCollection();
  assignSave(save, "latest");
  if (narrowScreen.matches) $("save-drawer").open = false;
  renderRoutes();
  renderNarrationSettings();
}

async function refreshList() {
  const initial = await api("init");
  state.token = initial.token;
  state.worlds = initial.worlds;
  state.demos = initial.demos ?? [];
  state.personas = initial.personas ?? [];
  state.shared = initial.shared;
  state.publicWorlds = initial.public_worlds ?? [];
  state.inviteUntil = initial.invite_seconds ? Date.now() + initial.invite_seconds * 1000 : 0;
  renderWorlds();
}

async function refreshGuest() {
  const requested = new URLSearchParams(window.location.search).get("world");
  if (!state.invitationEntry && requested === null) {
    const {worlds} = await api("guest-worlds");
    if (state.owner) return;
    const list = $("guest-world-list");
    const stamp = JSON.stringify(worlds);
    if (state.guestDirectoryStamp !== stamp) {
      list.replaceChildren(...worlds.map(world => {
        const link = element("a", world.name);
        link.href = "/?world=" + encodeURIComponent(world.world);
        link.append(element("small", `#${saveTag(world.world)}`));
        const row = element("li");
        row.append(link);
        return row;
      }));
      state.guestDirectoryStamp = stamp;
    }
    list.hidden = !worlds.length;
    $("guest-empty-message").textContent = worlds.length ? "选择一个公开存档。" : "主人还没有开放观览。";
    return;
  }
  let result;
  try {
    result = await api(state.invitationEntry ? "guest" : "guest?world=" + encodeURIComponent(requested));
  } catch (error) {
    if (!state.invitationEntry && error.status === 404) {
      window.location.replace("/");
      return;
    }
    throw error;
  }
  const {world, view, reactions, invite_required, timezone} = result;
  if (state.owner) return;
  if (timezone) setDisplayTimezone(timezone);
  $("guest-empty-message").textContent = invite_required
    ? "请使用主人发来的有效邀请链接。"
    : "主人还没有开放观览。";
  $("guest-world").hidden = !world;
  $("guest-back").hidden = state.invitationEntry;
  $("guest-empty").hidden = Boolean(world);
  if (view !== state.guestView) {
    $("guest-emoji").replaceChildren(...Object.entries(reactions).map(([emoji, label]) => {
      const button = element("button", emoji, "secondary");
      button.title = label;
      button.setAttribute("aria-label", label + " " + emoji);
      button.addEventListener("click", () => operation(button, async () => {
        await api("reaction", {view, emoji});
        notice("表情已发出。");
      }));
      return button;
    }));
  }
  if (world) $("guest-clock").textContent = formatTime(world.clock) + " · " + labels[world.lifecycle];
  const stamp = world ? JSON.stringify([world.name, world.lifecycle, world.history, displayTimezone]) : "empty";
  if (world && (stamp !== state.guestStamp || view !== state.guestView)) {
    const reader = $("guest-reader");
    const following = view !== state.guestView || reader.scrollHeight - reader.clientHeight - reader.scrollTop < 50;
    const position = reader.scrollTop;
    $("guest-title").textContent = world.name;
    const entries = world.history.length ? world.history : [{speaker: "开场", clock: world.clock, text: world.opening}];
    $("guest-entries").replaceChildren(...entries.map(record => recordRow(record)));
    reader.scrollTop = following ? reader.scrollHeight : position;
  } else if (!world) {
    $("guest-entries").replaceChildren();
    $("guest-title").textContent = "";
    $("guest-clock").textContent = "";
  }
  state.guestStamp = stamp;
  state.guestView = view;
}

async function joinFromAddress() {
  const invite = new URLSearchParams(window.location.hash.slice(1)).get("invite");
  if (invite === null) return;
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  try {
    await api("join", {invite});
  } catch (error) {
    notice(error.message, true);
  }
}

window.addEventListener("hashchange", () => {
  if (!state.invitationEntry || !window.location.hash) return;
  operation(null, async () => {
    await joinFromAddress();
    await refreshGuest();
  });
});

function receiveReactions() {
  const stream = new EventSource("/api/reactions");
  const toast = $("reaction-toast");
  let dismiss;
  stream.addEventListener("reaction", event => {
    const {emoji} = JSON.parse(event.data);
    toast.textContent = "访客 " + emoji;
    toast.hidden = false;
    clearTimeout(dismiss);
    dismiss = setTimeout(() => { toast.hidden = true; }, 3500);
  });
}

function updateMessageHint() {
  const input = $("message").value.trim();
  const hint = $("channel-hint");
  hint.textContent = "";
  hint.classList.remove("hint-error");
  if (input) {
    try {
      const {rp, questions} = splitMessage(input);
      if (questions.length) hint.textContent = rp ? "故事 + 旁白" : "旁白提问";
    } catch (error) {
      hint.textContent = error.message;
      hint.classList.add("hint-error");
    }
  }
  hint.hidden = !hint.textContent;
  updateReferenceChoices();
  updateControls();
}

let activeReference = -1;

function insertReference(entry, start = $("message").selectionStart, end = $("message").selectionEnd) {
  const input = $("message");
  const token = `@[${entry.name}|${entry.id}] `;
  if (input.value.length - (end - start) + token.length > input.maxLength) {
    notice("当前草稿太长，无法插入引用。", true);
    return;
  }
  input.setRangeText(token, start, end, "end");
  toggleCollection(false);
  input.focus({preventScroll: true});
  updateMessageHint();
}

function updateReferenceChoices() {
  const input = $("message");
  const panel = $("rp-mentions");
  const end = input.selectionStart;
  const match = input.value.slice(0, end).match(/@([^@\s\[\]，。！？；、,!?;]{0,35})$/u);
  const query = match?.[1].toLocaleLowerCase();
  const entries = match && state.catalog && state.catalog.world === state.save?.world
    ? state.catalog.entities.filter(entry => (entry.kind === "object" || isPerson(entry))
      && [entry.name, ...entry.aliases].some(label => label.toLocaleLowerCase().includes(query))).slice(0, 8) : [];
  panel.replaceChildren(...entries.map(entry => {
    const duplicate = state.catalog.entities.some(other => other.id !== entry.id && other.name === entry.name);
    const button = element("button", duplicate ? `${entry.name} · ${entry.id}` : entry.name, "quiet");
    button.type = "button";
    button.addEventListener("click", () => insertReference(entry, end - match[0].length, end));
    return button;
  }));
  panel.hidden = !entries.length;
  activeReference = -1;
}

async function create(source, persona = null, adaptation = "") {
  const world = source + "-" + crypto.randomUUID().slice(0, 8);
  await api("create", {world, source, persona, adaptation});
  await refreshList();
  await choose(world);
  show("play");
  notice("存档已创建。");
}

function show(section) {
  hideHint();
  if (section !== "play" && !$("play").hidden) {
    storyCatchingUp = true;
    finishLiveReplies();
  }
  for (const tab of ["play", "cards", "modules", "admin"]) {
    $(tab).hidden = section !== tab;
    $(tab + "-tab").classList.toggle("active", section === tab);
    $(tab + "-tab").setAttribute("aria-current", section === tab ? "page" : "false");
  }
  const authoring = section === "cards" || section === "modules";
  $("save-sidebar").hidden = authoring;
  $("owner-shell").classList.toggle("authoring", authoring);
  document.body.classList.toggle("playing", section === "play");
  if (section === "play" && state.save) {
    updateClock();
    reachLatest();
  }
  syncViewport();
}

function consent(routes, message = "本次操作可能调用真实模型并产生费用。") {
  if (routes.every(id => !id || id === "mock")) return true;
  if ($("confirm-model-calls").checked && !window.confirm(message + "继续？")) return false;
  notice(message, false, true);
  return true;
}

function toggleInspiration(open) {
  const panel = $("action-inspiration");
  if (panel.hidden === !open) return;
  $("action-inspiration-toggle").setAttribute("aria-expanded", String(open));
  if (open) {
    const target = inspirationTarget(state.save);
    $("action-inspiration-target").textContent = target ? `接 ${target.speaker} 刚才的话` : "";
    $("action-inspiration-target").hidden = !target;
  }
  const reader = $("story-scroll");
  const following = reader.scrollHeight - reader.scrollTop - reader.clientHeight < 48;
  panel.hidden = !open;
  if (following) reachLatest();
}

function inspirationTarget(save) {
  return save?.history.findLast(row => save.character_ids.includes(row.speaker_id));
}

function renderInspirationDrafts(reply) {
  const panel = $("action-inspiration-text");
  panel.replaceChildren(...reply.split(/\n\s*\n/).map(draft => {
    const card = element("div", "", "inspiration-draft");
    const insert = element("button", "放入输入框", "quiet");
    insert.type = "button";
    insert.addEventListener("click", () => {
      const input = $("message");
      const composed = input.value.trim() ? input.value.trimEnd() + "\n\n" + draft : draft;
      if (composed.length > input.maxLength) {
        notice("加入这段后会超过输入框字数上限。", true);
        return;
      }
      input.value = composed;
      input.setSelectionRange(composed.length, composed.length);
      updateMessageHint();
      input.focus();
    });
    card.append(element("p", draft), insert);
    return card;
  }));
}

$("action-inspiration-toggle").addEventListener("click", () => toggleInspiration($("action-inspiration").hidden));
$("action-inspiration-generate").addEventListener("click", async event => {
  const save = state.save;
  const previous = state.inspiration;
  if (!save || state.busy || previous?.loading || $("action-inspiration").hidden) return;
  if (!consent([save.routes.world], "行动灵感可能调用世界模型并产生费用。")) return;
  const request = {loading: true};
  state.inspiration = request;
  const button = event.currentTarget;
  button.disabled = true;
  const text = $("action-inspiration-text");
  const note = $("action-inspiration-note");
  text.classList.remove("hint-error");
  text.textContent = "正在找灵感…";
  note.hidden = true;
  try {
    const target = inspirationTarget(save);
    const question = "按当前正文续写下一段。";
    const variation = previous ? "请换一批。上一批的续写：" + previous.reply.slice(0, 300) : "";
    const result = await api("ooc", {world: save.world, consent: true, prose: true, text: question + variation, reply_to: target?.id});
    if (state.inspiration !== request) return;
    const reader = $("story-scroll");
    const following = reader.scrollHeight - reader.scrollTop - reader.clientHeight < 48;
    state.inspiration = {reply: result.reply};
    button.textContent = "换一批";
    button.disabled = state.busy;
    renderInspirationDrafts(result.reply);
    note.textContent = result.note ?? "";
    note.hidden = !result.note;
    if (following && !$("action-inspiration").hidden) reachLatest();
  } catch (error) {
    if (state.inspiration !== request) return;
    state.inspiration = previous;
    button.disabled = state.busy;
    if (previous) renderInspirationDrafts(previous.reply);
    else text.textContent = error.message;
    text.classList.toggle("hint-error", !previous);
    note.textContent = error.message;
    note.hidden = !previous;
  }
});

async function playTurn(kind, detail) {
  const save = state.save;
  if (!consent(Object.values(save.routes))) return;
  const latest = await api("turn", {
    world: save.world, version: save.version, kind, job: crypto.randomUUID(), consent: true, ...detail,
  });
  state.view = "history";
  assignSave(latest, "latest", true);
  if (latest.rejected) {
    notice(latest.reason, true);
  } else {
    if (kind === "rp") $("message").value = "";
    notice(kind === "advance" ? "新一轮已保存。" : "本轮已保存。");
  }
}

function modelOptions(select, selected, check = false, settings = state.settings) {
  const options = [new Option("Mock（离线）", "mock"), ...settings.models.map(profile => {
    const provider = settings.providers[profile.provider];
    const needsKey = !provider?.has_key;
    const label = `${profile.model_id} · ${provider?.label ?? providerNames[profile.provider] ?? profile.provider} (${profile.id})`;
    const option = new Option(label + (needsKey ? " · 缺少 Key" : ""), profile.id);
    option.disabled = check && needsKey;
    return option;
  })];
  select.replaceChildren(...options);
  if (options.some(option => option.value === selected && !option.disabled)) select.value = selected;
}

function renderRoutes() {
  if (!state.settings || !state.save) return;
  modelOptions($("route-character"), state.save.routes.character);
  modelOptions($("route-world"), state.save.routes.world);
  modelOptions($("route-summary"), state.save.routes.summary);
  const background = state.save.background;
  modelOptions($("background-character"), background.character);
  modelOptions($("background-world"), background.world);
  $("background-enabled").checked = background.enabled;
  $("background-limit").value = background.daily_limit;
  renderBackgroundUsage(background);
  for (const input of document.querySelectorAll("#routing select, #background-form select, #background-form input")) {
    input.disabled = state.save.lifecycle === "archived";
  }
}

function renderBackgroundUsage(background) {
  const label = id => id === "mock" ? "Mock" : state.settings?.models.find(model => model.id === id)?.model_id ?? id;
  const mode = background.enabled ? `后台角色 ${label(background.character)} · 世界 ${label(background.world)}`
    : "后台使用 Mock · 付费调用已关闭";
  const suffix = background.used >= background.daily_limit && background.enabled ? " · 已达上限" : "";
  const usage = `过去 24 小时已调用 ${background.used} / ${background.daily_limit} 次${suffix}`;
  for (const [id, text] of [["background-usage", mode + "。 " + usage], ["trace-background-mode", mode + suffix]]) {
    const status = $(id);
    if (status.textContent !== text) status.textContent = text;
  }
}

function renderSceneStatus(save) {
  const box = $("scene-status");
  const status = save.scene_status;
  if (!status || !status.cast?.length) {
    box.hidden = true;
    box.replaceChildren();
    return;
  }
  const overview = [status.weather, status.site].filter(Boolean).join(" · ");
  const chips = status.cast.map(member => {
    const chip = element("div", "", "status-chip" + (member.here ? " here" : ""));
    chip.append(element("strong", member.name));
    const bits = [member.here ? "在场" : member.location ?? "去向不明"];
    bits.push(member.routine ?? member.activity ?? "");
    chip.append(element("span", bits.filter(Boolean).join(" · "), "muted"));
    if (member.inner_voice) chip.append(element("q", member.inner_voice, "voice"));
    if (member.agenda) chip.append(element("span", "打算：" + member.agenda, "agenda muted"));
    return chip;
  });
  box.replaceChildren(element("span", overview || "—", "scene-overview muted"), ...chips);
  box.hidden = false;
}

const narrationLabels = {playfulness: ["含蓄", "自然", "爱接梗"], length: ["短", "适中", "长"]};
function updateNarrationLabels() {
  for (const [key, names] of Object.entries(narrationLabels)) {
    const value = Number($("narration-" + key).value);
    $(key + "-label").value = names[value < 34 ? 0 : value < 67 ? 1 : 2];
  }
}

function renderNarrationSettings() {
  const settings = state.save?.narration ?? {playfulness: 50, length: 50, emoji: false};
  for (const key of Object.keys(narrationLabels)) $("narration-" + key).value = settings[key];
  $("narration-emoji").checked = settings.emoji;
  $("narration-status-bar").checked = settings.status_bar ?? true;
  $("narration-auto-inspire").checked = settings.auto_inspire ?? false;
  for (const input of $("narration-form").querySelectorAll("input")) {
    input.disabled = state.save?.lifecycle === "archived";
  }
  updateNarrationLabels();
}

let newProviderId = "";

function renderProviders(selected) {
  const options = Object.keys(state.settings.providers).map(id => new Option(providerName(id), id));
  $("provider").replaceChildren(...options, new Option("新增 API 接入", ""));
  if (selected !== undefined) $("provider").value = selected;
}

function showProvider(profileId) {
  const provider = $("provider").value;
  if (!provider) newProviderId = "api-" + crypto.randomUUID();
  const settings = state.settings.providers[provider];
  const profiles = state.settings.models.filter(item => item.provider === provider);
  $("provider-label").required = !provider;
  $("provider-label").value = settings?.label ?? "";
  $("endpoint").value = settings?.endpoint ?? "";
  $("prompt-review").checked = settings?.prompt_review ?? false;
  $("key").value = "";
  const picker = $("provider-profile");
  picker.replaceChildren(...profiles.map(item => new Option(`${item.model_id} (${item.id})`, item.id)),
    new Option("新增模型档位", ""));
  if (profileId !== undefined) picker.value = profileId;
  showProviderProfile();
  clearModelCatalog();
  updateKeyState();
}

function showProviderProfile() {
  resetModelTest();
  const profile = state.settings.models.find(item => item.id === $("provider-profile").value);
  $("profile-id").value = profile?.id ?? "";
  $("profile-id").readOnly = Boolean(profile);
  $("model-id").value = profile?.model_id ?? "";
  $("json-mode").checked = profile?.json_mode ?? false;
  const inputLimit = $("model-input-limit");
  inputLimit.value = profile?.web_input_kib ?? "";
  const outputLimit = $("model-output-limit");
  outputLimit.value = profile?.web_output_tokens ?? "";
  inputLimit.placeholder = "默认 " + ((profile?.default_input_bytes ?? 31_488) / 1024)
    .toLocaleString("zh-CN", {maximumFractionDigits: 2});
}

function modelConnection() {
  const endpoint = $("endpoint").value.trim().replace(/\/+$/, "").replace(/\/chat\/completions$/, "").replace(/\/+$/, "");
  return {provider: $("provider").value || newProviderId, endpoint, key: $("key").value.trim()};
}

function updateKeyState() {
  const {provider, endpoint, key} = modelConnection();
  const saved = state.settings?.providers[provider];
  const message = key ? "已填写 Key，保存后可供存档使用"
    : saved?.has_key && saved.endpoint === endpoint ? "当前地址已保存 Key" : "当前地址需要填写 Key";
  $("key-state").textContent = message;
}

function clearModelCatalog() {
  $("model-catalog-field").hidden = true;
  $("model-catalog").replaceChildren();
}

function selectCatalogModel() {
  const model = $("model-catalog").value;
  if (!model) return;
  const {provider, endpoint} = modelConnection();
  const saved = state.settings.providers[provider];
  const profiles = state.settings.models;
  const existing = saved?.endpoint === endpoint
    ? profiles.find(item => item.provider === provider && item.model_id === model) : null;
  $("provider-profile").value = existing?.id ?? "";
  showProviderProfile();
  if (existing) return;
  const used = new Set(["mock", ...profiles.map(item => item.id)]);
  const slug = model.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").slice(0, 50);
  const base = /^[a-z]/.test(slug) ? slug : "model-" + slug;
  let id = base;
  for (let suffix = 2; used.has(id); suffix++) id = `${base}-${suffix}`;
  $("model-id").value = model;
  $("profile-id").value = id;
}

function usage(summary) {
  const stats = [summary.day_utc + " UTC", "Mock " + summary.mock_calls + " 次", "真实 " + summary.api_calls + " 次",
    "输入 " + summary.input + " / 输出 " + summary.output + " Token"];
  if (summary.unknown) stats.push(summary.unknown + " 次真实请求未报告用量");
  $("usage").textContent = stats.join(" · ");
}

function renderSettings(settings, fillProvider = false, checkProfile = $("check-profile").value) {
  state.settings = settings;
  usage(settings.usage);
  const firstReady = !checkProfile && fillProvider
    ? settings.models.find(item => item.id === settings.default_profile)
      ?? settings.models.find(item => settings.providers[item.provider]?.has_key) : null;
  modelOptions($("check-profile"), checkProfile || firstReady?.id || "mock", true);
  renderDefaultModel(settings.default_profile);
  $("proxy-url").value = settings.proxy_url ?? "";
  if (fillProvider) {
    const selected = settings.models.find(item => item.id === checkProfile) ?? firstReady;
    renderProviders(selected?.provider ?? ($("provider").options.length ? $("provider").value : undefined));
    showProvider(selected?.id);
  }
  renderRoutes();
}

function renderDefaultModel(profile) {
  const model = state.settings?.models.find(item => item.id === profile);
  $("default-model-profile").textContent = model ? `新存档默认模型 · ${model.model_id}（${model.id}）`
    : "新存档默认模型 · Mock。测试通过的已保存档位会成为默认模型。";
  updateDefaultModelButton();
}

function updateDefaultModelButton() {
  const selected = $("check-profile").value;
  $("set-default-model").disabled = state.busy || selected === state.settings?.default_profile
    || !state.settings?.verified_profiles?.includes(selected);
}

$("check-profile").addEventListener("change", updateDefaultModelButton);
click("set-default-model", async () => {
  const selected = $("check-profile").value;
  renderSettings(await api("default-model", {profile: selected}), false, selected);
  notice("新档默认档位已保存。");
});

$("proxy-form").addEventListener("submit", async event => {
  event.preventDefault();
  const proxy = $("proxy-url").value.trim();
  renderSettings(await api("proxy", {proxy_url: proxy}), false);
  notice(proxy ? "代理已保存，之后的 API 调用都会经过这个本地端口。" : "已清空代理，恢复直连。");
});

let traceStamp = "";
let serverLogStamp = "";
let serverLogLoading = false;
const serverLogActions = {start: "服务启动", stop: "服务停止", character: "角色模型", world: "世界模型",
  support: "同场角色模型", check: "连接测试", rp: "玩家回合", advance: "手动推进", scene: "场景收尾", auto: "自主推进",
  character_validation: "角色校验", world_validation: "世界校验", queued_rp: "队列处理", ambient: "催促描写",
  context_limit: "上下文超限", background_call: "后台调用", prompt_review: "提示词审查"};
const serverLogResults = {ok: "完成", error: "失败", running: "调用中", committed: "已入档", rejected: "已拒绝", skipped: "已跳过",
  flagged: "命中注入特征"};
const serverLogValidation = {
  character_voice: "世界代写了角色的言行，这段描写没有入档",
  extra_fields: "模型多带了字段，已自动忽略",
  ambient_kind: "氛围回合的动作类型不适用，已忽略",
  ambient: "不符合氛围回合的要求",
  weather: "天气描写不适用，已忽略",
  inner_voice: "心声超长或涉及他人私密，未入档",
  agenda: "打算超长或涉及他人私密，未入档",
  npc_suggestion: "新人物建议未通过校验",
  proposal: "提议未通过校验",
  character_preview: "角色提议预演未通过",
  no_character_on_scene: "这一轮没有角色在场，所以没有角色回应",
  characters_asleep: "在场的角色都在休息，所以没有角色回应",
  real_disabled: "后台未开启真实调用，本轮用 Mock",
  mock_selected: "后台档位选了 Mock",
};
const serverLogFieldValues = {direction: {out: "发往网关", in: "模型返回"},
  pattern: {instruction_override: "覆盖指令", role_hijack: "冒充系统角色", prompt_extraction: "套取提示词",
    credential_material: "夹带凭据", command_execution: "要求执行命令", credential_request: "索取凭据",
    unsolicited_link: "陌生链接"}};
const serverLogFields = {world: "存档", job: "回合 ID", role: "调用阶段", profile: "档位", provider: "供应商", model_id: "模型",
  http_status: "HTTP", seconds: "耗时（秒）", prompt_bytes: "请求上下文（字节）", structured: "程序要求 JSON",
  input_budget_bytes: "本地输入上限（字节）",
  json_mode: "发送了 JSON 模式参数", output_limit: "输出上限", finish: "结束原因", reply_chars: "正文长度（字符）",
  json: "JSON", normalized: "整理过格式", fields: "识别字段", extra_fields: "其他字段数",
  line: "错误行", column: "错误列", problem: "解析提示", validation: "校验", exception: "错误类型",
  input: "输入 Token", output: "输出 Token", cache: "缓存 Token", reasoning: "推理 Token",
  automated: "自动执行", version: "存档版本", event_count: "提交事件数", pid: "进程", port: "端口",
  direction: "审查方向", pattern: "注入特征", message_index: "消息序号", author_role: "消息角色"};

async function loadServerLog() {
  if (serverLogLoading) return;
  const list = $("server-log-entries");
  serverLogLoading = true;
  try {
    const {entries} = await api("server-log");
    const stamp = JSON.stringify([displayTimezone, entries]);
    if (stamp === serverLogStamp) return;
    serverLogStamp = stamp;
    const opened = new Set([...list.querySelectorAll("details[open]")].map(row => row.dataset.logKey));
    const scroll = list.scrollTop;
    list.replaceChildren(...entries.map(entry => {
      const row = element("li");
      const details = element("details");
      details.dataset.logKey = [entry.stamp, entry.category, entry.action, entry.fields.job].join("|");
      details.open = opened.has(details.dataset.logKey);
      const action = serverLogActions[entry.action] ?? entry.action;
      const result = entry.category === "model" && entry.result === "ok" ? "已返回" : serverLogResults[entry.result];
      const reason = serverLogValidation[entry.fields.validation]
        ?? (entry.result === "error" && entry.fields.exception ? entry.fields.exception : null);
      const title = [turnTimeFormat.format(new Date(entry.stamp)), action, entry.fields.profile, result,
                     reason ? `（${reason}）` : null].filter(Boolean);
      details.append(element("summary", title.join(" · "), entry.result === "error" ? "pending-error" : ""));
      const fields = element("dl");
      for (const [key, name] of Object.entries(serverLogFields)) {
        const value = entry.fields[key];
        if (value == null) continue;
        const display = typeof value === "boolean" ? (value ? "是" : "否")
          : Array.isArray(value) ? (value.join("、") || "—")
          : String(serverLogFieldValues[key]?.[value] ?? value);
        fields.append(element("dt", name), element("dd", display));
      }
      details.append(fields);
      row.append(details);
      return row;
    }));
    if (!entries.length) list.append(element("li", "暂无服务器记录。", "muted"));
    list.scrollTop = scroll;
  } catch {
    if (!list.children.length) list.append(element("li", "暂时无法读取服务器日志。", "muted"));
  } finally {
    serverLogLoading = false;
  }
}

$("server-log-inspect").addEventListener("toggle", () => {
  if ($("server-log-inspect").open) loadServerLog();
});
$("refresh-server-log").addEventListener("click", loadServerLog);
window.setInterval(() => {
  if (state.owner && !$("play").hidden && $("server-log").open && $("server-log-inspect").open && !document.hidden
      && $("collection").getClientRects().length) loadServerLog();
}, 4000);

async function copyServerLog() {
  const feedback = $("server-log-feedback");
  feedback.textContent = "";
  feedback.hidden = false;
  let report;
  try {
    report = await api("server-log");
  } catch (error) {
    feedback.textContent = error.message;
    return;
  }
  try {
    await navigator.clipboard.writeText(JSON.stringify(report, null, 2));
    feedback.textContent = "诊断日志已复制。";
  } catch {
    feedback.textContent = "浏览器无法复制。可以点「下载 JSON」。";
  }
}

click("copy-server-log", copyServerLog);

async function loadTrace() {
  const save = state.save;
  if (!save) return;
  const params = new URLSearchParams({world: save.world});
  const {turns} = await api("trace?" + params);
  if (state.save?.world === save.world) renderTrace(save, turns);
}

function renderTrace(save, turns) {
  const stamp = JSON.stringify([save.world, turns]);
  const list = $("story-debug-list");
  if (stamp === traceStamp && list.hasChildNodes()) return;
  traceStamp = stamp;
  const opened = new Set([...list.querySelectorAll("details[open]")].map(row => row.dataset.traceKey));
  function detail(key, title) {
    const section = element("details", "", "trace-call");
    section.dataset.traceKey = key;
    section.open = opened.has(key);
    section.append(element("summary", title));
    return section;
  }
  const kinds = {rp: "玩家 RP", auto: "自主推进", manual: "手动回合", ooc: "旁白 OOC"};
  const rows = turns.map(turn => {
    const row = element("li", "", "trace-turn");
    const heading = element("div", "", "trace-meta");
    let stateLabel = "未入档";
    if (turn.kind === "ooc") stateLabel = "只读问答";
    else if (turn.committed) stateLabel = turn.error ? "仅原话入档" : "已入档";
    else if (turn.waiting) stateLabel = "等待调用";
    else if (!turn.calls.length && turn.error?.includes("本轮上下文超过")) stateLabel = "本地拦截";
    else if (!turn.error && turn.calls.some(call => !call.outcome)) stateLabel = "调用中";
    const kind = turn.kind === "auto" && turn.job.startsWith("scene-") ? "场景收尾" : kinds[turn.kind];
    heading.append(element("strong", kind), element("span", stateLabel));
    row.append(heading);
    const stamp = turn.stamp ?? turn.calls.at(-1)?.stamp;
    if (stamp) row.append(element("time", formatTime(stamp), "muted"));
    if (turn.error) {
      row.append(element("p", turn.error, "pending-error trace-phrase"));
      if (turn.hint) row.append(element("p", turn.hint, "muted trace-phrase"));
    }
    if (turn.text) {
      const input = detail(turn.job + ":input", "玩家原文");
      input.append(element("p", visibleReferences(turn.text), "trace-phrase"));
      row.append(input);
    }
    for (const call of turn.calls) {
      const diagnostic = JSON.parse(call.diagnostic || "{}");
      const route = providerName(call.provider) ?? "旧记录";
      const actualModel = call.model_id ?? call.profile;
      const responseIssue = {401: "接入认证失败", 403: "接入权限不足", 429: "供应商限流", 504: "网关响应超时"};
      const failure = diagnostic.failure === "timeout" ? "供应商响应超时"
        : diagnostic.finish === "length" ? "回复被截断"
        : responseIssue[call.http_status] ?? (call.http_status === 200 ? "回复无法读取"
          : call.http_status ? "HTTP " + call.http_status : "连接失败");
      const outcome = call.outcome === "ok" ? "已返回" : call.outcome === "error" ? failure : "调用中";
      const card = detail(`${turn.job}:${call.role}`, [roleNames[call.role], actualModel, outcome].join(" · "));
      const backgroundReason = {real_disabled: "当时未开启后台付费调用", mock_selected: "该后台档位选用了 Mock"};
      const details = [formatTime(call.stamp), route, "档位 " + call.profile, call.http_status && "HTTP " + call.http_status,
        backgroundReason[diagnostic.background_route],
        diagnostic.prompt_bytes != null && `上下文 ${diagnostic.prompt_bytes.toLocaleString()} 字节`,
        diagnostic.output_limit != null && `输出上限 ${diagnostic.output_limit} Token`,
        call.input !== null && call.output !== null && `${call.input} 入 / ${call.output} 出 Token`,
        call.profile !== "mock" && call.cache != null && `输入缓存命中 ${call.cache} Token`,
        call.seconds !== null && `${call.seconds.toFixed(2)} 秒`].filter(Boolean);
      card.append(element("p", details.join(" · "), "muted"));
      if (call.reply) card.append(element("p", call.reply, "trace-phrase"));
      row.append(card);
    }
    return row;
  });
  if (!rows.length) rows.push(element("li", "这个存档还没有调用记录。", "muted"));
  const scroll = $("story-debug-scroll");
  const position = list.dataset.world === save.world ? scroll.scrollTop : 0;
  list.dataset.world = save.world;
  list.replaceChildren(...rows);
  scroll.scrollTop = position;
}

let draftKind = "";
let draftInitial = null;

function draftFields() {
  return {text: $("draft-text").value, public_profile: Object.fromEntries(Object.keys(publicFields)
    .map(name => [name, $("draft-public-" + name).value.trim()]))};
}

async function loadDraft(kind = $("draft-kind").value) {
  const data = await api("draft?kind=" + kind);
  draftKind = kind;
  $("draft-text").value = data.text;
  $("draft-public-profile").hidden = kind !== "character";
  for (const name of Object.keys(publicFields)) $("draft-public-" + name).value = data.public_profile?.[name] ?? "";
  draftInitial = draftFields();
  draftSave.reset();
}

function autoSave(formId, statusId, snapshot, persist) {
  const form = $(formId);
  const status = $(statusId);
  let timer;
  let running;
  let composing = false;
  let failed = false;
  let revision = 0;

  function feedback(text, error = false) {
    status.hidden = !text;
    status.textContent = text;
    status.classList.toggle("pending-error", error);
    failed = error;
  }

  async function save() {
    let saved = false;
    try {
      let draft;
      while (!composing && (draft = snapshot())) {
        const submitted = revision;
        feedback("正在保存…");
        try {
          await persist(draft);
        } catch (error) {
          if (submitted !== revision) continue;
          throw error;
        }
        saved = true;
      }
      if (saved) feedback("已自动保存");
      else if (!composing && failed) feedback("");
      return !composing;
    } catch (error) {
      feedback(error.message + " · 修改仍在此页", true);
      return false;
    }
  }

  function flush() {
    window.clearTimeout(timer);
    if (!running) running = save().finally(() => { running = null; });
    return running;
  }

  function schedule(delay = 650, changed = true) {
    if (changed) revision++;
    window.clearTimeout(timer);
    if (!composing) timer = window.setTimeout(flush, delay);
  }

  form.addEventListener("compositionstart", () => { composing = true; });
  form.addEventListener("compositionend", () => { composing = false; schedule(); });
  form.addEventListener("input", event => { if (!event.isComposing) schedule(); });
  form.addEventListener("change", () => schedule(0));
  form.addEventListener("focusout", () => schedule(0, false));
  return {flush, schedule, reset: () => { window.clearTimeout(timer); feedback(""); }};
}

const draftSave = autoSave("draft-form", "draft-save-status", () => {
  if (!draftInitial) return null;
  const fields = draftFields();
  const profileChanged = draftKind === "character"
    && JSON.stringify(fields.public_profile) !== JSON.stringify(draftInitial.public_profile);
  return fields.text !== draftInitial.text || profileChanged ? {kind: draftKind, fields, profileChanged} : null;
}, async ({kind, fields, profileChanged}) => {
  const body = {kind, text: fields.text, ...(profileChanged && {public_profile: fields.public_profile})};
  const saved = await api("draft", body, {preserveDraft: true});
  const editor = $("draft-text");
  const current = draftFields();
  draftInitial = {...fields, text: saved.text};
  if (current.text === fields.text) editor.value = saved.text;
  if (!profileChanged && kind === "character" && fields.text === current.text) {
    const latest = await api("draft?kind=character", undefined, {preserveDraft: true});
    for (const name of Object.keys(publicFields)) {
      const input = $("draft-public-" + name);
      const value = latest.public_profile?.[name] ?? "";
      if (input.value.trim() === fields.public_profile[name]) input.value = value;
      draftInitial.public_profile[name] = value;
    }
  }
});

let library = null;
let cardKind = "self";
let cardId = null;
let cardInitial = null;
let cardTab = "detail";
let moduleId = null;
let moduleInitial = null;
let moduleCast = [];
let moduleItems = [];
let modulePlaces = [];
let moduleDeletedItems = new Set();

const currentModule = () => library?.modules.find(module => module.id === moduleId);
const cardRecords = () => cardKind === "self" ? library.personas : library.characters;
const currentCard = () => cardRecords().find(card => card.id === cardId);
const cardFieldNames = () => cardKind === "self" ? personaFields : extendedCardFields;

function cardReference(card, kind) {
  return kind === "self" ? "persona-" + card.id : card.id;
}

function moduleReferenceIds(module) {
  return new Set([module.player_card_id, ...module.cast.map(slot => slot.card_id)].filter(Boolean));
}

function moduleCardOptions() {
  const records = new Map([
    ...library.personas.map(card => [cardReference(card, "self"), card]),
    ...library.characters.map(card => [card.id, card]),
  ]);
  return library.card_options.map(option => {
    const card = records.get(option.id);
    return card ? {...option, name: card.name, nickname: card.nickname} : option;
  });
}

function moduleCardChoice(card) {
  const label = card.kind === "self" ? "玩家自设" : "模组角色";
  return new Option(cardLabel(card) + " · " + (card.builtin ? "范例卡" : label), card.id);
}

async function loadLibrary() {
  library = await api("library");
  state.personas = [...library.personas];
}

async function ensureLibrary() {
  if (library) return;
  await loadLibrary();
  editCard(library.personas[0]?.id ?? null);
  editModule(library.modules[0]?.id);
}

function authorListItem(label, detail, selected, choose) {
  const entry = element("li");
  const button = element("button", label);
  button.type = "button";
  button.setAttribute("aria-current", String(selected));
  if (detail) button.append(element("small", detail));
  button.addEventListener("click", choose);
  entry.append(button);
  return entry;
}

function renderCardPicker() {
  const npc = cardKind === "npc";
  const filter = $("card-module-filter");
  const selectedModule = library.modules.find(module => module.id === filter.value);
  filter.replaceChildren(new Option("全部角色卡", ""), ...library.modules.map(module => new Option(module.manifest.name, module.id)));
  filter.value = selectedModule?.id ?? "";
  filter.dataset.selected = filter.value;
  const linked = selectedModule ? moduleReferenceIds(selectedModule) : null;
  const cards = cardRecords().filter(card => !linked || linked.has(cardReference(card, cardKind)));
  for (const kind of ["self", "npc"]) {
    const active = cardKind === kind;
    $(kind + "-cards-tab").classList.toggle("active", active);
    $(kind + "-cards-tab").setAttribute("aria-pressed", String(active));
  }
  $("card-filter").hidden = false;
  $("card-module-cast").hidden = !linked;
  $("card-import").hidden = !npc;
  const list = cards.map(card => authorListItem(cardLabel(card), [card.builtin && "范例卡", card.identity].filter(Boolean).join(" · "),
    card.id === cardId, () => {
      if (card.id !== cardId) operation(null, async () => { if (await leaveCard()) editCard(card.id); });
    }));
  if (cardId === "") list.unshift(authorListItem("新卡片", "", true, () => $("card-form").elements.namedItem("name").focus()));
  $("card-list").replaceChildren(...list);
  $("card-empty").textContent = linked ? "这个模组没有引用这类人设卡。" : "这里还没有卡片。";
  $("card-empty").hidden = Boolean(list.length);
  return cards;
}

function editCard(id) {
  if (id !== cardId) $("card-asset-form").reset();
  cardId = id;
  const card = currentCard();
  const npc = cardKind === "npc";
  const builtin = Boolean(card?.builtin);
  const form = $("card-form");
  form.reset();
  for (const field of personaFields) form.elements.namedItem(field).value = card?.[field] ?? "";
  for (const field of addressFields) form.elements.namedItem(field).value = card?.[field] ?? "";
  form.elements.namedItem("player_relationship").value = card?.player_relationship ?? "";
  form.elements.namedItem("intimacy_response").value = card?.intimacy_response ?? "";
  for (const field of ["appearance", "personality", "background"]) form.elements.namedItem(field).maxLength = npc ? 16000 : 4000;
  form.elements.namedItem("speech_style").value = card?.template?.speech_style ?? "";
  $("card-communication").value = card?.template?.life_form?.communication?.join("\n") ?? "";
  renderCustomFields(card?.custom_fields ?? [], builtin);
  cardInitial = cardSnapshot();
  $("card-editor").hidden = !card && id !== "";
  $("card-editor-title").textContent = card ? cardLabel(card) : (npc ? "新建角色卡" : "新建自设卡");
  $("card-builtin").hidden = !builtin;
  for (const field of $("card-fields").querySelectorAll("input,textarea")) field.readOnly = builtin;
  $("card-communication-field").hidden = !npc;
  $("card-speech-field").hidden = !npc;
  $("card-player-relationship-field").hidden = !npc;
  $("card-intimacy-response-field").hidden = !npc;
  $("card-player-address-field").hidden = !npc;
  $("card-player-calls-field").hidden = !npc;
  $("card-create").hidden = id !== "";
  $("card-copy").hidden = !card;
  $("card-export").hidden = !npc || !card;
  $("card-export").textContent = card?.private_exchange ? "导出 V3（含私人资料）" : "导出 V3";
  $("card-delete").hidden = !card || builtin;
  const usedBy = card ? library.modules.filter(module => moduleReferenceIds(module).has(cardReference(card, cardKind))) : [];
  $("card-references").hidden = !usedBy.length;
  $("card-references").textContent = usedBy.length ? "模组引用 · " + usedBy.map(module => module.manifest.name).join("、") : "";
  showCardTab(id === "" ? "detail" : cardTab);
  renderCardAssets(card);
  cardSave.reset();
  renderCardPicker();
}

const cardAssetRoles = {reference: "参考图", portrait: "立绘", other: "其他素材"};
const cardAssetLimit = 12;
const cardAssetSize = 8 * 1024 * 1024;

function showCardTab(tab) {
  hideHint();
  cardTab = tab;
  const assets = tab === "assets";
  $("card-form").hidden = assets;
  $("card-assets-panel").hidden = !assets;
  for (const mode of ["detail", "assets"]) {
    const button = $("card-" + mode + "-tab");
    button.classList.toggle("active", mode === tab);
    button.setAttribute("aria-pressed", String(mode === tab));
  }
}

function cardAssetUrl(card, asset) {
  return "/api/card-asset?" + new URLSearchParams({kind: cardKind, card: card.id, asset: asset.id});
}

function previewCardAsset(card, asset) {
  $("card-asset-preview-title").textContent = asset.filename;
  $("card-asset-preview-meta").textContent = cardAssetRoles[asset.role] + " · " + asset.width + " × " + asset.height;
  const image = $("card-asset-preview-image");
  image.alt = asset.filename;
  image.src = cardAssetUrl(card, asset);
  $("card-asset-preview").showModal();
}

function cardAssetItem(card, asset) {
  const item = element("li", "", "card-asset");
  const preview = element("button", "", "card-asset-thumb");
  preview.type = "button";
  const image = element("img");
  image.alt = "";
  image.loading = "lazy";
  image.src = cardAssetUrl(card, asset);
  preview.append(image, element("span", asset.filename));
  preview.setAttribute("aria-label", "预览 " + asset.filename);
  preview.addEventListener("click", () => previewCardAsset(card, asset));
  const remove = element("button", "删除", "quiet author-remove");
  remove.type = "button";
  remove.setAttribute("aria-label", "删除 " + asset.filename);
  remove.addEventListener("click", () => operation(remove, async () => {
    if (!window.confirm("删除图片「" + asset.filename + "」？")) return;
    const {assets} = await api("card-asset-delete", {kind: cardKind, card: card.id, asset: asset.id});
    card.assets = assets;
    renderCardAssets(card);
    $("card-assets-tab").focus({preventScroll: true});
  }));
  item.append(preview, remove);
  return item;
}

function renderCardAssets(card) {
  const assets = card?.assets ?? [];
  const status = $("card-assets-status");
  const full = assets.length >= cardAssetLimit;
  status.textContent = !card ? "先在「资料」页保存卡片，即可上传图片。"
    : full ? "已满 12 张。删除图片后可继续上传。"
    : assets.length ? "" : "还没有图片素材。";
  status.hidden = !status.textContent;
  $("card-asset-form").hidden = !card || full;
  const groups = Object.entries(cardAssetRoles).flatMap(([role, label]) => {
    const matches = assets.filter(asset => asset.role === role);
    if (!matches.length) return [];
    const section = element("section", "", "card-asset-group");
    const list = element("ul", "", "card-asset-grid");
    list.append(...matches.map(asset => cardAssetItem(card, asset)));
    section.append(element("h4", label), list);
    return [section];
  });
  $("card-asset-list").replaceChildren(...groups);
}

const customFieldLimit = 12;

function readCustomFields() {
  return Array.from($("card-custom-list").children, row => ({
    label: row.querySelector("input").value.trim(),
    value: row.querySelector("textarea").value.trim(),
  }));
}

function incompleteCustomFields(fields = []) {
  return fields.some(field => !field.label || !field.value);
}

function updateCustomFields() {
  $("card-custom-status").hidden = !incompleteCustomFields(readCustomFields());
  $("card-custom-add").disabled = $("card-custom-list").children.length >= customFieldLimit;
}

function customFieldRow(field, readOnly) {
  const row = element("div", "", "card-custom-row");
  const name = element("label", "字段名");
  const input = element("input");
  input.type = "text";
  input.placeholder = "例如，对布偶猫的态度";
  input.maxLength = 40;
  input.value = field.label;
  input.readOnly = readOnly;
  name.append(input);
  const content = element("label", "内容");
  const textarea = element("textarea");
  textarea.rows = 2;
  textarea.maxLength = 600;
  textarea.value = field.value;
  textarea.readOnly = readOnly;
  content.append(textarea);
  const remove = element("button", "移除", "quiet author-remove");
  remove.type = "button";
  remove.hidden = readOnly;
  remove.addEventListener("click", () => {
    row.remove();
    updateCustomFields();
    cardSave.schedule(0);
    $("card-custom-add").focus();
  });
  row.append(name, content, remove);
  return row;
}

function renderCustomFields(fields, readOnly) {
  $("card-custom-list").replaceChildren(...fields.map(field => customFieldRow(field, readOnly)));
  $("card-custom-add").hidden = readOnly;
  updateCustomFields();
}

function checkCustomFields() {
  if (!incompleteCustomFields(readCustomFields())) return true;
  $("card-custom-fields").open = true;
  $("card-custom-list").querySelector(".card-custom-row input:placeholder-shown")?.focus();
  return false;
}

function cardSnapshot() {
  return {...readCardFields($("card-form"), cardFieldNames()), custom_fields: readCustomFields()};
}

function cardEdits() {
  if (cardId === null) return {};
  return Object.fromEntries(Object.entries(cardSnapshot())
    .filter(([field, value]) => field === "custom_fields"
      ? JSON.stringify(value) !== JSON.stringify(cardInitial[field]) : value !== cardInitial[field]));
}

function cardPayload(fields) {
  const payload = {...fields};
  if (Object.hasOwn(payload, "communication")) {
    const lines = payload.communication.split(/\r?\n/).map(value => value.trim()).filter(Boolean);
    payload.communication = lines.length ? lines : null;
  }
  return payload;
}

const cardSave = autoSave("card-form", "card-save-status", () => {
  if (!cardId || currentCard()?.builtin) return null;
  const fields = cardEdits();
  if (incompleteCustomFields(fields.custom_fields)) delete fields.custom_fields;
  return Object.keys(fields).length ? fields : null;
}, async fields => {
  const form = $("card-form");
  if (!form.elements.namedItem("name").value.trim()) throw new Error("请填写名字");
  const card = currentCard();
  const kind = cardKind;
  const saved = await api(kind === "self" ? "personas" : "character-cards",
    {id: card.id, ...cardPayload(fields)}, {preserveDraft: true});
  if (currentCard() !== card) return;
  Object.assign(card, {...saved, assets: card.assets ?? saved.assets});
  if (kind === "self") state.personas = [...library.personas];
  Object.assign(cardInitial, fields);
  $("card-editor-title").textContent = cardLabel(card);
  renderCardPicker();
  renderModuleCast();
});

async function leaveCard() {
  const saved = await cardSave.flush();
  if (saved && !Object.keys(cardEdits()).length) return true;
  return window.confirm("放弃这张卡片尚未保存的修改？");
}

async function showCardGroup(kind, module = "", id = "") {
  if (!await leaveCard()) return;
  cardKind = kind;
  $("card-module-filter").value = module;
  const cards = renderCardPicker();
  editCard(cards.find(card => card.id === id)?.id ?? cards[0]?.id ?? null);
  show("cards");
}


const guideSteps = ["idea", "detail", "preview"];
const guideLabels = {name: "名字", nickname: "昵称", gender: "性别", identity: "身份", species: "种族",
  appearance: "外貌", personality: "性格", background: "背景", player_relationship: "与玩家的初始关系",
  intimacy_response: "亲密行为反应",
  player_address: "角色称呼玩家", player_calls_character: "玩家称呼角色", speech_style: "说话方式", communication: "沟通方式"};
const guideDetails = ["name", "identity", "temperament", "motivation", "relationships", "tone"];
let guideStep = 0;
let guideStarted = false;
let guidePreview = null;
let guideGenerating = false;

function guideInputs() {
  return {
    kind: $("card-guide-kind").value,
    module: $("card-guide-module").value,
    idea: $("card-guide-idea").value.trim(),
    details: Object.fromEntries(guideDetails.map(field => [field, $("card-guide-" + field).value.trim()])),
  };
}

function guideStatus(text = "", error = false) {
  const status = $("card-guide-status");
  status.hidden = !text;
  status.textContent = text;
  status.classList.toggle("pending-error", error);
}

function showGuideStep(index) {
  guideStep = index;
  for (const [i, step] of guideSteps.entries()) $("card-guide-" + step + "-step").hidden = i !== index;
  for (const [i, step] of Array.from($("card-guide").querySelectorAll(".card-guide-steps li")).entries()) {
    if (i === index) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  }
  $("card-guide-back").hidden = index === 0;
  $("card-guide-next").textContent = ["下一步", "手动整理", "带入新卡"][index];
  guideStatus();
  $("card-guide").scrollTop = 0;
  const pane = $("card-guide-" + guideSteps[index] + "-step");
  pane.tabIndex = -1;
  pane.focus({preventScroll: true});
}

function readGuidePreview() {
  return readCardFields($("card-guide-form"), Object.keys(guidePreview.fields));
}

function canReplaceGuidePreview() {
  return !guidePreview || JSON.stringify(readGuidePreview()) === JSON.stringify(guidePreview.fields)
    || window.confirm("要用新草稿替换你已经修改过的预览吗？");
}

function showGuidePreview(input, draft) {
  const keys = (input.kind === "self" ? personaFields : extendedCardFields).filter(key => key !== "notes");
  const form = $("card-form");
  const fields = {};
  const items = keys.map(key => {
    const original = form.elements.namedItem(key);
    const multiline = original.tagName === "TEXTAREA";
    const field = element(multiline ? "textarea" : "input");
    field.name = key;
    if (multiline) field.rows = 2;
    else field.type = "text";
    const long = ["appearance", "personality", "background"].includes(key);
    const limit = long ? (input.kind === "self" ? 4000 : 16000) : original.maxLength;
    if (limit > 0) field.maxLength = limit;
    const value = draft[key];
    field.value = key === "communication" && Array.isArray(value) ? value.join("\n") : typeof value === "string" ? value : "";
    fields[key] = field.value.trim();
    const label = element("label", guideLabels[key], multiline || key === "identity" ? "wide" : "");
    label.append(field);
    return label;
  });
  guidePreview = {key: JSON.stringify(input), kind: input.kind, fields};
  $("card-guide-preview-fields").replaceChildren(...items);
  showGuideStep(2);
}

function manualGuideDraft({kind, idea, details}) {
  const {name, identity, temperament, motivation, relationships, tone} = details;
  const personality = [temperament, motivation && "动机与矛盾：" + motivation, kind === "self" && tone && "说话方式：" + tone];
  const background = [idea, kind === "self" && relationships && "与他人的关系：" + relationships];
  return {name, identity, personality: personality.filter(Boolean).join("\n\n"), background: background.filter(Boolean).join("\n\n"),
    ...(kind === "npc" && {player_relationship: relationships, speech_style: tone})};
}

click("card-guide-open", () => {
  const dialog = $("card-guide");
  const picker = $("card-guide-module");
  const selected = guideStarted ? picker.value : $("card-module-filter").value;
  picker.replaceChildren(new Option("不指定模组", ""), ...library.modules.map(module =>
    new Option(module.manifest.name + (module.builtin ? " · 范例模组" : ""), module.id)));
  if ([...picker.options].some(option => option.value === selected)) picker.value = selected;
  if (!guideStarted) {
    $("card-guide-kind").value = cardKind;
    guideStarted = true;
  }
  dialog.showModal();
  showGuideStep(guideStep);
});

bindHint($("card-guide-module-info"), () => [
  "参考模组提供给 AI 拟稿。创建卡片后，可在模组里选择使用哪张卡。",
  library?.modules.find(module => module.id === $("card-guide-module").value)?.manifest.description,
].filter(Boolean));

$("card-guide-ai").addEventListener("toggle", async event => {
  if (!event.currentTarget.open) return;
  try {
    const settings = await api("models", undefined, {preserveDraft: true});
    const picker = $("card-guide-profile");
    modelOptions(picker, picker.value, true, settings);
  } catch (error) {
    guideStatus(error.message, true);
  }
});

$("card-guide").addEventListener("cancel", event => {
  if (guideGenerating) event.preventDefault();
});
click("card-guide-close", () => $("card-guide").close());
click("card-guide-back", () => showGuideStep(Math.max(0, guideStep - 1)));

click("card-guide-generate", async () => {
  const input = guideInputs();
  if (!input.idea && !Object.values(input.details).some(Boolean)) {
    guideStatus("先写一点角色想法，再请 AI 拟稿。", true);
    return;
  }
  if (!canReplaceGuidePreview()) return;
  const profile = $("card-guide-profile").value;
  if (!consent([profile], "AI 拟稿可能调用真实模型并产生费用。")) return;
  const pane = $("card-guide-detail-step");
  const buttons = ["next", "back", "close"].map(id => $("card-guide-" + id));
  guideGenerating = true;
  pane.inert = true;
  for (const button of buttons) button.disabled = true;
  guideStatus("正在拟稿…");
  try {
    const body = {...input, profile, consent: true, job: crypto.randomUUID()};
    if (!body.module) delete body.module;
    const {fields} = await api("character-draft", body, {preserveDraft: true});
    showGuidePreview(input, fields);
  } catch (error) {
    guideStatus(error.message, true);
  } finally {
    pane.inert = false;
    guideGenerating = false;
    for (const button of buttons) button.disabled = false;
  }
});

submit("card-guide-form", async () => {
  if (guideStep === 0) {
    showGuideStep(1);
  } else if (guideStep === 1) {
    const input = guideInputs();
    if (guidePreview?.key === JSON.stringify(input)) showGuideStep(2);
    else if (canReplaceGuidePreview()) showGuidePreview(input, manualGuideDraft(input));
  } else {
    if (!await leaveCard()) return;
    const fields = readGuidePreview();
    if (cardKind !== guidePreview.kind) $("card-module-filter").value = "";
    cardKind = guidePreview.kind;
    editCard("");
    const form = $("card-form");
    for (const [name, value] of Object.entries(fields)) form.elements.namedItem(name).value = value;
    $("card-guide").close();
    $("card-guide-form").reset();
    $("card-guide-ai").open = false;
    $("card-guide-preview-fields").replaceChildren();
    guideStarted = false;
    guidePreview = null;
    guideStep = 0;
    form.elements.namedItem("name").focus();
  }
});


function renderModulePicker() {
  $("module-list").replaceChildren(...library.modules.map(module => authorListItem(module.manifest.name,
    module.builtin ? "范例模组" : "", module.id === moduleId, () => {
      if (module.id !== moduleId) operation(null, async () => { if (await leaveModule()) editModule(module.id); });
    })));
}

const moduleWorldFields = ["premise", "era", "culture", "technology_and_magic", "atmosphere"];
const moduleFields = ["name", "description", "opening", "text", "time", "player-card", "opening-location",
  ...moduleWorldFields, "tendencies", "visual_style"];
const moduleInput = field => $("module-" + field.replaceAll("_", "-"));

function readModuleFields() {
  return Object.fromEntries(moduleFields.map(field => [field, moduleInput(field).value]));
}

function moduleViewFields(module) {
  return {name: module.manifest.name, description: module.manifest.description ?? "", opening: module.opening ?? "",
    time: module.time_mode ?? "", text: module.text, "player-card": module.player_card_id ?? "",
    "opening-location": module.opening_location_id ?? "",
    ...Object.fromEntries(moduleWorldFields.map(field => [field, module.world?.[field] ?? ""])),
    tendencies: (module.tendencies ?? []).join("\n"), visual_style: module.visual_style ?? ""};
}

function editModule(id) {
  moduleId = id;
  const module = currentModule();
  $("module-editor").hidden = !module;
  renderModulePicker();
  if (!module) return;
  $("module-editor-title").textContent = module.manifest.name;
  renderModulePlayerCard(module.player_card_id ?? "");
  renderModuleLocation(module.opening_location_id ?? "");
  for (const [field, value] of Object.entries(moduleViewFields(module))) {
    const input = moduleInput(field);
    input.value = value;
    if (input.matches("input, textarea")) input.readOnly = module.builtin;
  }
  $("module-builtin").hidden = !module.builtin;
  $("module-time").disabled = module.builtin;
  $("module-player-card").disabled = module.builtin;
  $("module-opening-location").disabled = module.builtin;
  $("module-new-location").hidden = module.builtin;
  $("module-new-location-name").value = "";
  $("module-location-make-opening").checked = false;
  $("module-resident-name").value = "";
  $("module-delete").hidden = module.builtin;
  $("module-cast-browse").textContent = module.builtin ? "查看范例角色卡" : "查看阵容人设卡";
  moduleCast = module.cast.map(slot => ({...slot}));
  moduleItems = module.items.map(item => ({...item}));
  modulePlaces = copyModulePlaces(module);
  moduleDeletedItems = new Set();
  moduleInitial = readModuleFields();
  moduleSave.reset();
  renderModuleCast();
  renderModuleItems();
  renderModulePlaces();
  renderModuleResidents();
}

function moduleItemValues() {
  return moduleItems.map(item => ({...item, name: item.name.trim()}));
}

function itemSignature(items) {
  return JSON.stringify(items.map(({id, name, held, location_id, quantity}) => [id, name, held, location_id, quantity]));
}

function copyModulePlaces(module) {
  return module.location_entries.map(place => ({...place, links: place.links.map(link => ({...link}))}));
}

function moduleLocationUpdates(module) {
  const original = new Map(module.location_entries.map(place => [place.id, place]));
  return modulePlaces.flatMap(place => {
    const before = original.get(place.id);
    if (!before) return [];
    const change = {id: place.id};
    if (place.description.trim() !== before.description.trim()) change.description = place.description.trim();
    if (JSON.stringify(place.links) !== JSON.stringify(before.links)) change.links = place.links.map(link => ({...link}));
    return Object.keys(change).length > 1 ? [change] : [];
  });
}

function pendingModuleEdit() {
  const module = currentModule();
  if (!module || module.builtin) return null;
  const current = readModuleFields();
  const fields = Object.fromEntries(Object.entries(current).filter(([name, value]) => value !== moduleInitial[name]));
  const castChanged = moduleCast.length !== module.cast.length || moduleCast.some((slot, index) =>
    ["actor_id", "card_id", "location_id"].some(key => slot[key] !== module.cast[index]?.[key]));
  const items = moduleItemValues();
  const itemsChanged = itemSignature(items) !== itemSignature(module.items);
  const deletedItems = [...moduleDeletedItems];
  const locations = moduleLocationUpdates(module);
  return Object.keys(fields).length || castChanged || itemsChanged || deletedItems.length || locations.length
    ? {current, fields, castChanged, items, itemsChanged, deletedItems, locations} : null;
}

const moduleSave = autoSave("module-form", "module-save-status", pendingModuleEdit, async ({current, fields, castChanged, items, itemsChanged, deletedItems, locations}) => {
  const module = currentModule();
  if (!current.name.trim() || !current.opening.trim()) throw new Error("请填写模组名称和开场正文");
  if (moduleCast.some(slot => !slot.card_id)) throw new Error("请选择新增角色卡，或移除空行");
  if (items.some(item => !item.name)) throw new Error("请填写新增物品名称，或移出空行");
  if (items.some(({held, location_id, quantity}) => !Number.isInteger(held) || held < 0 || held > 999
      || (location_id && (!Number.isInteger(quantity) || quantity < 1 || quantity > 999)))) {
    throw new Error("背包数量可填 0–999。选择摆放地点时，摆放数量需要 1–999");
  }
  const slots = [...moduleCast];
  const placesAtSubmit = JSON.stringify(modulePlaces);
  const payload = {id: module.id, ...fields};
  if (Object.hasOwn(fields, "tendencies")) {
    payload.tendencies = fields.tendencies.split("\n").map(line => line.trim()).filter(Boolean);
  }
  if (Object.hasOwn(payload, "time")) {
    payload.time_mode = payload.time || null;
    delete payload.time;
  }
  if (Object.hasOwn(payload, "player-card")) {
    payload.player_card_id = payload["player-card"] || null;
    delete payload["player-card"];
  }
  if (Object.hasOwn(payload, "opening-location")) {
    payload.opening_location_id = payload["opening-location"] || null;
    delete payload["opening-location"];
  }
  if (castChanged) payload.cast = slots.map(slot => ({...slot}));
  if (itemsChanged) payload.initial_items = items;
  if (deletedItems.length) payload.deleted_item_ids = deletedItems;
  if (locations.length) payload.location_updates = locations;
  const saved = await api("modules", payload, {preserveDraft: true});
  if (currentModule() !== module) return;
  const itemsEditedWhileSaving = itemSignature(moduleItemValues()) !== itemSignature(items);
  for (const id of deletedItems) moduleDeletedItems.delete(id);
  Object.assign(module, saved);
  if (castChanged) saved.cast.forEach((slot, index) => {
    const draft = slots[index];
    if (draft) {
      draft.actor_id = slot.actor_id;
      if (draft.location_id === payload.cast[index].location_id) draft.location_id = slot.location_id;
    }
  });
  const normalized = moduleViewFields(saved);
  for (const [field, value] of Object.entries(normalized)) {
    const input = moduleInput(field);
    if (field === "opening-location" && fields.text !== undefined) {
      renderModuleLocation(input.value === current[field] ? value : input.value);
      continue;
    }
    if (input.value !== current[field] || input.value === value) continue;
    if (document.activeElement === input && Object.hasOwn(fields, field)) normalized[field] = current[field];
    else input.value = value;
  }
  moduleInitial = normalized;
  $("module-editor-title").textContent = saved.manifest.name;
  const demo = state.demos.findIndex(entry => entry.mod_id === saved.id);
  if (demo !== -1) state.demos[demo] = {...state.demos[demo], ...saved.manifest, player_card_id: saved.player_card_id};
  renderModulePicker();
  renderCardPicker();
  if (fields.text !== undefined) {
    renderModuleCast();
    renderModuleResidents();
    if (JSON.stringify(modulePlaces) === placesAtSubmit) {
      modulePlaces = copyModulePlaces(saved);
      renderModulePlaces();
    }
  }
  if (!itemsEditedWhileSaving && (fields.text !== undefined
      || itemSignature(moduleItemValues()) !== itemSignature(saved.items))) {
    moduleItems = saved.items.map(item => ({...item}));
    renderModuleItems();
  }
});

async function leaveModule() {
  return await moduleSave.flush() || window.confirm("放弃这个模组尚未保存的修改？");
}

function updateCastChoices() {
  const player = $("module-player-card");
  const cast = new Set(moduleCast.map(slot => slot.card_id).filter(Boolean));
  for (const option of player.options) option.disabled = cast.has(option.value);
  for (const [index, input] of [...$("module-cast").querySelectorAll("select[data-card-picker]")].entries()) {
    const used = new Set(moduleCast.filter((_, other) => other !== index).map(slot => slot.card_id));
    if (player.value) used.add(player.value);
    for (const option of input.options) option.disabled = used.has(option.value) && Boolean(option.value);
  }
  $("module-cast-add").disabled = moduleCast.length >= Math.min(32, library.card_options.length - Number(Boolean(player.value)));
}

function renderModulePlayerCard(selected) {
  const picker = $("module-player-card");
  picker.replaceChildren(new Option("使用模组原有预设", ""), ...moduleCardOptions().map(moduleCardChoice));
  picker.value = selected;
}

function renderModuleLocation(selected) {
  const picker = $("module-opening-location");
  picker.replaceChildren(new Option("未指定", ""), ...currentModule().locations.map(site => new Option(site.name, site.id)));
  picker.value = selected;
}

async function applyModuleChange(changes) {
  const module = currentModule();
  Object.assign(module, await api("modules", {id: module.id, ...changes}, {preserveDraft: true}));
  editModule(module.id);
}

function deleteModuleEntry(button, describe, changes) {
  button.addEventListener("click", () => operation(button, lockAuthoring(async () => {
    if (!await moduleSave.flush()) return;
    const prompt = describe(currentModule());
    if (prompt && window.confirm(prompt)) await applyModuleChange(changes);
  })));
}

const moduleRouteKinds = {walk: "普通通路", portal: "传送", pocket: "箱中通道"};

function moduleRouteType(kind, disabled) {
  const picker = element("select");
  picker.append(...Object.entries(moduleRouteKinds).map(([value, label]) => new Option(label, value)));
  picker.value = kind;
  picker.disabled = disabled;
  picker.setAttribute("aria-label", "通行方式");
  return picker;
}

function renderModulePlaces() {
  const module = currentModule();
  const panel = $("module-places");
  const opened = new Set([...panel.querySelectorAll("details[open]")].map(row => row.dataset.place));
  const names = new Map(modulePlaces.map(place => [place.id, place.name]));
  const rows = [];
  for (const place of modulePlaces) {
    const row = element("details", "", "module-place");
    row.dataset.place = place.id;
    row.open = opened.has(place.id);
    row.append(element("summary", place.name + (place.public ? "" : " · 隐藏地点")));
    const body = element("div", "", "module-place-body");
    const description = element("textarea");
    description.value = place.description;
    description.rows = 3;
    description.maxLength = 2000;
    description.readOnly = module.builtin;
    description.addEventListener("input", () => { place.description = description.value; });
    const label = element("label", "地点描述");
    label.append(description);
    body.append(label, element("h3", "从这里出发的路线"));
    for (const [index, link] of place.links.entries()) {
      const route = element("div", "", "row module-route-row");
      const type = moduleRouteType(link.kind, module.builtin);
      type.addEventListener("change", () => { link.kind = type.value; });
      const remove = element("button", "移除此方向", "quiet author-remove");
      remove.type = "button";
      remove.hidden = module.builtin;
      remove.addEventListener("click", () => {
        place.links.splice(index, 1);
        renderModulePlaces();
        moduleSave.schedule(0);
      });
      route.append(element("span", names.get(link.to) ?? link.to), type, remove);
      body.append(route);
    }
    if (!module.builtin) {
      const choices = modulePlaces.filter(other => other !== place && !place.links.some(link => link.to === other.id));
      if (choices.length) {
        const target = element("select");
        target.setAttribute("aria-label", "路线目的地");
        target.append(...choices.map(other => new Option(other.name, other.id)));
        const type = moduleRouteType("walk", false);
        const both = element("input");
        both.type = "checkbox";
        both.checked = true;
        const direction = element("label", "", "toggle");
        direction.append(both, "双向");
        const add = element("button", "添加路线", "secondary");
        add.type = "button";
        add.addEventListener("click", () => {
          const destination = modulePlaces.find(other => other.id === target.value);
          place.links.push({to: destination.id, kind: type.value});
          if (both.checked && !destination.links.some(link => link.to === place.id)) {
            destination.links.push({to: place.id, kind: type.value});
          }
          renderModulePlaces();
          moduleSave.schedule(0);
        });
        const route = element("div", "", "row module-route-row");
        route.append(target, type, direction, add);
        body.append(route);
      }
      const remove = element("button", "删除地点", "quiet author-remove");
      remove.type = "button";
      deleteModuleEntry(remove, current => {
        const latest = current.location_entries.find(entry => entry.id === place.id);
        if (!latest) return "";
        const effects = latest.delete_effects.length ? "\n同时清理相关设置：" + latest.delete_effects.join("、") + "。" : "";
        return `删除地点「${latest.name}」？${effects}`;
      }, {deleted_location_id: place.id});
      body.append(remove);
    }
    row.append(body);
    rows.push(row);
  }
  panel.replaceChildren(...rows);
  $("module-places-empty").hidden = Boolean(rows.length);
}

function renderModuleResidents() {
  const module = currentModule();
  const places = new Map(module.location_entries.map(place => [place.id, place.name]));
  const rows = module.residents.map(resident => {
    const row = element("div", "", "module-stored-row");
    const place = places.get(resident.location_id);
    row.append(element("span", resident.name + (place ? " · " + place : "")));
    const remove = element("button", "删除居民", "quiet author-remove");
    remove.type = "button";
    remove.hidden = module.builtin;
    deleteModuleEntry(remove, () => `删除模组居民「${resident.name}」？`, {deleted_resident_id: resident.id});
    row.append(remove);
    return row;
  });
  $("module-residents").replaceChildren(...rows);
  $("module-new-resident").hidden = module.builtin;
  const picker = $("module-resident-place");
  const selected = picker.value;
  picker.replaceChildren(new Option("暂不指定", ""), ...module.locations.map(place => new Option(place.name, place.id)));
  picker.value = module.locations.some(place => place.id === selected) ? selected : "";
}

function renderModuleItems() {
  const module = currentModule();
  const rows = moduleItems.map((item, index) => {
    const row = element("div", "", "author-item-row");
    const name = element("input");
    name.maxLength = 120;
    name.value = item.name;
    name.readOnly = module.builtin;
    name.addEventListener("input", () => { item.name = name.value; });
    const place = element("select");
    place.disabled = module.builtin || !item.public;
    place.append(new Option("不摆放", ""), ...module.locations.map(site => new Option(site.name, site.id)));
    place.value = item.location_id ?? "";
    function number(field, minimum) {
      const input = element("input");
      input.type = "number";
      input.min = minimum;
      input.max = 999;
      input.value = item[field];
      input.readOnly = module.builtin;
      input.addEventListener("input", () => { item[field] = input.valueAsNumber; });
      return input;
    }
    const held = number("held", 0);
    const quantity = number("quantity", 1);
    held.disabled = !item.public;
    quantity.disabled = !item.public || !place.value;
    place.addEventListener("change", () => {
      item.location_id = place.value || null;
      quantity.disabled = !place.value;
      item.quantity = place.value ? item.quantity || 1 : 0;
      quantity.value = item.quantity;
    });
    const remove = element("button", "删除", "quiet author-remove");
    remove.type = "button";
    remove.hidden = module.builtin;
    remove.addEventListener("click", () => {
      const exists = currentModule().items.some(saved => saved.id === item.id);
      if ((exists || item.name.trim()) && !window.confirm(`删除物品「${item.name.trim() || "未命名物品"}」？`)) return;
      moduleDeletedItems.add(item.id);
      moduleItems.splice(index, 1);
      renderModuleItems();
      moduleSave.schedule(0);
    });
    for (const [caption, input] of [["物品名称", name], ["背包数量", held], ["摆放地点", place], ["摆放数量", quantity]]) {
      const label = element("label", caption);
      label.append(input);
      row.append(label);
    }
    row.append(remove);
    return row;
  });
  $("module-items").replaceChildren(...rows);
  $("module-items-empty").hidden = Boolean(rows.length);
  $("module-item-add").hidden = module.builtin;
}

function renderModuleCast() {
  const module = currentModule();
  if (!module) return;
  const cards = moduleCardOptions();
  renderModulePlayerCard($("module-player-card").value);
  const rows = moduleCast.map((slot, index) => {
    const row = element("div", "", "author-cast-row");
    const card = element("label", "角色卡");
    const picker = element("select");
    picker.dataset.cardPicker = "";
    picker.required = true;
    picker.disabled = module.builtin;
    picker.append(new Option("选择角色卡", ""), ...cards.map(moduleCardChoice));
    picker.value = slot.card_id;
    picker.addEventListener("change", () => {
      slot.card_id = picker.value;
      updateCastChoices();
    });
    card.append(picker);
    const location = element("label", "初始地点");
    const locationPicker = element("select");
    locationPicker.disabled = module.builtin;
    locationPicker.append(new Option("模组开场地点", ""),
      ...(module.locations ?? []).map(site => new Option(site.name, site.id)));
    locationPicker.value = slot.location_id ?? "";
    locationPicker.addEventListener("change", () => { slot.location_id = locationPicker.value || null; });
    location.append(locationPicker);
    const remove = element("button", "移除", "quiet author-remove");
    remove.type = "button";
    remove.hidden = module.builtin;
    remove.setAttribute("aria-label", "移除此角色引用");
    remove.addEventListener("click", () => {
      moduleCast.splice(index, 1);
      renderModuleCast();
      moduleSave.schedule(0);
    });
    row.append(card, location, remove);
    return row;
  });
  $("module-cast").replaceChildren(...rows);
  $("module-cast-empty").hidden = Boolean(rows.length);
  $("module-cast-add").hidden = module.builtin;
  updateCastChoices();
}

async function refreshCardAfterChange(id) {
  await loadLibrary();
  $("card-module-filter").value = "";
  editCard(id ?? cardRecords()[0]?.id ?? null);
  renderModuleCast();
}

async function refreshModuleAfterChange(id) {
  await loadLibrary();
  await refreshList();
  editModule(id ?? library.modules[0]?.id);
  renderCardPicker();
}

function lockAuthoring(action) {
  return async (...args) => {
    const forms = ["card-form", "module-form", "draft-form"].map($);
    for (const form of forms) form.inert = true;
    try {
      await action(...args);
    } finally {
      for (const form of forms) form.inert = false;
    }
  };
}

function downloadLibraryJSON(data, name) {
  const blob = new Blob([JSON.stringify(data, null, 2) + "\n"], {type: "application/json"});
  const link = element("a");
  const url = URL.createObjectURL(blob);
  link.href = url;
  link.download = name + ".json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function bindLibraryImport(kind, leave) {
  const input = $(kind + "-file");
  $(kind + "-import").addEventListener("click", () => {
    if (!state.busy) input.click();
  });
  input.addEventListener("change", () => {
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    operation(null, lockAuthoring(async () => {
      if (!await leave()) return;
      if (file.size > 2 * 1024 * 1024 - 16) throw new Error("文件超过 2 MiB。");
      let data;
      try {
        data = JSON.parse(await file.text());
      } catch (error) {
        if (error instanceof SyntaxError) throw new Error("无法读取 JSON，请检查文件格式。");
        throw error;
      }
      const result = await api(kind === "card" ? "character-import" : "module-import", {data});
      if (kind === "card") await refreshCardAfterChange(result.id);
      else await refreshModuleAfterChange(result.id);
      notice(kind === "card" ? "角色卡已导入。" : "模组和角色卡已导入。");
    }));
  });
}

click("cards-tab", async () => {
  await flushAuthoringPage();
  await ensureLibrary();
  show("cards");
});

click("modules-tab", async () => {
  await flushAuthoringPage();
  await ensureLibrary();
  show("modules");
});

for (const kind of ["self", "npc"]) {
  $(kind + "-cards-tab").addEventListener("click", () => {
    if (kind !== cardKind) operation(null, () => showCardGroup(kind, $("card-module-filter").value));
  });
}

$("card-module-filter").addEventListener("change", event => {
  const filter = event.currentTarget;
  const selected = filter.value;
  filter.value = filter.dataset.selected ?? "";
  operation(null, async () => {
    if (!await leaveCard()) return;
    filter.value = selected;
    const cards = renderCardPicker();
    editCard(cards.find(card => card.id === cardId)?.id ?? cards[0]?.id ?? null);
  });
});

click("card-new", async () => {
  if (!await leaveCard()) return;
  editCard("");
  $("card-form").elements.namedItem("name").focus();
});

$("card-custom-list").addEventListener("input", updateCustomFields);
$("card-custom-add").addEventListener("click", () => {
  if (state.busy || $("card-custom-add").disabled) return;
  const row = customFieldRow({label: "", value: ""}, false);
  $("card-custom-list").append(row);
  updateCustomFields();
  row.querySelector("input").focus();
});

for (const tab of ["detail", "assets"]) {
  $("card-" + tab + "-tab").addEventListener("click", () => showCardTab(tab));
}

$("card-asset-preview").addEventListener("close", () => $("card-asset-preview-image").removeAttribute("src"));

submit("card-asset-form", async () => {
  const card = currentCard();
  const kind = cardKind;
  const input = $("card-asset-file");
  const file = input.files[0];
  if (!card || !file) return;
  if (file.size > cardAssetSize) throw new Error("请选择 8 MiB 以内的图片。");
  const role = $("card-asset-role").value;
  const data = toBase64(await file.arrayBuffer());
  const {assets} = await api("card-asset-upload", {kind, card: card.id, role, filename: file.name, data});
  card.assets = assets;
  if (input.files[0] === file) input.value = "";
  renderCardAssets(card);
  notice("图片已上传。");
});

submit("card-form", lockAuthoring(async () => {
  if (cardId !== "") {
    await cardSave.flush();
    return;
  }
  const fields = cardEdits();
  if (!fields.name) throw new Error("请填写名字。");
  if (cardKind === "npc" && !["personality", "background", "appearance"].some(key => fields[key])) {
    throw new Error("请填写性格、背景或外貌。");
  }
  if (!checkCustomFields()) return;
  const card = await api(cardKind === "self" ? "personas" : "character-cards", cardPayload(fields), {preserveDraft: true});
  await refreshCardAfterChange(card.id);
  notice("卡片已创建。");
}));

click("card-copy", lockAuthoring(async () => {
  const old = currentCard();
  if (!old || !await cardSave.flush() || !checkCustomFields()) return;
  const duplicate = cardKind === "npc" ? await api("character-copy", {id: old.id})
    : await api("personas", {...Object.fromEntries(personaFields.map(field => [field, old[field] ?? ""])),
      name: old.name.slice(0, 57) + " 副本", custom_fields: old.custom_fields ?? []});
  await refreshCardAfterChange(duplicate.id);
  notice("卡片已复制。");
}));

click("card-delete", lockAuthoring(async () => {
  const old = currentCard();
  if (!old || !await leaveCard() || !window.confirm("删除「" + old.name + "」？")) return;
  await api(cardKind === "self" ? "persona-delete" : "character-delete", {id: old.id});
  await refreshCardAfterChange();
  notice("卡片已删除。");
}));

click("card-export", async () => {
  if (!await cardSave.flush() || !checkCustomFields()) return;
  downloadLibraryJSON(await api("character-export", {id: cardId}), cardId + "-v3");
});

bindLibraryImport("card", leaveCard);

$("module-item-add").addEventListener("click", () => {
  if (state.busy) return;
  moduleItems.push({id: "item-" + crypto.randomUUID(), name: "", held: 1, location_id: null, quantity: 0, public: true});
  renderModuleItems();
  $("module-items").lastElementChild.querySelector("input").focus();
});

click("module-add-location", lockAuthoring(async () => {
  if (!await moduleSave.flush()) return;
  const name = $("module-new-location-name").value.trim();
  if (!name) throw new Error("请填写地点名称。");
  const field = $("module-location-make-opening").checked ? "new_opening_location" : "new_location";
  await applyModuleChange({[field]: name});
  const added = modulePlaces.find(place => place.name === name);
  if (added) $("module-places").querySelector(`details[data-place="${CSS.escape(added.id)}"]`).open = true;
  notice("地点已保存。");
}));

$("module-new-location-name").addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  $("module-add-location").click();
});

click("module-add-resident", lockAuthoring(async () => {
  if (!await moduleSave.flush()) return;
  const name = $("module-resident-name").value.trim();
  if (!name) throw new Error("请填写居民名称。");
  await applyModuleChange({new_resident: {name, location_id: $("module-resident-place").value || null}});
  notice("居民已添加。");
}));

$("module-cast-add").addEventListener("click", () => {
  if (state.busy) return;
  moduleCast.push({card_id: "", location_id: null});
  renderModuleCast();
  $("module-cast").lastElementChild.querySelector("select").focus();
});

$("module-player-card").addEventListener("change", updateCastChoices);

click("module-cast-browse", async () => {
  if (!await moduleSave.flush()) return;
  const module = currentModule();
  const ref = module.cast[0]?.card_id ?? module.player_card_id;
  const card = moduleCardOptions().find(option => option.id === ref);
  const id = card?.kind === "self" ? card.id.slice("persona-".length) : card?.id;
  await showCardGroup(card?.kind ?? "npc", moduleId, id);
});

click("card-module-cast", async () => {
  if (!await cardSave.flush()) return;
  const id = $("card-module-filter").value;
  if (id !== moduleId) {
    if (!await leaveModule()) return;
    editModule(id);
  }
  show("modules");
  $("module-editor-title").focus();
});

$("module-form").addEventListener("submit", event => {
  event.preventDefault();
  moduleSave.flush();
});

click("module-copy", lockAuthoring(async () => {
  if (!await moduleSave.flush()) return;
  const module = await api("module-copy", {id: moduleId});
  await refreshModuleAfterChange(module.id);
  notice("模组已复制，可在这里修改。");
}));

click("module-delete", lockAuthoring(async () => {
  if (!await leaveModule() || !window.confirm("删除模组「" + currentModule().manifest.name + "」？")) return;
  await api("module-delete", {id: moduleId});
  await refreshModuleAfterChange();
  notice("模组已删除。");
}));

click("module-export", async () => {
  if (!await moduleSave.flush()) return;
  downloadLibraryJSON(await api("module-export", {id: moduleId}), moduleId + "-garden");
});

click("module-launch", async () => {
  if (await moduleSave.flush()) openDemoPicker(moduleId);
});

bindLibraryImport("module", leaveModule);

async function flushAuthoringPage() {
  if (!$("cards").hidden) await cardSave.flush();
  if (!$("modules").hidden) await Promise.all([moduleSave.flush(), draftSave.flush()]);
}

function authoringHasEdits() {
  const draftChanged = draftInitial && JSON.stringify(draftFields()) !== JSON.stringify(draftInitial);
  return Boolean(Object.keys(cardEdits()).length || pendingModuleEdit() || draftChanged);
}

window.addEventListener("beforeunload", event => {
  if (!authoringHasEdits()) return;
  event.preventDefault();
  event.returnValue = "";
});

function showModelTab(name) {
  for (const type of ["text", "image"]) {
    const active = type === name;
    $("model-" + type).hidden = !active;
    const tab = $("model-" + type + "-tab");
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-pressed", String(active));
  }
}

function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let text = "";
  for (let i = 0; i < bytes.length; i += 16384) text += String.fromCharCode(...bytes.subarray(i, i + 16384));
  return btoa(text);
}

function click(id, callback) {
  $(id).addEventListener("click", event => operation(event.currentTarget, callback));
}

function submit(id, callback) {
  $(id).addEventListener("submit", event => {
    event.preventDefault();
    operation(event.submitter, () => callback(event.submitter));
  });
}

click("session-action", async () => {
  if (state.owner) {
    const saved = await Promise.all([cardSave.flush(), moduleSave.flush(), draftSave.flush()]);
    if (saved.includes(false) || authoringHasEdits()) {
      notice("请处理人设卡或模组里尚未保存的修改，再退出登录。", true, false);
      return;
    }
    await api("logout", {});
    window.location.reload();
    return;
  }
  const initial = await api("init");
  state.token = initial.token;
  $("password-setup").hidden = initial.configured;
  $("login-submit").disabled = !initial.configured;
  $("login-feedback").hidden = true;
  $("login-dialog").showModal();
});
$("login-cancel").addEventListener("click", () => $("login-dialog").close());
$("login-dialog").addEventListener("close", () => { $("owner-password").value = ""; });
submit("login-form", async () => {
  const feedback = $("login-feedback");
  try {
    await api("login", {password: $("owner-password").value});
    window.location.reload();
  } catch (error) {
    feedback.textContent = error.message;
    feedback.hidden = false;
    $("owner-password").select();
  }
});
$("share-world").addEventListener("change", updateControls);
click("share-current", async () => {
  const result = await api("share", {world: $("share-world").value, public: true});
  if (state.shared !== result.shared) clearInvitation();
  state.shared = result.shared;
  state.publicWorlds = result.public_worlds;
  renderWorlds();
  notice("访客现在可以查看这个存档的公开动态。");
});
click("stop-sharing", async () => {
  const result = await api("share", {world: $("share-world").value, public: false});
  if (state.shared !== result.shared) clearInvitation();
  state.shared = result.shared;
  state.publicWorlds = result.public_worlds;
  renderWorlds();
  notice("观览已关闭。");
});
click("create-invite", async () => {
  const result = await api("invitation", {enabled: true});
  state.inviteUntil = Date.now() + result.expires_in * 1000;
  state.inviteLink = result.url;
});
click("revoke-invite", async () => {
  await api("invitation", {enabled: false});
  clearInvitation();
  notice("邀请已撤销。");
});
$("copy-invite").addEventListener("click", async () => {
  if (!state.inviteLink || state.inviteUntil <= Date.now()) return;
  try {
    await navigator.clipboard.writeText(state.inviteLink);
    notice("本机测试邀请已复制。");
  } catch {
    $("invite-link").select();
    notice("链接已选中，可按 Ctrl+C 复制。");
  }
});
click("begin", openDemoPicker);
click("new-trial", openDemoPicker);
click("draft-open", async () => {
  if (await draftSave.flush()) openDemoPicker("draft");
});
click("play-tab", async () => {
  await flushAuthoringPage();
  show("play");
});
async function loadImageSettings(models, settings) {
  imageProviders = models.providers;
  $("image-catalog-field").hidden = true;
  const providers = Object.entries(models.providers).map(([id, provider]) => {
    const choice = new Option(provider.label ?? providerNames[id] ?? id, id);
    choice.disabled = !provider.has_key;
    return choice;
  });
  $("image-provider").replaceChildren(new Option("选择已保存的接入", ""), ...providers);
  $("image-provider").value = settings.provider;
  $("image-model").value = settings.model_id;
  $("image-size").value = settings.size;
  $("image-base64").checked = settings.request_base64;
  imageConfigured = Boolean(settings.model_id && providers.some(choice => choice.value === settings.provider && !choice.disabled));
  const world = $("image-world").value || state.save?.world;
  $("image-world").replaceChildren(...state.worlds.map(save => new Option(save.name, save.world)));
  if (state.worlds.some(save => save.world === world)) $("image-world").value = world;
  await loadIllustrationTargets($("image-entry").value);
}
click("model-text-tab", () => showModelTab("text"));
click("model-image-tab", async () => {
  if (!$("model-image").hidden) return;
  const [models, settings] = await Promise.all([api("models"), api("image-settings")]);
  await loadImageSettings(models, settings);
  showModelTab("image");
});
click("admin-tab", async () => {
  await flushAuthoringPage();
  show("admin");
  const imageVisible = !$("model-image").hidden;
  const [models, settings] = await Promise.all([api("models"), imageVisible ? api("image-settings") : null]);
  renderSettings(models, true);
  if (imageVisible) await loadImageSettings(models, settings);
});
click("save-settings", async () => {
  const [models, save] = await Promise.all([api("models"), api("save?world=" + encodeURIComponent(state.save.world))]);
  assignLatestSave(save);
  renderSettings(models);
  renderNarrationSettings();
  $("settings-world").textContent = state.save.name;
  $("save-settings-feedback").hidden = true;
  $("save-settings-dialog").showModal();
});
$("trace-background-settings").addEventListener("click", () => $("save-settings").click());
$("debug-toggle").addEventListener("click", () => toggleDebug($("story-debug").hidden));
click("refresh-story-debug", loadTrace);
click("advance", () => playTurn("advance", {minutes: 60}));
for (const view of ["featured", "history"]) {
  click(view + "-tab", () => {
    if (state.view !== view) finishLiveReplies();
    state.view = view;
    toggleCollection(false);
    renderStory("latest");
  });
}
click("relative-time", () => {
  state.relativeTime = !state.relativeTime;
  $("relative-time").setAttribute("aria-pressed", String(state.relativeTime));
  writePref("localStorage", "garden-relative-time", state.relativeTime);
  renderStory();
});
click("collection-toggle", () => toggleCollection($("play-space").dataset.collectionOpen !== "true"));
click("npc-review", () => {
  state.collection = "directory";
  state.detail = null;
  toggleCollection(true);
  renderCollection();
  $("directory").querySelector(".npc-review-group h2")?.focus({preventScroll: true});
});
for (const section of ["directory", "map", "items"]) {
  click(section + "-tab", () => {
    state.collection = section;
    state.detail = null;
    renderCollection();
  });
}
click("older", async () => {
  const save = state.save;
  const response = await api("history?world=" + encodeURIComponent(save.world) + "&before=" + encodeURIComponent(save.older));
  save.history.unshift(...response.history);
  save.call_marks = {...save.call_marks, ...response.call_marks};
  save.older = response.older;
  renderStory("prepend");
});
click("write-note", async () => {
  const message = $("message");
  const save = await api("write-note", {world: state.save.world, job: crypto.randomUUID(), text: message.value.trim()});
  message.value = "";
  assignNoteSave(save, "latest");
  updateMessageHint();
});
click("close-note", () => $("note-dialog").close());
submit("note-form", async () => {
  const dialog = $("note-dialog");
  const error = $("note-error");
  error.hidden = true;
  try {
    const save = await api("write-note", {world: state.save.world, job: crypto.randomUUID(),
      text: $("note-text").value.trim(), after: dialog.dataset.after});
    dialog.close();
    assignNoteSave(save);
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
  }
});
click("lifecycle", async () => {
  const {world, version, lifecycle} = state.save;
  assignSave(await api("lifecycle", {world, version, status: lifecycle === "active" ? "sleeping" : "active"}));
});
click("delete-world", async () => {
  const save = state.save;
  if (!save) return;
  const label = `${save.name} #${saveTag(save.world)}`;
  const warning = `确定删除存档「${label}」吗？剧情、物品、队列和插画都会被移除，此操作不可恢复。需要的话请先下载备份。`;
  if (!window.confirm(warning)) return;
  await api("delete-world", {world: save.world});
  state.save = null;
  state.ooc = [];
  state.catalog = null;
  state.detail = null;
  await refreshList();
  renderStory();
  updateControls();
  notice("存档已删除。");
});
click("check-model", async () => {
  const profile = $("check-profile").value;
  if (!consent([profile])) return;
  await checkModel({profile});
});
click("load-model-catalog", async () => {
  if (!$("endpoint").reportValidity()) return;
  const connection = modelConnection();
  clearModelCatalog();
  const {models} = await api("model-catalog", connection);
  const current = modelConnection();
  if (Object.keys(connection).some(field => connection[field] !== current[field])) return;
  if (!models.length) {
    notice("网关未返回可用模型。可以手动填写模型 ID。");
    return;
  }
  const placeholder = new Option("选择模型", "");
  placeholder.disabled = true;
  placeholder.selected = true;
  $("model-catalog").replaceChildren(placeholder, ...models.map(id => new Option(id, id)));
  $("model-catalog-field").hidden = false;
});
$("model-catalog").addEventListener("change", selectCatalogModel);
function syncDrawer() {
  $("save-drawer").open = !narrowScreen.matches;
}
narrowScreen.addEventListener("change", syncDrawer);
syncDrawer();
$("composer").addEventListener("focusin", syncViewport);
$("composer").addEventListener("focusout", () => requestAnimationFrame(syncViewport));
window.addEventListener("resize", syncViewport);
window.visualViewport?.addEventListener("resize", syncViewport);
$("provider").addEventListener("change", () => showProvider());
$("provider-profile").addEventListener("change", showProviderProfile);
for (const id of ["endpoint", "key"]) $(id).addEventListener("input", () => {
  clearModelCatalog();
  updateKeyState();
});
$("draft-panel").addEventListener("toggle", () => {
  if ($("draft-panel").open && !draftKind) operation(null, () => loadDraft());
});
$("draft-kind").addEventListener("change", event => {
  const select = event.currentTarget;
  const requested = select.value;
  if (draftKind) select.value = draftKind;
  operation(select, lockAuthoring(async () => {
    if (await draftSave.flush()) {
      await loadDraft(requested);
      select.value = requested;
    }
  }));
});
$("draft-form").addEventListener("submit", event => {
  event.preventDefault();
  draftSave.flush();
});
$("message").addEventListener("input", updateMessageHint);
$("message").addEventListener("click", updateReferenceChoices);
$("play-guide").addEventListener("click", () => $("play-guide-dialog").showModal());
$("message").addEventListener("keydown", event => {
  const choices = $("rp-mentions");
  if (!choices.hidden && !event.isComposing) {
    if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      const count = choices.children.length;
      activeReference = activeReference < 0 ? (event.key === "ArrowDown" ? 0 : count - 1)
        : (activeReference + (event.key === "ArrowDown" ? 1 : -1) + count) % count;
      for (const [index, choice] of Array.from(choices.children).entries()) choice.classList.toggle("active", index === activeReference);
      return;
    }
    if (event.key === "Escape") {
      choices.hidden = true;
      return;
    }
    if (event.key === "Enter" && !event.shiftKey && activeReference >= 0) {
      event.preventDefault();
      choices.children[activeReference]?.click();
      return;
    }
  }
  if (event.key !== "Enter" || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey
      || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!$("send").disabled && $("message").value.trim()) $("composer").requestSubmit($("send"));
});
submit("composer", async button => {
  const message = $("message");
  const input = message.value.trim();
  const save = state.save;
  if (!input || !save) return;
  const {rp, questions} = splitMessage(input);
  if (rp && save.lifecycle !== "active") {
    throw new Error("请先唤醒存档再发送 RP。休眠时仍可单独发送双层括号内的旁白问题。");
  }
  if (rp && !Array.isArray(save.pending)) {
    throw new Error("当前服务不支持延后处理 RP，请重启 Garden 后刷新页面。");
  }
  const routes = rp ? Object.values(save.routes) : questions.length ? [save.routes.world] : [];
  const groupNotice = rp && save.routes.character !== "mock" && save.characters.length > 1
    ? "本次操作可能产生模型费用。同场有另一位角色参与时，最多会额外调用一次角色模型。" : undefined;
  if (!consent(routes, groupNotice)) return;
  let sent = 0;
  try {
    if (rp) {
      const latest = await api("queue-rp", {world: save.world, text: rp, routes: save.routes,
        job: crypto.randomUUID(), consent: true, separate: button?.id === "send-new-topic"});
      sent += 1;
      state.view = "history";
      toggleCollection(false);
      assignSave(latest, "latest", true);
    }
    for (const question of questions) {
      const failed = state.ooc.findLast(row => row.question === question.text && row.response?.failed);
      const row = failed ?? {question: question.text, response: null};
      row.response = null;
      row.collapsed = false;
      row.after = state.save.history.at(-1)?.id;
      if (!failed) state.ooc.push(row);
      state.view = "history";
      toggleCollection(false);
      renderStory("latest");
      try {
        row.response = await api("ooc", {world: save.world, text: question.text, consent: true});
        sent += 1;
        if (row.response.call_id) refreshMarks(state.save);
      } catch (error) {
        row.response = {reply: error.message, failed: true};
        break;
      } finally {
        renderStory("latest");
      }
    }
  } finally {
    if (sent) {
      const parts = rp ? [rp, ...questions.map(question => question.source)] : questions.map(question => question.source);
      message.value = parts.slice(sent).join("\n");
      updateMessageHint();
    }
  }
});
async function checkModel(input) {
  const result = await api("check", {...input, consent: true});
  usage(result.usage);
  if (state.settings) {
    state.settings.default_profile = result.default_profile;
    state.settings.verified_profiles = result.verified_profiles;
  }
  renderDefaultModel(result.default_profile);
  notice(result.model_id + (input.draft ? " 测试通过。点击保存接入后可用于存档。" : " 连接测试通过。"));
}

function resetModelTest() {
  modelDraftVerified = false;
  $("save-model").disabled = true;
  $("model-test-state").textContent = "测试通过后可保存档位。";
}

$("model-form").addEventListener("input", resetModelTest);
$("model-form").addEventListener("change", resetModelTest);

let imageConfigured = false;
let imageProviders = {};

function illustrationURL(world, entry) {
  return "/api/illustration?" + new URLSearchParams({world, entry});
}

function showIllustration(world, entry, name, fresh = false) {
  const preview = $("image-preview");
  preview.alt = name + "的插画";
  preview.src = illustrationURL(world, entry) + (fresh ? "&updated=" + Date.now() : "");
  preview.hidden = false;
}

async function loadIllustrationTargets(preferred = "") {
  const world = $("image-world").value;
  const picker = $("image-entry");
  const draft = preferred ? $("image-prompt").value : "";
  picker.replaceChildren(new Option("选择物品或地点", ""));
  await loadIllustrationEntry();
  if (!world) return;
  const catalog = await api("directory?" + new URLSearchParams({world}));
  if ($("image-world").value !== world) return;
  picker.append(...catalog.entities.filter(entry => ["object", "location"].includes(entry.kind)).map(entry =>
    new Option((entry.kind === "location" ? "地点 · " : "物品 · ") + entry.name, entry.id)));
  if (preferred && Array.from(picker.options).some(option => option.value === preferred)) {
    picker.value = preferred;
    await loadIllustrationEntry(draft);
  }
}

async function loadIllustrationEntry(draft = "") {
  const world = $("image-world").value;
  const entry = $("image-entry").value;
  $("image-preview").hidden = true;
  $("image-output-size").hidden = true;
  $("image-prompt").value = "";
  $("image-generate").disabled = true;
  if (!entry || !world) return;
  const detail = await api("directory?" + new URLSearchParams({world, entry}));
  if ($("image-world").value !== world || $("image-entry").value !== entry) return;
  const subject = detail.entity.kind === "location" ? "场景插画" : "物品插画";
  $("image-prompt").value ||= draft || `${subject}，主体为${detail.entity.name}。${detail.identity}`;
  $("image-generate").disabled = !imageConfigured;
  if (detail.illustrated) showIllustration(world, entry, detail.entity.name);
}

$("image-world").addEventListener("change", () => loadIllustrationTargets().catch(error => notice(error.message, true, false)));
$("image-entry").addEventListener("change", () => loadIllustrationEntry().catch(error => notice(error.message, true, false)));
$("image-provider").addEventListener("change", () => { $("image-catalog-field").hidden = true; });
click("image-load-catalog", async () => {
  const provider = $("image-provider").value;
  if (!provider) throw new Error("请先选择有 Key 的接入。");
  const {models} = await api("model-catalog", {provider, endpoint: imageProviders[provider].endpoint});
  if ($("image-provider").value !== provider) return;
  if (!models.length) throw new Error("网关没有返回模型列表。可手动填写生图模型 ID。");
  $("image-catalog").replaceChildren(new Option("选择网关里的生图模型", ""), ...models.map(id => new Option(id, id)));
  $("image-catalog-field").hidden = false;
});
$("image-catalog").addEventListener("change", () => {
  if ($("image-catalog").value) $("image-model").value = $("image-catalog").value;
});
submit("image-settings-form", async () => {
  await api("image-settings", {provider: $("image-provider").value, model_id: $("image-model").value,
    size: $("image-size").value.trim().toLowerCase(), request_base64: $("image-base64").checked});
  imageConfigured = true;
  $("image-generate").disabled = !$("image-entry").value;
  notice("生图接入已保存。", false, true);
});
submit("illustration-form", async () => {
  const world = $("image-world").value;
  const entry = $("image-entry").value;
  const label = $("image-entry").selectedOptions[0]?.textContent.split(" · ").slice(1).join(" · ");
  if (!imageConfigured || !world || !entry || !consent(["image"], "生成插画可能产生费用。")) return;
  const result = await api("illustration", {world, entry, prompt: $("image-prompt").value, consent: true});
  if ($("image-world").value !== world || $("image-entry").value !== entry) return;
  showIllustration(world, entry, label, true);
  $("image-output-size").textContent = `生成 ${result.generated_size.join("×")} · 卡片 ${result.preview_size.join("×")}`;
  $("image-output-size").hidden = false;
  if (state.save?.world === world && state.detail?.entity.id === entry) state.detail.illustrated = true;
});

function modelDraft() {
  const inputLimit = $("model-input-limit");
  const outputLimit = $("model-output-limit");
  const draft = {
    ...modelConnection(), profile_id: $("profile-id").value.trim(),
    model_id: $("model-id").value.trim(), json_mode: $("json-mode").checked,
    prompt_review: $("prompt-review").checked,
    web_input_kib: inputLimit.value ? inputLimit.valueAsNumber : null,
    web_output_tokens: outputLimit.value ? outputLimit.valueAsNumber : null,
  };
  const label = $("provider-label").value.trim();
  if (label) draft.provider_label = label;
  return draft;
}

submit("model-form", async button => {
  const draft = modelDraft();
  if (button?.id === "check-draft") {
    if (!consent([draft.provider])) return;
    resetModelTest();
    await checkModel({draft});
    if (JSON.stringify(modelDraft()) === JSON.stringify(draft)) {
      modelDraftVerified = true;
      $("save-model").disabled = false;
      $("model-test-state").textContent = "当前配置测试通过，可以保存。";
    }
    return;
  }
  if (!modelDraftVerified) throw new Error("请先测试当前填写。");
  let saved;
  try {
    saved = await api("models", draft);
  } finally {
    resetModelTest();
  }
  const stillEditing = modelConnection().provider === draft.provider && $("profile-id").value.trim() === draft.profile_id;
  const selectedProvider = $("provider").value;
  renderSettings(saved, false, draft.profile_id);
  renderProviders(stillEditing ? draft.provider : selectedProvider);
  if (stillEditing) showProvider(draft.profile_id);
  notice("接入已保存。可在当前存档选择此档位。");
});
$("display-timezone").addEventListener("change", event => {
  const input = event.currentTarget;
  const timezone = input.value;
  operation(input, async () => {
    try {
      const settings = await api("display", {timezone});
      setDisplayTimezone(settings.timezone);
      traceStamp = "";
      renderStory();
      if (state.save) loadTrace().catch(() => {});
    } catch (error) {
      input.value = displayTimezone;
      notice("时区未保存。" + error.message, true, false);
    }
  });
});
$("narration-form").addEventListener("input", updateNarrationLabels);
const saveSettingsPaths = {routing: "routes", "background-form": "background", "narration-form": "narration"};
const pendingSaveSettings = new Map();
let savingSettings = false;

function settingValue(input) {
  if (input.type === "checkbox") return input.checked;
  if (input.type === "range" || input.type === "number") return input.valueAsNumber;
  return input.value;
}

function restoreSetting(input, value) {
  if (input.type === "checkbox") input.checked = value;
  else input.value = value;
}

function saveSettingsError(form, message) {
  const feedback = $("save-settings-feedback");
  feedback.textContent = "设置未保存。" + message;
  form.append(feedback);
  feedback.hidden = false;
  if (!$("save-settings-dialog").open) notice(feedback.textContent, true, false);
}

function postSaveSettings(form, path, edits) {
  const {world, version} = state.save;
  if (path === "background") return api(path, {world, settings: edits});
  const fields = Array.from(form.elements).filter(input => input.name);
  const values = Object.fromEntries(fields.map(({name}) => [name, edits[name] ?? state.save[path][name]]));
  if (fields.every(({name}) => values[name] === state.save[path][name])) return state.save;
  return api(path, {world, version, [path === "routes" ? "routes" : "settings"]: values});
}

async function flushSaveSettings() {
  if (savingSettings) return;
  savingSettings = true;
  await operation(null, async () => {
    while (pendingSaveSettings.size) {
      const [form, edits] = pendingSaveSettings.entries().next().value;
      const path = saveSettingsPaths[form.id];
      pendingSaveSettings.delete(form);
      try {
        let save;
        try {
          save = await postSaveSettings(form, path, edits);
        } catch (error) {
          if (error.message !== "存档版本冲突") throw error;
          assignLatestSave(await api("save?world=" + encodeURIComponent(state.save.world)));
          save = await postSaveSettings(form, path, edits);
        }
        if (save !== state.save) assignLatestSave(save);
      } catch (error) {
        saveSettingsError(form, error.message);
        for (const [name, value] of Object.entries(edits)) {
          const input = form.elements.namedItem(name);
          if (!(name in (pendingSaveSettings.get(form) ?? {})) && settingValue(input) === value) {
            restoreSetting(input, state.save[path][name]);
          }
        }
        updateNarrationLabels();
      }
    }
  });
  savingSettings = false;
}

for (const [id, path] of Object.entries(saveSettingsPaths)) {
  const form = $(id);
  form.addEventListener("submit", event => event.preventDefault());
  form.addEventListener("change", event => {
    const input = event.target;
    if (!input.name || input.disabled) return;
    const feedback = $("save-settings-feedback");
    if (form.contains(feedback)) feedback.hidden = true;
    const edits = pendingSaveSettings.get(form) ?? {};
    if (!input.validity.valid) {
      restoreSetting(input, edits[input.name] ?? state.save[path][input.name]);
      saveSettingsError(form, "请输入 1–24 之间的整数。");
      return;
    }
    pendingSaveSettings.set(form, {...edits, [input.name]: settingValue(input)});
    flushSaveSettings();
  });
}
submit("restore", async () => {
  const file = $("archive").files[0];
  if (!file) return;
  if (file.size > 12 * 1024 * 1024 + 4096) throw new Error("备份超过 12 MiB");
  const world = "restored-" + crypto.randomUUID().slice(0, 8);
  await api("restore", {world, archive: toBase64(await file.arrayBuffer())});
  $("restore").reset();
  await refreshList();
  await choose(world);
  show("play");
  notice("已恢复为独立存档。");
});

operation(null, async () => {
  const initial = await api("init");
  state.token = initial.token;
  setDisplayTimezone(initial.timezone);
  state.owner = initial.owner;
  state.invitationEntry = Boolean(initial.invitation_entry);
  $("session-action").hidden = state.invitationEntry;
  if (!state.owner) {
    if (state.invitationEntry) await joinFromAddress();
    await refreshGuest();
    return;
  }
  state.worlds = initial.worlds;
  state.demos = initial.demos ?? [];
  state.personas = initial.personas ?? [];
  state.shared = initial.shared;
  state.publicWorlds = initial.public_worlds ?? [];
  state.inviteUntil = initial.invite_seconds ? Date.now() + initial.invite_seconds * 1000 : 0;
  $("owner-nav").hidden = false;
  $("owner-shell").hidden = false;
  $("guest").hidden = true;
  $("session-action").textContent = "退出";
  document.body.classList.remove("watching");
  show("play");
  const requested = new URLSearchParams(window.location.search).get("save");
  const first = state.worlds.find(item => item.world === requested) ?? state.worlds[0];
  if (first) await choose(first.world);
  receiveReactions();
});

window.setInterval(updateClock, 250);
let traceRefreshing = false;
window.setInterval(async () => {
  if (!state.owner || !state.save || state.busy || traceRefreshing || $("play").hidden
      || $("story-debug").hidden || document.hidden) return;
  traceRefreshing = true;
  try {
    await loadTrace();
  } catch {
    // Keep the last successful result while the service reconnects.
  } finally {
    traceRefreshing = false;
  }
}, 5000);

let guestRefreshing = false;
window.setInterval(async () => {
  if (state.owner || state.busy || guestRefreshing || document.hidden) return;
  guestRefreshing = true;
  try {
    await refreshGuest();
  } catch {
    // Leave the last visible snapshot in place until a refresh succeeds.
  } finally {
    guestRefreshing = false;
  }
}, 3000);

let storyRefreshing = false;
let lastStoryRefresh = 0;
window.setInterval(async () => {
  if (!state.owner || !state.save || state.busy || storyRefreshing || $("play").hidden || document.hidden) return;
  if (!(state.save.pending ?? []).some(item => !item.error) && Date.now() - lastStoryRefresh < 12000) return;
  const previous = state.save;
  storyRefreshing = true;
  lastStoryRefresh = Date.now();
  try {
    const save = await api("save?world=" + encodeURIComponent(previous.world));
    const queueChanged = JSON.stringify(save.pending) !== JSON.stringify(previous.pending);
    if (state.save === previous && !state.busy && !$("play").hidden && !document.hidden) {
      const reveal = !storyCatchingUp;
      storyCatchingUp = false;
      if (save.version !== previous.version || queueChanged) assignLatestSave(save, reveal);
      else if ((save.pending ?? []).some(item => item.running)) refreshMarks(save);
    }
    if (state.save === previous) {
      state.save.background = save.background;
      renderBackgroundUsage(save.background);
    }
  } catch {
    // A later refresh can reconnect while preserving the current draft.
  } finally {
    storyRefreshing = false;
  }
}, 3000);
