import {splitMessage} from "./message.mjs";

const $ = id => document.getElementById(id);
const state = {token: "", owner: false, worlds: [], demos: [], save: null, shared: null, settings: null,
  view: "featured", collection: "directory", catalog: null, detail: null, ooc: [],
  collectionPrefs: null, marks: new Map(), markStamp: "", relativeTime: false,
  busy: false, guestView: null, guestStamp: null,
  invitationEntry: false, inviteUntil: 0, inviteLink: ""};
const labels = {active: "运行中", sleeping: "休眠中", archived: "已归档"};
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
const roleNames = {character: "角色", world: "世界"};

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
  hint.replaceChildren(...lines.map(line => element("p", line)));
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
document.addEventListener("keydown", event => { if (event.key === "Escape") hideHint(); });
document.addEventListener("scroll", () => { if (hintTarget) hideHint(); }, true);
window.addEventListener("resize", hideHint);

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

function notice(message = "", error = false) {
  const target = state.owner ? $("notice") : $("guest-feedback");
  target.textContent = message;
  target.hidden = !message;
  target.classList.toggle("error", error);
}

async function api(path, body) {
  const response = await fetch("/api/" + path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json", "X-Garden-Token": state.token},
    body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401 && state.owner) window.location.reload();
    throw new Error(result.error ?? "请求失败");
  }
  return result;
}

async function operation(button, action) {
  if (state.busy) return;
  state.busy = true;
  if (button) button.disabled = true;
  notice();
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
  if ($("clock").textContent === display) return;
  $("clock").textContent = display;
  if (!state.relativeTime) return;
  for (const time of $("entries").querySelectorAll("time")) {
    const value = storyTime(new Date(time.dateTime), now);
    if (time.textContent !== value) time.textContent = value;
  }
}

function updateControls() {
  const save = state.save;
  const inactive = !save || save.lifecycle !== "active";
  $("advance").disabled = inactive || state.busy;
  $("send").disabled = !save || state.busy || !$("message").value.trim();
  $("message").readOnly = state.busy;
  $("lifecycle").disabled = !save || save.lifecycle === "archived" || state.busy;
  $("lifecycle").textContent = save?.lifecycle === "sleeping" ? "唤醒存档" : save?.lifecycle === "archived" ? "已归档" : "休眠存档";
  const shared = state.worlds.find(world => world.world === state.shared);
  $("shared-world").textContent = shared ? "当前公开 · " + shared.name : "尚未开放存档。";
  $("share-current").disabled = !save || save.world === state.shared || state.busy;
  $("stop-sharing").hidden = !state.shared;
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

function renderWorlds() {
  $("world-list").replaceChildren(...state.worlds.map(world => {
    const button = element("button", world.name);
    button.append(element("small", labels[world.lifecycle]));
    button.setAttribute("aria-current", String(state.save?.world === world.world));
    button.title = world.world;
    button.addEventListener("click", () => operation(button, () => choose(world.world)));
    return button;
  }));
}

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
  $("route-panel").hidden = !save;
  $("trace-panel").hidden = !save;
  $("narration-panel").hidden = !save;
  if (!save) return;
  $("title").textContent = save.name;
  $("cast").textContent = save.characters.join("、");
  const {character, world} = save.routes;
  $("route-caption").textContent = character === "mock" && world === "mock"
    ? "离线演示 · Mock" : "互动模型 · 角色 " + character + " ／ 世界 " + world;
  updateClock();
  $("export").href = "/api/export?world=" + encodeURIComponent(save.world);
  $("export").setAttribute("title", "备份包含仅管理员可读的私有资料");
  for (const view of ["featured", "history"]) {
    const tab = $(view + "-tab");
    tab.classList.toggle("active", state.view === view);
    tab.setAttribute("aria-pressed", String(state.view === view));
  }
  $("older").hidden = state.view !== "history" || !save.older;
  const events = state.view === "featured" ? (save.featured.length ? save.featured : save.history.slice(-4)) : save.history;
  const entries = [];
  const anchored = new Map();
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
    entries.push(recordRow(event, true), ...(anchored.get(event.id) ?? []));
  }
  if ((state.view === "history" && !save.older) || !events.length) {
    const opening = element("li", "", "entry entry-opening");
    opening.append(element("strong", "开场"), element("p", save.opening));
    entries.unshift(opening);
  }
  $("entries").replaceChildren(...entries);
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
  const category = event.kind === "rp" ? "player" : event.speaker === "世界" ? "world" : "character";
  const row = element("li", "", "entry entry-" + category);
  const time = element("time", compactTime ? storyTime(new Date(event.clock), liveClock(state.save)) : formatTime(event.clock));
  time.dateTime = event.clock;
  time.title = formatTime(event.clock);
  const meta = element("div", "", "entry-meta");
  meta.append(element("strong", event.speaker), time);
  if (compactTime) appendCallMark(meta, event.id);
  row.append(meta, element("p", event.text));
  return row;
}

function appendCallMark(container, id) {
  const calls = state.marks.get(id);
  if (!calls?.length) return;
  const button = element("button", "", "call-marker");
  button.type = "button";
  button.setAttribute("aria-label", "查看真实模型调用");
  bindHint(button, calls.map(call => [
    roleNames[call.role], providerNames[call.provider], call.model_id ?? call.profile,
    call.http_status && "HTTP " + call.http_status,
    call.outcome === "ok" ? "已返回" : call.outcome === "error" ? "失败" : "等待返回",
    call.input != null && call.output != null && `${call.input} 入 / ${call.output} 出 Token`,
    call.cache != null && `输入缓存命中 ${call.cache} Token`,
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

function renderOoc({question, response}) {
  const row = element("li", "", "entry entry-ooc");
  const heading = element("div", "", "entry-meta");
  heading.append(element("strong", "旁白 · OOC"));
  if (response?.call_id) appendCallMark(heading, response.call_id);
  row.append(heading, element("p", question, "ooc-question"));
  if (!response) {
    row.append(element("p", "旁白正在回答…", "muted"));
    return row;
  }
  if (response.note) row.append(element("p", response.note, "ooc-note muted"));
  row.append(element("p", response.reply, response.failed ? "pending-error" : ""));
  if (response.sources?.length) {
    const sources = element("details", "", "ooc-sources");
    sources.append(element("summary", "查看关联原文"));
    for (const source of response.sources) {
      sources.append(element("p", source.speaker + " · " + source.text));
    }
    row.append(sources);
  }
  return row;
}

function renderPending(pending = []) {
  $("pending").replaceChildren(...pending.map(item => {
    const row = element("li", "", "entry entry-player entry-pending");
    const body = element("div", "", "pending-body");
    const phrase = element("p", item.text);
    appendCallMark(phrase, item.job);
    body.append(phrase);
    if (item.error) body.append(element("p", item.error, "pending-error"));
    row.append(body);
    if (!item.running) {
      const label = item.error ? "取回并编辑" : "撤回并编辑";
      const edit = element("button", "↶", "quiet recall-message");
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
      }));
      row.append(edit);
    }
    return row;
  }));
}

function toggleCollection(open) {
  const toggle = $("collection-toggle");
  $("play-space").dataset.collectionOpen = String(open);
  toggle.setAttribute("aria-expanded", String(open));
  toggle.textContent = open ? "返回故事" : "查阅资料";
  if (!open && $("collection").contains(document.activeElement)) {
    $("message").focus({preventScroll: true});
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
    const changed = !old || old.world !== save.world || ["entities", "places", "inventory"]
      .some(key => JSON.stringify(old[key]) !== JSON.stringify(next[key]));
    state.catalog = next;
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
  };
}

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
  writePref("localStorage", prefs.key, {pins: [...prefs.pins], removed: [...prefs.removed]});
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
    place.parent && "位于 " + place.parent,
    place.present.length && place.present.join("、") + " 在这里",
    place.adjacent.length && "已知路线 · " + place.adjacent.join("、"),
  ].filter(Boolean) : Object.entries(publicFields).flatMap(([name, label]) =>
    entry.public_profile?.[name] ? [label + " · " + entry.public_profile[name]] : []);
  const name = element(lines.length ? "button" : "span", entry.name, "compact-name");
  if (lines.length) bindHint(name, lines);
  if (place?.present.some(person => state.save.characters.includes(person) ||
      state.catalog.entities.some(entity => entity.name === person && state.collectionPrefs.pins.has(entity.id)))) {
    const dot = element("span", "", "place-dot");
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", "重要角色在场");
    name.append(dot);
  }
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
  menu.append(summary, actions);
  row.append(name, menu);
  return row;
}

function isPerson(entry) {
  return ["npc", "character", "player"].includes(entry.kind);
}

function showPeople(panel) {
  const list = element("ul", "", "compact-list");
  for (const entry of currentList(state.catalog.entities.filter(isPerson))) {
    list.append(compactEntry(entry));
  }
  panel.replaceChildren(list.children.length ? list : element("p", "暂无显示的人物。", "muted"));
}

function renderCollection(resetScroll = true) {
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
  const list = element("ul", "", "compact-list");
  for (const place of currentList(places)) list.append(compactEntry(place, place));
  panel.replaceChildren(list.children.length ? list : element("p", "暂无显示的地点。", "muted"));
}

function openDemoPicker() {
  if (!state.demos.length) {
    notice("当前服务没有返回试玩模组，请重启 Garden 后刷新页面。", true);
    return;
  }
  $("demo-options").replaceChildren(...state.demos.map(demo => {
    const button = element("button", demo.name, "secondary");
    button.append(element("small", demo.description));
    button.addEventListener("click", () => operation(button, async () => {
      $("demo-dialog").close();
      await create(demo.mod_id);
    }));
    return button;
  }));
  $("demo-dialog").showModal();
}

function assignSave(save, scroll) {
  state.save = save;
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

async function choose(world) {
  const save = await api("save?world=" + encodeURIComponent(world));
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
  if (!$("admin").hidden) await loadTrace();
}

async function refreshList() {
  const initial = await api("init");
  state.token = initial.token;
  state.worlds = initial.worlds;
  state.demos = initial.demos ?? [];
  state.shared = initial.shared;
  state.inviteUntil = initial.invite_seconds ? Date.now() + initial.invite_seconds * 1000 : 0;
  renderWorlds();
}

async function refreshGuest() {
  const {world, view, reactions, invite_required, timezone} = await api("guest");
  if (state.owner) return;
  if (timezone) setDisplayTimezone(timezone);
  $("guest-empty-message").textContent = invite_required
    ? "请使用主人发来的有效邀请链接。"
    : "主人还没有开放观览。";
  $("guest-world").hidden = !world;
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
  hint.textContent = "第三人称 RP · ((问题)) 或（（问题））问旁白";
  hint.classList.remove("hint-error");
  if (input) {
    try {
      const {rp, questions} = splitMessage(input);
      hint.textContent = questions.length
        ? (rp ? "故事与旁白会分开发送" : "只向旁白提问 · 不推进故事")
        : "第三人称 RP · 双层括号内可问旁白";
    } catch (error) {
      hint.textContent = error.message;
      hint.classList.add("hint-error");
    }
  }
  updateControls();
}

async function create(source) {
  const world = source + "-" + crypto.randomUUID().slice(0, 8);
  await api("create", {world, source});
  await refreshList();
  await choose(world);
  show("play");
  notice("存档已创建。");
}

function show(section) {
  $("play").hidden = section !== "play";
  $("admin").hidden = section !== "admin";
  $("play-tab").classList.toggle("active", section === "play");
  $("admin-tab").classList.toggle("active", section === "admin");
  document.body.classList.toggle("playing", section === "play");
  if (section === "play" && state.save) {
    updateClock();
    reachLatest();
  }
  syncViewport();
}

function consent(routes) {
  return routes.every(id => id === "mock") || window.confirm("本次将调用真实模型，供应商可能计费。继续？");
}

async function playTurn(kind, detail) {
  const save = state.save;
  if (!consent(Object.values(save.routes))) return;
  const latest = await api("turn", {
    world: save.world, version: save.version, kind, job: crypto.randomUUID(), consent: true, ...detail,
  });
  state.view = "history";
  assignSave(latest, "latest");
  if (latest.rejected) {
    notice(latest.reason, true);
  } else {
    if (kind === "rp") $("message").value = "";
    notice(kind === "advance" ? "新一轮已保存。" : "本轮已保存。");
  }
}

function modelOptions(select, selected) {
  const options = [new Option("Mock（离线）", "mock"), ...state.settings.models.map(
    profile => new Option(profile.model_id + " · " + profile.id, profile.id))];
  select.replaceChildren(...options);
  if (options.some(option => option.value === selected)) select.value = selected;
}

function renderRoutes() {
  if (!state.settings || !state.save) return;
  modelOptions($("route-character"), state.save.routes.character);
  modelOptions($("route-world"), state.save.routes.world);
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
  for (const input of $("narration-form").querySelectorAll("input,button")) {
    input.disabled = state.save?.lifecycle === "archived";
  }
  updateNarrationLabels();
}

function showProvider() {
  const provider = $("provider").value;
  const settings = state.settings.providers[provider];
  const profile = state.settings.models.find(item => item.provider === provider);
  $("endpoint").value = settings?.endpoint ?? "";
  $("profile-id").value = profile?.id ?? "custom-model";
  $("model-id").value = profile?.model_id ?? "";
  $("key").value = "";
  $("json-mode").checked = profile?.json_mode ?? false;
  $("key-state").textContent = settings?.has_key ? "服务器已保存 Key" : "尚未为此供应商保存 Key";
}

function usage(summary) {
  const stats = [summary.day_utc + " UTC", "Mock " + summary.mock_calls + " 次", "真实 " + summary.api_calls + " 次",
    "输入 " + summary.input + " / 输出 " + summary.output + " Token"];
  if (summary.unknown) stats.push(summary.unknown + " 次真实请求未报告用量");
  $("usage").textContent = stats.join(" · ");
}

function renderSettings(settings, fillProvider = false) {
  state.settings = settings;
  usage(settings.usage);
  modelOptions($("check-profile"), $("check-profile").value || "mock");
  if (fillProvider) showProvider();
  renderRoutes();
}

let traceStamp = "";
async function loadTrace() {
  const save = state.save;
  if (!save) return;
  if ($("trace-world").dataset.world !== save.world) {
    $("trace-world").dataset.world = save.world;
    $("trace-world").textContent = save.name + " · 最近 60 次调用";
    $("trace-list").replaceChildren();
  }
  const params = new URLSearchParams({world: save.world});
  const {turns} = await api("trace?" + params);
  if (state.save?.world !== save.world) return;
  const stamp = JSON.stringify([save.world, turns]);
  if (stamp === traceStamp && $("trace-list").hasChildNodes()) return;
  traceStamp = stamp;
  const kinds = {rp: "玩家 RP", auto: "自主推进", manual: "手动回合", ooc: "旁白 OOC"};
  const rows = turns.map(turn => {
    const row = element("li", "", "trace-turn");
    const heading = element("div", "", "trace-meta");
    const stateLabel = turn.kind === "ooc" ? "只读问答" : turn.committed ? "已入档" : turn.waiting ? "等待调用" : "未入档";
    heading.append(element("strong", kinds[turn.kind]), element("span", stateLabel));
    row.append(heading);
    if (turn.text) row.append(element("p", turn.text, "trace-phrase"));
    for (const call of turn.calls) {
      const card = element("div", "", "trace-call");
      const route = providerNames[call.provider] ?? "旧记录";
      const actualModel = call.model_id ?? "模型 ID 未记录";
      const outcome = call.outcome === "ok" ? "已返回" : call.outcome === "error" ? "失败" : "请求未结束";
      const details = [formatTime(call.stamp), outcome, call.http_status && "HTTP " + call.http_status,
        call.input !== null && call.output !== null && `${call.input} 入 / ${call.output} 出 Token`,
        call.profile !== "mock" && call.cache != null && `输入缓存命中 ${call.cache} Token`,
        call.seconds !== null && `${call.seconds.toFixed(2)} 秒`].filter(Boolean);
      card.append(element("strong", [roleNames[call.role], route, actualModel, "档位 " + call.profile].join(" · ")),
        element("p", details.join(" · "), "muted"));
      if (call.reply) card.append(element("p", call.reply, "trace-phrase"));
      row.append(card);
    }
    return row;
  });
  $("trace-list").replaceChildren(...(rows.length ? rows : [element("li", "这个存档还没有调用记录。", "muted")]));
}

let publicProfileEdited = false;
$("draft-public-profile").addEventListener("input", () => { publicProfileEdited = true; });

async function loadDraft() {
  const kind = $("draft-kind").value;
  const data = await api("draft?kind=" + kind);
  $("draft-text").value = data.text;
  $("draft-public-profile").hidden = kind !== "character";
  for (const name of Object.keys(publicFields)) $("draft-public-" + name).value = data.public_profile?.[name] ?? "";
  publicProfileEdited = false;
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
    operation(event.submitter, callback);
  });
}

click("session-action", async () => {
  if (state.owner) {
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
click("share-current", async () => {
  const result = await api("share", {world: state.save.world});
  state.shared = result.shared;
  clearInvitation();
  notice("访客现在可以查看这个存档的公开动态。");
});
click("stop-sharing", async () => {
  const result = await api("share", {world: null});
  state.shared = result.shared;
  clearInvitation();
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
click("draft-open", () => create("draft"));
click("play-tab", () => show("play"));
click("admin-tab", async () => {
  show("admin");
  renderSettings(await api("models"), true);
  renderNarrationSettings();
  await Promise.all([loadDraft(), loadTrace()]);
});
click("refresh-trace", loadTrace);
click("advance", () => playTurn("advance", {minutes: 60}));
for (const view of ["featured", "history"]) {
  click(view + "-tab", () => {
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
  save.older = response.older;
  renderStory("prepend");
});
click("lifecycle", async () => {
  const {world, version, lifecycle} = state.save;
  assignSave(await api("lifecycle", {world, version, status: lifecycle === "active" ? "sleeping" : "active"}));
});
click("check-model", async () => {
  const profile = $("check-profile").value;
  if (!consent([profile])) return;
  const result = await api("check", {profile, consent: true});
  usage(result.usage);
  notice(result.model_id + " 连接测试通过。");
});
click("draft-save", async () => {
  const kind = $("draft-kind").value;
  const draft = {kind, text: $("draft-text").value};
  if (kind === "character" && publicProfileEdited) {
    draft.public_profile = Object.fromEntries(Object.keys(publicFields)
      .map(name => [name, $("draft-public-" + name).value.trim()]));
  }
  await api("draft", draft);
  await loadDraft();
  notice("草稿已保存。");
});
function syncDrawer() {
  $("save-drawer").open = !narrowScreen.matches;
}
narrowScreen.addEventListener("change", syncDrawer);
syncDrawer();
$("composer").addEventListener("focusin", syncViewport);
$("composer").addEventListener("focusout", () => requestAnimationFrame(syncViewport));
window.addEventListener("resize", syncViewport);
window.visualViewport?.addEventListener("resize", syncViewport);
$("provider").addEventListener("change", showProvider);
$("draft-kind").addEventListener("change", () => operation(null, loadDraft));
$("message").addEventListener("input", updateMessageHint);
$("message").addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey
      || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!$("send").disabled && $("message").value.trim()) $("composer").requestSubmit($("send"));
});
submit("composer", async () => {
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
  let sent = 0;
  try {
    if (rp) {
      const latest = await api("queue-rp", {world: save.world, text: rp, routes: save.routes,
        job: crypto.randomUUID(), consent: true});
      sent += 1;
      state.view = "history";
      toggleCollection(false);
      assignSave(latest, "latest");
    }
    for (const question of questions) {
      const row = {question: question.text, response: null, after: state.save.history.at(-1)?.id};
      state.ooc.push(row);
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
submit("model-form", async () => {
  const saved = await api("models", {
    provider: $("provider").value, profile_id: $("profile-id").value.trim(),
    model_id: $("model-id").value.trim(), endpoint: $("endpoint").value.trim(),
    key: $("key").value.trim(), json_mode: $("json-mode").checked,
  });
  renderSettings(saved);
  const profile = saved.models.find(item => item.id === $("profile-id").value.trim());
  $("model-id").value = profile.model_id;
  $("key").value = "";
  $("key-state").textContent = state.settings.providers[$("provider").value]?.has_key ? "服务器已保存 Key" : "尚未保存 Key";
  notice("接入已保存。");
});
submit("display-form", async () => {
  const settings = await api("display", {timezone: $("display-timezone").value});
  setDisplayTimezone(settings.timezone);
  traceStamp = "";
  renderStory();
  await loadTrace();
  notice("时区已保存。");
});
$("narration-form").addEventListener("input", updateNarrationLabels);
submit("narration-form", async () => {
  const {world, version} = state.save;
  const settings = {length: Number($("narration-length").value),
    playfulness: Number($("narration-playfulness").value), emoji: $("narration-emoji").checked};
  assignSave(await api("narration", {world, version, settings}));
  renderNarrationSettings();
  notice("叙事设置已保存。");
});
submit("routing", async () => {
  const {world, version} = state.save;
  const routes = {character: $("route-character").value, world: $("route-world").value};
  assignSave(await api("routes", {world, version, routes}));
  renderRoutes();
  notice("当前存档的模型已更新。");
});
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
  state.shared = initial.shared;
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
  if (!state.owner || !state.save || state.busy || traceRefreshing || $("admin").hidden || document.hidden) return;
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
    if (state.save === previous && !state.busy && (save.version !== previous.version || queueChanged)) {
      const known = new Set(save.history.map(event => event.id));
      const earlier = previous.history.filter(event => !known.has(event.id));
      if (earlier.length) {
        save.history.unshift(...earlier);
        save.older = previous.older;
      }
      assignSave(save);
    } else if (state.save === previous && (save.pending ?? []).some(item => item.running)) {
      refreshMarks(save);
    }
  } catch {
    // A later refresh can reconnect while preserving the current draft.
  } finally {
    storyRefreshing = false;
  }
}, 3000);
