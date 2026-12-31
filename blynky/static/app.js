// Blynky UI: a grid of camera stills that isolates one camera when
// motion is described.

const el = (id) => document.getElementById(id);

const state = {
  cameras: new Map(),   // name -> camera entry from the server
  selected: null,       // camera name currently isolated, or null for grid
  showingClip: false,
  showingLive: false,   // detail view is on the live still, not an event
  shownId: null,        // id of the event on screen, so its row can be marked
  snapping: new Set(),  // cameras with a new-picture request in flight
  events: [],           // recent motion across every camera, newest first
  feeds: new Map(),     // "camera|subject" -> that list of motion, newest first
  timeline: 25,         // how many rows either timeline shows
  peopleOnly: false,    // both timelines are showing only events with a person
  lastPoll: null,       // ISO time of the last completed motion check
  pollSeconds: 60,
  ntfy: null,           // whether the server's push notifications are paused
  pageSize: 60,
  status: "starting",   // starting | needs-credentials | awaiting-2fa | watching
};

// The backlog of saved clips with no description, and whether the server is
// working through it.
const backfill = { pending: 0, running: false };

// The manual pull of whatever clips Blink still holds. Blink only keeps a
// clip where the account's storage puts it, and a poll that was not running -
// or that the sync module was too busy to answer - never sees it at all.
const sync = { running: false, found: 0, saved: 0, at: null };

// Whether the server writes a summary of each camera's day, and how far a
// backfill of past days has got. The server's setting, shared by everyone.
const daily = {
  enabled: false,
  ntfy: false,    // whether the server has an ntfy topic to send to
  notify: false,  // whether each night's summaries are pushed there
  scopes: ["camera"], // what gets one: "camera", "location" and/or "all"
  groups: [],     // the location and all-camera summaries, as {key, kind, name}
  running: false,
  done: 0,
  total: 0,
  pending: 0,   // past days with descriptions and no summary
  clips: 0,     // descriptions those days hold
  tokens: 0,    // the server's rough estimate of what sending them costs
  zones: {},    // camera slug: its zone, where its location is not home's
};

// Days run midnight to midnight where the server is: its summaries cover
// those days, so the library's headings and every clock beside them have to
// split them there too, or a summary would sit over another day's clips.
// The server names its zone in the state message when TZ is set; without
// one this is the browser's own. Each formatter is kept, made once per zone.
let homeZone;
const formats = new Map();

// The days listed under the camera on screen, newest first.
const days = { slug: null, list: [], more: false, loading: false, busy: new Set() };

// The library view is a separate, paged read of everything on disk. It keeps
// its own list because the live feed above is only ever the recent tail.
const NO_FILTERS = { camera: "", kind: "", subject: "", q: "", since: "", until: "", starred: "" };

const lib = {
  open: false,
  items: [],            // records loaded so far, newest first
  next: null,           // cursor for the following page, or null at the end
  loading: false,
  generation: 0,        // bumped per reload, so a superseded page is dropped
  span: null,           // the archive's oldest and newest stamps, for the date picker
  filters: { ...NO_FILTERS },
  viewing: null,        // index into items, or null when the viewer is closed
  closing: false,       // the viewer is on its way out through history.back()
  stale: false,         // the archive moved on while this view was closed
};

// --------------------------------------------------------------- preferences

// Choices that belong to this browser rather than to the server: a wall
// display wants different things from a phone. Storage can be missing or
// refuse (private windows), and nothing here is worth failing over.
const PREFS_KEY = "blynky.";
const prefs = {
  follow: loadPref("follow", true),
  peopleOnly: loadPref("peopleOnly", false),
  theme: loadPref("theme", "auto"),
  notify: loadPref("notify", false),
  wake: loadPref("wake", false),
  sound: loadPref("sound", false),
  ntfyHours: loadPref("ntfyHours", "8"),
};

function loadPref(name, fallback) {
  try {
    const raw = localStorage.getItem(PREFS_KEY + name);
    if (raw === null) return fallback;
    if (typeof fallback === "boolean") return raw === "true";
    return raw;
  } catch (err) {
    return fallback;
  }
}

function savePref(name, value) {
  prefs[name] = value;
  try {
    localStorage.setItem(PREFS_KEY + name, String(value));
  } catch (err) {
    // Remembered for this page only, then.
  }
}

// ---------------------------------------------------------------- rendering

function icon(name, className = "icon") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", className);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

function pill(text, extra) {
  const span = document.createElement("span");
  span.className = extra ? `pill ${extra}` : "pill";
  span.textContent = text;
  return span;
}

function cameraCard(camera) {
  const card = document.createElement("article");
  card.className = "card";
  card.dataset.name = camera.name;

  const thumb = document.createElement("div");
  thumb.className = "thumb";
  if (camera.image) {
    const img = document.createElement("img");
    img.src = mediaUrl(camera.image);
    img.alt = "";
    thumb.append(img);
  } else {
    const ph = document.createElement("div");
    ph.className = "placeholder";
    ph.textContent = "no image yet";
    thumb.append(ph);
  }

  // A disarmed sync module reports no motion at all, and an offline camera
  // cannot take a picture; both would otherwise just look quiet.
  const flags = document.createElement("div");
  flags.className = "flags";
  if (!camera.armed) flags.append(pill("Disarmed", "warn"));
  if (camera.online === false) flags.append(pill("Offline", "bad"));
  if (flags.childElementCount) thumb.append(flags);

  // Blink only stores a new thumbnail when something asks for one, so a still
  // can be months old. Say how old it is rather than implying it is live.
  if (camera.captured) {
    const age = pill(relAge(camera.captured), "age");
    if (ageSeconds(camera.captured) > 3600) age.classList.add("stale");
    age.title = `Taken ${fullTime(camera.captured, zoneOf(camera))}`;
    thumb.append(age);
  }

  thumb.append(snapButton(camera));

  const foot = document.createElement("div");
  foot.className = "card-foot";

  // The name is the card's one real button, stretched over the whole card,
  // so the card can be reached and opened from the keyboard.
  const name = document.createElement("button");
  name.type = "button";
  name.className = "name card-open";
  name.textContent = camera.name;
  if (camera.sync) name.title = `${camera.name} - ${camera.sync}`;

  const meta = document.createElement("span");
  meta.className = "meta";
  if (camera.last_event) {
    meta.textContent = friendlyTime(camera.last_event.stamp, zoneOf(camera));
    meta.title = `Last motion ${fullTime(camera.last_event.stamp, zoneOf(camera))}`;
  }

  foot.append(name, meta);

  // What the last motion was, so the grid alone answers "anything worth
  // opening?" without opening every camera.
  const last = camera.last_event;
  if (last) {
    const line = document.createElement("span");
    line.className = "last";
    if (last.who && last.who.length) {
      const who = document.createElement("span");
      who.className = last.who_confidence === "confirmed" ? "tl-who sure" : "tl-who";
      who.textContent = last.who.join(" & ");
      line.append(who);
    }
    if (last.summary) line.append(...describe(last.summary));
    else line.append(last.state === "describing" ? "Describing…" : "No description");
    line.title = last.summary || "";
    foot.append(line);
  }

  card.append(thumb, foot);
  card.addEventListener("click", () => transition(() => isolate(camera.name)));
  return card;
}

function snapButton(camera) {
  const button = document.createElement("button");
  button.type = "button";
  const busy = state.snapping.has(camera.name);
  button.className = busy ? "snap working" : "snap";
  button.disabled = busy || !camera.online;
  button.append(icon("shutter"), busy ? "Taking…" : "Refresh");
  button.title = camera.online
    ? "Wake this camera and take a new picture"
    : "Camera is offline";
  button.setAttribute("aria-label", `${button.title}: ${camera.name}`);
  // The card itself opens the detail view; the button must not.
  button.addEventListener("click", (e) => {
    e.stopPropagation();
    snap(camera.name);
  });
  return button;
}

// Waking a camera costs battery, so a new still is only ever taken when
// someone asks for one.
async function snap(name) {
  if (state.snapping.has(name)) return;
  state.snapping.add(name);
  refreshCamera(name);

  try {
    const result = await post("/api/snap", { camera: name });
    state.snapping.delete(name);
    if (result.status === "ok" && result.camera) {
      state.cameras.set(name, result.camera);
      if (state.selected === name) isolate(name, null, true);
    } else if (result.status !== "ok") {
      showMessage(`Could not refresh ${name}`, result.message || "Blink said no.");
    }
  } catch (err) {
    state.snapping.delete(name);
    showMessage(`Could not refresh ${name}`, "The server is unreachable.");
  }
  refreshCamera(name);
}

function refreshCamera(name) {
  const camera = state.cameras.get(name);
  if (camera) updateCard(camera);
  if (state.selected === name) renderDetailTools();
}

function renderGrid() {
  const grid = el("grid");
  // Until the server has said it is watching, an empty list means "not
  // heard yet", so the placeholders stay.
  if (!state.cameras.size && state.status !== "watching") return;
  grid.setAttribute("aria-busy", "false");
  if (!state.cameras.size) {
    const empty = document.createElement("p");
    empty.className = "grid-empty";
    empty.textContent = "Blink has not reported any cameras yet.";
    grid.replaceChildren(empty);
    return;
  }
  grid.replaceChildren(...[...state.cameras.values()].map(cameraCard));
}

function updateCard(camera) {
  const card = document.querySelector(`.card[data-name="${cssEscape(camera.name)}"]`);
  if (!card) {
    renderGrid();
    return;
  }
  const focused = card.contains(document.activeElement);
  const fresh = cameraCard(camera);
  card.replaceWith(fresh);
  // Redrawing a card must not throw keyboard focus back to the top.
  if (focused) fresh.querySelector(".card-open").focus({ preventScroll: true });
}

// ------------------------------------------------------------- detail panel

function isolate(name, event, live) {
  const camera = state.cameras.get(name);
  if (!camera) return;
  // Going from one camera to another replaces the history entry; arriving
  // from the grid or the library adds one, so Back returns there.
  const fromDetail = state.selected !== null && !lib.open;
  // The library covers the same screen area, so leave it before taking over.
  if (lib.open) closeLibrary({ quiet: true });

  state.selected = name;
  state.showingClip = false;
  // A caller that knows which picture it wants says so. A plain click on a
  // card asks for whatever that card is showing, and "source" is the server's
  // record of which picture that is: a still someone asked for, or a frame cut
  // out of the last clip. Defaulting to the event instead would answer a
  // refresh by opening a clip from hours ago.
  state.showingLive =
    live === undefined && !event ? camera.source === "snapshot" : Boolean(live);

  // Prefer the event that was just described; fall back to the camera's
  // most recent one, then to the live still.
  const shown = state.showingLive ? null : event || camera.last_event;

  el("detail-name").textContent = name;
  // Which Blink system it is in: arming is per system, so it matters.
  el("detail-system").textContent = camera.sync || "";
  const stamp = el("detail-stamp");
  stamp.textContent = shown
    ? friendlyTime(shown.stamp, zoneOf(camera))
    : camera.captured
      ? `still, ${relAge(camera.captured)}`
      : "still";
  stamp.title = shown ? fullTime(shown.stamp, zoneOf(camera)) : "";

  const img = el("detail-image");
  const video = el("detail-video");
  const toggle = el("toggle-media");

  img.src = mediaUrl((shown && shown.image) || camera.image);
  img.alt = shown ? `${name} at ${fullTime(shown.stamp, zoneOf(camera))}` : `${name}, latest still`;
  img.hidden = false;
  video.hidden = true;
  video.pause();
  video.removeAttribute("src");

  if (shown && shown.clip) {
    toggle.hidden = false;
    toggle.textContent = "Play clip";
    toggle.onclick = () => toggleMedia(shown.clip);
  } else if (state.showingLive && camera.last_event) {
    // Looking at the newer still, but the last event is still worth one
    // click. Switching to it brings its own description along, which playing
    // the clip in place under this still's caption would not.
    toggle.hidden = false;
    toggle.textContent = "Last motion";
    toggle.onclick = () => isolate(name, camera.last_event);
  } else {
    toggle.hidden = true;
    toggle.onclick = null;
  }
  el("stage-play").hidden = !(shown && shown.clip);

  const download = el("detail-download");
  const media = mediaUrl((shown && (shown.clip || shown.image)) || camera.image);
  download.hidden = !media;
  if (media) download.href = media;
  else download.removeAttribute("href");

  const names = [...state.cameras.keys()];
  el("detail-count").textContent =
    names.length > 1 ? `${names.indexOf(name) + 1} / ${names.length}` : "";
  el("detail-prev").disabled = names.length < 2;
  el("detail-next").disabled = names.length < 2;

  renderDetailTools();
  renderSummary(shown, camera);
  showDays(camera.slug);

  // Which row to mark as the one on screen, and the rows themselves.
  state.shownId = shown ? shown.id : null;
  renderDetailTimeline(name);
  loadCameraTimeline(name);

  el("home").hidden = true;
  el("detail").hidden = false;
  renderTabs();
  // Looking at the camera answers its popup.
  dismissToast(`motion:${name}`);
  syncHistory(fromDetail ? "replace" : "push");
  if (!fromDetail) window.scrollTo(0, 0);
}

// The cameras are in the order the server lists them, which is the grid's
// order too, and stepping off either end wraps around.
function stepCamera(delta) {
  const names = [...state.cameras.keys()];
  if (!state.selected || names.length < 2) return;
  const at = names.indexOf(state.selected);
  isolate(names[(at + delta + names.length) % names.length]);
}

function renderDetailTools() {
  const camera = state.cameras.get(state.selected);
  const button = el("detail-snap");
  const sceneButton = el("detail-scene");
  sceneButton.hidden = !(camera && state.sceneMemory && camera.slug);
  if (camera) sceneButton.onclick = () => openScene(camera.slug, camera.name);
  if (!camera) {
    button.hidden = true;
    return;
  }
  const busy = state.snapping.has(camera.name);
  button.hidden = false;
  button.disabled = busy || !camera.online;
  button.textContent = busy ? "Taking…" : "New picture";
  button.onclick = () => snap(camera.name);
}

function toggleMedia(clipUrl) {
  const img = el("detail-image");
  const video = el("detail-video");
  const toggle = el("toggle-media");

  state.showingClip = !state.showingClip;
  el("stage-play").hidden = state.showingClip;
  if (state.showingClip) {
    video.src = mediaUrl(clipUrl);
    video.hidden = false;
    img.hidden = true;
    toggle.textContent = "Show still";
    video.play().catch(() => {
      // Autoplay can be blocked; the controls are there either way.
    });
  } else {
    video.pause();
    video.hidden = true;
    img.hidden = false;
    toggle.textContent = "Play clip";
  }
}

function renderSummary(event, camera) {
  const box = el("summary");
  box.classList.remove("pending", "empty");

  if (!event) {
    box.classList.add("empty");
    // A still has nothing to describe, but saying there is no motion event
    // would be a lie whenever the camera has one waiting behind the button.
    box.textContent =
      camera && camera.last_event
        ? `Latest still. The last motion was ${friendlyTime(camera.last_event.stamp, zoneOf(camera)).toLowerCase()}.`
        : "No motion event recorded for this camera yet.";
    return;
  }
  if (event.state === "describing") {
    box.classList.add("pending");
    box.textContent = "Describing…";
    return;
  }
  if (!event.summary) {
    box.classList.add("empty");
    box.textContent = "No description available for this event.";
    return;
  }
  box.replaceChildren(...describe(event.summary));
}

function stopDetailVideo() {
  const video = el("detail-video");
  video.pause();
  video.removeAttribute("src");
}

function backToGrid() {
  const was = state.selected;
  state.selected = null;
  stopDetailVideo();
  el("detail").hidden = true;
  el("home").hidden = false;
  renderTabs();
  syncHistory("push");
  // Land back on the card that was open, for anyone moving by keyboard.
  if (was) {
    const card = document.querySelector(`.card[data-name="${cssEscape(was)}"] .card-open`);
    if (card) card.focus({ preventScroll: true });
  }
}

function renderTabs() {
  const [on, off] = lib.open
    ? [el("open-library"), el("tab-cameras")]
    : [el("tab-cameras"), el("open-library")];
  on.setAttribute("aria-current", "page");
  off.removeAttribute("aria-current");
}

// ----------------------------------------------------------------- timeline

// Two lists, one renderer: what has moved lately across every camera, under
// the grid, and one camera's own history, under its picture. Both are motion
// only - a still nobody has looked at is library material, not activity.

// Words that mean a human being. Highlighting them lets a list of events be
// scanned for the ones worth opening: most of what these cameras notice is
// animals, vehicles and weather, and those read the same as anything else.
// The optional first group is why "no people, animals or vehicles visible" -
// the model's way of saying the clip was empty - is matched but left plain:
// highlighting it would say the exact opposite. It is captured rather than
// looked behind for, which every browser can parse.
const PEOPLE =
  /(\b(?:no|without)\s+)?\b(?:persons?|people|man|men|woman|women|child(?:ren)?|kids?|boys?|girls?|someone|somebody|individuals?|adults?)\b/gi;

// textContent, except the words above come out wrapped. Built out of nodes
// rather than innerHTML: a description is model output, and it is text.
function describe(text) {
  const parts = [];
  let at = 0;
  for (const match of text.matchAll(PEOPLE)) {
    if (match.index > at) parts.push(document.createTextNode(text.slice(at, match.index)));
    if (match[1]) {
      parts.push(document.createTextNode(match[0]));
    } else {
      const who = document.createElement("mark");
      who.textContent = match[0];
      parts.push(who);
    }
    at = match.index + match[0].length;
  }
  if (at < text.length) parts.push(document.createTextNode(text.slice(at)));
  return parts;
}

// A record's tags as chips. `names` is false where the row already leads
// with who was recognised, so the name is not said twice. With `onPick`, each
// chip is a button that filters by its tag; without, it is just a label,
// because the row it sits in is already the thing to click.
function tagChips(record, { names = true, onPick = null } = {}) {
  const box = document.createElement("span");
  box.className = "tags";
  const people = new Set((record.who || []).map(tagForName));
  for (const tag of record.tags || []) {
    const person = people.has(tag);
    if (person && !names) continue;
    const chip = document.createElement(onPick ? "button" : "span");
    chip.className = person ? "tag person" : "tag";
    if (person && record.who_confidence !== "confirmed") {
      chip.classList.add("guess");
      chip.title = "Recognised by the model - a guess, not a certainty";
    }
    chip.textContent = `#${tag}`;
    if (onPick) {
      chip.type = "button";
      chip.title = chip.title || `Show everything tagged #${tag}`;
      chip.addEventListener("click", (e) => {
        e.stopPropagation();
        onPick(tag);
      });
    }
    box.append(chip);
  }
  return box.childElementCount ? box : null;
}

// The same slug the server files a name's tag under: lowercase, and anything
// that is not a letter or digit collapsed to a hyphen.
function tagForName(name) {
  return name
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

// "#dog #delivery front door": the tags it names, and the text left over.
// Mirrors library.split_search on the server.
function splitSearch(q) {
  const tags = [];
  const words = [];
  for (const word of (q || "").toLowerCase().split(/\s+/).filter(Boolean)) {
    if (word.startsWith("#")) {
      if (word.length > 1) tags.push(word.slice(1));
    } else {
      words.push(word);
    }
  }
  return { tags, text: words.join(" ") };
}

// Rows and tiles are list items rather than buttons, so they are given the
// keyboard behaviour of one.
function activatable(node, open) {
  node.tabIndex = 0;
  node.addEventListener("click", open);
  node.addEventListener("keydown", (e) => {
    if (e.target !== node) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      open();
    }
  });
}

// `burst`, when given, makes this the one row standing for several clips:
// { newest, count, key, open, current }.
function timelineRow(record, withCamera, open, burst) {
  const row = document.createElement("li");
  const current = burst ? burst.current : record.id === state.shownId;
  row.className = current ? "tl-row current" : "tl-row";
  row.dataset.id = record.id;

  const picture = record.thumb || record.image;
  if (picture) {
    const thumb = document.createElement("img");
    thumb.className = "tl-thumb";
    thumb.src = mediaUrl(picture);
    thumb.alt = "";
    thumb.loading = "lazy";
    row.append(thumb);
  } else {
    const thumb = document.createElement("span");
    thumb.className = "tl-thumb";
    thumb.append(icon(record.clip ? "play" : "shutter"));
    row.append(thumb);
  }

  const meta = document.createElement("span");
  meta.className = "tl-meta";
  // A burst is dated by its newest clip, which is where it sits in the list.
  const stamp = burst ? burst.newest.stamp : record.stamp;
  const time = document.createElement("time");
  time.className = "tl-time";
  time.dateTime = stamp;
  time.textContent = friendlyTime(stamp, zoneOf(record));
  time.title = fullTime(stamp, zoneOf(record));
  // The time and, for a burst, its clip count share the time's column.
  const when = document.createElement("span");
  when.className = "tl-when";
  when.append(time);
  meta.append(when);

  if (withCamera) {
    const name = document.createElement("span");
    name.className = "tl-camera";
    name.textContent = record.camera;
    meta.append(name);
  }
  row.append(meta);

  const text = document.createElement("span");
  const describing = record.state === "describing";
  text.className = record.summary ? "tl-text" : `tl-text ${describing ? "pending" : "empty"}`;
  // A recognised name leads the row: it is the thing being scanned for, and
  // it stays hedged so nobody reads a guess as a fact.
  if (record.who && record.who.length) {
    const name = document.createElement("span");
    name.className = "tl-who";
    name.textContent = record.who.join(" & ");
    name.title =
      record.who_confidence === "confirmed"
        ? "Confirmed by hand"
        : record.who_confidence
          ? `Probably - ${record.who_confidence} confidence`
          : "A guess, not a certainty";
    if (record.who_confidence === "confirmed") name.className = "tl-who sure";
    text.append(name, document.createTextNode(" "));
  }
  if (record.summary) text.append(...describe(record.summary));
  else text.append(describing ? "Describing…" : "No description");
  // Under the text rather than in it: the text is clamped to two lines and
  // would cut them off. One cell either way, so the row's grid is unchanged.
  const chips = tagChips(record, { names: false });
  if (chips) {
    const body = document.createElement("span");
    body.className = "tl-body";
    body.append(text, chips);
    row.append(body);
  } else {
    row.append(text);
  }

  if (burst) {
    row.dataset.burst = burst.key;
    const more = document.createElement("button");
    more.type = "button";
    more.className = "tl-burst";
    more.setAttribute("aria-expanded", String(burst.open));
    more.title = burst.open ? "Fold these clips back into one row" : "Show every clip";
    more.append(`${burst.count} clips`, icon("next", "icon chevron"));
    more.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleBurst(burst.key);
    });
    when.append(more);
  }

  activatable(row, open);
  return row;
}

// ------------------------------------------------------------------ bursts

// Someone walking past sets a camera off several times, so one visit is a
// run of clips. Measured on this archive, clips from one camera never start
// within 15 seconds of each other and the gaps pile up through the first two
// minutes before settling into a background rate, so a clip that follows the
// previous one within that is taken as the same visit. The chain can run on:
// a camera facing a swaying branch for an hour is one row, which is the point.
const BURST_SECONDS = 120;

// Bursts someone has opened out, by their oldest clip's id - the one member
// that never changes as a burst grows.
const openBursts = new Set();

// Newest-first records into newest-first groups, one camera per group. Other
// cameras' clips may fall in between; a burst is still one row, placed at its
// newest clip.
function groupBursts(records) {
  const groups = [];
  const latest = new Map(); // camera -> the group its next-older clip may join
  for (const record of records) {
    const at = new Date(record.stamp).getTime();
    const group = latest.get(record.camera);
    if (group && group.oldestAt - at <= BURST_SECONDS * 1000) {
      group.members.push(record);
      group.oldestAt = at;
    } else {
      const fresh = { members: [record], oldestAt: at };
      groups.push(fresh);
      latest.set(record.camera, fresh);
    }
  }
  return groups;
}

// The clip that stands for a burst: the first one with a person in it, as
// that is what anyone scanning the list is looking for; failing that, the
// first described one, which shows what arrived rather than what was left.
function burstLead(members) {
  const oldestFirst = [...members].reverse();
  return (
    oldestFirst.find((m) => (m.subjects || []).includes("person")) ||
    oldestFirst.find((m) => m.summary) ||
    members[0]
  );
}

function burstRows(records, withCamera, openFor) {
  const rows = [];
  for (const { members } of groupBursts(records)) {
    if (members.length === 1) {
      rows.push(timelineRow(members[0], withCamera, openFor(members[0])));
      continue;
    }
    const key = members[members.length - 1].id;
    const lead = burstLead(members);
    const open = openBursts.has(key);
    rows.push(
      timelineRow(lead, withCamera, openFor(lead), {
        newest: members[0],
        count: members.length,
        key,
        open,
        // Folded, the row stands for all of them; open, each marks itself.
        current: !open && members.some((m) => m.id === state.shownId),
      })
    );
    if (open) {
      for (const member of members) {
        const row = timelineRow(member, withCamera, openFor(member));
        row.classList.add("member");
        rows.push(row);
      }
    }
  }
  return rows;
}

function toggleBurst(key) {
  if (openBursts.has(key)) openBursts.delete(key);
  else openBursts.add(key);
  renderTimeline();
  if (state.selected) renderDetailTimeline(state.selected);
  // Redrawing replaced the button that was pressed; hand focus to its twin.
  const button = document.querySelector(
    `#${state.selected ? "detail-timeline" : "timeline"} [data-burst="${cssEscape(key)}"] .tl-burst`
  );
  if (button) button.focus({ preventScroll: true });
}

// The lists are keyed by camera and by whether people are being filtered for,
// so switching the toggle back and forth does not refetch what is already
// held. An empty camera means the shared list under the grid.
function feedKey(camera) {
  return `${camera || ""}|${state.peopleOnly ? "person" : ""}`;
}

// A record with no subjects at all has not been described yet. Hiding those
// would make a live event vanish for a minute and then reappear, so the
// filter only removes what is known to have no person in it.
function hasPerson(record) {
  return !record.subjects || record.subjects.includes("person");
}

// Unfiltered, the list under the grid is the feed the page was handed on
// load - already in memory, and free. Filtered, it has to come from the
// archive: 25 recent events might hold only three with a person in them.
function timelineRows() {
  if (!state.peopleOnly) return state.events;
  return state.feeds.get(feedKey("")) || null;
}

function renderTimeline() {
  const held = timelineRows();
  const rows = (held || []).slice(0, state.timeline);
  el("timeline-list").replaceChildren(
    ...burstRows(rows, true, (record) => () =>
      transition(() => isolate(record.camera, record))
    )
  );
  el("timeline-empty").hidden = rows.length > 0 || !Array.isArray(held);
  el("timeline-empty").textContent = state.peopleOnly
    ? "No recent motion with a person in it."
    : "Nothing has moved yet.";
  el("timeline-note").textContent = rows.length ? `last ${rows.length}` : "";
}

// Both checkboxes drive one state, so the two lists can never disagree about
// what they are showing.
async function setPeopleOnly(on) {
  state.peopleOnly = Boolean(on);
  savePref("peopleOnly", state.peopleOnly);
  el("timeline-people").checked = state.peopleOnly;
  el("detail-timeline-people").checked = state.peopleOnly;
  renderTimeline();
  if (state.selected) renderDetailTimeline(state.selected);
  await Promise.all([
    state.peopleOnly ? loadTimelineFeed("") : Promise.resolve(),
    state.selected ? loadTimelineFeed(state.selected) : Promise.resolve(),
  ]);
}

function renderDetailTimeline(name) {
  const held = state.feeds.get(feedKey(name));
  const rows = (held || []).slice(0, state.timeline);
  el("detail-timeline-list").replaceChildren(
    ...burstRows(rows, false, (record) => () => isolate(name, record))
  );
  // Null means the fetch is still out. Saying "no motion recorded" before the
  // answer arrives would be a guess, and usually the wrong one.
  el("detail-timeline-empty").hidden = rows.length > 0 || !Array.isArray(held);
  el("detail-timeline-empty").textContent = state.peopleOnly
    ? "No motion with a person in it for this camera."
    : "No motion recorded for this camera yet.";
  el("detail-timeline-note").textContent = rows.length ? `last ${rows.length}` : "";
}

async function loadCameraTimeline(name) {
  if (state.cameras.has(name)) await loadTimelineFeed(name);
}

// One fetch for either list: the shared one when camera is empty, otherwise
// that camera's own. A camera's timeline comes off the archive rather than
// the shared feed because that feed holds the last few events across every
// camera at once, which for a quiet camera can be none of them.
async function loadTimelineFeed(camera) {
  const key = feedKey(camera);
  if (state.feeds.has(key)) return;
  // Claim the slot before awaiting. isolate() runs again on every socket
  // message, and each run would otherwise start a request of its own.
  state.feeds.set(key, null);

  const slug = camera ? (state.cameras.get(camera) || {}).slug : null;
  if (camera && !slug) {
    state.feeds.delete(key);
    return;
  }
  const params = new URLSearchParams({ kind: "motion", limit: state.timeline });
  if (slug) params.set("camera", slug);
  if (state.peopleOnly) params.set("subject", "person");

  try {
    const page = await getJSON(`/api/library?${params}`);
    state.feeds.set(key, page.events || []);
  } catch (err) {
    // Leave nothing behind, so asking again tries afresh.
    state.feeds.delete(key);
    return;
  }
  if (!camera) renderTimeline();
  else if (state.selected === camera) renderDetailTimeline(camera);
}

// A description landing later belongs on the entry already there; a new event
// goes on top. Either way the list stays capped at what the timeline shows.
function recordEvent(list, event) {
  const at = list.findIndex((item) => item.id === event.id);
  if (at >= 0) {
    list[at] = { ...list[at], ...event };
    return list;
  }
  // Insert where the stamp belongs rather than at the front. Live motion is
  // newest and lands at the top either way, but a description finishing for a
  // clip captured weeks ago must not push it to the head of "recent motion".
  const when = new Date(event.stamp);
  const before = list.findIndex((item) => new Date(item.stamp) < when);
  if (before >= 0) list.splice(before, 0, event);
  else if (list.length < state.timeline) list.push(event);
  if (list.length > state.timeline) list.length = state.timeline;
  return list;
}

// Fold one event into every list that should be holding it: the in-memory
// feed, and whichever fetched lists it belongs to. An event with no person
// belongs in no people-only list, which is the one case a plain merge would
// get wrong.
function mergeIntoFeeds(event) {
  recordEvent(state.events, event);
  for (const [key, held] of state.feeds) {
    if (!Array.isArray(held)) continue;
    const [camera, subject] = key.split("|");
    if (camera && camera !== event.camera) continue;
    if (subject && !hasPerson(event)) continue;
    recordEvent(held, event);
  }
}

// A description that landed on a clip captured long ago. It belongs on
// whatever row is already showing that event, and in any list it now
// qualifies for, but nothing about it is news: no card flashes, no camera is
// opened, and recordEvent files it by its own stamp, not at the top.
function updateEventInPlace(event) {
  mergeIntoFeeds(event);
  renderTimeline();
  if (state.selected) renderDetailTimeline(state.selected);
  if (state.shownId === event.id) {
    renderSummary(event, state.cameras.get(event.camera));
  }
}

// ------------------------------------------------------------------ library

async function openLibrary() {
  lib.open = true;
  // The camera that was open is left behind, and so is anything it was
  // playing: a clip carrying on unseen behind the archive is just noise.
  state.selected = null;
  stopDetailVideo();
  el("home").hidden = true;
  el("detail").hidden = true;
  el("library").hidden = false;
  renderTabs();
  syncHistory("push");
  loadStats();
  refreshBackfill();
  loadPeople();
  // Coming back to a view that has fallen behind has to refetch; coming back
  // to one that is still current keeps its pages, and its scroll position.
  if (!lib.items.length || lib.stale) await reloadLibrary();
}

// Open the library already narrowed down, e.g. to the camera on screen.
function openLibraryWith(filters) {
  const next = { ...NO_FILTERS, ...filters };
  if (!sameFilters(next, lib.filters)) {
    lib.filters = next;
    lib.stale = true;
  }
  setFilterControls();
  return openLibrary();
}

function sameFilters(a, b) {
  return Object.keys(NO_FILTERS).every((key) => (a[key] || "") === (b[key] || ""));
}

// How many saved clips still have no description, and a way to start on them.
// Hidden when there is nothing to do, which is the normal state.
async function refreshBackfill() {
  try {
    const status = await getJSON("/api/backfill");
    backfill.pending = status.pending;
    backfill.running = status.running;
  } catch (err) {
    el("describe-missing").hidden = true;
    return;
  }
  renderBackfill();
}

function renderBackfill() {
  const button = el("describe-missing");
  button.hidden = !backfill.pending;
  button.disabled = backfill.running;
  button.textContent = backfill.running
    ? `Describing ${backfill.pending}…`
    : `Describe ${backfill.pending} missing`;
}

// --------------------------------------------------------------- sync now

function renderSync() {
  const button = el("sync-now");
  const label = el("sync-label");
  button.disabled = sync.running;
  button.classList.toggle("running", sync.running);
  button.setAttribute("aria-busy", String(sync.running));
  if (sync.running) {
    label.textContent = sync.found
      ? `Syncing ${sync.saved}/${sync.found}…`
      : "Syncing…";
    return;
  }
  // Say what the last run found, since the usual answer is "nothing new" and
  // a button that silently returns to its label looks like it did nothing.
  label.textContent = sync.at
    ? sync.saved
      ? `Synced ${sync.saved} new`
      : "Nothing new"
    : "Sync now";
  button.setAttribute(
    "aria-label",
    sync.at ? `Sync now (last run: ${label.textContent.toLowerCase()})` : "Sync now"
  );
}

// A run started before this page loaded is still running on the server, so
// the button has to be told what it is looking at rather than assume idle.
async function refreshSync() {
  try {
    Object.assign(sync, await getJSON("/api/sync"));
  } catch (err) {
    return;
  }
  renderSync();
}

async function startSync() {
  if (sync.running) return;
  sync.running = true;
  sync.found = 0;
  sync.saved = 0;
  renderSync();
  try {
    const result = await post("/api/sync", {});
    if (result.status === "error") {
      sync.running = false;
      showMessage("Could not sync", result.message || "The server said no.");
    } else {
      Object.assign(sync, result);
    }
  } catch (err) {
    sync.running = false;
    showMessage("Could not sync", "The server is unreachable.");
  }
  renderSync();
}

async function startBackfill() {
  backfill.running = true;
  renderBackfill();
  try {
    const status = await post("/api/backfill", {});
    backfill.pending = status.pending;
    backfill.running = status.running;
  } catch (err) {
    backfill.running = false;
  }
  renderBackfill();
}

function closeLibrary(options = {}) {
  lib.open = false;
  closeViewerNow();
  el("library").hidden = true;
  el("home").hidden = false;
  state.selected = null;
  renderTabs();
  if (!options.quiet) syncHistory("push");
}

async function loadStats() {
  try {
    const stats = await getJSON("/api/library/stats");

    // Rebuild the camera filter from what the archive actually holds, not
    // from the cameras Blink reports now: a camera that has been removed
    // still has months of footage worth looking at.
    const select = el("filter-camera");
    const chosen = lib.filters.camera;
    select.replaceChildren();
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "All cameras";
    select.append(all);
    for (const camera of stats.cameras) {
      const option = document.createElement("option");
      option.value = camera.slug;
      option.textContent = `${camera.camera} (${camera.count})`;
      select.append(option);
    }
    select.value = chosen;

    // Every tag in use, most used first, offered as the search is typed.
    el("tag-suggestions").replaceChildren(
      ...Object.entries(stats.tags || {}).map(([tag, count]) => {
        const option = document.createElement("option");
        option.value = `#${tag}`;
        option.label = `${count} saved`;
        return option;
      }),
    );

    lib.span = { oldest: stats.oldest, newest: stats.newest };
    setUntilBounds();

    const parts = [`${stats.total} saved`];
    if (stats.stills) parts.push(`${stats.motion} motion, ${stats.stills} stills`);
    parts.push(humanBytes(stats.bytes));
    if (stats.oldest) parts.push(`since ${shortTime(stats.oldest)}`);
    el("library-stats").textContent = parts.join(" · ");
    el("starred-count").textContent = stats.starred ? String(stats.starred) : "";
  } catch (err) {
    el("library-stats").textContent = "";
  }
}

async function reloadLibrary() {
  // A page still on its way was asked for under the old filters. It is let
  // finish and thrown away, rather than blocking this one - which is what
  // happened when two filters changed in quick succession.
  lib.generation += 1;
  lib.loading = false;
  lib.items = [];
  lib.next = null;
  lib.stale = false;
  el("library-grid").replaceChildren();
  el("library-empty").hidden = true;
  await loadLibraryPage();
}

async function loadLibraryPage() {
  if (lib.loading) return;
  lib.loading = true;
  const generation = lib.generation;
  const more = el("library-more");
  more.disabled = true;
  more.textContent = "Loading…";
  el("library-grid").setAttribute("aria-busy", "true");

  const params = new URLSearchParams();
  if (lib.filters.camera) params.set("camera", lib.filters.camera);
  if (lib.filters.kind) params.set("kind", lib.filters.kind);
  if (lib.filters.subject) params.set("subject", lib.filters.subject);
  if (lib.filters.q) params.set("q", lib.filters.q);
  if (lib.filters.until) params.set("until", endOfDay(lib.filters.until, viewZone()));
  if (lib.filters.since) {
    params.set("since", new Date(homeMidnight(lib.filters.since, viewZone())).toISOString());
  }
  if (lib.filters.starred) params.set("starred", "1");
  if (lib.next) params.set("cursor", lib.next);
  params.set("limit", String(state.pageSize));

  let page = null;
  try {
    page = await getJSON(`/api/library?${params}`);
  } catch (err) {
    if (generation === lib.generation) {
      showMessage("Could not load the library", "The server is unreachable.");
    }
  }
  if (generation !== lib.generation) return;
  try {
    if (page) {
      appendLibrary(page.events || []);
      lib.next = page.next || null;
    }
  } finally {
    lib.loading = false;
    more.disabled = false;
    more.textContent = "Load more";
    el("library-grid").setAttribute("aria-busy", "false");
    renderLibraryFooter();
  }
}

function appendLibrary(records) {
  const grid = el("library-grid");
  // Day headings only make sense against what is already on screen, so the
  // last item of the previous page seeds the comparison.
  let previous = lib.items.length ? lib.items[lib.items.length - 1] : null;
  const zone = viewZone();

  for (const record of records) {
    if (!previous || dayKey(record.stamp, zone) !== dayKey(previous.stamp, zone)) {
      const heading = document.createElement("h3");
      heading.className = "day";
      heading.textContent = dayLabel(record.stamp, zone);
      heading.dataset.date = localDate(record.stamp, zone);
      grid.append(heading);
    }
    lib.items.push(record);
    grid.append(libraryTile(record));
    previous = record;
  }
  addDaySummaries();
  el("library-empty").hidden = lib.items.length > 0;
  el("library-empty").textContent = sameFilters(lib.filters, { ...NO_FILTERS, starred: "1" })
    ? "Nothing starred yet. Star a capture with the star on its tile or in the viewer."
    : hasFilters()
      ? "Nothing matches these filters."
      : "Nothing saved yet.";
}

function libraryTile(record) {
  const tile = document.createElement("article");
  tile.className = "tile";
  tile.dataset.id = record.id;
  tile.setAttribute("aria-label", `${record.camera}, ${fullTime(record.stamp, zoneOf(record))}`);

  const thumb = document.createElement("div");
  thumb.className = "tile-thumb";
  if (record.image) {
    const img = document.createElement("img");
    img.src = mediaUrl(record.thumb || record.image);
    img.alt = "";
    img.loading = "lazy";
    thumb.append(img);
  } else {
    const ph = document.createElement("div");
    ph.className = "placeholder";
    ph.textContent = record.clip ? "clip only" : "no image";
    thumb.append(ph);
  }
  if (record.clip) {
    const play = document.createElement("span");
    play.className = "play";
    play.title = "Clip";
    play.append(icon("play"));
    thumb.append(play);
  }
  thumb.append(pill(clockTime(record.stamp, zoneOf(record)), "tile-time"));
  thumb.append(starButton(record));

  const foot = document.createElement("div");
  foot.className = "tile-foot";
  const name = document.createElement("span");
  name.className = "tile-name";
  name.textContent = record.camera;
  if (record.who && record.who.length) {
    const who = document.createElement("span");
    who.className = record.who_confidence === "confirmed" ? "tl-who sure" : "tl-who";
    who.textContent = record.who.join(" & ");
    name.append(who);
  }
  const text = document.createElement("span");
  text.className = record.summary ? "tile-summary" : "tile-summary empty";
  text.textContent =
    record.summary ||
    (record.state === "describing" ? "Describing…" : "No description");
  foot.append(name, text);
  // Always a row, empty or not, so every tile stays the same height.
  const chips = tagChips(record, { names: false, onPick: toggleTag });
  foot.append(chips || Object.assign(document.createElement("span"), { className: "tags" }));

  tile.append(thumb, foot);
  // Looked up rather than baked in: a capture arriving live is inserted at the
  // front, which shifts every position after it.
  activatable(tile, () => openViewer(indexOf(record.id)));
  return tile;
}

function indexOf(id) {
  return lib.items.findIndex((item) => item.id === id);
}

// A capture that lands while the archive is open belongs at the top of it.
// Inserting one beats rebuilding: the pages already loaded stay loaded, and
// nobody reading page four is thrown back to page one.
function prependLibrary(record) {
  const grid = el("library-grid");
  const first = lib.items[0];
  if (!first) {
    appendLibrary([record]);
    return;
  }

  const tile = libraryTile(record);
  const zone = viewZone();
  if (dayKey(record.stamp, zone) === dayKey(first.stamp, zone)) {
    // The day's heading is already there, and maybe its summary; the tile
    // goes directly under them.
    let after = grid.children[1] || null;
    while (after && after.classList.contains("day-summary")) after = after.nextSibling;
    grid.insertBefore(tile, after);
  } else {
    const heading = document.createElement("h3");
    heading.className = "day";
    heading.textContent = dayLabel(record.stamp, zone);
    heading.dataset.date = localDate(record.stamp, zone);
    grid.prepend(tile);
    grid.prepend(heading);
  }

  lib.items.unshift(record);
  // Everything the viewer is tracking just moved down one.
  if (lib.viewing !== null) lib.viewing += 1;
  el("library-empty").hidden = true;
  renderLibraryFooter();
}

function renderLibraryFooter() {
  el("library-more").hidden = !lib.next;
  const end = el("library-end");
  end.hidden = Boolean(lib.next) || !lib.items.length;
  end.textContent = `${lib.items.length} shown — that is everything`;
  el("filter-clear").hidden = !hasFilters();
}

function hasFilters() {
  return !sameFilters(lib.filters, NO_FILTERS);
}

function setFilterControls() {
  // A camera the archive has not been asked about yet still has to show as
  // chosen; loadStats replaces this list with the real one.
  const select = el("filter-camera");
  const camera = lib.filters.camera;
  if (camera && ![...select.options].some((option) => option.value === camera)) {
    const option = document.createElement("option");
    option.value = camera;
    option.textContent = camera;
    select.append(option);
  }
  select.value = camera;
  el("filter-kind").value = lib.filters.kind;
  el("filter-subject").value = lib.filters.subject;
  el("filter-search").value = lib.filters.q;
  el("filter-until").value = lib.filters.until;
  el("filter-since").value = lib.filters.since;
  el("filter-starred").setAttribute("aria-pressed", String(Boolean(lib.filters.starred)));
  el("filter-clear").hidden = !hasFilters();
}

// Re-running the whole query on every keystroke would be one request per
// letter, so the search box settles first.
let searchTimer = null;

// The date picker cannot usefully offer days outside the archive, counted
// in the days the headings are in - which follow the camera chosen.
function setUntilBounds() {
  const until = el("filter-until");
  const { oldest, newest } = lib.span || {};
  until.min = oldest ? localDate(oldest, viewZone()) : "";
  until.max = newest ? localDate(newest, viewZone()) : "";
  const since = el("filter-since");
  since.min = until.min;
  since.max = until.max;
}

function applyFilters() {
  clearTimeout(searchTimer);
  lib.filters.camera = el("filter-camera").value;
  lib.filters.kind = el("filter-kind").value;
  lib.filters.subject = el("filter-subject").value;
  lib.filters.q = el("filter-search").value.trim();
  lib.filters.until = el("filter-until").value;
  lib.filters.since = el("filter-since").value;
  el("filter-starred").setAttribute("aria-pressed", String(Boolean(lib.filters.starred)));
  el("filter-clear").hidden = !hasFilters();
  syncHistory("replace");
  setUntilBounds();
  reloadLibrary();
}

function toggleStarredFilter() {
  lib.filters.starred = lib.filters.starred ? "" : "1";
  applyFilters();
}

// ------------------------------------------------------------------ starring

// The star on a tile: always shown once starred, otherwise on hover - and
// always on a touch screen, which has no hover to reveal it.
function starButton(record) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "tile-star star-btn";
  button.append(icon("star"));
  setStar(button, record.starred);
  button.addEventListener("click", (e) => {
    // The tile itself opens the viewer; the star must not.
    e.stopPropagation();
    toggleStar(record.id);
  });
  button.addEventListener("keydown", (e) => e.stopPropagation());
  return button;
}

function setStar(button, starred) {
  button.setAttribute("aria-pressed", String(Boolean(starred)));
  button.setAttribute("aria-label", starred ? "Unstar" : "Star");
  button.title = starred ? "Starred - kept whatever its age. Click to unstar" : "Star";
}

// Flip the star at once and tell the server; put it back if that fails. The
// server's broadcast then reaches every other open page.
async function toggleStar(id) {
  const at = indexOf(id);
  if (at < 0) return;
  const record = lib.items[at];
  const starred = !record.starred;
  applyStar({ ...record, starred });
  try {
    const response = await apiFetch(`/api/library/event/${encodeURIComponent(id)}/star`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ starred }),
    });
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    applyStar(await response.json());
  } catch (err) {
    applyStar({ ...record, starred: !starred });
    showMessage(
      starred ? "Could not star this capture" : "Could not unstar this capture",
      "The server is unreachable."
    );
  }
}

// A star changed, here or on another page. Unstarring under the Starred
// filter leaves the tile in place, so a slip is one click to undo; it is
// gone on the next reload.
function applyStar(record) {
  const at = indexOf(record.id);
  if (at < 0) {
    // Starred somewhere this page has not loaded: it belongs in a starred
    // list, but in date order, which a reload gets right.
    if (lib.filters.starred) lib.stale = true;
    return;
  }
  lib.items[at].starred = record.starred;
  const tile = document.querySelector(`.tile[data-id="${cssEscape(record.id)}"] .tile-star`);
  if (tile) setStar(tile, record.starred);
  if (lib.viewing === at) setStar(el("viewer-star"), record.starred);
  if (lib.open) loadStats();
}

// A question in plain words, turned into the filters above by the vision
// model. The filters are then just filters: shown, and changeable.
async function askLibrary() {
  const input = el("filter-search");
  const question = input.value.trim().replace(/\?+$/, "").trim();
  if (!question) {
    input.focus();
    return;
  }
  const button = el("filter-ask");
  button.disabled = true;
  button.textContent = "Asking…";
  let body;
  try {
    body = await post("/api/library/ask", {
      question,
      zone: homeZone || Intl.DateTimeFormat().resolvedOptions().timeZone || "",
    });
  } catch (err) {
    body = { status: "error", message: "The server is unreachable." };
  }
  button.disabled = false;
  button.textContent = "Ask";
  if (body.status !== "ok") {
    showMessage("Could not answer that", body.message || "The server said no.");
    return;
  }
  const f = body.filters || {};
  lib.filters = {
    ...NO_FILTERS,
    camera: f.camera || "",
    subject: f.subject || "",
    q: f.q || "",
    since: f.since || "",
    until: f.until || "",
    starred: f.starred || "",
  };
  setFilterControls();
  syncHistory("replace");
  setUntilBounds();
  reloadLibrary();
}

function clearFilters() {
  lib.filters = { ...NO_FILTERS };
  setFilterControls();
  syncHistory("replace");
  reloadLibrary();
}

// Add a tag to the search, or take it back out if it is already there.
// `only` keeps it rather than toggling it off, for a chip picked in the
// viewer, where the point is always "show me more like this".
function toggleTag(tag, only = false) {
  const input = el("filter-search");
  const words = input.value.split(/\s+/).filter(Boolean);
  const term = `#${tag}`;
  const at = words.findIndex((word) => word.toLowerCase() === term);
  if (at >= 0 && !only) words.splice(at, 1);
  else if (at < 0) words.push(term);
  input.value = words.join(" ");
  applyFilters();
}

// ------------------------------------------------------------------- viewer

function openViewer(index) {
  const record = lib.items[index];
  if (!record) return;
  lib.viewing = index;

  el("viewer-camera").textContent = record.camera;
  el("viewer-stamp").textContent = fullTime(record.stamp, zoneOf(record));
  el("viewer-pos").textContent = `${index + 1} of ${lib.items.length}${lib.next ? "+" : ""}`;

  const img = el("viewer-image");
  const video = el("viewer-video");

  if (record.clip) {
    // The clip is the whole point of a motion capture; the still is only its
    // poster frame, so the video goes straight on screen ready to play.
    // Assigning src reloads the video even when the URL has not changed, so a
    // description landing mid-playback would otherwise restart the clip.
    const clip = mediaUrl(record.clip);
    if (video.getAttribute("src") !== clip) {
      video.pause();
      video.src = clip;
      if (record.image) video.poster = mediaUrl(record.image);
      else video.removeAttribute("poster");
    }
    video.hidden = false;
    img.hidden = true;
    img.removeAttribute("src");
  } else {
    video.pause();
    video.removeAttribute("src");
    video.hidden = true;
    img.src = mediaUrl(record.image);
    img.alt = `${record.camera} at ${fullTime(record.stamp, zoneOf(record))}`;
    img.hidden = false;
  }

  setStar(el("viewer-star"), record.starred);

  const download = el("viewer-download");
  download.href = mediaUrl(record.clip || record.image) || "#";
  download.hidden = !(record.clip || record.image);

  const summary = el("viewer-summary");
  summary.className = record.summary ? "viewer-summary" : "viewer-summary empty";
  if (record.summary) summary.replaceChildren(...describe(record.summary));
  else summary.textContent = "No description for this capture.";

  const tags = el("viewer-tags");
  const chips = tagChips(record, {
    onPick: (tag) => {
      closeViewerNow();
      toggleTag(tag, true);
    },
  });
  tags.replaceChildren(...(chips ? [chips] : []));
  tags.hidden = !chips;

  renderWho(record);

  el("viewer-scene-row").hidden = !(state.sceneMemory && record.slug);
  el("viewer-scene").onclick = () => openScene(record.slug, record.camera);

  el("viewer-prev").disabled = index <= 0;
  el("viewer-next").disabled = index >= lib.items.length - 1 && !lib.next;

  const dialog = el("viewer");
  if (!dialog.open) {
    showModal(dialog);
    // Its own history entry, so Back on a phone closes the viewer instead of
    // leaving the page. The address does not change: there is nothing to
    // link to that the library route does not already say.
    if (!route.applying) history.pushState({ viewer: true }, "", location.hash || "#/library");
  }
}

// ------------------------------------------------------------ known people

// Enrolled people, and their reference counts. Loaded once the library is
// opened, since that is the only place enrolling happens.
const who = { people: [], loading: false };
let whoNoteTimer = null;

async function loadPeople() {
  try {
    const data = await getJSON("/api/people");
    who.people = data.people || [];
  } catch (err) {
    who.people = [];
  }
  if (lib.viewing !== null) renderWho(lib.items[lib.viewing]);
}

// Whether this capture is even a candidate for tagging. A clip of an empty
// yard has nobody in it to name.
function taggable(record) {
  return (record.subjects || []).includes("person");
}

// How many people the model counted, when it said. Two people in one frame
// changes both the wording and what the frame is good for.
function crowded(record) {
  return (record.people_count || 0) > 1;
}

function renderWho(record) {
  const box = el("viewer-who");
  box.hidden = !taggable(record);
  if (box.hidden) return;

  const named = record.who || [];
  const confirmed = record.who_confidence === "confirmed";

  // A guess stays hedged, because the model is matching build and posture on
  // a figure a hundred-odd pixels tall. Somebody saying who it is does not.
  const guess = el("who-guess");
  guess.hidden = named.length === 0;
  guess.className = confirmed ? "who-guess confirmed" : "who-guess";
  // Cleared rather than merely hidden, so a previous capture's name cannot
  // reappear when the next one turns the line back on.
  guess.textContent = "";
  if (named.length) {
    const who_ = named.join(" and ");
    guess.textContent = confirmed
      ? `${who_} — confirmed`
      : `Looks like ${who_}${
          record.who_confidence ? ` (${record.who_confidence} confidence)` : ""
        }`;
  }

  // A guess below the bar: not shown as anyone, but worth one click to
  // settle. Yes keeps the frame as an example; no stops it being guessed.
  const suggest = el("who-suggest");
  const suggested = (record.who_suggested || []).filter((n) => !named.includes(n));
  suggest.hidden = suggested.length === 0;
  suggest.replaceChildren();
  for (const name of suggested) {
    const text = document.createElement("span");
    text.textContent = `Might be ${name}${
      record.who_suggested_confidence ? ` (${record.who_suggested_confidence} confidence)` : ""
    }?`;
    const yes = document.createElement("button");
    yes.type = "button";
    yes.className = "who-pick";
    yes.textContent = "Yes";
    yes.title = `Confirm it is ${name}, and keep this frame as an example`;
    yes.disabled = who.loading;
    yes.addEventListener("click", () => tagPerson(name, record));
    const no = document.createElement("button");
    no.type = "button";
    no.className = "who-pick";
    no.textContent = "No";
    no.title = `It is not ${name}`;
    no.disabled = who.loading;
    no.addEventListener("click", () => rejectPerson(name, record));
    suggest.append(text, yes, no);
  }

  // "Who is this?" is the wrong question of a clip with two people in it.
  el("who-label").textContent = crowded(record)
    ? `Who is in this? (${record.people_count} people)`
    : "Who is this?";

  const people = el("who-people");
  people.replaceChildren(
    ...who.people.map((person) => {
      const button = document.createElement("button");
      button.type = "button";
      const on = named.includes(person.name);
      button.className = on ? "who-pick on" : "who-pick";
      // The count is what makes a second click on the same name visibly do
      // something, rather than looking like nothing happened.
      const count = (person.references || []).length;
      button.textContent = count ? `${person.name} · ${count}` : person.name;
      button.title = crowded(record)
        ? `Note that ${person.name} is in this clip`
        : `Add this frame as an example of ${person.name} (${count} so far)`;
      button.disabled = who.loading;
      button.addEventListener("click", () => tagPerson(person.name, record));
      return button;
    })
  );
  el("who-new").disabled = who.loading;
}

function showWhoNote(text) {
  const note = el("who-note");
  note.textContent = text || "";
  note.hidden = !text;
  clearTimeout(whoNoteTimer);
  if (text) whoNoteTimer = setTimeout(() => (el("who-note").hidden = true), 6000);
}

// Tagging is also how a wrong guess gets corrected: the frame it got wrong
// becomes an example of who it actually was, so the next one is better.
async function tagPerson(name, record) {
  if (who.loading) return;
  who.loading = true;
  showWhoNote("");
  renderWho(record);

  let note = "";
  try {
    const result = await post("/api/people", { name, event: record.id });
    if (result.status !== "ok") {
      showMessage("Could not save that", result.message || "The server said no.");
    } else {
      who.people = result.people || who.people;
      // The server records the confirmation on the capture itself, so take
      // the record back from it rather than guessing at what changed here.
      if (result.event) Object.assign(record, result.event);
      note = result.note || `Saved as an example of ${name}.`;
    }
  } catch (err) {
    showMessage("Could not save that", "The server is unreachable.");
  }

  who.loading = false;
  renderWho(record);
  showWhoNote(note);
}

async function rejectPerson(name, record) {
  if (who.loading) return;
  who.loading = true;
  renderWho(record);
  let note = "";
  try {
    const result = await post(
      `/api/library/event/${encodeURIComponent(record.id)}/who`,
      { reject: name }
    );
    if (result && result.id) {
      Object.assign(record, result);
      note = `Noted: not ${name}.`;
    } else {
      showMessage("Could not save that", (result && result.message) || "The server said no.");
    }
  } catch (err) {
    showMessage("Could not save that", "The server is unreachable.");
  }
  who.loading = false;
  renderWho(record);
  showWhoNote(note);
}

// Asked for in a dialog of its own rather than window.prompt(), which some
// browsers suppress and which cannot be styled or cancelled cleanly.
function newPerson() {
  const record = lib.viewing === null ? null : lib.items[lib.viewing];
  if (!record) return;
  const dialog = el("name-dialog");
  const input = el("name-input");
  input.value = "";
  dialog.returnValue = "";
  dialog.onclose = () => {
    const name = input.value.trim();
    if (dialog.returnValue === "ok" && name) tagPerson(name, record);
  };
  showModal(dialog);
  input.focus();
}

// Server settings: what used to mean editing the environment or .env. Saved
// to settings.env in the data folder, where they win over both, and applied
// when the server restarts. Secrets never come back from the server - only
// whether each is set - so an empty secret field means "leave it".
const serverSettings = {
  data: null,
  changes: new Map(),
  resets: new Set(),
  // The vision providers being edited, in order, and whether that differs
  // from what the server has: null until changed, "reset" to forget them.
  providers: [],
  providersEdit: null,
  // How each running provider has been doing, by id, from the server.
  status: {},
};

const TASK_LABELS = {
  describe: "Descriptions",
  identify: "Identification",
  summarize: "Daily summaries",
  scenes: "Scene learning",
};

async function openServerSettings() {
  hideMenu();
  const dialog = el("server-settings");
  el("ss-groups").replaceChildren();
  setSettingsStatus("Loading…");
  showModal(dialog);
  try {
    serverSettings.data = await getJSON("/api/settings");
  } catch (err) {
    setSettingsStatus("Could not load the settings.", true);
    return;
  }
  resetSettingsEdits();
  renderServerSettings();
  refreshProviderStatus();
  clearInterval(serverSettings.statusTimer);
  serverSettings.statusTimer = setInterval(() => {
    if (dialog.open) refreshProviderStatus();
    else clearInterval(serverSettings.statusTimer);
  }, 15000);
}

async function refreshProviderStatus() {
  try {
    const body = await getJSON("/api/providers/status");
    serverSettings.status = Object.fromEntries(
      (body.providers || []).map((item) => [item.id, item])
    );
  } catch (err) {
    return;
  }
  // In place, not by redrawing the cards: that would take focus from a field
  // somebody is typing in.
  for (const item of serverSettings.providers) {
    const line = item.statusLine;
    if (!line) continue;
    line.textContent = providerStatusText(item);
    line.classList.toggle("warn", Boolean((serverSettings.status[item.id] || {}).cooling_down));
  }
}

// One line on how a provider has done since the server started.
function providerStatusText(item) {
  const stat = serverSettings.status[item.id];
  if (!item.id || !stat) return "Not in use until saved and restarted.";
  if (!stat.requests) return "No requests yet since the server started.";
  const parts = [`${stat.answered} answered`];
  if (stat.failed) parts.push(`${stat.failed} failed`);
  if (stat.unusable) parts.push(`${stat.unusable} unusable`);
  if (stat.average_seconds !== null) parts.push(`avg ${stat.average_seconds}s`);
  if (stat.last_ok) parts.push(`last answer ${clockTime(stat.last_ok)}`);
  let text = parts.join(" · ");
  if (stat.cooling_down) text += ` · skipped for another ${stat.cooling_down}s`;
  if (stat.last_error) {
    text += ` · last problem: ${stat.last_error} at ${clockTime(stat.last_error_at)}`;
  }
  return text;
}

async function testProvider(item) {
  item.testing = true;
  item.testResult = null;
  renderProviders();
  let result;
  try {
    result = await post("/api/providers/test", {
      id: item.id,
      provider: item.provider,
      url: item.url,
      model: item.model,
      api_key: item.clearKey ? "" : item.newKey,
      reasoning: item.reasoning || "",
    });
  } catch (err) {
    result = { ok: false, error: "The server is unreachable." };
  }
  item.testing = false;
  item.testResult = result.ok
    ? { ok: true, text: `OK in ${result.seconds}s: “${result.reply}”` }
    : { ok: false, text: result.error || "The test failed." };
  renderProviders();
}

function providerTasks(item, tasks) {
  const box = document.createElement("div");
  box.className = "ss-ptasks";
  const span = document.createElement("span");
  span.textContent = "Use for";
  span.title = "Leave all ticked, or none, to use it for everything.";
  box.append(span);
  const chosen = item.tasks.length ? item.tasks : tasks;
  for (const task of tasks) {
    const label = document.createElement("label");
    const box_ = document.createElement("input");
    box_.type = "checkbox";
    box_.checked = chosen.includes(task);
    box_.disabled = !serverSettings.data.editable;
    box_.addEventListener("change", () => {
      const now = new Set(item.tasks.length ? item.tasks : tasks);
      if (box_.checked) now.add(task);
      else now.delete(task);
      // All of them, or none, both mean everything: store that as empty.
      item.tasks = now.size === tasks.length ? [] : tasks.filter((t) => now.has(t));
      serverSettings.providersEdit = "list";
      refreshSettingsState();
      renderProviders();
    });
    label.append(box_, ` ${TASK_LABELS[task] || task}`);
    box.append(label);
  }
  return box;
}

function resetSettingsEdits() {
  serverSettings.changes.clear();
  serverSettings.resets.clear();
  serverSettings.providersEdit = null;
  serverSettings.providers = serverSettings.data.providers.list.map((item) => ({
    ...item,
    pause: item.pause ?? "",
    reasoning: item.reasoning || "",
    tasks: item.tasks || [],
    newKey: "",
    clearKey: false,
  }));
}

function setSettingsStatus(text, error = false) {
  const status = el("ss-status");
  status.textContent = text;
  status.classList.toggle("error", error);
}

function settingsDirty() {
  return (
    serverSettings.changes.size > 0 ||
    serverSettings.resets.size > 0 ||
    serverSettings.providersEdit !== null
  );
}

function refreshSettingsState() {
  const { data } = serverSettings;
  const dirty = settingsDirty();
  el("ss-save").disabled = !dirty || !data.editable;
  el("ss-restart").hidden = !data.restart || !data.editable;
  if (dirty) setSettingsStatus("Unsaved changes.");
  else if (data.restart) setSettingsStatus("Saved. Restart Blynky to apply.");
  else setSettingsStatus("");
}

function providersChanged() {
  serverSettings.providersEdit = "list";
  renderProviders();
  refreshSettingsState();
}

function providerInput(labelText, value, placeholder, onInput, type = "text") {
  const wrap = document.createElement("label");
  wrap.className = "ss-pfield";
  const span = document.createElement("span");
  span.textContent = labelText;
  const input = document.createElement("input");
  input.type = type;
  input.value = value;
  input.placeholder = placeholder || "";
  input.spellcheck = false;
  input.autocapitalize = "off";
  input.autocomplete = type === "password" ? "new-password" : "off";
  input.disabled = !serverSettings.data.editable;
  input.addEventListener("input", () => {
    onInput(input.value);
    serverSettings.providersEdit = "list";
    refreshSettingsState();
  });
  wrap.append(span, input);
  return wrap;
}

// Sent as reasoning_effort. A thinking model left to its default can spend
// the whole token budget reasoning and answer nothing.
function providerThinking(item, levels) {
  const wrap = document.createElement("label");
  wrap.className = "ss-pfield";
  const span = document.createElement("span");
  span.textContent = "Thinking";
  const select = document.createElement("select");
  const labels = { "": "Model default", none: "Off (none)" };
  for (const level of ["", ...levels]) {
    const option = document.createElement("option");
    option.value = level;
    option.textContent = labels[level] || level;
    select.append(option);
  }
  select.value = item.reasoning || "";
  select.disabled = !serverSettings.data.editable;
  select.title = "Off is faster and stops a thinking model running out of "
    + "tokens. Leave at Model default for a model that cannot think.";
  select.addEventListener("change", () => {
    item.reasoning = select.value;
    serverSettings.providersEdit = "list";
    refreshSettingsState();
  });
  wrap.append(span, select);
  return wrap;
}

function providerButton(text, title, onClick, disabled = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn ss-pbtn";
  button.textContent = text;
  button.title = title;
  button.setAttribute("aria-label", title);
  button.disabled = disabled || !serverSettings.data.editable;
  button.addEventListener("click", onClick);
  return button;
}

// The ordered list of vision models: each is asked in turn until one gives
// a usable answer.
function renderProviders() {
  const box = el("ss-providers");
  if (!box) return;
  const { data, providers: list } = serverSettings;
  const { defaults, kinds } = data.providers;
  const cards = list.map((item, index) => {
    const card = document.createElement("div");
    card.className = "ss-provider";

    const head = document.createElement("div");
    head.className = "ss-phead";
    const number = document.createElement("strong");
    number.textContent = index === 0 ? "1. First choice" : `${index + 1}. Fallback`;
    const kind = document.createElement("select");
    kind.setAttribute("aria-label", `Provider ${index + 1} type`);
    for (const name of kinds) {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name === "gemini" ? "gemini (deprecated)" : name;
      kind.append(option);
    }
    kind.value = item.provider;
    kind.disabled = !data.editable;
    kind.addEventListener("change", () => {
      // The old kind's defaults mean nothing to the new one.
      const before = defaults[item.provider] || {};
      if (item.url === before.url) item.url = "";
      if (item.model === before.model) item.model = "";
      item.provider = kind.value;
      providersChanged();
    });
    const move = (to) => {
      list.splice(to, 0, ...list.splice(index, 1));
      providersChanged();
    };
    head.append(
      number,
      kind,
      providerButton("↑", "Move up", () => move(index - 1), index === 0),
      providerButton("↓", "Move down", () => move(index + 1), index === list.length - 1),
      providerButton("✕", "Remove", () => {
        list.splice(index, 1);
        providersChanged();
      }, list.length === 1),
    );

    const fields = document.createElement("div");
    fields.className = "ss-pfields";
    const fallback = defaults[item.provider] || {};
    fields.append(
      providerInput("URL", item.url === fallback.url ? "" : item.url,
        fallback.url || "http://host:1234/v1", (v) => { item.url = v; }),
      providerInput("Model", item.model === fallback.model ? "" : item.model,
        fallback.model || "the id at /v1/models", (v) => { item.model = v; }),
    );
    const keyNote = item.clearKey
      ? "Will be cleared"
      : item.key_set
        ? "Set - type to replace"
        : item.provider === "gemini" ? "Required" : "Not set";
    const key = providerInput("API key", item.newKey, keyNote, (v) => {
      item.newKey = v;
      item.clearKey = false;
    }, "password");
    if (item.key_set && data.editable) {
      const clear = document.createElement("button");
      clear.type = "button";
      clear.className = "ss-reset";
      clear.textContent = item.clearKey ? "Keep key" : "Clear key";
      clear.addEventListener("click", () => {
        item.clearKey = !item.clearKey;
        item.newKey = "";
        providersChanged();
      });
      key.append(clear);
    }
    fields.append(
      key,
      providerInput("Pause (seconds)", String(item.pause ?? ""), "Default",
        (v) => { item.pause = v; }),
      providerThinking(item, data.providers.reasoning || []),
    );
    const foot = document.createElement("div");
    foot.className = "ss-pfoot";
    const stat = document.createElement("p");
    stat.className = "ss-pstatus";
    const cooling = (serverSettings.status[item.id] || {}).cooling_down;
    stat.classList.toggle("warn", Boolean(cooling));
    stat.textContent = providerStatusText(item);
    item.statusLine = stat;
    const test = providerButton(
      item.testing ? "Testing…" : "Test",
      "Send this provider one picture now, as entered here",
      () => testProvider(item),
      item.testing,
    );
    // Testing changes nothing, so it is allowed even when settings are read-only.
    test.disabled = Boolean(item.testing);
    foot.append(stat, test);
    card.append(head);
    if (item.provider === "gemini") {
      const dep = document.createElement("p");
      dep.className = "ss-pstatus warn";
      dep.textContent =
        "Deprecated: use openai-compatible with https://generativelanguage.googleapis.com/v1beta/openai instead.";
      card.append(dep);
    }
    card.append(fields, providerTasks(item, data.providers.tasks || []), foot);
    if (item.testResult) {
      const result = document.createElement("p");
      result.className = `ss-ptest ${item.testResult.ok ? "ok" : "error"}`;
      result.textContent = item.testResult.text;
      card.append(result);
    }
    return card;
  });

  const add = providerButton("Add a fallback", "Add a fallback provider", () => {
    list.push({
      id: "",
      provider: "openai-compatible",
      url: "",
      model: "",
      key_set: false,
      pause: "",
      reasoning: "",
      tasks: [],
      newKey: "",
      clearKey: false,
    });
    providersChanged();
  }, list.length >= 8);
  add.classList.remove("ss-pbtn");
  add.textContent = "+ Add a fallback";
  box.replaceChildren(...cards, add);
}

function providersBlock() {
  const { data } = serverSettings;
  const row = document.createElement("div");
  row.className = "ss-row";
  const head = document.createElement("div");
  head.className = "ss-head";
  const label = document.createElement("label");
  label.textContent = "Providers, in order ";
  const key = document.createElement("code");
  key.textContent = "VISION_PROVIDERS";
  label.append(key);
  const source = document.createElement("span");
  source.className = `ss-source ${data.providers.source}`;
  source.textContent = SETTING_SOURCES[data.providers.source];
  head.append(label, source);
  if (data.providers.source === "settings" && data.editable) {
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "ss-reset";
    reset.textContent = "Reset";
    reset.title = "Stop saving the list here: the environment's applies again";
    reset.addEventListener("click", () => {
      const marked = serverSettings.providersEdit !== "reset";
      serverSettings.providersEdit = marked ? "reset" : null;
      reset.classList.toggle("armed", marked);
      reset.textContent = marked ? "Will reset" : "Reset";
      refreshSettingsState();
    });
    head.append(reset);
  }
  const help = document.createElement("p");
  help.className = "ss-help";
  help.textContent =
    "Each is asked in turn until one answers. One that cannot be reached, " +
    "or answers with an error, is skipped for a while after. Leave URL and " +
    "model empty for the provider's default.";
  const list = document.createElement("div");
  list.id = "ss-providers";
  list.className = "ss-providers";
  row.append(head, help, list);
  return row;
}

function settingControl(field) {
  const id = `ss-${field.key}`;
  const current = field.value ?? "";
  let control;
  if (field.kind === "bool" || field.kind === "choice") {
    control = document.createElement("select");
    const choices =
      field.kind === "bool"
        ? [["1", "On"], ["0", "Off"]]
        : field.choices.map((choice) => [choice, choice]);
    if (field.source === "default" && field.default === undefined) {
      choices.unshift(["", "Not set"]);
    }
    for (const [value, text] of choices) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value === field.default ? `${text} (default)` : text;
      control.append(option);
    }
    control.value = field.value ?? field.default ?? "";
  } else {
    control = document.createElement("input");
    control.type = field.kind === "secret" ? "password" : "text";
    control.spellcheck = false;
    control.autocapitalize = "off";
    if (field.kind === "secret") {
      control.autocomplete = "new-password";
      control.placeholder = field.set ? "Set - type to replace" : "Not set";
    } else {
      control.autocomplete = "off";
      control.value = current;
      if (field.default !== undefined) control.placeholder = field.default;
      if (field.kind === "int") control.inputMode = "numeric";
      if (field.kind === "float") control.inputMode = "decimal";
    }
  }
  control.id = id;
  control.disabled = !serverSettings.data.editable;
  control.addEventListener(control.tagName === "SELECT" ? "change" : "input", () => {
    const value = control.value;
    serverSettings.resets.delete(field.key);
    const unchanged =
      field.kind === "secret"
        ? value === ""
        : control.tagName === "SELECT"
          ? value === (field.value ?? field.default ?? "")
          : value === current;
    if (unchanged) serverSettings.changes.delete(field.key);
    else serverSettings.changes.set(field.key, value);
    refreshSettingsState();
  });
  return control;
}

const SETTING_SOURCES = {
  settings: "Saved here",
  environment: "From environment",
  default: "Default",
};

function renderServerSettings() {
  const { data } = serverSettings;
  el("ss-readonly").hidden = data.editable;
  el("ss-import").disabled = !data.editable;
  const groups = data.groups.map((group) => {
    const box = document.createElement("fieldset");
    box.className = "ss-group";
    const legend = document.createElement("legend");
    legend.textContent = group.title;
    box.append(legend);
    if (group.title === "Vision model") box.append(providersBlock());
    for (const field of group.fields) {
      const row = document.createElement("div");
      row.className = "ss-row";

      const label = document.createElement("label");
      label.htmlFor = `ss-${field.key}`;
      label.textContent = field.label;
      const key = document.createElement("code");
      key.textContent = field.key;
      label.append(" ", key);

      const source = document.createElement("span");
      source.className = `ss-source ${field.source}`;
      source.textContent = SETTING_SOURCES[field.source];

      const head = document.createElement("div");
      head.className = "ss-head";
      head.append(label, source);
      if (field.source === "settings" && data.editable) {
        const reset = document.createElement("button");
        reset.type = "button";
        reset.className = "ss-reset";
        reset.textContent = "Reset";
        reset.title = "Stop saving this here: the environment or default applies again";
        reset.addEventListener("click", () => {
          const marked = !serverSettings.resets.has(field.key);
          if (marked) {
            serverSettings.resets.add(field.key);
            serverSettings.changes.delete(field.key);
          } else {
            serverSettings.resets.delete(field.key);
          }
          reset.classList.toggle("armed", marked);
          reset.textContent = marked ? "Will reset" : "Reset";
          refreshSettingsState();
        });
        head.append(reset);
      }
      row.append(head, settingControl(field));
      if (field.help) {
        const help = document.createElement("p");
        help.className = "ss-help";
        help.textContent = field.help;
        row.append(help);
      }
      box.append(row);
    }
    return box;
  });
  el("ss-groups").replaceChildren(...groups);
  renderProviders();
  refreshSettingsState();
}

async function saveServerSettings(e) {
  e.preventDefault();
  if (!settingsDirty()) return;
  const button = el("ss-save");
  button.disabled = true;
  setSettingsStatus("Checking…");
  let result;
  try {
    const payload = {
      set: Object.fromEntries(serverSettings.changes),
      reset: [...serverSettings.resets],
    };
    if (serverSettings.providersEdit === "reset") payload.reset_providers = true;
    if (serverSettings.providersEdit === "list") {
      payload.providers = serverSettings.providers.map((item) => ({
        id: item.id,
        provider: item.provider,
        url: item.url,
        model: item.model,
        api_key: item.newKey,
        clear_key: item.clearKey,
        pause: String(item.pause ?? "").trim() || null,
        reasoning: item.reasoning || "",
        tasks: item.tasks || [],
      }));
    }
    result = await post("/api/settings", payload);
  } catch (err) {
    setSettingsStatus("The server is unreachable.", true);
    button.disabled = false;
    return;
  }
  if (result.status !== "ok") {
    setSettingsStatus(result.message || "Not saved.", true);
    button.disabled = false;
    return;
  }
  serverSettings.data = result;
  resetSettingsEdits();
  renderServerSettings();
}

async function restartServer() {
  el("ss-restart").disabled = true;
  el("ss-save").disabled = true;
  setSettingsStatus("Restarting…");
  try {
    await post("/api/restart", {});
  } catch (err) {
    setSettingsStatus("The server is unreachable.", true);
    el("ss-restart").disabled = false;
    return;
  }
  // Give the old process time to go, then wait for the new one to answer.
  await new Promise((resolve) => setTimeout(resolve, 1500));
  for (let tries = 0; tries < 90; tries++) {
    try {
      const response = await fetch("/healthz", { cache: "no-store" });
      if (response.ok) {
        location.reload();
        return;
      }
    } catch (err) {
      // Still down.
    }
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  setSettingsStatus("Blynky has not come back. The server log says why.", true);
  el("ss-restart").disabled = false;
}

// After a restore or an import: the server's view replaces whatever was
// being edited, which no longer means anything.
function settingsReplaced(result, note) {
  serverSettings.data = result;
  resetSettingsEdits();
  renderServerSettings();
  setSettingsStatus(note);
  if (!el("ss-history").hidden) loadSettingsHistory();
}

async function loadSettingsHistory() {
  const list = el("ss-history-list");
  let versions;
  try {
    versions = (await getJSON("/api/settings/history")).versions || [];
  } catch (err) {
    list.replaceChildren();
    setSettingsStatus("Could not load the history.", true);
    return;
  }
  if (!versions.length) {
    const empty = document.createElement("li");
    empty.className = "ss-help";
    empty.textContent = "Nothing yet: a version is kept each time settings are saved.";
    list.replaceChildren(empty);
    return;
  }
  list.replaceChildren(
    ...versions.map((version) => {
      const item = document.createElement("li");
      const when = document.createElement("strong");
      when.textContent = fullTime(version.time);
      const what = document.createElement("span");
      what.textContent = version.changed.length
        ? `before ${version.changed.join(", ")} changed`
        : "no differences";
      item.append(when, what);
      if (serverSettings.data && serverSettings.data.editable) {
        const restore = document.createElement("button");
        restore.type = "button";
        restore.className = "ss-reset";
        restore.textContent = "Restore";
        confirmClick(restore, "Restore it?", () => restoreSettings(version.id));
        item.append(restore);
      }
      return item;
    })
  );
}

async function restoreSettings(id) {
  setSettingsStatus("Restoring…");
  let result;
  try {
    result = await post("/api/settings/restore", { id });
  } catch (err) {
    setSettingsStatus("The server is unreachable.", true);
    return;
  }
  if (result.status !== "ok") {
    setSettingsStatus(result.message || "Not restored.", true);
    loadSettingsHistory();
    return;
  }
  settingsReplaced(result, "Restored. Restart to apply it.");
}

async function importSettings(file) {
  if (!file) return;
  setSettingsStatus("Importing…");
  let result;
  try {
    const text = await file.text();
    result = await post("/api/settings/import", { text });
  } catch (err) {
    setSettingsStatus("Could not import that file.", true);
    return;
  }
  if (result.status !== "ok") {
    setSettingsStatus(result.message || "Not imported.", true);
    return;
  }
  const skipped = result.skipped || [];
  settingsReplaced(
    result,
    `Imported. Restart to apply it.${
      skipped.length ? ` Skipped, as not settings this screen manages: ${skipped.join(", ")}.` : ""
    }`
  );
}

function setupServerSettings() {
  el("open-server-settings").addEventListener("click", openServerSettings);
  el("ss-history-toggle").addEventListener("click", () => {
    const panel = el("ss-history");
    panel.hidden = !panel.hidden;
    el("ss-history-toggle").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) loadSettingsHistory();
  });
  el("ss-import").addEventListener("click", () => el("ss-import-file").click());
  el("ss-import-file").addEventListener("change", (e) => {
    importSettings(e.target.files[0]);
    e.target.value = "";
  });
  el("server-settings-form").addEventListener("submit", saveServerSettings);
  el("ss-restart").addEventListener("click", restartServer);
}

// Notification rules, per camera. Saved on every change: there is no draft
// to lose, and each change is small.
const SNOOZES = [
  ["", "Not snoozed"],
  ["1", "Snooze 1 hour"],
  ["4", "Snooze 4 hours"],
  ["8", "Snooze 8 hours"],
  ["12", "Snooze 12 hours"],
  ["24", "Snooze 24 hours"],
  ["72", "Snooze 3 days"],
  ["168", "Snooze 1 week"],
];
const ONLY_LABELS = [
  ["", "Anything notifiable"],
  ["people", "Only people"],
  ["unknown", "Only unrecognised people"],
];

let notifyRules = [];

async function openRules() {
  hideMenu();
  el("rules-list").replaceChildren();
  setRulesStatus("Loading…");
  showModal(el("rules-dialog"));
  try {
    const body = await getJSON("/api/notify/rules");
    notifyRules = body.cameras || [];
    setRulesStatus(
      body.configured ? "" : "Push notifications are not set up (NTFY_URL), so these do nothing yet."
    );
  } catch (err) {
    setRulesStatus("Could not load the rules.", true);
    return;
  }
  renderRules();
}

function setRulesStatus(text, error = false) {
  const status = el("rules-status");
  status.textContent = text;
  status.hidden = !text;
  status.classList.toggle("error", error);
}

async function saveRules(cameras, changes) {
  setRulesStatus("Saving…");
  let body;
  try {
    body = await post("/api/notify/rules", { cameras, ...changes });
  } catch (err) {
    setRulesStatus("The server is unreachable.", true);
    return;
  }
  if (body.status !== "ok") {
    setRulesStatus(body.message || "The server said no.", true);
  } else {
    notifyRules = body.cameras || notifyRules;
    setRulesStatus("Saved.");
    setTimeout(() => {
      if (el("rules-status").textContent === "Saved.") setRulesStatus("");
    }, 2000);
  }
  renderRules();
}

function ruleSelect(options, value, label, onChange) {
  const select = document.createElement("select");
  select.setAttribute("aria-label", label);
  for (const [v, text] of options) {
    const option = document.createElement("option");
    option.value = v;
    option.textContent = text;
    select.append(option);
  }
  select.value = value;
  select.addEventListener("change", () => onChange(select.value));
  return select;
}

function snoozeControl(cameras, until, label) {
  const options = until
    ? [["keep", `Snoozed until ${friendlyTime(until)}`], ["0", "End snooze"], ...SNOOZES.slice(1)]
    : SNOOZES;
  return ruleSelect(options, until ? "keep" : "", label, (value) => {
    if (value === "keep" || value === "") return;
    saveRules(cameras, { snooze_hours: Number(value) });
  });
}

function quietControl(rule) {
  const box = document.createElement("span");
  box.className = "rule-quiet";
  const [from, to] = (rule.quiet || "-").split("-");
  const start = document.createElement("input");
  start.type = "time";
  start.value = from || "";
  start.setAttribute("aria-label", `Quiet from, ${rule.camera}`);
  const end = document.createElement("input");
  end.type = "time";
  end.value = to || "";
  end.setAttribute("aria-label", `Quiet until, ${rule.camera}`);
  const apply = () => {
    if (!start.value && !end.value) {
      if (rule.quiet) saveRules([rule.slug], { quiet: "" });
      return;
    }
    if (start.value && end.value && start.value !== end.value) {
      saveRules([rule.slug], { quiet: `${start.value}-${end.value}` });
    }
  };
  start.addEventListener("change", apply);
  end.addEventListener("change", apply);
  const label = document.createElement("span");
  label.textContent = "Quiet";
  const dash = document.createElement("span");
  dash.textContent = "–";
  box.append(label, start, dash, end);
  if (rule.quiet) {
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "ss-reset";
    clear.textContent = "Clear";
    clear.addEventListener("click", () => saveRules([rule.slug], { quiet: "" }));
    box.append(clear);
  }
  return box;
}

function renderRules() {
  const list = el("rules-list");
  if (!notifyRules.length) {
    const empty = document.createElement("p");
    empty.className = "people-empty";
    empty.textContent = "No cameras yet.";
    list.replaceChildren(empty);
    return;
  }
  const sites = new Map();
  for (const rule of notifyRules) {
    if (!sites.has(rule.site)) sites.set(rule.site, []);
    sites.get(rule.site).push(rule);
  }
  const blocks = [];
  for (const [site, cameras] of sites) {
    const section = document.createElement("section");
    section.className = "rules-site";
    const head = document.createElement("div");
    head.className = "rules-site-head";
    const title = document.createElement("strong");
    title.textContent = site || "Cameras";
    const all = ruleSelect(
      [["", `Snooze every camera here…`], ...SNOOZES.slice(1), ["0", "End every snooze here"]],
      "",
      `Snooze every camera at ${site || "this location"}`,
      (value) => {
        if (value !== "") saveRules(cameras.map((c) => c.slug), { snooze_hours: Number(value) });
      }
    );
    head.append(title, all);
    section.append(head);
    for (const rule of cameras) {
      const row = document.createElement("div");
      row.className = "rule-row";
      row.classList.toggle("snoozed", Boolean(rule.snooze_until));
      const name = document.createElement("span");
      name.className = "rule-camera";
      name.textContent = rule.camera;
      row.append(
        name,
        snoozeControl([rule.slug], rule.snooze_until, `Snooze ${rule.camera}`),
        ruleSelect(ONLY_LABELS, rule.only || "", `What ${rule.camera} notifies about`, (value) =>
          saveRules([rule.slug], { only: value })
        ),
        quietControl(rule),
      );
      section.append(row);
    }
    blocks.push(section);
  }
  list.replaceChildren(...blocks);
}

// Everyone enrolled, with the frames they are recognised by. A frame that
// shows the wrong person teaches the model the wrong thing, and until now
// there was no way to take one back.
async function openPeople() {
  hideMenu();
  renderPeopleList();
  showModal(el("people-dialog"));
  await loadPeople();
  renderPeopleList();
}

function renderPeopleList() {
  const list = el("people-list");
  if (!who.people.length) {
    const empty = document.createElement("p");
    empty.className = "people-empty";
    empty.textContent =
      "Nobody is enrolled yet. Open a capture with a person in it in the " +
      "library and say who it is.";
    list.replaceChildren(empty);
    return;
  }

  list.replaceChildren(
    ...who.people.map((person) => {
      const box = document.createElement("section");
      box.className = "person";

      const head = document.createElement("div");
      head.className = "person-head";
      const name = document.createElement("strong");
      name.textContent = person.name;
      const count = document.createElement("span");
      const n = person.references.length;
      count.textContent = `${n} example${n === 1 ? "" : "s"}`;
      const forget = document.createElement("button");
      forget.type = "button";
      forget.className = "btn danger";
      forget.textContent = "Forget";
      forget.title = `Forget ${person.name} and every example of them`;
      confirmClick(forget, "Forget them?", () =>
        forgetPerson(person.slug, null, `Forgot ${person.name}.`)
      );
      const floor = document.createElement("select");
      floor.className = "person-floor";
      floor.title = "How sure the model must be before it names " + person.name;
      floor.setAttribute("aria-label", `Confidence needed to name ${person.name}`);
      for (const [value, text] of [
        ["", "Default confidence"],
        ["low", "Name at low confidence"],
        ["medium", "Name at medium confidence"],
        ["high", "Name only at high confidence"],
      ]) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = text;
        floor.append(option);
      }
      floor.value = person.min_confidence || "";
      floor.addEventListener("change", () => setPersonFloor(person, floor));
      head.append(name, count, floor, forget);

      const refs = document.createElement("div");
      refs.className = "refs";
      for (const ref of person.references) {
        const item = document.createElement("figure");
        item.className = "ref";
        item.style.margin = "0";
        const img = document.createElement("img");
        img.src = mediaUrl(ref.url);
        img.alt = `Example of ${person.name}`;
        img.loading = "lazy";
        if (ref.added) img.title = `Added ${fullTime(ref.added)}`;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.setAttribute("aria-label", `Remove this example of ${person.name}`);
        remove.title = "Remove this example";
        remove.append(icon("close"));
        confirmClick(remove, "Remove?", () =>
          forgetPerson(person.slug, ref.file, "Example removed.")
        );
        item.append(img, remove);
        refs.append(item);
      }
      box.append(head, refs);
      return box;
    })
  );
}

async function setPersonFloor(person, select) {
  select.disabled = true;
  try {
    const result = await post(`/api/people/${encodeURIComponent(person.slug)}`, {
      min_confidence: select.value,
    });
    if (result.status === "ok") {
      who.people = result.people || who.people;
      person.min_confidence = select.value;
    } else {
      select.value = person.min_confidence || "";
      showMessage("Could not save that", result.message || "The server said no.");
    }
  } catch (err) {
    select.value = person.min_confidence || "";
    showMessage("Could not save that", "The server is unreachable.");
  }
  select.disabled = false;
}

async function forgetPerson(slug, reference, done) {
  const query = reference ? `?reference=${encodeURIComponent(reference)}` : "";
  try {
    const response = await apiFetch(`/api/people/${encodeURIComponent(slug)}${query}`, {
      method: "DELETE",
    });
    if (!response.ok) throw new Error(response.statusText);
    const result = await response.json();
    who.people = result.people || [];
    showMessage(done, "");
  } catch (err) {
    showMessage("Could not remove that", "The server is unreachable or said no.");
  }
  renderPeopleList();
  if (lib.viewing !== null) renderWho(lib.items[lib.viewing]);
}

// ------------------------------------------------------------ scene memory

// One camera's notes, and what it has learned is usually in view. Experimental
// and off unless the server has SCENE_MEMORY=1, in which case the state
// message says so and the buttons that open this appear.
const scene = { slug: null, name: null, data: null, busy: false };

async function openScene(slug, name) {
  scene.slug = slug;
  scene.name = name;
  scene.data = null;
  el("scene-title").textContent = `${name} — scene`;
  el("scene-notes").value = "";
  el("scene-saved").textContent = "";
  renderScene();
  showModal(el("scene-dialog"));
  try {
    const data = await getJSON(`/api/scenes/${encodeURIComponent(slug)}`);
    // Another camera's dialog may have been opened while this one loaded.
    if (scene.slug !== slug) return;
    scene.data = data;
    el("scene-notes").value = data.notes || "";
  } catch (err) {
    el("scene-status").textContent = "Could not load this camera's scene.";
    return;
  }
  renderScene();
}

async function sceneRequest(payload, failure) {
  if (scene.busy || !scene.slug) return null;
  const slug = scene.slug;
  scene.busy = true;
  renderScene();
  let result = null;
  try {
    result = await post(`/api/scenes/${encodeURIComponent(slug)}`, payload);
    if (result.status === "error") {
      showMessage(failure, result.message || "The server said no.");
      result = null;
    } else if (scene.slug === slug) {
      scene.data = result;
    }
  } catch (err) {
    showMessage(failure, "The server is unreachable or said no.");
  }
  scene.busy = false;
  renderScene();
  return result;
}

function sceneItem(text, label, title, payload, failure) {
  const item = document.createElement("li");
  item.append(text);
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.title = title;
  button.disabled = scene.busy;
  button.addEventListener("click", () => sceneRequest(payload, failure));
  item.append(button);
  return item;
}

function renderScene() {
  const data = scene.data;
  const busy = scene.busy || !data;
  el("scene-save").disabled = busy;
  el("scene-learn").disabled = busy || !data.clips || data.learning;
  el("scene-reset").disabled = busy || !(data.clips || data.usual.length);

  const status = el("scene-status");
  if (!data) {
    status.textContent = "Loading…";
  } else if (data.learning) {
    status.textContent = "Learning from recent clips…";
  } else if (!data.clips) {
    status.textContent =
      "Nothing learned yet. Each clip described from now on is noted, and " +
      `after ${data.learn_every} the list is built.`;
  } else {
    const left = Math.max(0, data.learn_every - data.since_learn);
    const when = data.learned_at ? `Updated ${friendlyTime(data.learned_at)}. ` : "";
    status.textContent =
      `${when}Learned from the last ${plural(data.clips, "clip")}; ` +
      (left ? `next update in ${plural(left, "clip")}.` : "updating with the next clip.");
  }

  const usual = el("scene-usual");
  usual.replaceChildren(
    ...((data && data.usual) || []).map((text) =>
      sceneItem(
        text,
        "Remove",
        "Take this off the list, and keep it off",
        { forget: text },
        "Could not remove that"
      )
    )
  );
  usual.hidden = !(data && data.usual.length);

  const ignored = (data && data.ignored) || [];
  el("scene-ignored-box").hidden = !ignored.length;
  el("scene-ignored").replaceChildren(
    ...ignored.map((text) =>
      sceneItem(
        text,
        "Allow",
        "Let the next update put this back on the list if it is still there",
        { restore: text },
        "Could not change that"
      )
    )
  );
}

function setupScene() {
  el("scene-save").addEventListener("click", async () => {
    const result = await sceneRequest(
      { notes: el("scene-notes").value },
      "Could not save the notes"
    );
    if (result) el("scene-saved").textContent = "Saved. Used from the next clip.";
  });
  el("scene-notes").addEventListener("input", () => {
    el("scene-saved").textContent = "";
  });
  el("scene-learn").addEventListener("click", async () => {
    // Learning is a model call and can take a while; say so meanwhile.
    if (scene.data) scene.data.learning = true;
    renderScene();
    await sceneRequest({ learn: true }, "Could not learn this camera");
    if (scene.data) scene.data.learning = false;
    renderScene();
  });
  confirmClick(el("scene-reset"), "Forget it all?", async () => {
    await sceneRequest({ reset: true }, "Could not start over");
    // confirmClick leaves the question showing; this button is not rebuilt.
    const button = el("scene-reset");
    button.classList.remove("armed");
    button.textContent = "Start over";
    renderScene();
  });
}

// A destructive button asks twice: the first press turns it into the
// question, the second within a few seconds answers it. No modal needed, and
// a stray tap does nothing.
function confirmClick(button, question, action) {
  let timer = null;
  const original = [...button.childNodes];
  button.addEventListener("click", () => {
    if (button.classList.contains("armed")) {
      clearTimeout(timer);
      button.disabled = true;
      action();
      return;
    }
    button.classList.add("armed");
    button.replaceChildren(question);
    timer = setTimeout(() => {
      button.classList.remove("armed");
      button.replaceChildren(...original);
    }, 3500);
  });
}

async function stepViewer(delta) {
  if (lib.viewing === null) return;
  const target = lib.viewing + delta;
  if (target < 0) return;
  // Walking off the end of what is loaded pulls the next page in rather than
  // stopping at an arbitrary boundary.
  if (target >= lib.items.length) {
    if (!lib.next) return;
    await loadLibraryPage();
    if (target >= lib.items.length) return;
  }
  openViewer(target);
}

// Closing by hand goes back through history, so the entry openViewer added
// is used up rather than left for Back to land on a closed viewer.
function closeViewer() {
  if (lib.viewing === null || lib.closing) return;
  if (history.state && history.state.viewer) {
    lib.closing = true;
    history.back();
  } else {
    closeViewerNow();
  }
}

// Closing on the way somewhere else - the library shutting, a sign-in - just
// shuts it, and neutralises its history entry instead of racing a back().
function closeViewerNow() {
  const video = el("viewer-video");
  video.pause();
  video.removeAttribute("src");
  lib.viewing = null;
  lib.closing = false;
  const dialog = el("viewer");
  closeDialog(dialog);
  if (history.state && history.state.viewer && !route.applying) {
    history.replaceState(null, "", location.hash);
  }
}

// ------------------------------------------------------------------- toasts

// Motion the page did not jump to, and anything worth saying, as a stack of
// popups in a corner. A top-layer popover where the browser has them, so one
// raised while the viewer is open is drawn over it instead of underneath.
const toastBox = el("toasts");
const popovers = typeof toastBox.showPopover === "function";
if (!popovers) toastBox.hidden = true;

const toasts = {
  items: new Map(),     // key -> { node, timer, ms, eventId, clips }
  dismissed: new Set(), // motion events someone already dealt with
  max: 4,
};

function revealToasts() {
  rehomeToasts();
  if (popovers) {
    if (!toastBox.matches(":popover-open")) toastBox.showPopover();
  } else {
    toastBox.hidden = false;
  }
}

// A modal dialog makes everything outside it inert: drawn, but not clickable.
// So the stack lives inside whichever modal is on top - the viewer, usually -
// and back in the page once none is. Moving it takes it out of the top layer,
// so it is shown again, which also puts it above the dialog it moved into.
function rehomeToasts() {
  const modal = [...document.querySelectorAll("dialog[open]")]
    .filter((dialog) => dialog.matches(":modal"))
    .pop();
  const host = modal || document.body;
  if (toastBox.parentElement === host) return;
  host.append(toastBox);
  if (popovers && toasts.items.size && !toastBox.matches(":popover-open")) {
    toastBox.showPopover();
  }
}

function showModal(dialog) {
  dialog.showModal();
  rehomeToasts();
}

// The close event would rehome the popups too, but browsers are allowed to
// deliver it late - Chrome holds it back in a background tab - and popups
// left inside a closed dialog are not drawn at all.
function closeDialog(dialog, value) {
  if (dialog.open) dialog.close(value);
  rehomeToasts();
}

function armToast(key) {
  const item = toasts.items.get(key);
  if (!item) return;
  clearTimeout(item.timer);
  item.timer = setTimeout(() => dismissToast(key), item.ms);
}

// Add a popup under this key, or replace the one already there. The newest
// sits nearest the corner, and the oldest goes when there are too many.
function placeToast(key, node, ms, extra = {}) {
  const old = toasts.items.get(key);
  if (old) {
    clearTimeout(old.timer);
    old.node.remove();
    toasts.items.delete(key);
  }
  toastBox.append(node);
  toasts.items.set(key, { node, timer: null, ms, ...extra });
  // Reading one should not have it vanish mid-sentence.
  node.addEventListener("mouseenter", () => clearTimeout(toasts.items.get(key)?.timer));
  node.addEventListener("mouseleave", () => armToast(key));
  armToast(key);
  while (toasts.items.size > toasts.max) dismissToast(toasts.items.keys().next().value);
  revealToasts();
}

function dismissToast(key) {
  const item = toasts.items.get(key);
  if (!item) return;
  clearTimeout(item.timer);
  item.node.remove();
  toasts.items.delete(key);
  if (item.eventId) toasts.dismissed.add(item.eventId);
  if (!toasts.items.size) {
    if (popovers) {
      if (toastBox.matches(":popover-open")) toastBox.hidePopover();
    } else {
      toastBox.hidden = true;
    }
  }
}

function closeButton(key, label) {
  const close = document.createElement("button");
  close.type = "button";
  close.className = "toast-close";
  close.setAttribute("aria-label", label);
  close.append(icon("close"));
  close.addEventListener("click", (e) => {
    e.stopPropagation();
    dismissToast(key);
  });
  return close;
}

// One popup per camera: a burst of clips updates it rather than stacking a
// card per clip, and says how many there have been. Its description fills in
// when the model answers. Clicking it opens that clip.
function showToast(event) {
  const key = `motion:${event.camera}`;
  const held = toasts.items.get(key);
  // Dismissed already - by hand, or by opening the camera - so the
  // description arriving is no reason to bring it back.
  if (toasts.dismissed.has(event.id) && (!held || held.eventId !== event.id)) return;

  if (held && held.eventId === event.id) {
    // The description landing on the popup already showing: in place, so
    // it does not replay its entrance, and with its timer started afresh.
    fillMotionToast(held.node, event, held.clips);
    held.node.onclick = () => openFromToast(key, event);
    armToast(key);
    return;
  }

  const clips = held ? held.clips + 1 : 1;
  const node = document.createElement("div");
  node.className = "toast motion";
  node.tabIndex = 0;
  node.setAttribute("role", "button");
  fillMotionToast(node, event, clips);
  node.onclick = () => openFromToast(key, event);
  node.addEventListener("keydown", (e) => {
    if (e.target === node && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      node.onclick();
    }
  });
  placeToast(key, node, 30000, { eventId: event.id, clips });
}

function fillMotionToast(node, event, clips) {
  const picture = event.thumb || event.image;
  const thumb = document.createElement(picture ? "img" : "span");
  thumb.className = "toast-thumb";
  if (picture) {
    thumb.src = mediaUrl(picture);
    thumb.alt = "";
  } else {
    thumb.append(icon("play"));
  }

  const body = document.createElement("div");
  body.className = "toast-body";
  // The camera gets a line to itself: it is the one thing a glance needs.
  const title = document.createElement("strong");
  title.textContent = event.camera;
  const when = document.createElement("time");
  when.dateTime = event.stamp;
  const clock = clockTime(event.stamp, zoneOf(event));
  when.textContent = clips > 1 ? `${clock} · ${clips} clips` : clock;

  const text = document.createElement("span");
  text.className = event.summary ? "toast-text" : "toast-text pending";
  if (event.summary) text.append(...describe(event.summary));
  else text.textContent = "Motion - describing…";

  body.append(title, text, when);
  node.setAttribute("aria-label", `Motion on ${event.camera}. Open it.`);
  node.replaceChildren(thumb, body, closeButton(`motion:${event.camera}`, "Dismiss"));
}

function openFromToast(key, event) {
  dismissToast(key);
  transition(() => isolate(event.camera, event));
}

function showMessage(title, detail) {
  const key = `message:${title}`;
  const node = document.createElement("div");
  node.className = "toast message";
  const body = document.createElement("div");
  body.className = "toast-body";
  const head = document.createElement("strong");
  head.textContent = title;
  body.append(head);
  if (detail) {
    const text = document.createElement("span");
    text.className = "toast-text";
    text.textContent = detail;
    body.append(text);
  }
  node.append(body, closeButton(key, "Dismiss"));
  node.addEventListener("click", () => dismissToast(key));
  placeToast(key, node, 8000);
}

// ---------------------------------------------------------------- the chime

// A soft bell, synthesised rather than shipped as a file: a sine at A5 with
// two quieter, inharmonic partials - the ratios a small bell actually has -
// each fading on its own curve. Quiet, short, and not an alarm.
const chime = { ctx: null, last: 0 };

function audioContext() {
  if (!chime.ctx) {
    const Context = window.AudioContext || window.webkitAudioContext;
    if (!Context) return null;
    chime.ctx = new Context();
  }
  return chime.ctx;
}

function ding(force = false) {
  if (!prefs.sound && !force) return;
  // Several cameras tripping together get one chime, not a chord.
  const now = Date.now();
  if (!force && now - chime.last < 2500) return;
  chime.last = now;

  const ctx = audioContext();
  if (!ctx) return;
  // Browsers start audio suspended until the page has been interacted with.
  // Resuming here works once that has happened; before it, this is silent.
  if (ctx.state === "suspended") ctx.resume().catch(() => {});

  const start = ctx.currentTime + 0.01;
  const master = ctx.createGain();
  master.gain.value = 0.16;
  master.connect(ctx.destination);
  for (const [ratio, level, decay] of [
    [1, 1, 1.6],
    [2.76, 0.28, 0.7],
    [5.4, 0.1, 0.35],
  ]) {
    const osc = ctx.createOscillator();
    osc.type = "sine";
    osc.frequency.value = 880 * ratio;
    const gain = ctx.createGain();
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(level, start + 0.008);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + decay);
    osc.connect(gain);
    gain.connect(master);
    osc.start(start);
    osc.stop(start + decay + 0.05);
  }
}

// The audio context may only start after someone has touched the page, so
// the first touch unlocks it - otherwise a reloaded wall display would stay
// silent until someone happened to open the settings.
function unlockAudio() {
  if (prefs.sound) {
    const ctx = audioContext();
    if (ctx && ctx.state === "suspended") ctx.resume().catch(() => {});
  }
}
for (const type of ["pointerdown", "keydown"]) {
  document.addEventListener(type, unlockAudio, { capture: true, passive: true });
}

// ------------------------------------------------------------------ helpers

// Days and clocks are read in homeZone, declared at the top.

// Whether the zone changed, so whatever is on screen has to be drawn again.
function setHomeZone(zone) {
  let next = zone || undefined;
  try {
    if (next) new Intl.DateTimeFormat([], { timeZone: next });
  } catch {
    next = undefined;
  }
  if (next === homeZone) return false;
  homeZone = next;
  formats.clear();
  return true;
}

// A camera's own zone, where its location is not home's: its clips
// are timed, and its days split, where it is. `item` is a camera, a record
// or an event - anything with a slug, or failing that a camera's name.
function zoneOf(item) {
  const slug = item?.slug ?? state.cameras?.get(item?.camera)?.slug;
  return (slug && daily.zones?.[slug]) || homeZone;
}

// The zone the library's day headings are in: the camera's, when narrowed
// to one, so they match its summaries; otherwise home's.
function viewZone() {
  return lib.filters.camera ? zoneOf({ slug: lib.filters.camera }) : homeZone;
}

// Tiles format their times by the hundred, so each formatter is made once.
function format(options, locale = [], zone = homeZone) {
  const key = JSON.stringify([locale, zone, options]);
  let formatter = formats.get(key);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat(locale, { ...options, timeZone: zone });
    formats.set(key, formatter);
  }
  return formatter;
}

// A time away from home says which zone it is in: "7:30 PM MST". With no
// home zone from the server, home is the browser's own, by name.
const browserZone = new Intl.DateTimeFormat().resolvedOptions().timeZone;
function zoned(options, zone) {
  const here = (zone ?? browserZone) === (homeZone ?? browserZone);
  return here ? options : { ...options, timeZoneName: "short" };
}

// An instant's wall clock in a zone, as numbers.
function wallClock(date, zone = homeZone) {
  const parts = format(
    {
      year: "numeric",
      month: "numeric",
      day: "numeric",
      hour: "numeric",
      minute: "numeric",
      second: "numeric",
      hourCycle: "h23",
    },
    "en-US",
    zone,
  ).formatToParts(date);
  const value = (type) => Number(parts.find((part) => part.type === type).value);
  return {
    year: value("year"),
    month: value("month"),
    day: value("day"),
    hour: value("hour"),
    minute: value("minute"),
    second: value("second"),
  };
}

// How far a zone is ahead of UTC at an instant, in milliseconds.
function homeOffset(time, zone = homeZone) {
  const c = wallClock(new Date(time), zone);
  const wall = Date.UTC(c.year, c.month - 1, c.day, c.hour, c.minute, c.second);
  return wall - Math.floor(time / 1000) * 1000;
}

// The instant a calendar day starts in a zone. Guess with the offset at UTC
// midnight, then check once more in case that guess crossed a DST change.
function homeMidnight(day, zone = homeZone) {
  const [year, month, date] = day.split("-").map(Number);
  const guess = Date.UTC(year, month - 1, date);
  let start = guess - homeOffset(guess, zone);
  const offset = homeOffset(start, zone);
  if (guess - offset !== start) start = guess - offset;
  return start;
}

// "2026-11-03" moved by whole days, as calendar arithmetic with no zone.
function shiftDay(day, by) {
  const [year, month, date] = day.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, date + by)).toISOString().slice(0, 10);
}

function dayDiff(later, earlier) {
  const utc = (day) => {
    const [year, month, date] = day.split("-").map(Number);
    return Date.UTC(year, month - 1, date);
  };
  return Math.round((utc(later) - utc(earlier)) / 86400000);
}

function shortTime(stamp, zone = homeZone) {
  if (!stamp) return "";
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return stamp;
  return format(
    zoned({ month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }, zone),
    [],
    zone,
  ).format(date);
}

// "Today 5:02 PM", "Yesterday 1:39 PM", "Tue 8:10 AM", then a date: what
// someone glancing at a list of events actually wants to know first.
function friendlyTime(stamp, zone = homeZone) {
  if (!stamp) return "";
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return stamp;
  const clock = clockTime(stamp, zone);
  const days = dayDiff(localDate(new Date(), zone), localDate(date, zone));
  if (days === 0) return `Today ${clock}`;
  if (days === 1) return `Yesterday ${clock}`;
  if (days > 1 && days < 7) {
    return `${format({ weekday: "short" }, [], zone).format(date)} ${clock}`;
  }
  return format(
    zoned({ month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }, zone),
    [],
    zone,
  ).format(date);
}

function clockTime(stamp, zone = homeZone) {
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return stamp || "";
  return format(zoned({ hour: "numeric", minute: "2-digit" }, zone), [], zone).format(date);
}

function fullTime(stamp, zone = homeZone) {
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return stamp || "";
  return format(
    zoned(
      {
        weekday: "short",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      },
      zone,
    ),
    [],
    zone,
  ).format(date);
}

// The calendar day an instant falls on in a zone, as YYYY-MM-DD: what a date
// input and the server's summaries both speak.
function localDate(stamp, zone = homeZone) {
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return "";
  const { year, month, day } = wallClock(date, zone);
  const pad = (n) => String(n).padStart(2, "0");
  return `${year}-${pad(month)}-${pad(day)}`;
}

// The last instant of a calendar day in a zone, as the archive's ISO stamp.
function endOfDay(day, zone = homeZone) {
  return new Date(homeMidnight(shiftDay(day, 1), zone) - 1).toISOString();
}

// Day headings group the archive by the same days the summaries cover.
function dayKey(stamp, zone = homeZone) {
  return localDate(stamp, zone) || String(stamp);
}

function dayLabel(stamp, zone = homeZone) {
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return String(stamp);
  const today = localDate(new Date(), zone);
  const day = localDate(date, zone);
  if (day === today) return "Today";
  if (day === shiftDay(today, -1)) return "Yesterday";
  return format(
    {
      weekday: "long",
      month: "long",
      day: "numeric",
      year: day.slice(0, 4) === today.slice(0, 4) ? undefined : "numeric",
    },
    [],
    zone,
  ).format(date);
}

function humanBytes(size) {
  let value = Number(size) || 0;
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (value < 1024 || unit === "GB") {
      return unit === "B" ? `${Math.round(value)} B` : `${value.toFixed(1)} ${unit}`;
    }
    value /= 1024;
  }
  return `${value.toFixed(1)} GB`;
}

function ageSeconds(stamp) {
  const then = new Date(stamp);
  if (Number.isNaN(then.getTime())) return 0;
  return Math.max(0, Math.round((Date.now() - then.getTime()) / 1000));
}

function relAge(stamp) {
  const seconds = ageSeconds(stamp);
  if (seconds < 90) return "just now";
  if (seconds < 5400) return `${Math.round(seconds / 60)}m old`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)}h old`;
  return `${Math.round(seconds / 86400)}d old`;
}

function cssEscape(value) {
  return (window.CSS && CSS.escape) ? CSS.escape(value) : value.replace(/["\\]/g, "\\$&");
}

// Media addresses arrive over the socket and are always the server's own
// paths. Anything else - another site, a javascript: link - is dropped
// rather than shown or offered for download.
function mediaUrl(value) {
  if (!value) return "";
  try {
    const url = new URL(value, location.href);
    return url.origin === location.origin ? url.pathname + url.search : "";
  } catch (err) {
    return "";
  }
}

function setStatus(text, cls) {
  el("status").className = `status ${cls}`;
  el("status-text").textContent = text;
}

// A cross-fade between views where the browser can do one. Only for moves
// someone asked for: a camera opened by motion should just be there.
function transition(update) {
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!document.startViewTransition || reduce || document.hidden) {
    update();
    return;
  }
  // A transition is abandoned - its promises rejected - when another starts
  // before it finishes, or the page is hidden mid-way. The update still runs
  // either way, so that is not an error worth reporting.
  const shift = document.startViewTransition(update);
  shift.ready.catch(() => {});
  shift.finished.catch(() => {});
  // This one only fails if the update itself threw, which is a real bug.
  shift.updateCallbackDone.catch((err) => console.error(err));
}

// ------------------------------------------------------- last-checked clock

function renderLastCheck() {
  const rel = el("last-check-rel");
  const abs = el("last-check-abs");
  const box = el("last-check");

  if (!state.lastPoll) {
    rel.textContent = "never";
    abs.textContent = "";
    box.classList.remove("stale");
    return;
  }

  const when = new Date(state.lastPoll);
  const seconds = Math.max(0, Math.round((Date.now() - when.getTime()) / 1000));

  if (seconds < 10) rel.textContent = "just now";
  else if (seconds < 90) rel.textContent = `${seconds}s ago`;
  else if (seconds < 5400) rel.textContent = `${Math.round(seconds / 60)}m ago`;
  else rel.textContent = `${Math.round(seconds / 3600)}h ago`;

  abs.textContent = format({
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(when);
  box.title = `Last completed check for motion: ${fullTime(state.lastPoll)}`;

  // A poll is overdue once it is well past its interval - the loop is wedged
  // or Blink is unreachable.
  box.classList.toggle("stale", seconds > state.pollSeconds * 2);
}

setInterval(renderLastCheck, 1000);

// Card ages are baked in when a card renders, and cards can sit untouched for
// hours, so tick the labels over on their own.
setInterval(() => {
  for (const camera of state.cameras.values()) {
    if (!camera.captured) continue;
    const label = document.querySelector(
      `.card[data-name="${cssEscape(camera.name)}"] .age`
    );
    if (!label) continue;
    label.textContent = relAge(camera.captured);
    label.classList.toggle("stale", ageSeconds(camera.captured) > 3600);
  }
}, 30000);

// ---------------------------------------------------------- the tab itself

// Motion seen while this tab was in the background, counted in its title so
// a pinned tab says there is something to look at.
const unseen = new Set();
const TITLE = document.title;

function renderTitle() {
  document.title = unseen.size ? `(${unseen.size}) ${TITLE}` : TITLE;
}

function noticeInBackground(event) {
  if (!document.hidden) return;
  const first = !unseen.has(event.id);
  unseen.add(event.id);
  renderTitle();
  if (!prefs.notify || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;
  // One notification per event: the description landing later replaces the
  // "describing" one in place instead of buzzing a second time.
  try {
    const note = new Notification(`Motion: ${event.camera}`, {
      body: event.summary || "Describing…",
      tag: event.id,
      icon: event.image || "/static/icon.svg",
      silent: !first,
    });
    note.onclick = () => {
      window.focus();
      isolate(event.camera, event);
      note.close();
    };
  } catch (err) {
    // Android only allows these from a service worker; the title still counts.
  }
}

// The screen of a wall display should stay on while the page is open. The
// lock is dropped whenever the page is hidden and has to be asked for again.
let wakeLock = null;

async function applyWakeLock() {
  if (!("wakeLock" in navigator)) return;
  if (prefs.wake && document.visibilityState === "visible") {
    if (wakeLock) return;
    try {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => {
        wakeLock = null;
      });
    } catch (err) {
      wakeLock = null;
    }
  } else if (wakeLock) {
    wakeLock.release().catch(() => {});
    wakeLock = null;
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  unseen.clear();
  renderTitle();
  applyWakeLock();
  // A phone that slept for an hour has a socket that died with it. Waiting
  // out the retry timer would show an hour-old page for a few more seconds.
  reconnectNow();
});
window.addEventListener("online", reconnectNow);

// -------------------------------------------------------------------- socket

function applyEvent(event) {
  // Both timelines read out of these lists, so they are brought up to date
  // before anything decides what to show.
  mergeIntoFeeds(event);
  renderTimeline();
  noticeInBackground(event);

  // Redrawn even while that camera is open in the detail view: the card
  // carries the description, and returning to the grid must not find it
  // still saying "Describing…".
  const camera = state.cameras.get(event.camera);
  if (camera) {
    camera.last_event = event;
    updateCard(camera);
  }

  // Flash the card even if we are not switching to it.
  const card = document.querySelector(`.card[data-name="${cssEscape(event.camera)}"]`);
  if (card) {
    card.classList.add("alert");
    setTimeout(() => card.classList.remove("alert"), 4500);
  }

  // Never yank someone out of the archive they are reading; the toast is
  // still there if they want to jump to the new event.
  const following = el("follow").checked && !lib.open;
  if (following) {
    isolate(event.camera, event);
  } else if (state.selected === event.camera && !lib.open) {
    // Already looking at this camera: refresh in place.
    isolate(event.camera, event);
  } else {
    showToast(event);
  }
}

// A capture that arrives while the library is open belongs at the top of it,
// and a description landing later belongs on the tile already there.
function mergeIntoLibrary(record) {
  const existing = indexOf(record.id);
  if (existing >= 0) {
    lib.items[existing] = { ...lib.items[existing], ...record };
    const tile = document.querySelector(
      `.tile[data-id="${cssEscape(record.id)}"]`
    );
    if (tile) tile.replaceWith(libraryTile(lib.items[existing]));
    if (lib.viewing === existing) openViewer(existing);
    return;
  }

  // Something that the current filters would hide changes nothing on screen,
  // and changing the filters refetches anyway.
  if (!matchesFilters(record)) return;

  if (!lib.open) {
    // Nothing to redraw while the view is closed, so just remember that what
    // it holds is now behind the archive.
    lib.stale = true;
    return;
  }
  prependLibrary(record);
  loadStats();
}

function matchesFilters(record) {
  const { camera, kind, subject, q, since, until, starred } = lib.filters;
  if (camera && record.slug !== camera) return false;
  if (starred && !record.starred) return false;
  if (kind && record.kind !== kind) return false;
  if (subject && !(record.subjects || []).includes(subject)) return false;
  if (until && new Date(record.stamp) > new Date(endOfDay(until, viewZone()))) return false;
  if (since && new Date(record.stamp).getTime() < homeMidnight(since, viewZone())) return false;
  if (q) {
    const { tags, text } = splitSearch(q);
    if (tags.some((tag) => !(record.tags || []).includes(tag))) return false;
    const summary = (record.summary || "").toLowerCase();
    if (text && !summary.includes(text) && !record.camera.toLowerCase().includes(text)) {
      return false;
    }
  }
  return true;
}

let socket = null;
let reconnectTimer = null;

async function checkSession() {
  try {
    const response = await fetch("/api/auth");
    const auth = await response.json();
    if (auth.enabled && !auth.signed_in) toLogin();
  } catch {
    // The server is down, not the session: the reconnect will retry.
  }
}

function connect() {
  clearTimeout(reconnectTimer);
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  socket = ws;

  ws.onopen = () => setStatus("watching", "live");
  ws.onclose = () => {
    // A socket that was already replaced has nothing left to retry.
    if (socket !== ws) return;
    setStatus("reconnecting", "down");
    reconnectTimer = setTimeout(connect, 3000);
    // A refused handshake looks like any other drop - the browser keeps the
    // status to itself - so ask whether it was the session that ran out.
    checkSession();
  };
  ws.onerror = () => ws.close();

  ws.onmessage = (msg) => {
    const data = JSON.parse(msg.data);

    if (data.type === "sync") {
      Object.assign(sync, data.sync);
      renderSync();
      return;
    }

    if (data.type === "backfill") {
      Object.assign(backfill, data.backfill);
      renderBackfill();
      return;
    }

    if (data.type === "ntfy") {
      state.ntfy = data.ntfy;
      renderNtfy();
      return;
    }
    if (data.type === "email") {
      state.email = data.email;
      renderEmail();
      return;
    }

    if (data.type === "daily") {
      const before = daily.scopes.join();
      const zones = JSON.stringify(daily.zones);
      Object.assign(daily, data.daily);
      if (daily.scopes.join() !== before) {
        days.slug = null;
        removeDaySummaries();
      }
      if (JSON.stringify(daily.zones) !== zones && lib.open) {
        setUntilBounds();
        reloadLibrary();
      }
      renderDaily();
      return;
    }

    if (data.type === "day") {
      mergeDay(data.slug, data.day);
      return;
    }

    if (data.type === "state") {
      let rezoned = setHomeZone(data.time_zone);
      state.ntfy = data.ntfy || null;
      state.email = data.email || null;
      renderNtfy();
      renderEmail();
      const zones = JSON.stringify(daily.zones);
      if (data.daily) Object.assign(daily, data.daily);
      if (JSON.stringify(daily.zones) !== zones) rezoned = true;
      // Summaries written while the socket was down reached nobody.
      days.slug = null;
      renderDaily();
      state.cameras = new Map(data.cameras.map((c) => [c.name, c]));
      state.model = data.model || null;
      state.sceneMemory = Boolean(data.scene_memory);
      state.lastPoll = data.last_poll;
      state.pollSeconds = data.poll_seconds || 60;
      state.pageSize = data.page_size || state.pageSize;
      state.timeline = data.timeline || state.timeline;
      state.events = (data.events || []).slice(0, state.timeline);
      // Anything captured while the socket was down was broadcast to nobody,
      // so every fetched list has to come off the archive again, and the
      // library too.
      state.feeds.clear();
      if (state.peopleOnly) loadTimelineFeed("");
      lib.stale = true;
      // An open library is not refetched on reconnect, but its day headings
      // and date picker move with the zone.
      // It also has everything to show once the server has read the archive.
      if ((rezoned || state.status === "starting") && lib.open) {
        reloadLibrary();
        loadStats();
      }
      // So is the end of a describe run, which would leave its button stuck.
      if (lib.open) refreshBackfill();
      applyStatus(data.status, data.message);
      renderGrid();
      renderTimeline();
      renderLastCheck();
      if (data.status === "watching") {
        setStatus(`${data.cameras.length} cameras`, "live");
      }
      // A link waits for a server still starting up: it knows no captures yet.
      if (route.pending && data.status !== "starting") {
        const pending = route.pending;
        route.pending = null;
        applyRoute(pending, history.state);
      } else if (state.selected) {
        isolate(state.selected, null, state.showingLive);
      }
      return;
    }

    if (data.type === "status") {
      applyStatus(data.status, data.message);
      return;
    }

    if (data.type === "poll") {
      state.lastPoll = data.last_poll;
      state.pollSeconds = data.poll_seconds || state.pollSeconds;
      renderLastCheck();
      if (data.status === "error") {
        setStatus("check failed", "down");
      } else {
        setStatus(`${state.cameras.size} cameras`, "live");
      }
      return;
    }

    if (data.type === "snapshot") {
      state.cameras.set(data.camera.name, data.camera);
      // Only refresh a live still; never yank a clip out from under someone.
      if (
        state.selected === data.camera.name &&
        !state.showingClip &&
        (state.showingLive || !data.camera.last_event)
      ) {
        isolate(data.camera.name, null, state.showingLive);
      }
      updateCard(data.camera);
      return;
    }

    if (data.type === "star") {
      applyStar(data.event);
      return;
    }

    if (data.type === "capture") {
      // A newly saved still: nothing to isolate, but the library should show
      // it without a reload.
      mergeIntoLibrary(data.event);
      return;
    }

    if (data.type === "motion" || data.type === "summary") {
      // Once per clip, when it is first seen: a description arriving later
      // is not new motion, and neither is a clip from weeks ago.
      if (data.type === "motion" && !data.backfill) ding();
      mergeIntoLibrary(data.event);
      if (data.backfill) updateEventInPlace(data.event);
      else applyEvent(data.event);
    }
  };
}

function reconnectNow() {
  if (!socket || socket.readyState === WebSocket.CLOSING || socket.readyState === WebSocket.CLOSED) {
    connect();
  }
}

// ------------------------------------------------------------------- routing

// The view is mirrored in the address - #/, #/camera/<slug>, #/library with
// its filters - so Back and Forward move between views, a reload lands where
// it was, and a camera or a filtered search can be bookmarked or sent on.
// #/event/<id> is only ever arrived at, from a notification: it opens that
// capture and is replaced by the library view it opens in.
const route = {
  applying: false,  // replaying history; do not write it back
  pending: null,    // a camera route waiting for the camera list to arrive
};

function currentHash() {
  if (lib.open) {
    const params = new URLSearchParams();
    for (const key of Object.keys(NO_FILTERS)) {
      if (lib.filters[key]) params.set(key, lib.filters[key]);
    }
    const query = params.toString();
    return query ? `#/library?${query}` : "#/library";
  }
  if (state.selected) {
    const camera = state.cameras.get(state.selected);
    return `#/camera/${encodeURIComponent(camera ? camera.slug : state.selected)}`;
  }
  return "#/";
}

function syncHistory(mode) {
  if (route.applying) return;
  const hash = currentHash();
  if (hash === (location.hash || "#/")) return;
  if (mode === "replace") history.replaceState(null, "", hash);
  else history.pushState(null, "", hash);
}

function parseRoute(hash) {
  const raw = (hash || "").replace(/^#\/?/, "");
  const [path, query] = raw.split("?");
  const parts = path.split("/").filter(Boolean);
  if (parts[0] === "library") {
    return { view: "library", params: new URLSearchParams(query || "") };
  }
  if (parts[0] === "camera" && parts[1]) {
    return { view: "camera", slug: decodeURIComponent(parts[1]) };
  }
  if (parts[0] === "event" && parts[1]) {
    return { view: "event", id: decodeURIComponent(parts[1]) };
  }
  return { view: "home" };
}

// Only values the controls could have produced: a hand-edited address must
// not send the server a kind or subject it will refuse.
function filtersFrom(params) {
  const allowed = (id, value) =>
    [...el(id).options].some((option) => option.value === value) ? value : "";
  const until = params.get("until") || "";
  const since = params.get("since") || "";
  return {
    camera: params.get("camera") || "",
    kind: allowed("filter-kind", params.get("kind") || ""),
    subject: allowed("filter-subject", params.get("subject") || ""),
    q: params.get("q") || "",
    until: /^\d{4}-\d{2}-\d{2}$/.test(until) ? until : "",
    since: /^\d{4}-\d{2}-\d{2}$/.test(since) ? since : "",
    starred: params.get("starred") === "1" ? "1" : "",
  };
}

function applyRoute(target, historyState) {
  route.applying = true;
  try {
    if (lib.viewing !== null && !(historyState && historyState.viewer)) {
      closeViewerNow();
    }
    if (target.view === "library") {
      const filters = filtersFrom(target.params);
      if (!sameFilters(filters, lib.filters)) {
        lib.filters = filters;
        setFilterControls();
        if (lib.open) reloadLibrary();
        else lib.stale = true;
      }
      if (!lib.open) openLibrary();
    } else if (target.view === "event") {
      openEvent(target.id);
    } else if (target.view === "camera") {
      const camera = [...state.cameras.values()].find((c) => c.slug === target.slug);
      if (camera) {
        isolate(camera.name);
      } else if (!state.cameras.size) {
        // Nothing to open yet: the camera list arrives with the socket.
        route.pending = target;
      } else {
        showMessage("No such camera", `Nothing called "${target.slug}" here now.`);
        if (lib.open) closeLibrary();
        else if (state.selected) backToGrid();
        history.replaceState(null, "", "#/");
      }
    } else if (lib.open) {
      closeLibrary();
    } else if (state.selected) {
      backToGrid();
    }
  } finally {
    route.applying = false;
  }
}

// Open one capture from a link. It is shown in the library narrowed to its
// camera and day, which puts it on the first page or close to it, so Next and
// Previous step through what that camera saw around it. The link's own entry
// becomes the home view first: Back then leaves the library, rather than
// landing on the link and opening the capture all over again.
async function openEvent(id) {
  let record = null;
  try {
    const response = await apiFetch(`/api/library/event/${encodeURIComponent(id)}`);
    if (response.ok) record = await response.json();
    else if (response.status !== 404) throw new Error(response.statusText);
  } catch (err) {
    history.replaceState(null, "", "#/");
    showMessage("Could not open that capture", "The server is unreachable.");
    return;
  }
  history.replaceState(null, "", "#/");
  if (!record) {
    showMessage("Capture not found", "It is no longer in the archive.");
    return;
  }

  await openLibraryWith({ camera: record.slug, until: localDate(record.stamp, zoneOf(record)) });
  // Anything that camera caught later the same day comes first. Page down to
  // it, giving up if the filters change underneath or a page brings nothing.
  const generation = lib.generation;
  let index = lib.items.findIndex((item) => item.id === id);
  while (index < 0 && lib.next && generation === lib.generation) {
    const loaded = lib.items.length;
    await loadLibraryPage();
    if (lib.items.length === loaded) break;
    index = lib.items.findIndex((item) => item.id === id);
  }
  if (index >= 0 && generation === lib.generation) openViewer(index);
}

window.addEventListener("popstate", (e) => {
  const closing = lib.closing;
  lib.closing = false;
  // A viewer entry only means "viewer open" while one is. Landing on one
  // any other way - Forward after closing it, or overshooting on the way
  // out - leaves a marker for a later close to trip over, so it is cleared.
  let marker = Boolean(e.state && e.state.viewer);
  if (marker && (closing || lib.viewing === null)) {
    history.replaceState(null, "", location.hash);
    marker = false;
  }
  applyRoute(parseRoute(location.hash), marker ? e.state : null);
});

// ------------------------------------------------------------------ settings

function applyTheme(theme) {
  const root = document.documentElement;
  if (theme === "light" || theme === "dark") root.dataset.theme = theme;
  else delete root.dataset.theme;
  // The browser's own chrome - the address bar on a phone - matches too.
  const color = getComputedStyle(root).getPropertyValue("--bg").trim();
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta && color) meta.content = color;
}

function setupSettings() {
  const menu = el("settings");
  const button = el("open-settings");

  // Placed under its button each time it opens: the header wraps on a
  // narrow screen, so there is no one place it always is.
  const place = () => {
    const rect = button.getBoundingClientRect();
    menu.style.top = `${Math.round(rect.bottom + 8)}px`;
    menu.style.right = `${Math.max(8, Math.round(window.innerWidth - rect.right))}px`;
  };
  if (typeof menu.showPopover === "function") {
    menu.addEventListener("beforetoggle", (e) => {
      if (e.newState === "open") {
        place();
        refreshBugLink();
      }
    });
  } else {
    // No popover support: a plain toggle, closed by clicking elsewhere.
    menu.hidden = true;
    button.addEventListener("click", (e) => {
      e.stopPropagation();
      place();
      if (menu.hidden) refreshBugLink();
      menu.hidden = !menu.hidden;
    });
    document.addEventListener("click", (e) => {
      if (!menu.contains(e.target)) menu.hidden = true;
    });
  }

  for (const radio of document.querySelectorAll('input[name="theme"]')) {
    radio.checked = radio.value === prefs.theme;
    radio.addEventListener("change", () => {
      savePref("theme", radio.value);
      applyTheme(radio.value);
    });
  }
  window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () =>
    applyTheme(prefs.theme)
  );
  applyTheme(prefs.theme);

  // Both need a secure context - localhost, or HTTPS - and are simply not
  // offered when the page is served over plain HTTP on the LAN.
  const sound = el("pref-sound");
  sound.checked = prefs.sound;
  sound.addEventListener("change", () => {
    savePref("sound", sound.checked);
    // Turning it on is a click, which is what lets audio start - and a
    // sample of what it will sound like.
    if (sound.checked) ding(true);
  });

  if ("Notification" in window && window.isSecureContext) {
    el("notify-row").hidden = false;
    const box = el("pref-notify");
    box.checked = prefs.notify && Notification.permission === "granted";
    box.addEventListener("change", async () => {
      if (box.checked && Notification.permission !== "granted") {
        const answer = await Notification.requestPermission();
        if (answer !== "granted") {
          box.checked = false;
          showMessage(
            "Desktop alerts are blocked",
            "Allow notifications for this site in the browser's settings."
          );
        }
      }
      savePref("notify", box.checked);
    });
  }

  if ("wakeLock" in navigator) {
    el("wake-row").hidden = false;
    const box = el("pref-wake");
    box.checked = prefs.wake;
    box.addEventListener("change", () => {
      savePref("wake", box.checked);
      applyWakeLock();
    });
    applyWakeLock();
  }

  if (document.fullscreenEnabled) {
    const full = el("go-fullscreen");
    full.hidden = false;
    full.addEventListener("click", () => {
      hideMenu();
      toggleFullscreen();
    });
  }

  setupNtfy();
  setupDaily();
  el("open-people").addEventListener("click", openPeople);
  el("open-rules").addEventListener("click", openRules);
  setupServerSettings();
  setupScene();
  el("open-help").addEventListener("click", openHelp);
  el("report-bug").addEventListener("click", hideMenu);
  setupSignOut();
}

// Sign out is only offered when the server has a login to sign out of.
async function setupSignOut() {
  const button = el("sign-out");
  try {
    const auth = await getJSON("/api/auth");
    button.hidden = !auth.enabled;
  } catch {
    return;
  }
  button.addEventListener("click", async () => {
    hideMenu();
    try {
      await fetch("/api/auth/logout", { method: "POST" });
    } finally {
      location.replace("/login");
    }
  });
}

// ------------------------------------------------------- push notifications

// Unlike everything else in the menu this is not a browser preference: the
// server sends the notifications, so a pause here is a pause for everyone.
// Only the length offered for the next pause is remembered per browser.
let ntfyTimer = null;

function setupNtfy() {
  const box = el("ntfy-on");
  const hours = el("ntfy-hours");
  hours.value = prefs.ntfyHours;
  if (hours.selectedIndex < 0) hours.value = "8";

  box.addEventListener("change", () => {
    setNtfy(box.checked ? { paused: false } : pauseRequest());
  });
  hours.addEventListener("change", () => {
    savePref("ntfyHours", hours.value);
    // Already paused: the new length counts from now, which is what someone
    // picking "2 hours" means whatever was chosen before.
    if (state.ntfy && state.ntfy.paused) setNtfy(pauseRequest());
  });
  setupWebPush();
}

function pauseRequest() {
  const value = el("ntfy-hours").value;
  return value ? { paused: true, hours: Number(value) } : { paused: true };
}

async function setNtfy(payload) {
  const box = el("ntfy-on");
  box.disabled = true;
  try {
    const response = await apiFetch("/api/ntfy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    state.ntfy = await response.json();
  } catch (err) {
    showMessage("Could not change push notifications", "The server is unreachable.");
  } finally {
    box.disabled = false;
    // Puts the switch back where the server says it is if the request failed.
    renderNtfy();
  }
}

function renderEmail() {
  const info = state.email;
  el("email-group").hidden = !(info && info.configured);
  const input = el("email-to");
  if (document.activeElement !== input) input.value = (info && info.to) || "";
  renderEmailNote();
}

// "Send by email" with nobody to send to would do nothing, silently.
function renderEmailNote() {
  const on = daily.enabled && daily.smtp && daily.email;
  el("daily-email-note").hidden = !(on && !(state.email && state.email.to));
}

function renderNtfy() {
  const info = state.ntfy;
  clearTimeout(ntfyTimer);
  ntfyTimer = null;
  el("ntfy-group").hidden = !(info && info.configured);
  renderWebPush();
  const paused = Boolean(info && info.configured && info.paused);
  el("ntfy-paused").hidden = !paused;
  el("ntfy-on").checked = !paused;

  const note = el("ntfy-note");
  note.classList.toggle("paused", paused);
  if (!paused) {
    note.textContent = "Turning this off pauses them for everyone.";
    return;
  }
  const text = info.until
    ? `Paused until ${friendlyTime(info.until)}`
    : "Paused until turned back on";
  note.textContent = text;
  el("ntfy-paused").title = `Push notifications are ${text.toLowerCase()}`;

  // The server ends the pause by itself and says nothing when it does, so
  // the page keeps its own time rather than show a pause that is over.
  if (info.until) {
    const left = new Date(info.until).getTime() - Date.now();
    ntfyTimer = setTimeout(() => {
      state.ntfy = { ...info, paused: false, until: null };
      renderNtfy();
    }, Math.max(0, left) + 1000);
  }
}

// --------------------------------------------------------------- web push

function webPushSupported() {
  return (
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window &&
    window.isSecureContext
  );
}

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const output = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) output[i] = raw.charCodeAt(i);
  return output;
}

function setupWebPush() {
  const box = el("webpush-on");
  if (!box) return;
  box.addEventListener("change", async () => {
    if (!webPushSupported()) return;
    box.disabled = true;
    try {
      if (box.checked) {
        if (Notification.permission !== "granted") {
          const answer = await Notification.requestPermission();
          if (answer !== "granted") {
            box.checked = false;
            showMessage(
              "Notifications are blocked",
              "Allow notifications for this site in the browser's settings."
            );
            return;
          }
        }
        const keyResp = await apiFetch("/api/push/key");
        if (!keyResp.ok) throw new Error(`${keyResp.status} ${keyResp.statusText}`);
        const keyData = await keyResp.json();
        if (!keyData.publicKey) {
          box.checked = false;
          showMessage("Push unavailable", "Web Push VAPID keys are not configured.");
          return;
        }
        const reg = await navigator.serviceWorker.register("/sw.js");
        await navigator.serviceWorker.ready;
        let sub = await reg.pushManager.getSubscription();
        if (!sub) {
          sub = await reg.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: urlBase64ToUint8Array(keyData.publicKey),
          });
        }
        const resp = await apiFetch("/api/push/subscribe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(sub.toJSON()),
        });
        if (!resp.ok) throw new Error(`${resp.status} ${resp.statusText}`);
      } else {
        const reg = await navigator.serviceWorker.getRegistration("/sw.js");
        const sub = reg ? await reg.pushManager.getSubscription() : null;
        if (sub) {
          await apiFetch("/api/push/subscribe", {
            method: "DELETE",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ endpoint: sub.endpoint }),
          });
          await sub.unsubscribe();
        }
      }
    } catch (err) {
      box.checked = !box.checked;
      showMessage("Could not update device notifications", String(err.message || err));
    } finally {
      box.disabled = false;
    }
  });
}

async function renderWebPush() {
  const row = el("webpush-row");
  const box = el("webpush-on");
  if (!row || !box) return;
  const enabled = Boolean(state.ntfy && state.ntfy.webpush && webPushSupported());
  row.hidden = !enabled;
  if (!enabled) return;
  try {
    const reg = await navigator.serviceWorker.getRegistration("/sw.js");
    const sub = reg ? await reg.pushManager.getSubscription() : null;
    box.checked = Boolean(sub) && Notification.permission === "granted";
  } catch {
    box.checked = false;
  }
}

// --------------------------------------------------------- daily summaries

function setupDaily() {
  const box = el("daily-on");
  box.addEventListener("change", () => setDaily(box, { enabled: box.checked }));
  const send = el("daily-notify");
  send.addEventListener("change", () => setDaily(send, { notify: send.checked }));
  const sendEmail = el("daily-email");
  sendEmail.addEventListener("change", () => setDaily(sendEmail, { email: sendEmail.checked }));
  const emailTo = el("email-to");
  emailTo.addEventListener("change", async () => {
    const to = emailTo.value.trim();
    emailTo.disabled = true;
    try {
      const response = await apiFetch("/api/email", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ to }),
      });
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      state.email = await response.json();
    } catch {
      showMessage("Could not save email address", "Check the address and try again.");
    } finally {
      emailTo.disabled = false;
      renderEmail();
    }
  });
  for (const box of document.querySelectorAll("[data-daily-scope]")) {
    box.addEventListener("change", () => {
      const scopes = [...document.querySelectorAll("[data-daily-scope]")]
        .filter((each) => each.checked)
        .map((each) => each.dataset.dailyScope);
      setDaily(box, { scopes });
    });
  }

  el("daily-backfill").addEventListener("click", askDailyBackfill);
  el("daily-cancel").addEventListener("click", cancelDailyBackfill);
  const dialog = el("daily-dialog");
  dialog.addEventListener("close", () => {
    rehomeToasts();
    if (dialog.returnValue === "ok") startDailyBackfill();
  });
  el("daily-more").addEventListener("click", () => loadDays(days.slug, true));
}

async function setDaily(box, payload) {
  box.disabled = true;
  try {
    const response = await apiFetch("/api/daily", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    Object.assign(daily, await response.json());
  } catch (err) {
    showMessage("Could not change daily summaries", "The server is unreachable.");
  } finally {
    box.disabled = false;
    if ("enabled" in payload || "scopes" in payload) days.slug = null;
    // Blocks for a kind just switched off go, and any just switched on come.
    if ("scopes" in payload) removeDaySummaries();
    // Puts the switch back where the server says it is if the request failed.
    renderDaily();
  }
}

function plural(count, word) {
  return `${count.toLocaleString()} ${word}${count === 1 ? "" : "s"}`;
}

function renderDaily() {
  el("daily-on").checked = daily.enabled;
  el("daily-scopes").hidden = !daily.enabled;
  const boxes = [...document.querySelectorAll("[data-daily-scope]")];
  for (const box of boxes) box.checked = daily.scopes.includes(box.dataset.dailyScope);
  // The last kind left on stays on: with none, the switch above says it.
  for (const box of boxes) box.disabled = box.checked && daily.scopes.length === 1;
  // With one location, its summary would be the all-cameras one again.
  const locations = daily.groups.filter((group) => group.kind === "location").length;
  el("daily-scope-location-row").hidden =
    locations < 2 && !daily.scopes.includes("location");
  el("daily-notify-row").hidden = !(daily.enabled && daily.ntfy);
  el("daily-notify").checked = daily.notify;
  el("daily-email-row").hidden = !(daily.enabled && daily.smtp);
  el("daily-email").checked = !!daily.email;
  renderEmailNote();
  const note = el("daily-note");
  const backfillButton = el("daily-backfill");
  const cancel = el("daily-cancel");
  const pill = el("daily-running");

  if (daily.running) {
    note.textContent = `Summarizing day ${Math.min(daily.done + 1, daily.total)} of ${daily.total}…`;
  } else if (!daily.enabled) {
    note.textContent = "Sends the day's descriptions to the model once a day.";
  } else if (daily.pending) {
    note.textContent = `${plural(daily.pending, "past day")} without one.`;
  } else {
    note.textContent = "Yesterday's are written after midnight.";
  }
  backfillButton.hidden = !(daily.enabled && !daily.running && daily.pending);
  backfillButton.textContent = `Summarize ${plural(daily.pending, "past day")}…`;
  cancel.hidden = !daily.running;
  el("daily-actions").hidden = backfillButton.hidden && cancel.hidden;
  pill.hidden = !daily.running;
  el("daily-running-label").textContent = `Summarizing ${daily.done}/${daily.total}`;

  el("detail-daily").hidden = !byCamera();
  if (daily.enabled) addDaySummaries();
  else removeDaySummaries();
  if (state.selected) {
    const camera = state.cameras.get(state.selected);
    if (camera) showDays(camera.slug);
  }
}

// Whether each camera gets a summary of its own, shown on its page.
function byCamera() {
  return daily.enabled && daily.scopes.includes("camera");
}

// The warning comes first, every time: a long archive is a lot of requests.
function askDailyBackfill() {
  hideMenu();
  const tokens = daily.tokens >= 1000
    ? `${Math.round(daily.tokens / 1000).toLocaleString()}k`
    : daily.tokens.toLocaleString();
  el("daily-warning").textContent =
    `This sends ${plural(daily.clips, "clip description")} from ` +
    `${plural(daily.pending, "day")} to ${state.model || "the model"}: ` +
    `${plural(daily.pending, "request")}, roughly ${tokens} tokens in, ` +
    "plus each reply.";
  const dialog = el("daily-dialog");
  dialog.returnValue = "";
  showModal(dialog);
}

async function startDailyBackfill() {
  try {
    const response = await apiFetch("/api/daily/backfill", { method: "POST" });
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    Object.assign(daily, await response.json());
  } catch (err) {
    showMessage("Could not start the summaries", "The server is unreachable.");
  }
  renderDaily();
}

async function cancelDailyBackfill() {
  try {
    const response = await apiFetch("/api/daily/backfill", { method: "DELETE" });
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    Object.assign(daily, await response.json());
  } catch (err) {
    showMessage("Could not cancel the summaries", "The server is unreachable.");
  }
  renderDaily();
}

// Fetch the day list for the camera on screen, unless it is already held.
function showDays(slug) {
  if (!byCamera() || !slug) return;
  if (days.slug === slug) return;
  days.slug = slug;
  days.list = [];
  days.more = false;
  renderDays();
  loadDays(slug);
}

async function loadDays(slug, older = false) {
  if (days.loading && older) return;
  days.loading = true;
  const params = new URLSearchParams({ limit: 7 });
  if (older && days.list.length) params.set("before", days.list[days.list.length - 1].date);
  try {
    const page = await getJSON(`/api/daily/${encodeURIComponent(slug)}?${params}`);
    // The camera on screen changed while this was out.
    if (days.slug !== slug) return;
    days.list = older ? [...days.list, ...page.days] : page.days;
    days.more = page.more;
  } catch (err) {
    if (days.slug === slug) days.slug = null;
    return;
  } finally {
    days.loading = false;
  }
  renderDays();
}

// A summary written here or anywhere else: in place, if that day is listed.
function mergeDay(slug, day) {
  const selector = `.day-summary[data-slug="${cssEscape(slug)}"][data-date="${day.date}"]`;
  for (const block of document.querySelectorAll(selector)) fillDaySummary(block, slug, day);
  if (days.slug !== slug) return;
  const at = days.list.findIndex((item) => item.date === day.date);
  if (at < 0) return;
  days.list[at] = day;
  days.busy.delete(`${slug}|${day.date}`);
  renderDays();
}

// "2026-11-03" is a calendar day where its summary's days run, not an
// instant, so it is read as noon there - safely that day whatever the offset.
function dayStamp(date, zone = homeZone) {
  return new Date(homeMidnight(date, zone) + 12 * 3600 * 1000).toISOString();
}

function renderDays() {
  const slug = days.slug;
  const rows = days.list.map((day) => {
    const row = document.createElement("li");
    row.className = "daily-row";

    const head = document.createElement("div");
    head.className = "daily-head";
    const label = document.createElement("button");
    label.type = "button";
    label.className = "daily-day";
    const zone = zoneOf({ slug });
    label.textContent = dayLabel(dayStamp(day.date, zone), zone);
    label.title = "Show this day in the library";
    label.addEventListener("click", () => openLibraryWith({ camera: slug, until: day.date }));
    const count = document.createElement("span");
    count.className = "timeline-note";
    count.textContent = day.clips ? plural(day.clips, "clip") : "";
    head.append(label, count);

    const { button, text } = daySummaryContent(slug, day);
    if (button) head.append(button);
    row.append(head, text);
    return row;
  });
  el("daily-list").replaceChildren(...rows);
  el("daily-empty").hidden = rows.length > 0 || days.loading;
  el("daily-more").hidden = !days.more;
}

// What one day's summary shows, wherever it is shown: its text, and a button
// to write it when there is something to write it from.
function daySummaryContent(slug, day) {
  const busy = days.busy.has(`${slug}|${day.date}`);
  let button = null;
  if (!day.today && day.described > 0 && (!day.summary || day.stale || busy)) {
    button = document.createElement("button");
    button.type = "button";
    button.className = "btn small";
    button.disabled = busy;
    button.textContent = busy ? "Summarizing…" : day.summary ? "Update" : "Summarize";
    if (day.stale) button.title = "Clips were described after this summary was written";
    button.addEventListener("click", (e) => {
      e.stopPropagation();
      summarizeDay(slug, day.date);
    });
  }

  const text = document.createElement("p");
  text.className = "daily-text";
  if (day.summary) {
    text.append(...describe(day.summary));
  } else {
    text.classList.add("empty");
    text.textContent = day.today
      ? "Written once the day is over."
      : day.described
        ? "No summary of this day yet."
        : "No descriptions to summarize.";
  }
  return { button, text };
}

// The summaries that head each day in the library as it is filtered now:
// the camera's own and its location's when narrowed to one, otherwise every
// camera's together and each location's - whichever of those are being
// written. A location whose days are not home's is only shown narrowed to
// one of its cameras, the one view whose headings are its days.
function librarySummaries() {
  if (!daily.enabled) return [];
  const writing = (group) => daily.scopes.includes(group.kind);
  const slug = lib.filters.camera;
  if (slug) {
    const camera = [...state.cameras.values()].find((c) => c.slug === slug);
    const location = daily.groups.find(
      (group) => group.kind === "location" && camera?.sync && group.name === camera.sync,
    );
    return [
      ...(daily.scopes.includes("camera") ? [{ key: slug, name: null }] : []),
      ...(location && writing(location) ? [location] : []),
    ];
  }
  return daily.groups.filter((group) => writing(group) && !group.time_zone);
}

// The library opens each past day with what the model made of it. One
// request per summary per day heading, only while summaries are on.
function addDaySummaries() {
  const wanted = librarySummaries();
  if (!wanted.length) return;
  const today = localDate(new Date(), viewZone());
  for (const heading of el("library-grid").querySelectorAll("h3.day[data-date]")) {
    const date = heading.dataset.date;
    if (date >= today) continue;
    const held = new Set();
    let last = heading;
    while (last.nextElementSibling?.classList.contains("day-summary")) {
      last = last.nextElementSibling;
      held.add(last.dataset.slug);
    }
    for (const { key, name } of wanted) {
      if (held.has(key)) continue;
      const block = document.createElement("div");
      block.className = "day-summary";
      block.dataset.slug = key;
      block.dataset.date = date;
      // Named when it is not the camera the library is narrowed to.
      if (name) block.dataset.name = name;
      block.hidden = true;
      last.after(block);
      last = block;
      loadDaySummary(block, key, date);
    }
  }
}

async function loadDaySummary(block, slug, date) {
  try {
    const day = await getJSON(`/api/daily/${encodeURIComponent(slug)}/${encodeURIComponent(date)}`);
    fillDaySummary(block, slug, day);
  } catch (err) {
    block.remove();
  }
}

function fillDaySummary(block, slug, day) {
  // A day with nothing described has nothing to say, here of all places.
  if (!day.summary && !day.described) {
    block.hidden = true;
    return;
  }
  const { button, text } = daySummaryContent(slug, day);
  if (block.dataset.name) {
    const label = document.createElement("strong");
    label.className = "day-summary-label";
    label.textContent = `${block.dataset.name}: `;
    text.prepend(label);
  }
  block.replaceChildren(text, ...(button ? [button] : []));
  block.hidden = false;
}

function removeDaySummaries() {
  for (const block of document.querySelectorAll(".day-summary")) block.remove();
}

function refreshDayBlocks(slug, date) {
  const selector = `.day-summary[data-slug="${cssEscape(slug)}"][data-date="${date}"]`;
  for (const block of document.querySelectorAll(selector)) loadDaySummary(block, slug, date);
}

async function summarizeDay(slug, date) {
  const key = `${slug}|${date}`;
  if (days.busy.has(key)) return;
  days.busy.add(key);
  renderDays();
  refreshDayBlocks(slug, date);
  try {
    const result = await post(`/api/daily/${encodeURIComponent(slug)}/${encodeURIComponent(date)}`, {});
    if (result.status === "ok") mergeDay(slug, result.day);
    else showMessage("No summary written", result.message || "The server said no.");
  } catch (err) {
    showMessage("No summary written", "The server is unreachable.");
  } finally {
    days.busy.delete(key);
    renderDays();
    refreshDayBlocks(slug, date);
  }
}

function hideMenu() {
  const menu = el("settings");
  if (typeof menu.hidePopover === "function") {
    if (menu.matches(":popover-open")) menu.hidePopover();
  } else {
    menu.hidden = true;
  }
}

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else document.documentElement.requestFullscreen().catch(() => {});
}

// ------------------------------------------------------------- bug reports

const ISSUE_URL = "https://github.com/gudlyf/blynky/issues/new";

// Point "Report a bug" at GitHub's issue form with the version and setup
// already filled in. Built ahead of the click rather than on it, because a
// window opened after an await is one a popup blocker is free to stop. The
// server only hands over versions and counts - nothing that names a camera,
// a place or an account - since the issue is public.
async function refreshBugLink() {
  let info = {};
  try {
    info = await getJSON("/api/diagnostics");
  } catch {
    // Still worth a link: the user can fill in what we couldn't.
  }
  const standalone =
    window.matchMedia("(display-mode: standalone)").matches ||
    navigator.standalone === true;
  const yesNo = (v) => (v === undefined ? "unknown" : v ? "yes" : "no");
  const lines = [
    `Blynky: ${info.version ?? "unknown"}${info.commit ? ` (${info.commit})` : ""}`,
    `blinkpy: ${info.blinkpy ?? "unknown"}`,
    `Python: ${info.python ?? "unknown"} on ${info.platform ?? "unknown"}`,
    `Docker: ${yesNo(info.docker)}`,
    `ffmpeg: ${info.ffmpeg === undefined ? "unknown" : info.ffmpeg ? "found" : "missing"}`,
    `Vision model: ${info.model ?? "unknown"}`,
    `Status: ${info.status ?? state.status}`,
    `Cameras: ${info.cameras ?? "unknown"} (${info.offline ?? "?"} offline) ` +
      `across ${info.systems ?? "?"} sync system(s)`,
    `Poll interval: ${info.poll_seconds ?? state.pollSeconds}s`,
    `ntfy configured: ${yesNo(info.ntfy)}`,
    `Known people: ${yesNo(info.identify)}`,
    `Login: ${yesNo(info.login)}`,
    `Browser: ${navigator.userAgent}`,
    `Installed app: ${standalone ? "yes" : "no"}`,
    `Theme: ${prefs.theme}`,
  ];
  const params = new URLSearchParams({
    template: "bug_report.yml",
    version: info.version ?? "",
    environment: lines.join("\n"),
  });
  el("report-bug").href = `${ISSUE_URL}?${params}`;
  // Same request, so the menu's footer says which build is running too.
  if (info.version) {
    el("app-version").textContent =
      `Blynky v${info.version}${info.commit ? ` · ${info.commit}` : ""}`;
  }
}

function openHelp() {
  hideMenu();
  showModal(el("help-dialog"));
}

// -------------------------------------------------------------------- login

function applyStatus(status, message) {
  state.status = status;
  const overlay = el("overlay");

  if (status === "watching") {
    overlay.hidden = true;
    return;
  }
  if (status === "starting") {
    setStatus("starting up", "");
    return;
  }
  if (status === "needs-credentials" || status === "awaiting-2fa") {
    // Anything modal would sit over the sign-in form in the top layer.
    closeViewerNow();
    for (const dialog of document.querySelectorAll("dialog[open]")) closeDialog(dialog);
    overlay.hidden = false;
    const needCode = status === "awaiting-2fa";
    el("login-form").hidden = needCode;
    el("tfa-form").hidden = !needCode;
    // Say why we are asking, when the server told us.
    showError("login-error", needCode ? "" : message);
    el(needCode ? "code" : "username").focus();
    setStatus(needCode ? "awaiting code" : "sign in required", "down");
  }
}

function showError(id, message) {
  const box = el(id);
  box.textContent = message || "";
  box.hidden = !message;
}

// With AUTH_USER set, a session that has run out answers 401. Going to the
// login page beats every button quietly failing; the page brings the browser
// back here, fragment and all, once signed in.
function toLogin() {
  const here = location.pathname + location.search;
  location.replace(`/login?next=${encodeURIComponent(here)}${location.hash}`);
}

async function apiFetch(url, options) {
  const response = await fetch(url, options);
  if (response.status === 401) {
    toLogin();
    // Never settles: the page is going away, and nothing should render an
    // error in the meantime.
    return new Promise(() => {});
  }
  return response;
}

async function post(url, payload) {
  const response = await apiFetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return response.json();
}

async function getJSON(url) {
  const response = await apiFetch(url);
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  return response.json();
}

el("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const button = el("login-submit");
  button.disabled = true;
  button.textContent = "Signing in…";
  showError("login-error", "");

  try {
    const result = await post("/api/login", {
      username: el("username").value,
      password: el("password").value,
    });
    // Clear the password either way; it lives on the server side now.
    el("password").value = "";

    if (result.status === "2fa_required") {
      applyStatus("awaiting-2fa");
    } else if (result.status === "connected") {
      applyStatus("watching");
    } else {
      showError("login-error", result.message || "Sign-in failed.");
    }
  } catch (err) {
    showError("login-error", "Could not reach the server.");
  } finally {
    button.disabled = false;
    button.textContent = "Sign in";
  }
});

el("tfa-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const button = el("tfa-submit");
  button.disabled = true;
  button.textContent = "Verifying…";
  showError("tfa-error", "");

  try {
    const result = await post("/api/2fa", { code: el("code").value });
    el("code").value = "";
    if (result.status === "connected") {
      applyStatus("watching");
    } else {
      showError("tfa-error", result.message || "Verification failed.");
    }
  } catch (err) {
    showError("tfa-error", "Could not reach the server.");
  } finally {
    button.disabled = false;
    button.textContent = "Verify";
  }
});

// ------------------------------------------------------------------- wiring

el("back").addEventListener("click", () => transition(backToGrid));
el("detail-prev").addEventListener("click", () => stepCamera(-1));
el("detail-next").addEventListener("click", () => stepCamera(1));
el("stage-play").addEventListener("click", () => el("toggle-media").click());
el("detail-library").addEventListener("click", () => {
  const camera = state.cameras.get(state.selected);
  if (camera) transition(() => openLibraryWith({ camera: camera.slug }));
});

el("tab-cameras").addEventListener("click", () => {
  if (lib.open) transition(() => closeLibrary());
  else if (state.selected) transition(backToGrid);
  else window.scrollTo({ top: 0, behavior: "smooth" });
});
el("open-library").addEventListener("click", () => {
  if (!lib.open) transition(openLibrary);
});
el("library-more").addEventListener("click", loadLibraryPage);
el("filter-camera").addEventListener("change", applyFilters);
el("filter-kind").addEventListener("change", applyFilters);
el("filter-starred").addEventListener("click", toggleStarredFilter);
el("viewer-star").addEventListener("click", () => {
  if (lib.viewing !== null) toggleStar(lib.items[lib.viewing].id);
});
el("filter-subject").addEventListener("change", applyFilters);
el("filter-until").addEventListener("change", applyFilters);
el("filter-clear").addEventListener("click", clearFilters);
el("describe-missing").addEventListener("click", startBackfill);
el("sync-now").addEventListener("click", startSync);
el("follow").addEventListener("change", (e) => savePref("follow", e.target.checked));
el("timeline-people").addEventListener("change", (e) => setPeopleOnly(e.target.checked));
el("detail-timeline-people").addEventListener("change", (e) =>
  setPeopleOnly(e.target.checked)
);
el("filter-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  // A question waits for Enter or Ask: searching for its literal words
  // as they are typed would only flash "nothing found".
  if (el("filter-search").value.trim().endsWith("?")) return;
  searchTimer = setTimeout(applyFilters, 250);
});
el("filter-search").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && el("filter-search").value.trim().endsWith("?")) {
    e.preventDefault();
    askLibrary();
  }
});
el("filter-ask").addEventListener("click", askLibrary);
el("filter-since").addEventListener("change", applyFilters);

el("who-new").addEventListener("click", newPerson);
el("name-cancel").addEventListener("click", () => closeDialog(el("name-dialog"), ""));

el("viewer-close").addEventListener("click", closeViewer);
el("viewer-prev").addEventListener("click", () => stepViewer(-1));
el("viewer-next").addEventListener("click", () => stepViewer(1));
// Clicking the backdrop closes; clicking the media itself must not.
el("viewer").addEventListener("click", (e) => {
  if (e.target === el("viewer")) closeViewer();
});
// Esc on a modal dialog closes it outright; route it through closeViewer so
// the history entry goes with it.
el("viewer").addEventListener("cancel", (e) => {
  e.preventDefault();
  closeViewer();
});
el("viewer").addEventListener("close", () => {
  if (lib.viewing !== null) closeViewerNow();
});

// A horizontal swipe across the picture steps through the archive on a
// touch screen, as the arrow keys do on a keyboard. A touch that starts on
// the video's control bar is scrubbing, not swiping.
(() => {
  const stage = el("viewer-stage");
  let start = null;
  stage.addEventListener(
    "touchstart",
    (e) => {
      if (e.touches.length !== 1) {
        start = null;
        return;
      }
      const touch = e.touches[0];
      const video = el("viewer-video");
      if (!video.hidden && e.target === video) {
        const rect = video.getBoundingClientRect();
        if (touch.clientY > rect.bottom - 64) {
          start = null;
          return;
        }
      }
      start = { x: touch.clientX, y: touch.clientY };
    },
    { passive: true }
  );
  stage.addEventListener(
    "touchend",
    (e) => {
      if (!start) return;
      const touch = e.changedTouches[0];
      const dx = touch.clientX - start.x;
      const dy = touch.clientY - start.y;
      start = null;
      if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.5) {
        stepViewer(dx < 0 ? 1 : -1);
      }
    },
    { passive: true }
  );
})();

// Whatever closes a dialog, the popups go back to where they can be clicked.
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("close", rehomeToasts);
}

// Every smaller dialog closes from its close button or its backdrop.
for (const dialog of document.querySelectorAll("dialog.sheet")) {
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog) closeDialog(dialog);
  });
  for (const button of dialog.querySelectorAll("[data-close]")) {
    button.addEventListener("click", () => closeDialog(dialog));
  }
}

// Pull the next page in as the bottom of the list comes into view, so
// scrolling the archive does not mean hunting for a button.
new IntersectionObserver(
  (entries) => {
    if (entries.some((entry) => entry.isIntersecting) && lib.open && lib.next) {
      loadLibraryPage();
    }
  },
  { rootMargin: "600px" }
).observe(el("library-more").parentElement);

// Sticky day headings sit under the header, whose height changes as it wraps.
new ResizeObserver(([entry]) => {
  const height = Math.round(entry.target.getBoundingClientRect().height);
  document.documentElement.style.setProperty("--header-h", `${height}px`);
}).observe(document.querySelector(".topbar"));

// ----------------------------------------------------------------- keyboard

function typingIn(target) {
  return Boolean(
    target.closest && target.closest("input, select, textarea, [contenteditable]")
  );
}

document.addEventListener("keydown", (e) => {
  if (e.defaultPrevented || e.isComposing) return;
  // The sign-in form and any smaller dialog handle their own keys.
  if (!el("overlay").hidden) return;
  if (document.querySelector("dialog.sheet[open]")) return;
  const menu = el("settings");
  if (menu.matches && menu.matches(":popover-open")) return;

  // Innermost thing first: the viewer sits on top of the library, which sits
  // in place of the grid.
  if (lib.viewing !== null) {
    if (e.key === "Escape") {
      e.preventDefault();
      closeViewer();
    } else if (e.key === "ArrowLeft") stepViewer(-1);
    else if (e.key === "ArrowRight") stepViewer(1);
    else if (e.key === "*" && !typingIn(e.target)) toggleStar(lib.items[lib.viewing].id);
    return;
  }

  if (e.key === "Escape") {
    // The first Esc leaves the search box; the next leaves the library.
    if (typingIn(e.target)) {
      e.target.blur();
      return;
    }
    if (lib.open) transition(() => closeLibrary());
    else if (state.selected) transition(backToGrid);
    return;
  }

  if (typingIn(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
  // A focused video seeks with the arrow keys.
  const onVideo = e.target.tagName === "VIDEO";

  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  const names = [...state.cameras.keys()];

  if (/^[1-9]$/.test(key) && names[Number(key) - 1]) {
    transition(() => isolate(names[Number(key) - 1]));
  } else if (key === "g") {
    if (lib.open) transition(() => closeLibrary());
    else if (state.selected) transition(backToGrid);
  } else if (key === "l") {
    if (!lib.open) transition(openLibrary);
  } else if (key === "/") {
    e.preventDefault();
    if (!lib.open) openLibrary();
    el("filter-search").focus();
  } else if (key === "s") {
    startSync();
  } else if (key === "f") {
    const follow = el("follow");
    follow.checked = !follow.checked;
    savePref("follow", follow.checked);
    showMessage(follow.checked ? "Following motion" : "Not following motion", "");
  } else if (key === "?") {
    openHelp();
  } else if (state.selected && !lib.open) {
    if (key === "ArrowLeft" && !onVideo) stepCamera(-1);
    else if (key === "ArrowRight" && !onVideo) stepCamera(1);
    else if (key === "p" && !el("toggle-media").hidden) el("toggle-media").click();
    else if (key === "r") snap(state.selected);
  }
});

// -------------------------------------------------------------------- start

el("follow").checked = prefs.follow;
state.peopleOnly = prefs.peopleOnly;
el("timeline-people").checked = state.peopleOnly;
el("detail-timeline-people").checked = state.peopleOnly;
setupSettings();

// A reload keeps history.state, including the marker of a viewer that is no
// longer open.
if (history.state && history.state.viewer) history.replaceState(null, "", location.hash);
applyRoute(parseRoute(location.hash), null);

connect();
refreshSync();
