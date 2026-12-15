# Scrabble Engine Arena

Run paired engine matches and inspect each turn, rack, draw, and bag count in a browser.

## Run locally

Requires Python 3.10+ and the CSW24 audit bundle, which is not included in this repository. The supplied Linux audit binaries are x86-64 executables; for other platforms, build compatible binaries from the corresponding source revisions. Unpack the bundle so that the folder holding the `build/` and `games/` directories is available, then run:

```sh
ARENA_AUDIT_DIR=/path/to/scrabble-engine python3 -m arena.server
```

Open [localhost:8080](http://localhost:8080). By default the server looks for the bundle in `/home/ubuntu/repos/csw24-audit/scrabble-engine` and stores games in `/home/ubuntu/repos/scrabble-arena-data/arena.db`. Set `PORT`, `ARENA_DB`, `ARENA_WORD_LIST`, or `ARENA_HISTORICAL_DIR` to override defaults. When the database is empty the server starts a Fast vs Baseline match at seed 24.

The downloadable Linux x86-64 app package already contains the audit assets in `audit/`. From the extracted `scrabble-arena` folder, run `./start-local.sh`; it binds to localhost and stores matches in `data/arena.db`. You can override the port with `PORT=8081 ./start-local.sh`.

The four built-in entries are the audited 398a0bd engine at three search settings and the supplied baseline. The Quackle audit games are available in the Historical tab. Historical draws are reconstructed from recorded racks; their physical order isn't known.

## Add a live engine

Use `LineEngine(name, command)` in `arena/adapters.py` to register an executable or wrapper in `BUILTINS`. See the **Adapter Protocol** tab for the wire format. Launch it with absolute executable and resource paths. The executable reads the visible position on stdin and proposes a move on stdout; it does not validate or apply the move itself. Implement an adapter around Quackle or Akuru's position evaluation, not around a game loop that owns its own bag. Live Quackle and Akuru wrappers are not bundled.

The referee owns deterministic shuffling, opening deals, exchanges, draws, validation, and scoring. The two legs of a seed have identical opening bag order and swap the engines' seats; draws can diverge after different moves or exchanges. The duplicate spread sums Engine A's score differential across both legs. Separate subprocesses prevent shared in-process state, but are not a sandbox for untrusted code. Only configure trusted executables.

## Verify

```sh
python3 -m unittest discover -s tests -v
```

Tests that require the audit bundle skip when the supplied assets are not installed.
