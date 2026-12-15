"use strict";

const $ = (id) => document.getElementById(id);
const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ?";
const points = [1, 3, 3, 2, 1, 4, 2, 4, 1, 8, 5, 1, 3, 1, 1, 3, 10, 1, 1, 1, 1, 4, 4, 8, 4, 10, 0];
const premiums = [
  "T..d...T...d..T", ".D...t...t...D.", "..D...d.d...D..", "d..D...d...D..d",
  "....D.....D....", ".t...t...t...t.", "..d...d.d...d..", "T..d...D...d..T",
  "..d...d.d...d..", ".t...t...t...t.", "....D.....D....", "d..D...d...D..d",
  "..D...d.d...D..", ".D...t...t...D.", "T..d...T...d..T",
];
const labels = {T: "TW", D: "DW", t: "TL", d: "DL", ".": ""};
const names = new Map();
const tabs = ["arena", "replay", "historical", "protocol"];
let route = readRoute(), match = null, matches = [], matchesLoaded = false, matchError = "";
let game = null, current = 0, playback = null, followLive = false, logRows = [];
let polling = false, stale = false, submitting = false, enginesLoading = false;
let arenaToken = "";
let gameRequest = 0, matchRequest = 0, pairKey = null, pairRows = new Map();
let archive = [], archiveStats = null, archiveLoading = false;

function node(tag, value = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function button(text, click) {
  const element = node("button", text);
  element.type = "button";
  element.addEventListener("click", click);
  return element;
}

function option(text, value) {
  return new Option(text, value);
}

async function api(path, options) {
  const headers = new Headers(options?.headers);
  if (arenaToken) headers.set("Authorization", "Bearer " + arenaToken);
  const response = await fetch("/api/" + path, {...options, headers});
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) $("auth-form").hidden = false;
    const retry = response.headers.get("Retry-After");
    const message = data.error || "Request failed (" + response.status + ")";
    throw Object.assign(new Error(retry ? message + " Retry in " + retry + " seconds." : message), {status: response.status});
  }
  return response.json();
}

function readRoute() {
  const params = new URLSearchParams(location.search);
  const tab = params.get("tab");
  const archive = params.get("archive");
  const game = params.get("game");
  return {
    tab: tabs.includes(tab) ? tab : game !== null || archive !== null ? "replay" : "arena",
    match: params.get("match"),
    game: archive === null ? game : null,
    archive,
  };
}

function navigate(next, mode = "pushState") {
  const previous = route;
  route = next;
  if (mode) {
    const url = new URL(location.href);
    const values = {...route, game: route.tab === "replay" ? route.game : null, archive: route.tab === "replay" ? route.archive : null};
    for (const [key, value] of Object.entries(values)) {
      if (value === null) url.searchParams.delete(key);
      else url.searchParams.set(key, value);
    }
    if (url.href !== location.href) history[mode](null, "", url);
  }
  for (const control of document.querySelectorAll("[data-tab]")) {
    const active = route.tab === control.dataset.tab;
    $(control.dataset.tab).hidden = !active;
    if (active) control.setAttribute("aria-current", "page");
    else control.removeAttribute("aria-current");
  }
  if (route.match !== previous.match) {
    match = null;
    matchError = "";
    renderMatch();
    renderMatchChoices();
    updateMatch().catch(markStale);
  }
  const changedGame = route.game !== previous.game || route.archive !== previous.archive ||
    (route.match !== previous.match && route.game !== null && previous.match !== null);
  if (changedGame) resetGame();
  if (route.tab === "replay") syncReplay();
  else stopPlaying();
}

function navigateTab(tab) {
  if (tab === route.tab) return;
  navigate({...route, tab, game: null, archive: null});
}

const matchLabel = (entry) => "#" + entry.id + " · " + entry.engines.map((id) => names.get(id) || id).join(" vs ");
const signed = (score) => score > 0 ? "+" + score : String(score);
const rounded = (score) => signed(Math.round(score * 10) / 10);
const recordLabel = ({wins, losses, ties}) => [wins, losses, ties].join("–");
const gameLabel = (entry) => "Seed " + entry.seed + " · Game " + (entry.leg + 1);

function changeText(element, value) {
  if (element.textContent !== String(value)) element.textContent = value;
}

function setOptions(select, entries, selected) {
  const existing = new Map([...select.options].map((entry) => [entry.value, entry]));
  entries.forEach(([label, value], index) => {
    const key = String(value);
    const entry = existing.get(key) || option(label, key);
    changeText(entry, label);
    if (select.options[index] !== entry) select.insertBefore(entry, select.options[index] || null);
    existing.delete(key);
  });
  for (const entry of existing.values()) entry.remove();
  if (selected !== null && select.value !== String(selected)) select.value = selected;
}

function row(values) {
  const tr = node("tr");
  for (const value of values) {
    const td = node("td");
    td.append(value);
    tr.append(td);
  }
  return tr;
}

function renderStats(id, stats) {
  const container = $(id);
  if (container.dataset.stats !== stats.join("|")) {
    container.replaceChildren(...stats.map((value) => node("span", value)));
    container.dataset.stats = stats.join("|");
  }
}

function renderMatchChoices() {
  const entries = matches.map((entry) => [matchLabel(entry), entry.id]);
  if (route.match !== null && !entries.some(([, id]) => String(id) === route.match)) {
    entries.push([match ? matchLabel(match) : "Match #" + route.match, route.match]);
  }
  setOptions($("match-choice"), entries.length ? entries : [[matchesLoaded ? "No matches yet" : "Loading matches…", ""]], route.match);
  $("match-choice").disabled = !entries.length;
}

function renderMatch() {
  changeText($("match-status"), match ? ({complete: "Complete", running: "Running", queued: "Queued", error: "Error"}[match.status]) :
    matchError ? "Error" : route.match !== null || !matchesLoaded ? "Loading" : "No matches");
  const message = match?.error || matchError || (match?.status === "running"
    ? match.games.filter((entry) => entry.reason).length + " / " + (2 * match.seeds.length) + " games complete. Replays update while games run."
    : match?.status === "queued" ? "Waiting for a match worker."
    : !match ? (route.match !== null || !matchesLoaded ? "Loading matches…" : "Run your first paired match to see results here.") : "");
  changeText($("match-message"), message);
  $("match-message").hidden = !message;
  $("match-message").classList.toggle("warning", Boolean(matchError || match?.error));
  $("match-stats").hidden = !match?.result;
  $("pair-table").hidden = !match;
  $("match-footnote").hidden = !match;
  if (!match) return;
  if (match.result) {
    renderStats("match-stats", [
      "Total A spread " + signed(match.result.total_spread),
      "Average per seed " + rounded(match.result.average_spread),
      "A W–L–T " + recordLabel(match.result),
    ]);
  }
  if (pairKey !== match.id) {
    pairKey = match.id;
    pairRows = new Map(match.seeds.map((seed) => [seed, row([seed, "Pending", "Pending", "—"])]));
    $("pairs").replaceChildren(...pairRows.values());
  }
  for (const seed of match.seeds) {
    const cells = pairRows.get(seed).cells;
    for (const entry of match.games.filter((candidate) => candidate.seed === seed)) {
      const cell = cells[entry.leg + 1];
      const label = (entry.reason ? entry.scores.join("–") : "Turn " + entry.turns) + " ↗";
      if (cell.firstElementChild) changeText(cell.firstElementChild, label);
      else cell.replaceChildren(button(label, () => openGame(entry.id)));
    }
    const pair = match.result?.pairs.find((entry) => entry.seed === seed);
    changeText(cells[3], pair ? signed(pair.duplicate_spread) : "—");
  }
}

function gameChoices() {
  const games = match?.games || [];
  $("game-choice-label").hidden = route.game === null || !games.some((entry) => String(entry.id) === route.game);
  if (!$("game-choice-label").hidden) {
    setOptions($("game-choice"), games.map((entry) => [gameLabel(entry), entry.id]), route.game);
  }
}

async function updateMatch() {
  const id = route.match;
  if (id === null) return;
  const request = ++matchRequest;
  try {
    const entry = await api("matches/" + encodeURIComponent(id));
    if (request !== matchRequest || id !== route.match) return;
    match = entry;
    matchError = "";
    renderMatch();
    renderMatchChoices();
    gameChoices();
    syncReplay();
  } catch (error) {
    if (request !== matchRequest || id !== route.match) return;
    if (error.status !== 404) throw error;
    matchError = "Match not found. Pick another match or start a new one.";
    renderMatch();
    syncReplay();
  }
}

function updateRunControl() {
  const note = enginesLoading ? "Loading engines…" : !names.size ? "Engine list is unavailable."
    : submitting ? "Submitting match…"
    : stale ? "Waiting for the server to reconnect…" : !matchesLoaded ? "Checking match status…" : "";
  $("run-match").disabled = Boolean(note);
  changeText($("run-note"), note);
  $("run-note").hidden = !note;
}

async function loadEngines() {
  if (enginesLoading) return;
  enginesLoading = true;
  $("engine-error").hidden = true;
  updateRunControl();
  try {
    const entries = await api("engines");
    if (!entries.length) throw new Error("No engines are registered.");
    for (const engine of entries) names.set(engine.id, engine.name);
    const options = [...names].map(([key, name]) => [name, key]);
    for (const id of ["engine-a", "engine-b"]) {
      setOptions($(id), options, id === "engine-b" && names.has("csw24-baseline") ? "csw24-baseline" : options[0][1]);
      $(id).disabled = false;
    }
    renderMatchChoices();
  } catch (error) {
    $("engine-error-message").textContent = "Could not load engines: " + error.message;
    $("engine-error").hidden = false;
  } finally {
    enginesLoading = false;
    updateRunControl();
  }
}

async function refreshMatches() {
  matches = await api("matches");
  matchesLoaded = true;
  if (route.match === null && route.game === null && matches.length) {
    navigate({...route, match: String(matches[0].id)}, "replaceState");
  } else if (route.match !== null) {
    const selected = matches.find((entry) => String(entry.id) === route.match);
    if (!match || ["queued", "running"].includes(match.status) || (selected && match.status !== selected.status)) {
      await updateMatch();
    }
  }
  renderMatchChoices();
  renderMatch();
}

function setStatus(message) {
  $("form-status").hidden = !message;
  $("form-status").textContent = message;
}

async function submitMatch(event) {
  event.preventDefault();
  if ($("run-match").disabled) return;
  const raw = $("seeds").value.trim();
  const values = raw ? raw.split(",").map((seed) => seed.trim()) : null;
  if (values?.some((value) => !/^\d+$/.test(value))) {
    setStatus("Enter comma-separated integer seeds or leave the field blank.");
    return;
  }
  submitting = true;
  updateRunControl();
  setStatus("Starting match…");
  try {
    const data = await api("matches", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({engines: [$("engine-a").value, $("engine-b").value], seeds: values?.map(Number)}),
    });
    navigate({tab: "arena", match: String(data.match_id), game: null, archive: null});
    setStatus("Match #" + data.match_id + " accepted.");
    poll();
  } catch (error) {
    setStatus(error.message);
  } finally {
    submitting = false;
    updateRunControl();
  }
}

function face(letter, className) {
  const blank = letter === "?" || letter !== letter.toUpperCase();
  const name = letter.toUpperCase();
  const tile = node("span", name, className + " tile" + (blank ? " blank" : ""));
  const value = blank ? 0 : points[letters.indexOf(name)];
  tile.append(node("small", value));
  tile.setAttribute("aria-label", (blank ? "Blank " : "") + name + ", " + value + " points");
  return tile;
}

function renderBoard(frame, previous) {
  const cells = [node("span", "", "axis")];
  for (const letter of letters.slice(0, 15)) cells.push(node("span", letter, "cell axis"));
  for (let r = 0; r < 15; r++) {
    cells.push(node("span", r + 1, "cell axis"));
    for (let c = 0; c < 15; c++) {
      const letter = frame.board_after[r][c], premium = premiums[r][c];
      if (letter === ".") {
        cells.push(node("span", r === 7 && c === 7 ? "★" : labels[premium], "cell " + premium.replace(".", "")));
      } else {
        const fresh = previous && previous.board_after[r][c] === ".";
        cells.push(face(letter, "cell" + (fresh ? " fresh" : "")));
      }
    }
  }
  $("board").replaceChildren(...cells);
}

function renderRacks(frame) {
  $("racks").replaceChildren(...game.players.map((player, seat) => {
    const rack = node("div", "", "rack");
    const line = node("div", "", "spread");
    line.append(node("strong", (seat + 1) + " · " + player), node("strong", frame.scores_after[seat], "mono"));
    const rackTiles = node("div", "", "rack-tiles");
    const drawn = [...(current === 0 ? game.opening_draws[seat] : frame.player_idx === seat ? frame.drawn_tiles : "")];
    for (const letter of frame.racks_after[seat]) {
      const index = drawn.indexOf(letter);
      rackTiles.append(face(letter, "rack-tile" + (index >= 0 ? " fresh" : "")));
      if (index >= 0) drawn.splice(index, 1);
    }
    if (!rackTiles.children.length) rackTiles.append(node("span", "Empty rack", "muted"));
    rack.append(line, rackTiles);
    return rack;
  }));
  const drawn = current > 0 ? frame.drawn_tiles || "—" : game.opening_draws.join(" / ");
  $("current-draw").textContent = (current > 0 ? "Drawn: " : "Opening draws: ") + drawn;
}

function renderBag(frame) {
  $("bag-total").textContent = frame.bag_after_count + " remaining";
  $("bag").replaceChildren(...[...letters].map((letter) => {
    const count = frame.bag_remaining.counts[letter];
    const cell = node("div", "", "bag-cell" + (count === 0 ? " zero" : ""));
    cell.append(node("strong", letter), node("span", count));
    return cell;
  }));
  $("bag-change").textContent = current > 0 ? "Bag: " + frame.bag_before_count + " → " + frame.bag_after_count : "After opening deal";
}

function moveLabel(move) {
  if (move.action === "M") return move.coord + " " + move.tiles;
  return move.action === "E" ? "Exchange " + move.tiles : "Pass";
}

function hasAdjustment() {
  return Boolean(game?.reason && game.turns.length && game.adjustments?.length === 2);
}

function finalIndex() {
  return game.turns.length + Number(hasAdjustment());
}

function isLive() {
  return Boolean(game && !game.reason && match?.status !== "error");
}

function renderLog() {
  for (const turn of game.turns.slice(logRows.length)) {
    const log = row([
      button(String(turn.turn), () => step(turn.turn)), turn.player_name, moveLabel(turn.move),
      signed(turn.move.score), turn.drawn_tiles || "—", turn.bag_before_count + " → " + turn.bag_after_count,
      turn.think_ms == null ? "—" : turn.think_ms + " ms",
    ]);
    logRows.push(log);
    $("move-log").append(log);
  }
  if (hasAdjustment() && logRows.length === game.turns.length) {
    const log = row([button("Final", () => step(finalIndex())), ""]);
    const detail = log.cells[1];
    detail.colSpan = 6;
    detail.className = "adjustment";
    detail.append(node("strong", "WESPA endgame rack adjustment"));
    for (const [seat, adjustment] of game.adjustments.entries()) {
      const score = game.scores[seat];
      detail.append(node("span", "Seat " + (seat + 1) + " (" + game.players[seat] + "): " +
        (score - adjustment) + " " + (adjustment < 0 ? "− " : "+ ") + Math.abs(adjustment) + " = " + score));
    }
    logRows.push(log);
    $("move-log").append(log);
  }
  changeText($("log-note"), game.historical ? "Draw order not recorded" : "Draw order as dealt");
}

function seek(index, scroll = false) {
  if (!game) return;
  const moveCount = game.turns.length;
  current = Math.max(0, Math.min(index, finalIndex()));
  const moveIndex = Math.min(current, moveCount);
  let frame = moveIndex ? game.turns[moveIndex - 1] : game.initial;
  if (hasAdjustment() && current === moveCount) {
    frame = {...frame, scores_after: game.scores.map((score, seat) => score - game.adjustments[seat])};
  } else if (current > moveCount) {
    frame = {...frame, player_idx: null, drawn_tiles: "", bag_before_count: frame.bag_after_count};
  }
  const previous = current > moveCount ? frame : moveIndex > 1 ? game.turns[moveIndex - 2] : moveIndex ? game.initial : null;
  renderBoard(frame, previous);
  renderRacks(frame);
  renderBag(frame);
  for (const [i, log] of logRows.entries()) log.classList.toggle("current", i + 1 === current);
  if (scroll) {
    if (current) logRows[current - 1]?.scrollIntoView({block: "nearest", inline: "nearest", container: "nearest"});
    else $("move-scroll").scrollTop = 0;
  }
  $("scrub").value = current;
  changeText($("turn-number"), current > moveCount ? "Final score" : current + " / " + moveCount);
  // Keep the focused control in place if a poll changes its availability.
  for (const [id, blocked] of [["prev-turn", current === 0], ["next-turn", current === finalIndex()]]) {
    $(id).setAttribute("aria-disabled", String(blocked));
  }
  $("jump-live").hidden = !isLive() || followLive || current === moveCount;
}

function step(index) {
  if (!game) return;
  stopPlaying();
  followLive = isLive() && index >= game.turns.length;
  seek(index, true);
}

function stopPlaying() {
  clearInterval(playback);
  playback = null;
  changeText($("play"), "Play");
  $("play").setAttribute("aria-label", "Play replay");
}

function togglePlaying() {
  if (playback) {
    stopPlaying();
    return;
  }
  if (!game || !finalIndex()) return;
  followLive = false;
  if (current === finalIndex()) seek(0, true);
  changeText($("play"), "Pause");
  $("play").setAttribute("aria-label", "Pause replay");
  playback = setInterval(() => {
    seek(current + 1, true);
    if (current === finalIndex()) stopPlaying();
  }, 700);
}

function showGame(entry, opening = false) {
  game = entry;
  $("replay-notice").hidden = true;
  $("viewer").hidden = false;
  changeText($("game-title"), entry.players.join(" vs "));
  changeText($("game-caption"), (entry.seed == null ? "Audit record" : "Seed " + entry.seed) +
    " · " + (entry.reason || (match?.status === "error" ? "Match stopped" : "In progress")));
  $("scrub").max = finalIndex();
  $("play").setAttribute("aria-disabled", String(!finalIndex()));
  gameChoices();
  archiveNav();
  renderLog();
  if (opening) followLive = isLive();
  if (followLive && !isLive()) followLive = false;
  const target = opening ? (isLive() ? finalIndex() : Math.min(1, finalIndex()))
    : followLive ? finalIndex() : current;
  seek(target, !opening && followLive);
  if (opening) {
    $("move-scroll").scrollTop = 0;
    $("move-scroll").scrollLeft = 0;
  }
}

function resetGame() {
  ++gameRequest;
  stopPlaying();
  game = null;
  current = 0;
  followLive = false;
  logRows = [];
  $("move-log").replaceChildren();
  $("move-scroll").scrollTop = 0;
  $("viewer").hidden = true;
  $("game-error").hidden = true;
  $("replay-notice").textContent = "";
}

function showGameError(error) {
  $("viewer").hidden = true;
  $("replay-notice").hidden = true;
  $("game-error").hidden = false;
  const notFound = error.status === 404;
  $("game-error-title").textContent = notFound ? "Game not found" : "Could not load game";
  $("game-error-message").textContent = notFound ? "This game ID is unavailable or does not belong to the selected match." : error.message;
  $("retry-game").hidden = notFound;
}

function gamePath() {
  return route.archive !== null ? "historical/" + encodeURIComponent(route.archive) : "games/" + encodeURIComponent(route.game);
}

async function loadGame() {
  const request = ++gameRequest;
  $("game-error").hidden = true;
  $("replay-notice").hidden = false;
  $("replay-notice").textContent = "Loading game…";
  try {
    const entry = await api(gamePath());
    if (request !== gameRequest) return;
    if (route.game !== null && entry.match_id != null) {
      const owner = String(entry.match_id);
      if (route.match !== null && route.match !== owner) throw Object.assign(new Error("Wrong match"), {status: 404});
      if (route.match === null) navigate({...route, match: owner}, "replaceState");
    }
    showGame(entry, true);
  } catch (error) {
    if (request === gameRequest) showGameError(error);
  }
}

function syncReplay() {
  if (route.tab !== "replay" || game || !$("game-error").hidden) return;
  if (route.game !== null || route.archive !== null) {
    if ($("replay-notice").textContent !== "Loading game…" || $("replay-notice").hidden) loadGame();
    return;
  }
  if (match?.games.length) {
    navigate({...route, game: String(match.games[0].id)}, "replaceState");
    return;
  }
  $("replay-notice").hidden = false;
  const note = match?.status === "queued" ? "Waiting for a match worker…"
    : match?.status === "running" ? "Waiting for the first game to start…"
    : matchError || (route.match !== null && !match ? "Loading match…" : "Open a game from the Arena or Historical tab to start.");
  changeText($("replay-notice"), note);
}

function openGame(id, historical = false) {
  navigate({...route, tab: "replay", game: historical ? null : String(id), archive: historical ? id : null});
}

function markStale() {
  stale = true;
  $("offline").hidden = false;
  updateRunControl();
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    await refreshMatches();
    if (route.tab === "replay" && route.game !== null && game && !game.reason) {
      const request = gameRequest, previous = game;
      const entry = await api(gamePath());
      if (request === gameRequest && (entry.turns.length !== previous.turns.length || entry.reason !== previous.reason ||
          match?.status === "error")) {
        const wasFollowing = followLive;
        showGame(entry);
        if (wasFollowing && entry.reason) seek(finalIndex(), true);
      }
    }
    stale = false;
    $("offline").hidden = true;
  } catch (error) {
    if (error.status !== 401) markStale();
  } finally {
    polling = false;
    updateRunControl();
  }
}

function visibleArchive() {
  const filter = $("archive-filter").value;
  const sort = $("archive-sort").value;
  const entries = archive.filter((entry) => !filter || entry.outcome === filter);
  if (sort !== "seed") entries.sort((a, b) => {
    if (a.spread == null) return b.spread == null ? 0 : 1;
    if (b.spread == null) return -1;
    return sort === "high" ? b.spread - a.spread : a.spread - b.spread;
  });
  return entries;
}

function nearbyArchive(offset) {
  const entries = visibleArchive();
  const index = entries.findIndex((entry) => entry.name === route.archive);
  return index < 0 ? null : entries[index + offset];
}

function archiveNav() {
  $("archive-nav").hidden = route.archive === null;
  $("prev-game").disabled = !nearbyArchive(-1);
  $("next-game").disabled = !nearbyArchive(1);
}

function renderArchive() {
  renderStats("archive-summary", archiveStats ? [
    "Engine W–L–T " + recordLabel(archiveStats),
    "Average Engine spread " + (archiveStats.average_spread === null ? "—" : rounded(archiveStats.average_spread)),
    archive.length + " games",
  ] : []);
  const entries = visibleArchive();
  $("archive-empty").hidden = Boolean(entries.length);
  $("archive-games").replaceChildren(...entries.map((entry) => {
    const seat = entry.players?.findIndex((player) => player === "Engine" || player === "Independent Engine");
    return row([
      button(entry.name, () => openGame(entry.name, true)),
      entry.scores?.[seat] ?? "—", entry.scores?.[1 - seat] ?? "—",
      entry.error || ({win: "Win", loss: "Loss", tie: "Tie"}[entry.outcome] ?? "—"),
      entry.spread == null ? "—" : signed(entry.spread),
    ]);
  }));
  archiveNav();
}

async function loadArchive() {
  if (archiveLoading) return;
  archiveLoading = true;
  $("archive-notice").hidden = false;
  $("archive-notice").textContent = "Loading archive…";
  $("retry-archive").hidden = true;
  try {
    const data = await api("historical?summary=1");
    archive = Array.isArray(data) ? [...data].sort((a, b) => a.name.localeCompare(b.name, undefined, {numeric: true})) : data.games;
    archiveStats = data.summary;
    $("archive-notice").hidden = Boolean(archive.length);
    $("archive-notice").textContent = "No historical records are installed.";
    $("archive").hidden = !archive.length;
    renderArchive();
  } catch (error) {
    $("archive-notice").textContent = "Could not load historical games: " + error.message;
    $("retry-archive").hidden = false;
  } finally {
    archiveLoading = false;
  }
}

function init() {
  $("auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("auth-token");
    arenaToken = input.value;
    input.value = "";
    try {
      await api("engines");
      $("auth-form").hidden = true;
      changeText($("auth-error"), "");
      if (!names.size) loadEngines();
      loadArchive();
      if (route.tab === "replay" && (route.game !== null || route.archive !== null) && !game) loadGame();
      poll();
    } catch (error) {
      arenaToken = "";
      changeText($("auth-error"), error.message);
    }
  });
  for (const control of document.querySelectorAll("[data-tab]")) {
    control.addEventListener("click", () => navigateTab(control.dataset.tab));
  }
  window.addEventListener("popstate", () => navigate(readRoute(), null));
  $("match-form").addEventListener("submit", submitMatch);
  $("match-choice").addEventListener("change", (event) => {
    navigate({tab: "arena", match: event.target.value, game: null, archive: null});
  });
  $("game-choice").addEventListener("change", (event) => openGame(event.target.value));
  $("prev-turn").addEventListener("click", () => { if (current > 0) step(current - 1); });
  $("next-turn").addEventListener("click", () => { if (game && current < finalIndex()) step(current + 1); });
  $("scrub").addEventListener("input", (event) => step(Number(event.target.value)));
  $("jump-live").addEventListener("click", () => {
    step(game.turns.length);
    $("scrub").focus({preventScroll: true});
  });
  $("play").addEventListener("click", togglePlaying);
  $("replay-back").addEventListener("click", () => navigateTab("arena"));
  $("retry-game").addEventListener("click", loadGame);
  $("retry-engines").addEventListener("click", loadEngines);
  $("retry-archive").addEventListener("click", loadArchive);
  $("archive-filter").addEventListener("change", renderArchive);
  $("archive-sort").addEventListener("change", renderArchive);
  for (const [id, offset] of [["prev-game", -1], ["next-game", 1]]) {
    $(id).addEventListener("click", () => {
      const entry = nearbyArchive(offset);
      if (entry) openGame(entry.name, true);
    });
  }
  document.addEventListener("keydown", (event) => {
    if (route.tab !== "replay" || !game || event.target.matches("input, select, textarea")) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    step(current + (event.key === "ArrowLeft" ? -1 : 1));
  });
  navigate(route, null);
  loadEngines();
  loadArchive();
  poll();
  setInterval(poll, 1500);
}

init();
