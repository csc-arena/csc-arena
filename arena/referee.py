import random
import re
import time
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from functools import lru_cache

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ?"
TILES = "AAAAAAAAABBCCDDDDEEEEEEEEEEEEFFGGGHHIIIIIIIIIJKLLLLMMNNNNNNOOOOOOOOPPQRRRRRRSSSSTTTTTTUUUUVVWWXYYZ??"
POINTS = dict(zip(LETTERS, (1, 3, 3, 2, 1, 4, 2, 4, 1, 8, 5, 1, 3, 1, 1, 3, 10, 1, 1, 1, 1, 4, 4, 8, 4, 10, 0)))
PREMIUMS = (
    "T..d...T...d..T", ".D...t...t...D.", "..D...d.d...D..", "d..D...d...D..d",
    "....D.....D....", ".t...t...t...t.", "..d...d.d...d..", "T..d...D...d..T",
    "..d...d.d...d..", ".t...t...t...t.", "....D.....D....", "d..D...d...D..d",
    "..D...d.d...D..", ".D...t...t...D.", "T..d...T...d..T",
)
EMPTY = ["." * 15 for _ in range(15)]


class IllegalMove(ValueError):
    pass


@dataclass(frozen=True)
class Move:
    action: str
    row: int = 0
    col: int = 0
    direction: str = "H"
    tiles: str = ""

    def record(self, score):
        col, row = chr(65 + self.col), self.row + 1
        coordinate = f"{row}{col}" if self.direction == "H" else f"{col}{row}"
        return {
            "action": self.action, "row": self.row, "col": self.col,
            "dir": self.direction, "tiles": self.tiles,
            "coord": coordinate if self.action == "M" else "", "score": score,
        }


@lru_cache(maxsize=4)
def dictionary(path):
    with open(path, encoding="ascii") as source:
        words = frozenset(word for word in source.read().split() if re.fullmatch("[A-Z]{2,15}", word))
    if not words:
        raise ValueError("Word list is empty")
    return words


def tile(letter):
    return "?" if letter.islower() else letter


def points(tiles):
    return sum(POINTS[tile(letter)] for letter in tiles)


def bag_record(tiles):
    counts = Counter(tiles)
    return {"counts": {letter: counts[letter] for letter in LETTERS}, "tiles": "".join(sorted(tiles))}


def inside(row, col):
    return 0 <= row < 15 and 0 <= col < 15


def placement(board, move):
    if move.direction not in ("H", "V") or not re.fullmatch("[A-Za-z.]{1,15}", move.tiles):
        raise IllegalMove("Invalid direction or placement tiles")
    dr, dc = (0, 1) if move.direction == "H" else (1, 0)
    new = {}
    for offset, letter in enumerate(move.tiles):
        row, col = move.row + dr * offset, move.col + dc * offset
        if not inside(row, col):
            raise IllegalMove("Placement leaves the board")
        if letter == ".":
            if board[row][col] == ".":
                raise IllegalMove("Play-through marker is on an empty square")
        elif board[row][col] != ".":
            raise IllegalMove("Placement replaces an existing tile")
        else:
            new[row, col] = letter
    if not new:
        raise IllegalMove("Placement must add at least one tile")
    return new


def place_tiles(board, new):
    result = [list(row) for row in board]
    for (row, col), letter in new.items():
        result[row][col] = letter
    return ["".join(row) for row in result]


def formed_word(board, row, col, dr, dc):
    def occupied(r, c):
        return inside(r, c) and board[r][c] != "."

    while occupied(row - dr, col - dc):
        row, col = row - dr, col - dc
    cells = []
    while occupied(row, col):
        cells.append((row, col))
        row, col = row + dr, col + dc
    return cells


def remove_tiles(rack, used):
    original, consumed = Counter(rack), Counter(used)
    if consumed - original:
        raise IllegalMove("Move uses tiles not on the rack")
    return "".join(sorted((original - consumed).elements()))


def score_placement(board, rack, move, words):
    new = placement(board, move)
    leave = remove_tiles(rack, (tile(letter) for letter in new.values()))
    result = place_tiles(board, new)
    dr, dc = (0, 1) if move.direction == "H" else (1, 0)
    row, col = next(iter(new))
    lines = [formed_word(result, row, col, dr, dc)]
    lines.extend(formed_word(result, r, c, dc, dr) for r, c in new)
    lines = [line for line in lines if len(line) >= 2]
    if not lines:
        raise IllegalMove("A play must form a word of at least two letters")
    if board == EMPTY:
        if (7, 7) not in new:
            raise IllegalMove("The first play must cover the center")
    elif not any(cell not in new for line in lines for cell in line):
        raise IllegalMove("Placement must connect to an existing word")

    score = 50 if len(new) == 7 else 0
    for line in lines:
        word = "".join(result[r][c] for r, c in line).upper()
        if word not in words:
            raise IllegalMove(f"{word} is not in the dictionary")
        word_points, multiplier = 0, 1
        for r, c in line:
            premium = PREMIUMS[r][c] if (r, c) in new else "."
            word_points += points(result[r][c]) * {"d": 2, "t": 3}.get(premium, 1)
            multiplier *= {"D": 2, "T": 3}.get(premium, 1)
        score += word_points * multiplier
    return result, leave, score


class Game:
    def __init__(self, seed, players, words):
        self.seed, self.players, self.words = seed, players, words
        self.rng = random.Random(seed)
        self.bag = list(TILES)
        self.rng.shuffle(self.bag)
        self.initial_bag_order = "".join(reversed(self.bag))
        self.opening_draws = [self.draw(7), self.draw(7)]
        self.racks = [self.sorted_rack(tiles) for tiles in self.opening_draws]
        self.board, self.scores = EMPTY.copy(), [0, 0]
        self.scoreless, self.reason, self.turns = 0, None, []
        self.adjustments = [0, 0]
        self.initial = self.snapshot()

    @staticmethod
    def sorted_rack(tiles):
        return "".join(sorted(tiles))

    def draw(self, count):
        return "".join(self.bag.pop() for _ in range(min(count, len(self.bag))))

    def snapshot(self):
        return {
            "board_after": self.board.copy(), "racks_after": self.racks.copy(),
            "bag_after_count": len(self.bag), "bag_remaining": bag_record(self.bag),
            "scores_after": self.scores.copy(),
        }

    def apply(self, move, think_ms=0):
        if self.reason:
            raise IllegalMove("Game already ended")
        seat = len(self.turns) % 2
        rack_before, bag_before = self.racks[seat], len(self.bag)
        leave, score, drawn = rack_before, 0, ""
        if move.action == "M":
            self.board, leave, score = score_placement(self.board, rack_before, move, self.words)
            drawn = self.draw(7 - len(leave))
        elif move.action == "E":
            if bag_before < 7:
                raise IllegalMove("Exchange requires at least seven tiles in the bag")
            if not re.fullmatch("[A-Z?]{1,7}", move.tiles):
                raise IllegalMove("Invalid exchange tiles")
            leave = remove_tiles(rack_before, move.tiles)
            drawn = self.draw(len(move.tiles))
            self.bag.extend(move.tiles)
            self.rng.shuffle(self.bag)
        elif move.action != "P":
            raise IllegalMove("Unknown action")

        self.racks[seat] = self.sorted_rack(leave + drawn)
        self.scores[seat] += score
        self.scoreless = 0 if score else self.scoreless + 1
        if not self.bag and not self.racks[seat]:
            self.reason = "played out"
            self.adjustments[seat] = 2 * points(self.racks[1 - seat])
        elif self.scoreless == 6:
            self.reason = "six scoreless turns"
            self.adjustments = [-points(rack) for rack in self.racks]
        if self.reason:
            self.scores = [score + adjustment for score, adjustment in zip(self.scores, self.adjustments)]

        self.turns.append({
            "turn": len(self.turns) + 1, "player_idx": seat, "player_name": self.players[seat],
            "rack_before": rack_before, "move": move.record(score), "drawn_tiles": drawn,
            "rack_after": self.racks[seat], "bag_before_count": bag_before, "think_ms": think_ms,
            **self.snapshot(),
        })

    def record(self):
        return {
            "seed": self.seed, "players": self.players, "initial_bag_order": self.initial_bag_order,
            "opening_draws": self.opening_draws, "initial": self.initial, "turns": self.turns.copy(),
            "reason": self.reason, "adjustments": self.adjustments, "scores": self.scores.copy(),
        }


def play_game(seed, engines, words, on_frame=None):
    game = Game(seed, [engine.name for engine in engines], words)
    if on_frame:
        on_frame(game.record())
    with ExitStack() as stack:
        adapters = [stack.enter_context(engine.open()) for engine in engines]
        while not game.reason:
            seat = len(game.turns) % 2
            # Only the observable multiset, never the split between bag and opponent rack.
            unseen = "".join(sorted(game.bag + list(game.racks[1 - seat])))
            start = time.monotonic()
            try:
                move = adapters[seat].move(game.board, game.racks[seat], len(game.bag), unseen)
                game.apply(move, round((time.monotonic() - start) * 1000))
            except (IllegalMove, RuntimeError) as exc:
                raise RuntimeError(f"{game.players[seat]}, turn {len(game.turns) + 1}: {exc}") from exc
            if on_frame:
                on_frame(game.record())
    return game.record()


def play_match(seeds, engines, words, on_frame=None):
    pairs = []
    for seed in seeds:
        spreads = []
        for leg in (0, 1):
            seats = engines if leg == 0 else engines[::-1]
            callback = None if on_frame is None else lambda frame: on_frame(seed, leg, frame)
            game = play_game(seed, seats, words, callback)
            first, second = game["scores"]
            spreads.append(first - second if leg == 0 else second - first)
        pairs.append({"seed": seed, "spreads": spreads, "duplicate_spread": sum(spreads)})
    results = [pair["duplicate_spread"] for pair in pairs]
    return {
        "pairs": pairs, "total_spread": sum(results),
        "average_spread": sum(results) / len(results) if results else None,
        "wins": sum(spread > 0 for spread in results), "losses": sum(spread < 0 for spread in results),
        "ties": results.count(0),
    }
