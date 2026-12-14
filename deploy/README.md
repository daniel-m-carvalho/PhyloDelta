# Running it

```sh
docker compose up --build
```

| | |
|---|---|
| **the app** | <http://localhost:3001> |
| API | <http://localhost:8001/api/v1/datasets> |
| API docs | <http://localhost:8001/docs> |

Four services: `phylodelta-seed` (builds the example catalogue once, then
exits), `phylodelta-service` (the API), `phylodelta-worker` (computes uploads)
and `phylodelta-web` (the frontend, which proxies `/api/v1/` to the API).

## The example catalogue builds itself, once

`phylodelta-seed` runs `build-all --if-empty` before the API and the worker
start, so a fresh volume comes up with the example already in it: the three
trees, their comparisons, **and the typing data**, which is what the app's
typing-data switch needs to have anything to switch on.

`--if-empty` makes every later start a no-op, so this costs one run rather than
one per restart. The image still carries **code only** — everything under
`store/` is derived from `datasets/` and lives on the volume, where it survives
restarts and redeploys.

Re-run it by hand when `datasets/` changes; it is safe to run again, and
without `--if-empty` it rebuilds regardless:

```sh
docker compose run --rm phylodelta-service phylodelta build-all
```

The runtime image has no `uv`: the venv is on `PATH`, so commands are
`phylodelta ...`, not `uv run phylodelta ...`.

To start over completely, delete the volume:

```sh
docker compose down -v
```

Individual stages, if you want them separately:

```sh
docker compose run --rm phylodelta-service phylodelta ingest-trees
docker compose run --rm phylodelta-service phylodelta compute-pairs --metric rf --metric triplet
docker compose run --rm phylodelta-service phylodelta ingest-isolates
```

**A store built before moved leaves existed** (DECISIONS §9.4) has RF but not `mast`. Add it once — it leaves
everything else as it is, and takes seconds per pair:

```sh
docker compose run --rm phylodelta-service phylodelta compute-pairs --metric mast
```

## Ports

`3001` (the app) and `8001` (the API) on the host; `80` and `8000` inside.
Override with `PHYLODELTA_WEB_PORT` and `PHYLODELTA_PORT` in `.env` (below).

Only `3001` is needed by a browser: the web container proxies `/api/v1/` to the
service, so the page and the API share one origin and no CORS configuration is
involved.

## On the university VM

Authentication is `mock` by default: every request is the same user, and
**anyone who can reach the port can upload and delete**. That is acceptable on
a VM reachable only from the university network or through an SSH tunnel; it is
not acceptable on the open internet. For real authentication set
`PHYLODELTA_AUTH=jwt` and the `PHYLODELTA_JWT_*` settings in `.env`; `.env.example`
lists them and `docs/api-integration.md` §1 explains each.

`PHYLODELTA_THREADS` is set to **2** for all three services in `docker-compose.yml`. `0` would take every core, and the measured trade-off is that at 564,640 leaves two threads give 1.92x at 96% efficiency where ten give 4.00x at 40% (DECISIONS §29.3). Two is also the setting every build time this project reports was measured at, so a deployment on the default would not behave like the documented one. Raise it if the machine is dedicated and single-comparison latency matters more than being a good neighbour.

`PHYLODELTA_METRIC_MEMORY` is the memory one metric run may take, read by the worker and the seed. **It has no default**: the right value depends on the machine, so set it in `.env` (e.g. `PHYLODELTA_METRIC_MEMORY=64G`, as on the VM); the worker prints the budget it is using when it starts. Only MAST declares a need today: its table is measured at 594 MiB for 17,645 shared leaves and 2,377 MiB for 35,290, growing with the square of the leaves (DECISIONS §8.5). A comparison whose MAST would need more is still computed, without MAST, and `/status` and the view options say why with both numbers. Set it from the machine's RAM: what is free with the stack running (`free -h`, `docker stats`), less a margin. Left unset, MAST runs on any pair, and one larger than the machine can hold ends with the worker killed by the kernel and the whole comparison failing after three attempts.

**This machine's settings go in `.env`**, next to `docker-compose.yml`: copy
`.env.example`, which lists every setting compose reads from it, and uncomment
what this machine needs. `.env` is ignored by git, so a `git pull` neither
overwrites it nor conflicts with it; editing `docker-compose.yml` itself would
do both, and would hand this machine's values to every other deployment.

Deploying a new version:

```sh
git pull
docker compose up -d --build
```

The store lives on the `phylodelta-data` volume and survives this. Only
`docker compose down -v` deletes it.

## The native extension is built in the image

`native/build.sh` compiles with whatever C++ compiler is present (`g++` in the
builder), so the image gets the 17x faster parser and 5.5x faster
correspondence search. Check it with:

```sh
docker compose exec phylodelta-service ls /app/native   # expect phylodelta_native*.so
```

If the compile fails the build still succeeds on the Python path — look for
`native extension unavailable` in the build output.

## Subprocess metrics

`triplet` and `rf-treediff` shell out to TreeDiff, which **is** built into the
image (`native/build_treediff.sh`, about a minute in the builder). Only the two
programs the metrics run, `rf_postorder` and `trip_sht`, reach the runtime
image, under `/app/native/TreeDiff/`.

TreeDiff is GPL-3.0 and this project is MIT, so it stays a separate program the
metrics run as a subprocess, never linked into this code and not vendored in
the repository. That is fine for running the image on the university VM. **If
you distribute the image itself**, you must also offer TreeDiff's source
(<https://github.com/pedroparedesbranco/TreeDiff>) with it.

`spr` runs rspr (`native/build_rspr.sh`, seconds), the same way: GPL-3.0, a
separate program under `/app/native/rspr/`, never linked. **If you distribute
the image**, offer its source too (<https://github.com/cwhidden/rspr>).

The builds are optional: if one fails, the image still builds, its metrics
report `available: false` at `/api/v1/metrics`, the upload form lists them as
"not installed on this server", and `rf` still works. Check with:

```sh
curl -s localhost:8001/api/v1/metrics   # each metric's "available"
```
