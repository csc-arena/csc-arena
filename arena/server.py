import json
import logging
import os
import random
import sqlite3
import threading
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .adapters import BUILTINS, HISTORICAL_DIR, WORD_LIST
from .historical import archive_entry, archive_paths, archive_summary, read_game
from .referee import dictionary, play_match

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get("ARENA_DB", "/home/ubuntu/repos/scrabble-arena-data/arena.db"))
STATIC = {
    "/": ("index.html", "text/html"),
    "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "application/javascript"),
}
FAVICON = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
<rect width="32" height="32" rx="5" fill="#215640"/>
<text x="7" y="23" fill="#fff" font-family="monospace" font-size="23" font-weight="bold">A</text>
<text x="22" y="26" fill="#fff" font-family="monospace" font-size="8">1</text>
</svg>"""
START_LOCK = threading.Lock()
MAX_SEEDS = 8
LOG = logging.getLogger(__name__)


@contextmanager
def connect():
    with closing(sqlite3.connect(DB)) as connection, connection:
        connection.row_factory = sqlite3.Row
        yield connection


def init_db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS matches (
                id INTEGER PRIMARY KEY,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                engines TEXT NOT NULL,
                seeds TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                result TEXT,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS games (
                id INTEGER PRIMARY KEY,
                match_id INTEGER NOT NULL REFERENCES matches(id),
                seed INTEGER NOT NULL,
                leg INTEGER NOT NULL,
                document TEXT NOT NULL,
                UNIQUE(match_id, seed, leg)
            );
            UPDATE matches SET status = 'error', error = 'Server restarted before the match completed'
            WHERE status = 'running';
        """)


def match_row(row):
    result = dict(row)
    for key in ("engines", "seeds", "result"):
        result[key] = json.loads(result[key]) if result[key] is not None else None
    return result


def list_matches():
    with connect() as db:
        return [match_row(row) for row in db.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 40")]


def get_match(match_id):
    with connect() as db:
        row = db.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
        if row is None:
            return None
        result = match_row(row)
        result["games"] = [
            dict(game) for game in db.execute("""
                SELECT id, seed, leg, json_extract(document, '$.players') AS players,
                    json_extract(document, '$.scores') AS scores,
                    json_array_length(document, '$.turns') AS turns,
                    json_extract(document, '$.reason') AS reason
                FROM games WHERE match_id = ? ORDER BY id
            """, (match_id,))
        ]
        for game in result["games"]:
            for key in ("players", "scores"):
                game[key] = json.loads(game[key])
        return result


def get_game(game_id):
    with connect() as db:
        row = db.execute("SELECT match_id, document FROM games WHERE id = ?", (game_id,)).fetchone()
        return {"match_id": row["match_id"], **json.loads(row["document"])} if row else None


def run_match(match_id, ids, seeds):
    def persist(seed, leg, frame):
        with connect() as db:
            db.execute("""
                INSERT INTO games (match_id, seed, leg, document) VALUES (?, ?, ?, ?)
                ON CONFLICT(match_id, seed, leg) DO UPDATE SET document = excluded.document
            """, (match_id, seed, leg, json.dumps(frame, separators=(",", ":"))))

    try:
        result = play_match(seeds, tuple(BUILTINS[key] for key in ids), dictionary(WORD_LIST), persist)
    except (RuntimeError, OSError, ValueError) as exc:
        LOG.error("Match %s failed: %s", match_id, exc)
        status, result, error = "error", None, str(exc)
    else:
        status, error = "complete", None

    with connect() as db:
        db.execute("UPDATE matches SET status = ?, result = ?, error = ? WHERE id = ?",
                   (status, json.dumps(result), error, match_id))


def start_match(ids, seeds):
    with START_LOCK, connect() as db:
        if db.execute("SELECT 1 FROM matches WHERE status = 'running'").fetchone():
            return None
        match_id = db.execute("INSERT INTO matches (engines, seeds) VALUES (?, ?)",
                              (json.dumps(ids), json.dumps(seeds))).lastrowid
    threading.Thread(target=run_match, args=(match_id, ids, seeds), daemon=True).start()
    return match_id


def match_request(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    ids, seeds = data.get("engines"), data.get("seeds")
    if not isinstance(ids, list) or len(ids) != 2 or any(type(key) is not str or key not in BUILTINS for key in ids):
        raise ValueError("Select two registered engines")
    if seeds is None:
        seeds = [random.SystemRandom().randrange(2**32)]
    if (not isinstance(seeds, list) or not 1 <= len(seeds) <= MAX_SEEDS
            or any(type(seed) is not int or not 0 <= seed < 2**32 for seed in seeds)
            or len(set(seeds)) != len(seeds)):
        raise ValueError("Provide 1–8 distinct integer seeds from 0 to 4294967295")
    return ids, seeds


def archives():
    return {path.stem: path for path in archive_paths(HISTORICAL_DIR)}


def archive_catalog():
    games = []
    for name, path in archives().items():
        try:
            games.append(archive_entry(path, path.stat().st_mtime_ns))
        except (OSError, ValueError) as exc:
            LOG.error("Archive %s failed: %s", path.name, exc)
            games.append({"name": name, "error": "Historical record could not be read"})
    return games


class Handler(BaseHTTPRequestHandler):
    def payload(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def json(self, value, status=200):
        self.payload(status, json.dumps(value).encode(), "application/json")

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path in STATIC:
            name, content_type = STATIC[path]
            self.payload(200, (ROOT / "static" / name).read_bytes(), content_type)
            return
        if path == "/favicon.ico":
            self.payload(200, FAVICON, "image/svg+xml")
            return
        if path == "/api/health":
            self.json({"status": "ok"})
            return
        if path == "/api/engines":
            self.json([{"id": key, "name": engine.name} for key, engine in BUILTINS.items()])
            return
        if path == "/api/matches":
            self.json(list_matches())
            return
        if path == "/api/historical":
            games = archive_catalog()
            self.json({"games": games, "summary": archive_summary(games)} if "summary" in parse_qs(url.query) else games)
            return
        base, _, key = path.rpartition("/")
        result = None
        if key.isascii() and key.isdecimal() and len(key) <= 18:
            if base == "/api/matches":
                result = get_match(int(key))
            elif base == "/api/games":
                result = get_game(int(key))
        if base == "/api/historical":
            archive = archives().get(unquote(key).removesuffix(".gcg"))
            if archive:
                try:
                    result = read_game(archive)
                except (OSError, ValueError) as exc:
                    LOG.error("Archive %s failed: %s", archive.name, exc)
                    self.json({"error": "Historical record could not be read"}, 422)
                    return
        if result is None:
            self.json({"error": "Not found"}, 404)
        else:
            self.json(result)

    def do_POST(self):
        if urlsplit(self.path).path != "/api/matches":
            self.json({"error": "Not found"}, 404)
            return
        if self.headers.get_content_type() != "application/json":
            self.json({"error": "Expected application/json"}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Expected a JSON body of 1–4096 bytes")
            ids, seeds = match_request(json.loads(self.rfile.read(length)))
        except (ValueError, RecursionError) as exc:
            self.json({"error": str(exc)}, 400)
            return
        match_id = start_match(ids, seeds)
        if match_id is None:
            self.json({"error": "Another match is running. Try again when it finishes."}, 409)
        else:
            self.json({"match_id": match_id}, 202)


def main():
    logging.basicConfig(level=logging.INFO)
    dictionary(WORD_LIST)
    init_db()
    with ThreadingHTTPServer((os.environ.get("ARENA_HOST", "0.0.0.0"), int(os.environ.get("PORT", "8080"))), Handler) as server:
        if not list_matches():
            start_match(["csw24-398a0bd-fast", "csw24-baseline"], [24])
        LOG.info("Arena listening on port %s", server.server_port)
        server.serve_forever()


if __name__ == "__main__":
    main()
