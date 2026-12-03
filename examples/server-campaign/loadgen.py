#!/usr/bin/env python3
"""Minimal RESP2 load generator for aura-redis profiling.

No third-party deps (redis-py is not installed on this host). Each mode
drives one workload shape so a profile can be attributed to it.

  get      hot GETs on a pre-populated keyspace (read-heavy)
  set      unique SET flood (write storm)
  mixed    50/50 GET/SET
  pipeline GETs pipelined in batches
  bigvalue SET/GET of 4 KiB values
  scan     SCAN/KEYS over a wide keyspace
  evict    unique SET flood against a maxmemory-limited server
  ttl      SET with PX + GET (TTL churn)

  python3 loadgen.py get --port 6399 --seconds 20 --clients 4
"""
import argparse
import random
import socket
import sys
import threading
import time

HOT_KEYS = 4096
WIDE_KEYS = 200000


def enc(*parts):
    out = [b"*%d\r\n" % len(parts)]
    for p in parts:
        if isinstance(p, str):
            p = p.encode()
        out.append(b"$%d\r\n" % len(p))
        out.append(p)
        out.append(b"\r\n")
    return b"".join(out)


def read_reply(f):
    line = f.readline()
    if not line:
        raise ConnectionError("closed")
    t, rest = line[:1], line[1:-2]
    if t in b"+-:":
        return rest
    if t == b"$":
        n = int(rest)
        if n == -1:
            return None
        data = f.read(n + 2)
        return data[:-2]
    if t == b"*":
        n = int(rest)
        return [read_reply(f) for _ in range(n)] if n >= 0 else None
    raise ValueError("bad reply: %r" % line)


class Client:
    def __init__(self, port, host="127.0.0.1"):
        self.sock = socket.create_connection((host, port), timeout=10)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.f = self.sock.makefile("rb")

    def cmd(self, *parts):
        self.sock.sendall(enc(*parts))
        return read_reply(self.f)

    def pipeline(self, batch):
        self.sock.sendall(b"".join(enc(*c) for c in batch))
        for _ in batch:
            read_reply(self.f)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def prepopulate(port, n=HOT_KEYS):
    c = Client(port)
    for i in range(n):
        c.cmd("SET", "hot:%d" % i, "v%d" % i)
    c.close()


def worker(mode, port, deadline, stats, lock, wid):
    rnd = random.Random(1000 + wid)
    c = Client(port)
    n = 0
    get_hits = 0
    try:
        while time.time() < deadline:
            if mode == "get":
                c.cmd("GET", "hot:%d" % rnd.randrange(HOT_KEYS))
                n += 1
            elif mode == "set":
                c.cmd("SET", "w:%d:%d" % (wid, n), "v")
                n += 1
            elif mode == "mixed":
                if rnd.random() < 0.5:
                    c.cmd("GET", "hot:%d" % rnd.randrange(HOT_KEYS))
                else:
                    c.cmd("SET", "w:%d:%d" % (wid, n), "v")
                n += 1
            elif mode == "pipeline":
                batch = [("GET", "hot:%d" % rnd.randrange(HOT_KEYS))
                         for _ in range(32)]
                c.pipeline(batch)
                n += len(batch)
            elif mode == "bigvalue":
                val = b"x" * 4096
                if rnd.random() < 0.5:
                    c.cmd("SET", "big:%d" % (n % 4096), val)
                else:
                    c.cmd("GET", "big:%d" % (n % 4096))
                n += 1
            elif mode == "scan":
                c.cmd("SCAN", str(rnd.randrange(0, 4096)), "COUNT", "500")
                n += 1
            elif mode == "evict":
                c.cmd("SET", "e:%d:%d" % (wid, n), "v" * 64)
                n += 1
            elif mode == "ttl":
                if rnd.random() < 0.5:
                    c.cmd("SET", "t:%d" % (n % 4096), "v", "PX", "2000")
                else:
                    c.cmd("GET", "t:%d" % (n % 4096))
                n += 1
            else:
                raise SystemExit("unknown mode %s" % mode)
    except Exception:
        pass
    finally:
        c.close()
        with lock:
            stats["ops"] += n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode")
    ap.add_argument("--port", type=int, default=6399)
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--prep", action="store_true")
    args = ap.parse_args()

    if args.prep:
        prepopulate(args.port)

    deadline = time.time() + args.seconds
    stats = {"ops": 0}
    lock = threading.Lock()
    threads = [threading.Thread(target=worker,
                                args=(args.mode, args.port, deadline,
                                      stats, lock, i))
               for i in range(args.clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print("%s ops=%d clients=%d seconds=%.1f ops_per_sec=%.0f" % (
        args.mode, stats["ops"], args.clients, args.seconds,
        stats["ops"] / max(0.001, args.seconds)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
