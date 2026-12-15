# CSC Engine Arena

Run paired engine matches and inspect each turn, rack, draw, and bag count in a browser.

## Run locally

Requires Python 3.10+ on a POSIX host and a C++20 compiler to build CSC Baseline. The arena needs CSW24 at runtime to validate plays and initialize the built-in engines; the list is intentionally excluded from Git and the Docker image and is not served over HTTP. Obtain your own authorized CSW24 word list from your Collins/WESPA lexicon provider or a licensed engine distribution. Keep it outside the checkout and supply a readable ASCII text file of uppercase words, one per line. Obtain the audit executable `build/engine-398a0bd` separately (or build a compatible executable for your platform). Historical `games/csw24/` records are optional.

```sh
mkdir -p build
g++ -std=c++20 -O3 -o build/greedy_engine arena/greedy_engine.cpp
ARENA_AUDIT_DIR=/path/to/scrabble-engine \
ARENA_WORD_LIST=/path/to/csw24.txt python3 -m arena.server
```

Open [localhost:8080](http://localhost:8080). When `ARENA_WORD_LIST` is not set, the arena tries `$ARENA_AUDIT_DIR/build/csw24.txt` and exits with setup instructions if it cannot load the list. The development default audit directory is `/home/ubuntu/repos/csw24-audit/scrabble-engine`; the default DB is `/home/ubuntu/repos/scrabble-arena-data/arena.db`. Set `PORT`, `ARENA_DB`, or `ARENA_HISTORICAL_DIR` to override defaults. When the database is empty and the audit engines are installed, the server starts a Fast vs Baseline match at seed 24.

For a local checkout you can also use `ARENA_WORD_LIST=/path/to/csw24.txt ./start-local.sh`. The launcher binds to localhost, looks for engine executables in `audit/build/` by default, and stores matches in `data/arena.db`.

CSC Baseline takes the highest-scoring legal placement or passes if there is none. CSC Fast uses the audited engine's static rack-leave heuristic; CSC Standard and CSC Deep use the same engine with 8 and 20 configured rollout samples, respectively. The Docker image builds Baseline automatically. The Quackle audit games are available in the Historical tab. Historical draws are reconstructed from recorded racks; their physical order isn't known.

## Host with Docker

Use Docker on a platform matching your engine binaries. Keep the word list and engine assets outside the image and mount them read-only. The example publishes only to localhost for use behind an HTTPS reverse proxy; the named volume preserves `/data/arena.db`. The running user (UID 10001) must be able to read the mounts and execute the binaries.

```sh
docker build -t scrabble-arena .
docker volume create arena-data
docker run --rm --init -p 127.0.0.1:8080:8080 \
  --mount type=volume,src=arena-data,dst=/data \
  --mount type=bind,src=/absolute/path/csw24.txt,dst=/data/csw24.txt,readonly \
  --mount type=bind,src=/absolute/path/to/scrabble-engine,dst=/audit,readonly \
  scrabble-arena
```

- Keep one Gunicorn worker process and one replica per database. Its HTTP threads share the bounded queue and rate limiter. In-flight and queued matches are marked interrupted on restart; completed matches remain available. Use a separate database for independent deployments.
- `ARENA_MAX_WORKERS` defaults to 2 and `ARENA_MAX_QUEUE` to 8. Excess POSTs return 503 with `Retry-After`; clients can inspect queued or running matches through the API.
- `ARENA_RATE_LIMIT_MAX` and `ARENA_RATE_LIMIT_WINDOW` default to 10 match POSTs per IP per 60 seconds (429 on exhaustion). Enable `ARENA_TRUST_PROXY=1` only when the back end is unreachable directly and the trusted proxy overwrites client-supplied `X-Forwarded-For` with a verified client address first.
- Match POST requests must be JSON with a known Content-Length of at most 16 KiB. `ARENA_REQUEST_TIMEOUT` defaults to 15 seconds. At the public edge, enforce header/body timeouts and connection limits as well.
- Set `ARENA_AUTH_TOKEN` via your host's secret manager (pass `-e ARENA_AUTH_TOKEN` to Docker if already set in the launch environment). When set, all API routes except the health probe require the bearer token. The browser prompts for it and retains it only in page memory. This is a shared access gate, not user accounts or per-user match privacy.
- `/api/health` reports DB and dictionary readiness, available engine configurations, and queue usage. If the word list changes, restart to load the new version. Have the production deployment reviewed before exposing it publicly.

## Add a live engine

Use `LineEngine(name, command)` in `arena/adapters.py` to register an executable or wrapper in `BUILTINS`. See the **Adapter Protocol** tab for the wire format. Launch it with absolute executable and resource paths. The executable reads the visible position on stdin and proposes a move on stdout; it does not validate or apply the move itself. Implement an adapter around Quackle or Akuru's position evaluation, not around a game loop that owns its own bag. Live Quackle and Akuru wrappers are not bundled.

The referee owns deterministic shuffling, opening deals, exchanges, draws, validation, and scoring. The two legs of a seed have identical opening bag order and swap the engines' seats; draws can diverge after different moves or exchanges. The duplicate spread sums Engine A's score differential across both legs. Separate subprocesses prevent shared in-process state, but are not a sandbox for untrusted code. Only configure trusted executables.

## Verify

```sh
python3 -m unittest discover -s tests -v
```

Tests that require the audit assets or the compiled CSC Baseline skip when they are not installed.
