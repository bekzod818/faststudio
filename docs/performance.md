# Performance

This page records a baseline: how long FastStudio's list, search, filter,
`/meta` and CSV export requests take on a 1,000,000-row PostgreSQL table, and
how to measure it again. It is a baseline for spotting regressions and slow
paths, not a guarantee: your hardware, database settings, indexes and network
change the numbers.

## Results

FastStudio 1.1.0.dev0 (the same list, search and export code as 1.0.1),
PostgreSQL 17.11 in the `postgres:17` Docker image with its default settings,
asyncpg, Python 3.12, on an Apple M3 Pro (Docker with 11 CPUs and 8 GB).
Each scenario ran 50 times after 3 warm-up requests (the export 10 times).
p95 is the nearest-rank 95th percentile (with 10 export runs, that is the
slowest one); the range is over three runs.

| Scenario | p50 ms | p95 ms | p95 range, 3 runs | `COUNT(*)` p95 ms | SQL p95 ms |
|---|---:|---:|---:|---:|---:|
| List, page 1 | 31.0 | 35.5 | 33.7–36.6 | 28.3 | 29.7 |
| List, last reachable page (page 400) | 32.1 | 37.7 | 34.9–54.2 | 27.8 | 31.8 |
| List, sorted by an unindexed column | 92.5 | 98.3 | 95.7–111.2 | 23.4 | 91.2 |
| **Search** | **472.9** | **503.6** | **503.6–524.9** | 220.7 | 494.6 |
| Filter, enum (12 % of rows) | 35.4 | 37.1 | 37.1–39.1 | 27.8 | 29.5 |
| Filter, boolean (10 % of rows) | 33.6 | 36.0 | 35.4–37.1 | 26.3 | 28.0 |
| `/meta`, 50 registered models | 3.8 | 5.8 | 4.3–5.8 | – | 0.8 |
| CSV export, 10,000 rows (1 MB) | 281.7 | 301.8 | 300.5–304.7 | 28.4 | 29.6 |

Search is the only scenario over 500 ms at p95
([#150](https://github.com/bekzod818/faststudio/issues/150)). With trigram
indexes on the search fields (below) it is **31.9 ms at p50 and 32.8 ms at
p95**, and the other scenarios do not change.

What the numbers show:

- **Lists and filters cost one `COUNT(*)`.** Every list answers `total`, so
  PostgreSQL counts the matching rows on each request. On 1,000,000 rows that
  is about 25–30 ms of the ~33 ms. Fetching the page itself is a few
  milliseconds when the ordering has an index (`created_at` here), on page 1
  and on the last reachable page alike: the [offset cap](configuration.md#deep-pagination)
  keeps `OFFSET` at most 10,000 rows.
- **Sorting by a column without an index** makes PostgreSQL read and sort
  every row for the page: about 95 ms. Index the columns your admins sort
  large tables by, or leave them out of `list_display` there.
- **Search scans the table twice.** Search is a case-insensitive
  contains-match (`ILIKE '%text%'`) on every search field. No ordinary index
  can serve a leading wildcard, so the count and the page each read all
  rows. See [Search on large tables](#search-on-large-tables).
- **`/meta` is cheap**: under 6 ms with 50 models, of which under 1 ms in
  the database.
- **CSV export** of 10,000 rows takes about 280 ms, almost all of it
  formatting rows in Python (about 25 µs a row). The export streams its rows
  in batches; batches after the first are fetched outside the timed execute
  call, so "SQL" undercounts it slightly. The
  default `max_export_rows` of 10,000 keeps one export near this size.

The columns: **p50/p95 ms** is the whole request, measured in the client
through the ASGI app; **`COUNT(*)` p95** is the list's count statement alone;
**SQL p95** is every statement of the request (the count, the page, and
loading the signed-in account), timed around the driver's execute call.

## Search on large tables

On PostgreSQL, add a trigram index for each field in `search_fields` of a
large table, in a migration:

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX orders_customer_trgm ON orders USING gin (customer gin_trgm_ops);
CREATE INDEX orders_email_trgm ON orders USING gin (email gin_trgm_ops);
```

PostgreSQL then uses them for FastStudio's `ILIKE '%text%'` searches without
any change to your `ModelAdmin`. In the baseline this took search from
503.6 ms to 32.8 ms at p95. Keep in mind:

- A trigram index needs at least three characters. A one- or two-character
  search still reads the whole table (a two-character search took about
  150 ms for its count alone, measured with `EXPLAIN ANALYZE` on tables kept
  with `--keep`).
- The indexes take space and slow writes a little: here 18 MB and 39 MB next
  to a 135 MB table (`pg_relation_size`, same tables).

On MySQL no index serves `LIKE '%text%'` (a `FULLTEXT` index answers a
different query), so search on a large MySQL table reads every row; keep its
`search_fields` few.

## Narrowing a search with filters

Since 1.1, `list_filter` takes foreign keys, dates, datetimes and numbers
([List filters](configuration.md#list-filters)). On an indexed column such a
filter narrows the rows before the search runs, because the database can
combine the index with the search condition:

```python
class OrderAdmin(ModelAdmin, model=Order):
    search_fields = ("customer", "email")
    list_filter = ("status", "customer_id", "created_at")  # customer_id, created_at indexed
```

- A date range on an indexed `created_at` (`filter[created_at][gte]=...`)
  or a customer filter (`filter[customer_id]=42`, on the foreign key's
  index) is the cheap way to search a very large table: the search then
  reads only that month's or that customer's rows.
- The filter does not make the search itself cheaper. A `LIKE '%term%'`
  still reads every row the filter leaves, so a wide range on a large table
  is as slow as no filter. Index the columns you filter on: PostgreSQL does
  not index a foreign-key column for you (MySQL's InnoDB does, for a
  declared foreign-key constraint).
- The count (`total`) runs the same conditions, so it gets the same help.

This is not the fix for slow search on large tables (#150), which stays
open for v1.2; the trigram indexes above remain the way on PostgreSQL.

## Upload quota

`LocalStorage(quota_bytes=)` keeps an exact count of the bytes under its
root (ADR-0031 §4): each 64 KiB piece of an upload takes one `flock` and
one rewrite of the count file with `fsync`, serialized across every upload
on the host. That puts a ceiling on the host's **total** upload rate,
whatever the number of uploads in flight. Measured with
`scripts/bench/uploads.py` (FastStudio 1.1.0.dev0, uvicorn with 4 worker
processes over one storage root, 10 MiB uploads sent over loopback from 4
client processes, 10 measured uploads per concurrent upload (`--runs 10`)
after one warm-up upload each, one run per cell):

| Filesystem | Concurrent uploads | p95 s, no quota | p95 s, quota | MiB/s, no quota | MiB/s, quota | `503`, quota |
|---|---:|---:|---:|---:|---:|---:|
| APFS (internal SSD) | 1 | 0.04 | 0.10 | 381 | 145 | 0 |
| APFS | 4 | 0.05 | 0.55 | 908 | 166 | 0 |
| APFS | 16 | 0.15 | 1.36 | 1403 | 177 | 0 |
| APFS | 32 | 0.30 | 3.23 | 1260 | 171 | 0 |
| ext4 (Docker Desktop VM) | 1 | 0.10 | 0.45 | 129 | 32 | 0 |
| ext4 | 4 | 0.10 | 1.73 | 425 | 50 | 0 |
| ext4 | 16 | 0.41 | 6.04 | 589 | 47 | 0 |
| ext4 | 32 | 1.05 | 9.17 | 624 | 56 | 1 of 320 |
| NFSv4.2 (one host, same VM) | 1 | 0.11 | 0.40 | 114 | 27 | 0 |
| NFSv4.2 | 4 | 0.16 | 1.73 | 313 | 33 | 0 |
| NFSv4.2 | 16 | 0.42 | 11.82 | 468 | 22 | 7 of 160 |
| NFSv4.2 | 32 | 2.01 | 31.42 | 306 | 20 | 23 of 320 |

The p95 columns are over the uploads that answered `201`; a `503` answer
waited at least the 2-second lock retry and is left out.

No upload answered `507` (the quota was far from full), and with the quota
the count file equalled the bytes on disk after every run, the refused
uploads included. Read the numbers as indicative: each cell ran once, the
ext4 numbers varied about 2× between runs, ext4 ran on a virtual disk, the
NFS server and client shared one VM (no network latency), and loopback
clients send far faster than browsers, so lock contention is a worst case.

What this means:

- With the quota, plan for a total upload rate of tens of MiB/s on a local
  disk and about 20–30 MiB/s on NFS. A client on a 100 Mbit/s link sends a
  piece about every 5 ms, against about 0.4 ms per count update on APFS
  and 1–2 ms on ext4 here, so a few concurrent admin uploads barely
  notice the quota.
- On NFS each count update took 2–3 ms here, and with 16 or more uploads
  in flight some of them waited longer than the lock's 2-second retry and
  answered `503 service_unavailable` (4–7 %; on ext4, 1 of 320 at 32).
  Prefer a local disk for a quota'd root, or keep concurrent uploads low.

To run it again (it starts its own server on loopback and removes its
files when it ends):

```bash
uv run python scripts/bench/uploads.py --root /path/on/the/disk/to/test \
  --runs 10 --json uploads.json
```

Reserving in larger blocks, which would raise the ceiling, is tracked in
[#184](https://github.com/bekzod818/faststudio/issues/184).

## Setup

The table has 1,000,000 orders with an `id` primary key, an index on
`created_at` (the default ordering, newest first) and no other index:
`number`; `customer` and `email` (`search_fields`); `status` (an enum with five
values, 60/25/12/2/1 %) and `is_gift` (10 % true) as `list_filter`,
`total` (`Numeric(12, 2)`), and a text note. The admin also registers 49 small
models, so `/meta` describes 50. A superuser signs in once; requests reuse
its session, as the admin page does.

The measurements run in one process: an `httpx` client calls the FastAPI app
through ASGI, with no network, proxy or browser. A real deployment adds
network time, TLS and your proxy; the database share stays the same.

The scenarios:

| Scenario | Request |
|---|---|
| List, page 1 | `GET /models/orders/items` |
| List, last reachable page | `GET /models/orders/items?page=400` (25 rows a page, 10,000-row offset cap) |
| List, sorted by an unindexed column | `GET /models/orders/items?ordering=-total` |
| Search | `GET /models/orders/items?q=customer4242@` (20 matches) |
| Filter, enum | `GET /models/orders/items?filter[status]=pending` |
| Filter, boolean | `GET /models/orders/items?filter[is_gift]=true` |
| `/meta` | `GET /meta` |
| CSV export | `GET /models/orders/export?format=csv&filter[status]=refunded` |

## Running it

The script is `scripts/bench/lists.py` in the repository; it is not part of
the package. It needs a PostgreSQL database whose name ends in `_bench` or
`_test`, because it drops and creates its tables there:

```bash
docker run --rm -d --name faststudio-bench -p 127.0.0.1:55433:5432 \
  -e POSTGRES_PASSWORD=bench -e POSTGRES_DB=faststudio_bench postgres:17
uv run python scripts/bench/lists.py \
  --url postgresql+asyncpg://postgres:bench@127.0.0.1:55433/faststudio_bench \
  --json results.json
uv run python scripts/bench/lists.py --url ... --trigram   # with trigram indexes
docker stop faststudio-bench
```

Options: `--rows` (1 to 1,000,000, the default; the export takes 1 % of the
rows and must stay within `max_export_rows`), `--runs` (default 50; exports run a
fifth as often), `--json` to keep the results, `--keep` to leave the tables
for `EXPLAIN ANALYZE`, `--trigram` to add the indexes above. Seeding takes
about 5 seconds and a full run under a minute. Every request must answer 200,
or the script stops.
