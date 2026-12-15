import hmac
import json
import logging
import os
import random
import sqlite3
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http import HTTPStatus
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .adapters import BUILTINS, HISTORICAL_DIR, WORD_LIST
from .historical import archive_entry, archive_paths, archive_summary, read_game
from .limits import MatchPool, RateLimiter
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
MAX_SEEDS = 8
MAX_BODY = 16 * 1024
LOG = logging.getLogger(__name__)
SECURITY_HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "same-origin"),
    ("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
)


def env_int(name, default, minimum=1):
    value = int(os.environ.get(name, default))
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def wordlist_signature(path):
    if not path.is_file():
        raise OSError("not a readable regular file")
    with path.open("rb") as source:
        stat = os.fstat(source.fileno())
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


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
            WHERE status IN ('running', 'queued');
        """)


def match_row(row):
    result = dict(row)
    for key in ("engines", "seeds", "result"):
        result[key] = json.loads(result[key]) if result[key] is not None else None
    return result


def list_matches():
    with connect() as db:
        return [match_row(row) for row in db.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 40")]


def seat_names(engine_ids, leg, recorded):
    seats = engine_ids if leg == 0 else engine_ids[::-1]
    return [BUILTINS[key].name if key in BUILTINS else name for key, name in zip(seats, recorded)]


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
            game["players"] = seat_names(result["engines"], game["leg"], json.loads(game["players"]))
            game["scores"] = json.loads(game["scores"])
        return result


def get_game(game_id):
    with connect() as db:
        row = db.execute("""
            SELECT games.match_id, games.leg, games.document, matches.engines
            FROM games JOIN matches ON matches.id = games.match_id WHERE games.id = ?
        """, (game_id,)).fetchone()
    if row is None:
        return None
    game = json.loads(row["document"])
    game["players"] = seat_names(json.loads(row["engines"]), row["leg"], game["players"])
    for turn in game["turns"]:
        turn["player_name"] = game["players"][turn["player_idx"]]
    return {"match_id": row["match_id"], **game}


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


def match_request(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    if data.keys() - {"engines", "seeds"}:
        raise ValueError("Only engines and seeds fields are supported")
    ids, seeds = data.get("engines"), data.get("seeds")
    if not isinstance(ids, list) or len(ids) != 2 or any(type(key) is not str or key not in BUILTINS for key in ids):
        raise ValueError("Select two registered engines")
    if "seeds" not in data:
        seeds = [random.SystemRandom().randrange(2**32)]
    if (not isinstance(seeds, list) or not 1 <= len(seeds) <= MAX_SEEDS
            or any(type(seed) is not int or not 0 <= seed < 2**32 for seed in seeds)
            or len(set(seeds)) != len(seeds)):
        raise ValueError("Provide 1–8 distinct integer seeds from 0 to 4294967295")
    return ids, seeds


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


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


class RequestTimeout(Exception):
    pass


def read_body(stream, length, timeout, sock=None):
    deadline = time.monotonic() + timeout
    try:
        if sock is None:
            return stream.read(length)
        read = getattr(stream, "read1", None)
        data = bytearray()
        while len(data) < length:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RequestTimeout
            sock.settimeout(remaining)
            chunk = read(length - len(data)) if read else stream.read(1)
            if not chunk:
                break
            data.extend(chunk)
        return bytes(data)
    except TimeoutError as exc:
        raise RequestTimeout from exc


def response(value, status=200, content_type="application/json", headers=()):
    body = json.dumps(value).encode() if content_type == "application/json" else value
    return status, [
        ("Content-Type", content_type + "; charset=utf-8"),
        ("Content-Length", str(len(body))),
        *SECURITY_HEADERS, *headers,
    ], body


def error(message, status, *headers):
    return response({"error": message}, status, headers=headers)


def initialize_wordlist():
    try:
        signature = wordlist_signature(WORD_LIST)
        return signature, len(dictionary(WORD_LIST))
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"Cannot load CSW24 word list at {WORD_LIST}: {exc}. "
            "Supply a readable uppercase CSW24 word list with ARENA_WORD_LIST=/path/to/csw24.txt."
        ) from exc


class Arena:
    def __init__(self):
        self.wordlist_signature, self.dictionary_words = initialize_wordlist()
        self.timeout = env_int("ARENA_REQUEST_TIMEOUT", 15)
        self.token = os.environ.get("ARENA_AUTH_TOKEN", "").encode()
        self.trust_proxy = os.environ.get("ARENA_TRUST_PROXY") == "1"
        self.rate = RateLimiter(env_int("ARENA_RATE_LIMIT_MAX", 10), env_int("ARENA_RATE_LIMIT_WINDOW", 60))
        self.pool = MatchPool(connect, run_match, env_int("ARENA_MAX_WORKERS", 2), env_int("ARENA_MAX_QUEUE", 8, 0))
        init_db()
        if not list_matches() and all(self.engine_available(engine) for engine in BUILTINS.values()):
            self.pool.submit(["csw24-398a0bd-fast", "csw24-baseline"], [24])

    @staticmethod
    def engine_available(engine):
        executable = Path(engine.command[0])
        return executable.is_file() and os.access(executable, os.X_OK)

    def health(self):
        try:
            dictionary_ok = self.wordlist_signature == wordlist_signature(WORD_LIST)
        except OSError:
            dictionary_ok = False
        try:
            with connect() as db:
                db.execute("SELECT id FROM matches LIMIT 1").fetchone()
                db.execute("SELECT id FROM games LIMIT 1").fetchone()
            db_ok = True
        except sqlite3.Error:
            db_ok = False
        active, queued = self.pool.counts()
        ready = db_ok and dictionary_ok
        return response({
            "status": "ok" if ready else "unavailable",
            "dictionary_words": self.dictionary_words if dictionary_ok else 0,
            "engines_available": sum(self.engine_available(engine) for engine in BUILTINS.values()),
            "active_matches": active, "queued_matches": queued, "max_workers": self.pool.max_workers,
            "max_queue": self.pool.max_queue, "db_ok": db_ok,
        }, 200 if ready else 503)

    def route(self, method, url, headers, stream, peer, sock=None):
        path = url.path
        if path == "/api/health" and method == "GET":
            return self.health()
        if self.token and path.startswith("/api/"):
            scheme, _, credential = headers.get("Authorization", "").partition(" ")
            valid = hmac.compare_digest(credential.encode(), self.token)
            if scheme.lower() != "bearer" or not valid:
                return error("A valid bearer token is required", 401, ("WWW-Authenticate", "Bearer"))
        if method == "POST" and path == "/api/matches":
            return self.create_match(headers, stream, peer, sock)
        if method != "GET":
            return error("Method not allowed", 405, ("Allow", "GET, POST"))
        return get_route(url)

    def create_match(self, headers, stream, peer, sock):
        ip = peer
        if self.trust_proxy:
            try:
                ip = str(ip_address(headers.get("X-Forwarded-For", "").split(",")[0].strip()))
            except ValueError:
                pass
        retry = self.rate.retry_after(ip)
        if retry is not None:
            return error("Too many match requests. Try again later.", 429, ("Retry-After", str(retry)))
        length = headers.get("Content-Length", "")
        if headers.get("Transfer-Encoding") or not length.isascii() or not length.isdecimal():
            return error("Expected one valid Content-Length and no Transfer-Encoding", 400)
        length = length.lstrip("0") or "0"
        if len(length) > len(str(MAX_BODY)):
            return error("Match request body exceeds 16 KiB", 413)
        length = int(length)
        if length > MAX_BODY:
            return error("Match request body exceeds 16 KiB", 413)
        if not length:
            return error("Expected a JSON body", 400)
        if headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            return error("Expected application/json", 415)
        try:
            body = read_body(stream, length, self.timeout, sock)
            if len(body) != length:
                return error("Incomplete request body", 400)
            ids, seeds = match_request(json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields))
        except RequestTimeout:
            return error("Request body timed out", 408)
        except (ValueError, RecursionError):
            return error("Invalid match JSON; provide two registered engine IDs and optional distinct integer seeds (0–4294967295)", 400)
        if not all(self.engine_available(BUILTINS[key]) for key in ids):
            return error("A selected engine executable is unavailable", 503)
        try:
            if self.wordlist_signature != wordlist_signature(WORD_LIST):
                raise OSError
        except OSError:
            return error("The word list is unavailable. An operator must check the mount and restart the server.", 503)
        match_id = self.pool.submit(ids, seeds)
        if match_id is None:
            return error("Match queue is full. Try again later.", 503, ("Retry-After", "5"))
        return response({"match_id": match_id}, 202)


def get_route(url):
    path = url.path
    if path in STATIC:
        name, content_type = STATIC[path]
        return response((ROOT / "static" / name).read_bytes(), content_type=content_type)
    if path == "/favicon.ico":
        return response(FAVICON, content_type="image/svg+xml")
    if path == "/api/engines":
        return response([{"id": key, "name": engine.name} for key, engine in BUILTINS.items()
                         if Arena.engine_available(engine)])
    if path == "/api/matches":
        return response(list_matches())
    if path == "/api/historical":
        games = archive_catalog()
        return response({"games": games, "summary": archive_summary(games)} if "summary" in parse_qs(url.query) else games)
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
                return error("Historical record could not be read", 422)
    return error("Not found", 404) if result is None else response(result)


def route_request(arena, method, target, headers, stream, peer, sock=None):
    try:
        url = urlsplit(target)
    except ValueError:
        return error("Invalid request target", 400)
    try:
        return arena.route(method, url, headers, stream, peer, sock)
    except (OSError, sqlite3.Error):
        LOG.exception("Request failed")
        return error("Arena is temporarily unavailable", 503)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(env_int("ARENA_REQUEST_TIMEOUT", 15))

    def send_error(self, code, message=None, explain=None):
        self.write_response(error(HTTPStatus(code).phrase, code))

    def write_response(self, result):
        status, headers, body = result
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def dispatch(self):
        headers = {}
        for name in ("Authorization", "Content-Type", "Content-Length", "Transfer-Encoding", "X-Forwarded-For"):
            values = self.headers.get_all(name, [])
            if len(values) > 1:
                self.write_response(error("Duplicate request header", 400))
                return
            if values:
                headers[name] = values[0]
        self.write_response(route_request(self.server.arena, self.command, self.path, headers,
                                          self.rfile, self.client_address[0], self.connection))

    do_GET = do_POST = dispatch


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        with ThreadingHTTPServer((os.environ.get("ARENA_HOST", "0.0.0.0"), env_int("PORT", 8080, 0)), Handler) as server:
            server.arena = Arena()
            LOG.info("Arena listening on port %s", server.server_port)
            server.serve_forever()
    except (RuntimeError, ValueError, sqlite3.Error, OSError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
