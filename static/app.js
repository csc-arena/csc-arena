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
let tab = "arena", matchId = null, match = null, gameId = null, historicalName = null;
let game = null, current = 0, playback = null, logRows = [], replayRequest = 0, matchRequest = 0;
let polling = false, submitting = false, running = false;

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
  const response = await fetch("/api/" + path, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || "Request failed (" + response.status + ")");
  }
  return response.json();
}

function chooseTab(next) {
  tab = next;
  for (const control of document.querySelectorAll("[data-tab]")) {
    const active = next === control.dataset.tab;
    $(control.dataset.tab).hidden = !active;
    if (active) control.setAttribute("aria-current", "page");
    else control.removeAttribute("aria-current");
  }
  if (next !== "replay") stopPlaying();
  else if (!game && gameId === null && historicalName === null && match?.games.length) openGame(match.games[0].id);
}

const matchLabel = (entry) => "#" + entry.id + " · " + entry.engines.map((id) => names.get(id) || id).join(" vs ");
const signed = (score) => score > 0 ? "+" + score : String(score);
const gameLabel = (entry) => "Seed " + entry.seed + " · Game " + (entry.leg + 1);

function row(values) {
  const tr = node("tr");
  for (const value of values) {
    const td = node("td");
    td.append(value);
    tr.append(td);
  }
  return tr;
}

function table(headers) {
  const element = node("table");
  const tr = node("tr");
  tr.append(...headers.map((header) => node("th", header)));
  element.createTHead().append(tr);
  const wrapper = node("div", "", "table-scroll");
  wrapper.append(element);
  return [wrapper, element.createTBody()];
}

function renderMatch() {
  const scoreboard = $("scoreboard");
  scoreboard.replaceChildren();
  $("match-status").textContent = match ? ({complete: "Complete", running: "Running", error: "Error"}[match.status]) : "No matches";
  if (!match) {
    scoreboard.append(node("p", "Run your first paired match to see results here."));
    return;
  }
  if (match.error) scoreboard.append(node("p", match.error, "notice"));
  if (match.status === "running") {
    const complete = match.games.filter((entry) => entry.reason).length;
    scoreboard.append(node("p", complete + " / " + (2 * match.seeds.length) + " games complete. Replays update while games run."));
  }
  if (match.result) {
    const stats = node("div", "", "stats");
    stats.append(...[
      "Total A spread " + signed(match.result.total_spread),
      "Average per seed " + signed(Math.round(match.result.average_spread * 10) / 10),
      "A W–L–T " + [match.result.wins, match.result.losses, match.result.ties].join("–"),
    ].map((value) => node("span", value)));
    scoreboard.append(stats);
  }
  const [pairTable, pairs] = table(["Seed", "Game 1", "Game 2", "A spread"]);
  for (const seed of match.seeds) {
    const games = [0, 1].map((leg) => match.games.find((entry) => entry.seed === seed && entry.leg === leg));
    const pair = match.result?.pairs.find((entry) => entry.seed === seed);
    pairs.append(row([seed, ...games.map((entry) => {
      if (!entry) return "Pending";
      const state = entry.reason ? entry.scores.join("–") : "Turn " + entry.turns;
      return button(state + " ↗", () => openGame(entry.id));
    }), pair ? signed(pair.duplicate_spread) : "—"]));
  }
  scoreboard.append(pairTable, node("p", "Game scores are shown in seat order. Engine A starts Game 1; Engine B starts Game 2.", "muted"));
}

function gameChoices() {
  $("game-choice-label").hidden = gameId === null || !match?.games.some((entry) => entry.id === gameId);
  if (!$("game-choice-label").hidden) {
    $("game-choice").replaceChildren(...match.games.map((entry) => option(gameLabel(entry), entry.id)));
    $("game-choice").value = gameId;
  }
}

async function updateMatch(id) {
  const request = ++matchRequest;
  const entry = await api("matches/" + id);
  if (request !== matchRequest || id !== matchId) return;
  match = entry;
  renderMatch();
  gameChoices();
  if (tab === "replay" && !game && !historicalName && gameId === null && match.games.length) openGame(match.games[0].id);
}

async function refreshMatches() {
  const list = await api("matches");
  running = list.some((entry) => entry.status === "running");
  $("run-match").disabled = running || submitting;
  if (!list.some((entry) => entry.id === matchId)) matchId = list[0]?.id ?? null;
  const select = $("match-choice");
  const options = list.map((entry) => option(matchLabel(entry), entry.id));
  select.replaceChildren(...(options.length ? options : [option("No matches yet", "")]));
  select.disabled = !options.length;
  if (matchId !== null) {
    select.value = matchId;
    const selected = list.find((entry) => entry.id === matchId);
    if (!match || match.id !== matchId || match.status !== selected.status || selected.status === "running") {
      await updateMatch(matchId);
    }
  } else {
    match = null;
    renderMatch();
  }
}

function setStatus(message) {
  $("form-status").hidden = !message;
  $("form-status").textContent = message;
}

async function submitMatch(event) {
  event.preventDefault();
  const raw = $("seeds").value.trim();
  const values = raw ? raw.split(",").map((seed) => seed.trim()) : null;
  if (values?.some((value) => !/^\d+$/.test(value))) {
    setStatus("Enter comma-separated integer seeds or leave the field blank.");
    return;
  }
  submitting = true;
  $("run-match").disabled = true;
  setStatus("Starting match…");
  try {
    const data = await api("matches", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({engines: [$("engine-a").value, $("engine-b").value], seeds: values?.map(Number)}),
    });
    matchId = data.match_id;
    setStatus("Match #" + matchId + " started.");
    await refreshMatches();
  } catch (error) {
    setStatus(error.message);
  } finally {
    submitting = false;
    $("run-match").disabled = running;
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

function renderLog() {
  logRows = game.turns.map((turn) => row([
    button(String(turn.turn), () => { stopPlaying(); seek(turn.turn); }), turn.player_name, moveLabel(turn.move),
    signed(turn.move.score), turn.drawn_tiles || "—", turn.bag_before_count + " → " + turn.bag_after_count,
    turn.think_ms == null ? "—" : turn.think_ms + " ms",
  ]));
  $("move-log").replaceChildren(...logRows);
  $("log-note").textContent = game.historical ? "Draw order not recorded" : "Draw order as dealt";
}

function seek(index) {
  if (!game) return;
  current = Math.max(0, Math.min(index, game.turns.length));
  const frame = current ? game.turns[current - 1] : game.initial;
  const previous = current > 1 ? game.turns[current - 2] : current ? game.initial : null;
  renderBoard(frame, previous);
  renderRacks(frame);
  renderBag(frame);
  for (const [i, log] of logRows.entries()) log.classList.toggle("current", i + 1 === current);
  $("scrub").value = current;
  $("turn-number").textContent = current + " / " + game.turns.length;
  $("prev-turn").disabled = current === 0;
  $("next-turn").disabled = current === game.turns.length;
}

function stopPlaying() {
  clearInterval(playback);
  playback = null;
  $("play").textContent = "Play";
  $("play").setAttribute("aria-label", "Play replay");
}

function togglePlaying() {
  if (playback) {
    stopPlaying();
    return;
  }
  if (!game?.turns.length) return;
  if (current === game.turns.length) seek(0);
  $("play").textContent = "Pause";
  $("play").setAttribute("aria-label", "Pause replay");
  playback = setInterval(() => {
    seek(current + 1);
    if (current === game.turns.length) stopPlaying();
  }, 700);
}

function showGame(entry, position) {
  game = entry;
  $("replay-notice").hidden = true;
  $("viewer").hidden = false;
  $("game-title").textContent = entry.players.join(" vs ");
  const adjustment = entry.adjustments?.some(Boolean) ? " · Endgame adjustment " + entry.adjustments.map(signed).join(" / ") : "";
  $("game-caption").textContent = (entry.seed == null ? "Audit record" : "Seed " + entry.seed) +
    " · " + (entry.reason || "In progress") + adjustment;
  $("scrub").max = entry.turns.length;
  $("play").disabled = !entry.turns.length;
  gameChoices();
  renderLog();
  seek(position);
}

async function openGame(id, archive = false) {
  const request = ++replayRequest;
  stopPlaying();
  gameId = archive ? null : id;
  historicalName = archive ? id : null;
  game = null;
  chooseTab("replay");
  $("viewer").hidden = true;
  $("replay-notice").hidden = false;
  $("replay-notice").textContent = "Loading game…";
  try {
    const entry = await api(archive ? "historical/" + encodeURIComponent(id) : "games/" + id);
    if (request === replayRequest) showGame(entry, Math.min(1, entry.turns.length));
  } catch (error) {
    if (request === replayRequest) $("replay-notice").textContent = error.message;
  }
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    await refreshMatches();
    if (tab === "replay" && gameId !== null && game && !game.reason) {
      const id = gameId, request = replayRequest;
      const entry = await api("games/" + id);
      if (request === replayRequest && (entry.turns.length !== game.turns.length || entry.reason !== game.reason)) {
        const tailing = !playback && current === game.turns.length;
        showGame(entry, tailing ? entry.turns.length : current);
      }
    }
  } catch (error) {
    if (!match) $("scoreboard").textContent = error.message;
  } finally {
    polling = false;
  }
}

async function loadArchive() {
  const archive = $("archive");
  try {
    const records = await api("historical");
    archive.replaceChildren(...records.map(({name}) => button(name, () => openGame(name, true))));
    if (!records.length) archive.textContent = "No historical records are installed.";
  } catch (error) {
    archive.textContent = error.message;
  }
}

async function init() {
  for (const control of document.querySelectorAll("[data-tab]")) {
    control.addEventListener("click", () => chooseTab(control.dataset.tab));
  }
  $("match-form").addEventListener("submit", submitMatch);
  $("match-choice").addEventListener("change", async (event) => {
    matchId = Number(event.target.value);
    try {
      await updateMatch(matchId);
    } catch (error) {
      $("scoreboard").textContent = error.message;
    }
  });
  $("game-choice").addEventListener("change", (event) => openGame(Number(event.target.value)));
  $("prev-turn").addEventListener("click", () => { stopPlaying(); seek(current - 1); });
  $("next-turn").addEventListener("click", () => { stopPlaying(); seek(current + 1); });
  $("scrub").addEventListener("input", (event) => { stopPlaying(); seek(Number(event.target.value)); });
  $("play").addEventListener("click", togglePlaying);
  document.addEventListener("keydown", (event) => {
    if (tab !== "replay" || !game || event.target.matches("input, select, textarea")) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    stopPlaying();
    seek(current + (event.key === "ArrowLeft" ? -1 : 1));
  });
  loadArchive();
  try {
    for (const engine of await api("engines")) names.set(engine.id, engine.name);
    for (const id of ["engine-a", "engine-b"]) {
      $(id).replaceChildren(...[...names].map(([key, name]) => option(name, key)));
    }
    $("engine-b").value = "csw24-baseline";
  } catch (error) {
    setStatus(error.message);
  }
  await poll();
  setInterval(poll, 1500);
}

init();
