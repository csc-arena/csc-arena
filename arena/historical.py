import re
from collections import Counter
from functools import lru_cache

from .referee import EMPTY, TILES, Move, bag_record, place_tiles, placement, remove_tiles, tile

EVENT = re.compile(r"^>([^:]+):\s+(.+)\s+([+-]\d+)\s+(-?\d+)$")
COORD = re.compile(r"^(?:([A-O])(\d{1,2})|(\d{1,2})([A-O]))$")


def archive_paths(directory):
    def order(path):
        seed = re.match(r"^(\d+)(?:-|$)", path.stem)
        return (seed is None, int(seed[1]) if seed else 0, path.stem)

    return sorted((path for path in directory.glob("*.gcg") if path.is_file()), key=order)


@lru_cache(maxsize=128)
def archive_entry(path, modified_ns):
    game = read_game(path)
    engine_seat = next(
        (seat for seat, player in enumerate(game["players"]) if player in ("Engine", "Independent Engine")),
        None,
    )
    spread = None if engine_seat is None else game["scores"][engine_seat] - game["scores"][1 - engine_seat]
    return {
        "name": path.stem, "seed": game["seed"], "players": game["players"], "scores": game["scores"],
        "spread": spread, "outcome": None if spread is None else "win" if spread > 0 else "loss" if spread < 0 else "tie",
    }


def archive_summary(games):
    spreads = [game["spread"] for game in games if game.get("spread") is not None]
    return {
        "wins": sum(spread > 0 for spread in spreads), "losses": sum(spread < 0 for spread in spreads),
        "ties": spreads.count(0), "average_spread": sum(spreads) / len(spreads) if spreads else None,
    }


def read_game(path):
    records = []
    players, description, times = [], "", []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("#description "):
            description = line.removeprefix("#description ")
        if line.startswith("#note Quackle search "):
            timing = re.search(r"\bwall_ms=(\d+)", line)
            if timing:
                times.append(int(timing[1]))
        event = EVENT.fullmatch(line)
        if not event:
            continue
        name, body, score, total = event.groups()
        if name not in players:
            players.append(name)
        records.append((players.index(name), body.split(), int(score), int(total)))

    if len(players) != 2:
        raise ValueError("Historical record does not have two players")
    next_rack = ["", ""]
    actions = []
    adjustments = []
    for seat, parts, score, total in reversed(records):
        if parts[-1].startswith("("):
            adjustments.append((seat, score, total))
            if len(parts) == 2:
                next_rack[seat] = parts[0]
            continue
        rack, token = parts[:2]
        if token.startswith("-"):
            move = Move("E", tiles=token[1:]) if token[1:] else Move("P")
        else:
            coordinate = COORD.fullmatch(token)
            if not coordinate or len(parts) != 3:
                raise ValueError("Invalid historical move")
            vcol, vrow, hrow, hcol = coordinate.groups()
            move = Move("M", int(vrow or hrow) - 1, ord(vcol or hcol) - 65, "V" if vcol else "H", parts[2])
        actions.append((seat, rack, move, score, total, next_rack[seat]))
        next_rack[seat] = rack

    board, racks, scores = EMPTY.copy(), next_rack.copy(), [0, 0]
    turns = []
    time_iter = iter(times)

    def snapshot():
        used = Counter("".join(racks))
        used.update(tile(letter) for row in board for letter in row if letter != ".")
        if used - Counter(TILES):
            raise ValueError("Historical record has inconsistent tiles")
        bag = Counter(TILES) - used
        return {
            "board_after": board, "racks_after": racks.copy(), "scores_after": scores.copy(),
            "bag_after_count": sum(bag.values()), "bag_remaining": bag_record(bag.elements()),
        }

    initial = snapshot()
    for seat, rack, move, score, total, after in reversed(actions):
        bag_before = turns[-1]["bag_after_count"] if turns else initial["bag_after_count"]
        used = move.tiles
        if move.action == "M":
            new = placement(board, move)
            board = place_tiles(board, new)
            used = "".join(tile(letter) for letter in new.values())
        leave = remove_tiles(rack, used)
        drawn = remove_tiles(after, leave)
        racks[seat], scores[seat] = after, total
        think_ms = next(time_iter, None) if players[seat] in ("Quackle", "Championship Player") else None
        turns.append({
            "turn": len(turns) + 1, "player_idx": seat, "player_name": players[seat], "rack_before": rack,
            "move": move.record(score), "drawn_tiles": drawn, "rack_after": after, "bag_before_count": bag_before,
            "think_ms": think_ms, **snapshot(),
        })

    changes = [0, 0]
    for seat, score, total in reversed(adjustments):
        changes[seat] += score
        scores[seat] = total
    if turns:
        turns[-1]["scores_after"] = scores.copy()
    seed = re.search(r"\bseed (\d+)", description)
    return {
        "historical": True, "seed": int(seed[1]) if seed else None, "players": players,
        "opening_draws": initial["racks_after"], "initial": initial, "turns": turns,
        "reason": "recorded result", "adjustments": changes, "scores": scores, "description": description,
    }
