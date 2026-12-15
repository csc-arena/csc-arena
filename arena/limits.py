import json
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor


class RateLimiter:
    def __init__(self, maximum, window, clock=time.monotonic):
        self.maximum, self.window, self.clock = maximum, window, clock
        self.buckets = OrderedDict()
        self.lock = threading.Lock()

    def retry_after(self, ip):
        with self.lock:
            now = self.clock()
            cutoff = now - self.window
            while self.buckets and next(iter(self.buckets.values()))[-1] <= cutoff:
                self.buckets.popitem(last=False)
            bucket = self.buckets.get(ip)
            if bucket is None:
                if len(self.buckets) >= 8192:
                    return max(1, math.ceil(next(iter(self.buckets.values()))[-1] - cutoff))
                bucket = self.buckets[ip] = deque()
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.maximum:
                return max(1, math.ceil(bucket[0] - cutoff))
            bucket.append(now)
            self.buckets.move_to_end(ip)
            return None


class MatchPool:
    def __init__(self, db, run, max_workers, max_queue):
        self.db, self.run = db, run
        self.max_workers, self.max_queue = max_workers, max_queue
        self.active = 0
        self.pending = deque()
        self.lock = threading.Lock()
        self.workers = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="arena-match")

    def submit(self, ids, seeds):
        with self.lock:
            if self.active >= self.max_workers and len(self.pending) >= self.max_queue:
                return None
            status = "running" if self.active < self.max_workers else "queued"
            with self.db() as db:
                match_id = db.execute("INSERT INTO matches (engines, seeds, status) VALUES (?, ?, ?)",
                                      (json.dumps(ids), json.dumps(seeds), status)).lastrowid
            job = (match_id, ids, seeds)
            if status == "running":
                self.active += 1
                self.workers.submit(self.work, job)
            else:
                self.pending.append(job)
            return match_id

    def work(self, job):
        while job:
            try:
                self.run(*job)
            except Exception:
                logging.getLogger(__name__).exception("Match %s could not be finalized", job[0])
            with self.lock:
                if not self.pending:
                    self.active -= 1
                    return
                job = self.pending.popleft()
                try:
                    with self.db() as db:
                        db.execute("UPDATE matches SET status = 'running' WHERE id = ?", (job[0],))
                except Exception:
                    logging.getLogger(__name__).exception("Match %s could not be marked running", job[0])

    def counts(self):
        with self.lock:
            return self.active, len(self.pending)
