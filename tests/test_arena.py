import sys
import unittest
from collections import Counter
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import urlopen

from arena.adapters import AUDIT_DIR, BUILTINS, HISTORICAL_DIR, WORD_LIST, LineAdapter, parse_move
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

    @unittest.skipUnless(WORD_LIST.is_file() and all((AUDIT_DIR / "build" / name).is_file()
                         for name in ("engine-398a0bd", "engine-baseline")), "audit binaries not installed")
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


class ApiTests(unittest.TestCase):
    def test_favicon(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/favicon.ico", timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get_content_type(), "image/svg+xml")
                    self.assertIn(b"<svg", response.read())
            finally:
                server.shutdown()
                thread.join()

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
                        {"engines": ids, "seeds": [True]}, {"engines": ["bad", ids[0]]}):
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
