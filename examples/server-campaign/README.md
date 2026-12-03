# Server campaign

Profile a **running server** under several load shapes, for hours, and
find the costs that are structural (hot in every load) against the ones
that belong to a single load.

This is the workflow for a server that is already running somewhere:
you cannot `autotune` it (that needs an Aura target), but you can
profile it and act on what the profile says.

## Run it

```sh
./campaign.sh \
  --server-cmd "./aura_redis_server --port 6399 --save ''" \
  --port 6399 \
  --out out/campaign \
  --hours 8
```

The server is restarted each round with a fresh keyspace, so one load
never inherits another's state. Every round writes:

| file | what it holds |
|---|---|
| `diagnosis.json` | the aura-perf diagnosis for that round |
| `profile.json`, `symbols.json` | the raw profile and its symbolized rows |
| `load.log` | the load generator's own count |
| `aura-probe.log` | the Aura runtime probe: it names the build whose semantics moved |
| `aura-test.log` | the value suite, every 30th round |

## Read it

```sh
python3 summarise.py out/campaign
```

```
rounds: 11
classes: network-io-bound=11
degraded: event-fallback=11

structural hotspots (hot in the most workloads):
  dispatch                   workloads=8  share= 13.07%  ar_server.c:1341, ar_server.c:2009
  parse_command              workloads=5  share= 11.80%  ar_server.c:6343, ar_server.c:6627
  key_eq_hashed              workloads=4  share= 29.55%  ar_core.c:423, ar_core.c:466

workload-specific hotspots:
  ar_core_active_expire      share=  4.69%  ar_core.c:1232

start here: dispatch  (hot in 8 of 8 workloads: a cost of the program, not of one load shape)
  ar_core.c:466
  ar_server.c:1341
```

The two lists are the point of the campaign:

- **structural** — hot in many workloads: the cost the server pays
  whatever you ask of it. Fix these first.
- **workload-specific** — hot in one workload only: that load's own
  cost (an expiry sweep under TTL pressure, say).

**start here** is the first structural hotspot and the edit sites to
look at first: after a long run the summary is what tells you where to
begin.

## For an agent

`--json` gives the same report as one document with the standard
aura-perf envelope (`schema_version`, `kind=campaign-summary`, `ok`,
`exit_reason`, `artifacts`), so an agent parses it like every other
aura-perf document:

```sh
aura-perf campaign-summary out/campaign --json
```

(`python3 summarise.py out/campaign --json` is the same thing.)

`start_here` names the symbol, the edit sites and why it was picked.
`structural[]` and `workload_specific[]` separate the program's own
cost from one load's cost.

## The load shapes

`get` `set` `mixed` `pipeline` `bigvalue` `scan` `evict` `ttl`, with
4 and with 8/12 clients. They are in `loadgen.py`; add one there and
put it in the `WORKLOADS` list in `campaign.sh`.

The generator speaks RESP over a socket and needs nothing installed
beyond `python3`.

## Notes

- `redis-cli ping` is used to wait for the server. Any client that
  answers `PONG` works; adjust `start_server` for another server.
- The Aura-side checks need an Aura checkout (`--aura-repo`, default
  this repository). The probe is cheap and runs every round; the value
  suite runs every 30th round, with no server up, because one of its
  cases asserts that no live process maps the target's shared object.
