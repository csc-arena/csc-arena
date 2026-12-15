import json
import os
import socket
import subprocess
import sys
import time
import unittest
from collections import Counter
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch
from urllib.request import urlopen

from arena import server as arena_server
from arena.adapters import BUILTINS, HISTORICAL_DIR, WORD_LIST, LineAdapter, LineEngine, parse_move
from arena.historical import archive_entry, archive_paths, archive_summary, read_game
from arena.referee import EMPTY, TILES, Game, IllegalMove, Move, dictionary, play_match, score_placement, tile
from arena.server import Handler, match_request


class RefereeTests(unittest.TestCase):
    def test_tile_conservation_through_exchange_and_placement(self):
        expected = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ?", [9, 2, 2, 4, 12, 2, 3, 2, 9, 1, 1, 4, 2, 6, 8, 2, 1, 6, 4, 6, 4, 2, 2, 1, 2, 1, 2]))
        self.assertEqual(len(TILES), 100)
        self.assertEqual(Counter(TILES), expected)
        game = Game(24, ["A", "B"], set())
        first, second = game.racks[1][:2].replace("?", "a")
        game.words = {(first + second).upper()}
        game.apply(Move("E", tiles=game.racks[0][:2]))
        game.apply(Move("M", 7, 7, "H", first + second))
        self.assertEqual(len(game.turns[0]["drawn_tiles"]), 2)
        self.assertEqual(game.turns[0]["bag_after_count"], 86)
        self.assertEqual(game.turns[1]["bag_after_count"], 84)
        for frame in [game.initial, *game.turns]:
            board_tiles = (tile(letter) for row in frame["board_after"] for letter in row if letter != ".")
            used = Counter(board_tiles) + Counter("".join(frame["racks_after"])) + Counter(frame["bag_remaining"]["tiles"])
            self.assertEqual(used, expected)

    def test_scoring_bingo_cross_word_and_blank(self):
        board, unused, score = score_placement(EMPTY, "ADEGINR", Move("M", 7, 4, "H", "READING"), {"READING"})
        self.assertEqual((unused, score), ("", 68))
        self.assertEqual(board[7][4:11], "READING")
        board, _, score = score_placement(EMPTY, "ACT", Move("M", 7, 6, "H", "CAT"), {"CAT"})
        self.assertEqual(score, 10)
        self.assertEqual(score_placement(board, "H", Move("M", 6, 7, "H", "H"), {"HA"})[2], 5)
        self.assertEqual(score_placement(EMPTY, "?T", Move("M", 7, 7, "H", "aT"), {"AT"})[2], 2)

    @unittest.skipUnless(WORD_LIST.is_file(), "CSW24 dictionary not installed")
    def test_csw24_validation(self):
        words = dictionary(WORD_LIST)
        self.assertEqual(score_placement(EMPTY, "AA", Move("M", 7, 7, "H", "AA"), words)[2], 4)
        with self.assertRaisesRegex(IllegalMove, "QQ is not in the dictionary"):
            score_placement(EMPTY, "QQ", Move("M", 7, 7, "H", "QQ"), words)

    def test_illegal_placements_leave_game_unchanged(self):
        game = Game(24, ["A", "B"], {"AA"})
        game.racks[0] = "AAB"
        for move, message in [
            (Move("M", 0, 0, "H", "AA"), "center"),
            (Move("M", 7, 7, "H", "CC"), "not on the rack"),
            (Move("M", 7, 7, "H", "A.A"), "empty square"),
            (Move("M", 7, 7, "H", "AB"), "not in the dictionary"),
        ]:
            with self.subTest(move=move), self.assertRaisesRegex(IllegalMove, message):
                game.apply(move)
        self.assertEqual(game.board, EMPTY)
        self.assertEqual(game.turns, [])

    def test_endgame_adjustments(self):
        game = Game(1, ["A", "B"], {"CAT"})
        game.racks = ["ACT", "Q"]
        game.bag = []
        with self.assertRaisesRegex(IllegalMove, "seven tiles"):
            game.apply(Move("E", tiles="A"))
        game.apply(Move("M", 7, 7, "H", "CAT"))
        self.assertEqual(game.reason, "played out")
        self.assertEqual(game.adjustments, [20, 0])
        self.assertEqual(game.scores, [30, 0])

        game = Game(1, ["A", "B"], set())
        game.racks = ["A", "Q"]
        for _ in range(6):
            game.apply(Move("P"))
        self.assertEqual(game.reason, "six scoreless turns")
        self.assertEqual(game.scores, [-1, -10])
        with self.assertRaisesRegex(IllegalMove, "already ended"):
            game.apply(Move("P"))


class AdapterTests(unittest.TestCase):
    def test_wire_actions(self):
        self.assertEqual(parse_move("X 0 0 H A? 0"), Move("E", tiles="A?"))
        self.assertEqual(parse_move("E 0 0 H A 0"), Move("E", tiles="A"))
        self.assertEqual(parse_move("P 0 0 H - 0"), Move("P"))
        self.assertEqual(parse_move("M 5 6 V A.b 99"), Move("M", 5, 6, "V", "A.b"))
        for invalid in ("", "M -1 0 H A 3", "P 0 0 H - bad", "debug trace"):
            with self.subTest(line=invalid), self.assertRaisesRegex(RuntimeError, "Invalid move"):
                parse_move(invalid)

    def test_empty_process_response(self):
        with LineAdapter((sys.executable, "-c", "import sys; sys.stdin.readline()")) as adapter:
            with self.assertRaisesRegex(RuntimeError, "exited without a move"):
                adapter.move(EMPTY, "ACT", 86, "")

    def test_optional_engine_score_and_parse_diagnostic(self):
        self.assertEqual(parse_move("M 5 6 V A.b"), Move("M", 5, 6, "V", "A.b"))
        self.assertEqual(parse_move("P 0 0 H -"), Move("P"))
        self.assertEqual(parse_move("E 0 0 H A"), Move("E", tiles="A"))
        for line in ("", "P 0 0 H - NaN", "diagnostic", "M 12 8 X AA"):
            with self.subTest(line=line), self.assertRaises(RuntimeError) as caught:
                parse_move(line)
            self.assertIn(repr(line), str(caught.exception))

    @unittest.skipUnless(WORD_LIST.is_file() and all(Path(BUILTINS[key].command[0]).is_file()
                         for key in ("csw24-398a0bd-fast", "csw24-baseline")), "match assets not installed")
    def test_paired_match_uses_duplicate_openings_and_swaps_seats(self):
        final = {}
        def record(seed, leg, game):
            final[seed, leg] = game

        ids = ["csw24-398a0bd-fast", "csw24-baseline"]
        result = play_match([24], tuple(BUILTINS[key] for key in ids), dictionary(WORD_LIST), record)
        first, second = final[24, 0], final[24, 1]
        self.assertEqual(first["initial_bag_order"], second["initial_bag_order"])
        self.assertEqual(first["opening_draws"], second["opening_draws"])
        self.assertEqual(first["players"], second["players"][::-1])
        self.assertIsNotNone(first["reason"])
        self.assertIsNotNone(second["reason"])
        self.assertTrue(first["turns"])
        self.assertTrue(second["turns"])
        self.assertEqual(result["total_spread"], first["scores"][0] - first["scores"][1] - second["scores"][0] + second["scores"][1])
        self.assertNotEqual(first["scores"], second["scores"])
        self.assertNotEqual(result["total_spread"], 0)

    @unittest.skipUnless(Path(BUILTINS["csw24-baseline"].command[0]).is_file(), "greedy binary not built")
    def test_baseline_chooses_raw_score_and_passes_without_a_play(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "words"
            path.write_text("AA\nCAT\n", encoding="ascii")
            binary = BUILTINS["csw24-baseline"].command[0]
            with LineAdapter((binary, str(path))) as adapter:
                move = adapter.move(EMPTY, "AAACT", 86, "-")
                _, _, score = score_placement(EMPTY, "AAACT", move, {"AA", "CAT"})
                self.assertEqual(score, 10)
                self.assertEqual(adapter.move(EMPTY, "ZZ", 86, "-"), Move("P"))
            with LineAdapter((binary, str(path.with_name("missing")))) as adapter:
                with self.assertRaisesRegex(RuntimeError, "Engine exited without a move|Engine protocol I/O failed"):
                    adapter.move(EMPTY, "AAACT", 86, "-")


class ApiTests(unittest.TestCase):
    def test_engine_labels_and_saved_replay_seats(self):
        expected = {
            "csw24-baseline": "CSC Baseline",
            "csw24-398a0bd-fast": "CSC Fast",
            "csw24-398a0bd-sim": "CSC Standard",
            "csw24-398a0bd-deep": "CSC Deep",
        }
        self.assertEqual({key: engine.name for key, engine in BUILTINS.items()}, expected)
        ids = ["csw24-398a0bd-sim", "csw24-baseline"]
        with test_server(engines=BUILTINS) as server:
            with arena_server.connect() as db:
                db.execute("INSERT INTO matches (id, engines, seeds) VALUES (1, ?, '[24]')", (json.dumps(ids),))
                for leg in range(2):
                    snapshot = {
                        "players": ["Old name 1", "Old name 2"], "scores": [0, 0],
                        "turns": [{"player_idx": 0, "player_name": "Old name 1"}],
                    }
                    db.execute("INSERT INTO games (match_id, seed, leg, document) VALUES (1, 24, ?, ?)",
                               (leg, json.dumps(snapshot)))
            _, _, data = http(server, "GET", "/api/matches/1")
            summaries = json.loads(data)["games"]
            for leg, seats in enumerate((ids, ids[::-1])):
                names = [expected[key] for key in seats]
                self.assertEqual(summaries[leg]["players"], names)
                _, _, data = http(server, "GET", f"/api/games/{leg + 1}")
                replay = json.loads(data)
                self.assertEqual(replay["players"], names)
                self.assertEqual(replay["turns"][0]["player_name"], names[0])
            self.assertEqual(http(server, "GET", "/api/games/999")[0], 404)

    def test_favicon(self):
        with test_server() as server:
            with urlopen(f"http://127.0.0.1:{server.server_port}/favicon.ico", timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "image/svg+xml")
                self.assertIn(b"<svg", response.read())

    def test_archive_paths_and_stats(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            names = ["1-quackle-first", "2-engine-first", "10-engine-first", "13-quackle-first", "native"]
            for name in reversed(names):
                (folder / f"{name}.gcg").touch()
            (folder / "3.done").touch()
            self.assertEqual([path.stem for path in archive_paths(folder)], names)
        self.assertEqual(archive_summary([]), {"wins": 0, "losses": 0, "ties": 0, "average_spread": None})
        self.assertEqual(
            archive_summary([{"spread": 32}, {"spread": -17}, {"spread": 0}, {"error": "unreadable"}]),
            {"wins": 1, "losses": 1, "ties": 1, "average_spread": 5},
        )

    def test_match_request(self):
        ids = ["csw24-baseline", "csw24-398a0bd-fast"]
        self.assertEqual(match_request({"engines": ids, "seeds": [0, 5]}), (ids, [0, 5]))
        self.assertEqual(len(match_request({"engines": ids})[1]), 1)
        for payload in (None, {}, {"engines": ids, "seeds": []}, {"engines": ids, "seeds": [1, 1]},
                        {"engines": ids, "seeds": [True]}, {"engines": ["bad", ids[0]]},
                        {"engines": ids, "seeds": None}, {"engines": ids, "other": True},
                        {"engines": ids, "seeds": [2**32]}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                match_request(payload)

    @unittest.skipUnless(HISTORICAL_DIR.is_dir(), "audit archives not installed")
    def test_read_audit_archives(self):
        paths = list(HISTORICAL_DIR.glob("*.gcg"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path.name):
                game = read_game(path)
                summary = archive_entry(path, path.stat().st_mtime_ns)
                engine_seat = 0 if game["players"][0] in ("Engine", "Independent Engine") else 1
                self.assertEqual(summary["spread"], game["scores"][engine_seat] - game["scores"][1 - engine_seat])
                self.assertEqual(game["initial"]["bag_after_count"], 86)
                self.assertTrue(game["turns"])
                self.assertEqual(game["scores"], game["turns"][-1]["scores_after"])
                for frame in game["turns"]:
                    self.assertEqual(frame["bag_before_count"] - frame["bag_after_count"],
                                     len(frame["drawn_tiles"]) if frame["move"]["action"] == "M" else 0)


@contextmanager
def test_server(settings=None, engines=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("ARENA_")}
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        words = folder / "words"
        words.write_text("AA\nCAT\n", encoding="ascii")
        with patch.dict(os.environ, {**env, **(settings or {})}, clear=True), patch.multiple(
            arena_server, WORD_LIST=words, DB=folder / "arena.db", BUILTINS=engines or {},
        ), ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            with patch.object(arena_server, "list_matches", return_value=[{"id": 0}]):
                server.arena = arena_server.Arena()
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join()
                server.arena.pool.workers.shutdown()


def http(server, method, path, body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


class HardeningTests(unittest.TestCase):
    def test_missing_wordlist_fails_startup(self):
        with TemporaryDirectory() as directory:
            env = {**os.environ, "ARENA_WORD_LIST": str(Path(directory) / "missing"), "PORT": "0"}
            result = subprocess.run([sys.executable, "-m", "arena.server"], env=env, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ARENA_WORD_LIST=/path/to/csw24.txt", result.stderr)

    def test_health_and_security_headers(self):
        with test_server() as server:
            status, headers, body = http(server, "GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {
                "status": "ok", "dictionary_words": 2, "engines_available": 0, "active_matches": 0,
                "queued_matches": 0, "max_workers": 2, "max_queue": 8, "db_ok": True,
            })
            for name, value in arena_server.SECURITY_HEADERS:
                self.assertEqual(headers[name], value)
            arena_server.WORD_LIST.unlink()
            self.assertEqual(http(server, "GET", "/api/health")[0], 503)
            arena_server.DB.unlink()
            status, _, body = http(server, "GET", "/api/health")
            self.assertEqual(status, 503)
            self.assertFalse(json.loads(body)["db_ok"])

    def test_token_gate(self):
        with test_server({"ARENA_AUTH_TOKEN": "test-token"}) as server:
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                status, response_headers, body = http(server, "GET", "/api/matches", headers=headers)
                self.assertEqual(status, 401)
                self.assertEqual(response_headers["WWW-Authenticate"], "Bearer")
                self.assertIn("error", json.loads(body))
            self.assertEqual(http(server, "GET", "/api/health")[0], 200)
            self.assertEqual(http(server, "GET", "/")[0], 200)
            self.assertEqual(http(server, "GET", "/api/matches", headers={"Authorization": "Bearer test-token"})[0], 200)

    def test_request_size_and_rate_limit(self):
        with test_server({"ARENA_RATE_LIMIT_MAX": "1", "ARENA_TRUST_PROXY": "1"}) as server:
            headers = {"Content-Type": "application/json", "X-Forwarded-For": "192.0.2.1, 192.0.2.3"}
            self.assertEqual(http(server, "POST", "/api/matches", b"x" * (16 * 1024 + 1), headers)[0], 413)
            status, response_headers, _ = http(server, "POST", "/api/matches", b"{}", headers)
            self.assertEqual(status, 429)
            self.assertGreater(int(response_headers["Retry-After"]), 0)
            headers["X-Forwarded-For"] = "192.0.2.2, 192.0.2.3"
            self.assertEqual(http(server, "POST", "/api/matches", b"{}", headers)[0], 400)

    def test_body_timeout(self):
        with test_server({"ARENA_REQUEST_TIMEOUT": "1"}) as server, socket.create_connection(
            ("127.0.0.1", server.server_port), timeout=3,
        ) as client:
            client.sendall(b"POST /api/matches HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                           b"Content-Length: 10\r\n\r\n{")
            self.assertIn(b"408", client.makefile("rb").readline())

    def test_queue_bounds_and_promotes(self):
        release, started, promoted = Event(), Event(), Event()
        engine = LineEngine("Dummy", (sys.executable,))

        def run(match_id, *_):
            (started if match_id == 1 else promoted).set()
            release.wait(5)
            with arena_server.connect() as db:
                db.execute("UPDATE matches SET status = 'complete' WHERE id = ?", (match_id,))

        with patch.object(arena_server, "run_match", run), test_server(
            {"ARENA_MAX_WORKERS": "1", "ARENA_MAX_QUEUE": "1"}, {"dummy": engine},
        ) as server:
            try:
                body = b'{"engines":["dummy","dummy"],"seeds":[1]}'
                headers = {"Content-Type": "application/json"}
                self.assertEqual(http(server, "POST", "/api/matches", body, headers)[0], 202)
                self.assertTrue(started.wait(2))
                self.assertEqual(http(server, "POST", "/api/matches", body, headers)[0], 202)
                self.assertEqual(json.loads(http(server, "GET", "/api/matches/2")[2])["status"], "queued")
                health = json.loads(http(server, "GET", "/api/health")[2])
                self.assertEqual((health["active_matches"], health["queued_matches"]), (1, 1))
                status, retry, _ = http(server, "POST", "/api/matches", body, headers)
                self.assertEqual(status, 503)
                self.assertGreater(int(retry["Retry-After"]), 0)
            finally:
                release.set()
            self.assertTrue(promoted.wait(2))

    def test_process_limits_and_timeout_kill_group(self):
        helper = (
            "import os,resource,time\n"
            "print(os.getpgrp(),resource.getrlimit(resource.RLIMIT_NOFILE)[0],flush=True)\n"
            "if os.fork()==0: time.sleep(30)\n"
            "time.sleep(30)\n"
        )
        with LineAdapter((sys.executable, "-c", helper), timeout=1) as adapter:
            group, descriptors = map(int, adapter.read_line(time.monotonic() + 1).split())
            self.assertEqual(group, adapter.process.pid)
            self.assertLessEqual(descriptors, 64)
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                adapter.move(EMPTY, "ACT", 86, "")
        self.assertEqual(adapter.process.returncode, -9)
