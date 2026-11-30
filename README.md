# imdb-non-commercial-datasets-db

Builds a SQLite database (`imdb-non-commercial-datasets.sqlite3`) from the
[IMDb non-commercial datasets](https://developer.imdb.com/non-commercial-datasets/)
published at <https://datasets.imdbws.com/>.

## Requirements

- Python 3.9+ with SQLite 3.37+ (for `STRICT` tables). No third-party packages.
- Disk: about 2 GB for `downloads/` and 25 GB for the database. A rebuild keeps
  the old database until the new one is ready, and vacuuming writes a compacted
  copy before replacing it, so allow about 52 GB in total.
- Time: about 20 minutes to download and 25 minutes to build (measured 2026-11).

## Usage

```sh
python3 build.py                     # download changed files; rebuild if any source changed
python3 build.py --force             # rebuild even if nothing changed
python3 build.py --no-download       # build from what is already in downloads/
python3 build.py --keep-orphans      # keep rows whose foreign keys have no target (see below)
python3 build.py --smaller-max-mb 5  # keep the smaller database under 5 MB (default 10)
python3 build.py --no-smaller        # don't create the smaller database
python3 build.py --db other.sqlite3  # write somewhere else (smaller: other-smaller.sqlite3)
```

- Downloads use `If-Modified-Since`, so unchanged files are not fetched again.
  Each file is gzip-verified before it replaces the previous copy.
- The database is built as `imdb-non-commercial-datasets.sqlite3.building` and
  renamed over `imdb-non-commercial-datasets.sqlite3` only after every table has
  loaded and passed validation. A failed run leaves the old database untouched.
- After the swap, the database is vacuumed with `VACUUM INTO` a new file, which
  is then renamed into place.
- If the sources and the `--keep-orphans` setting match the current database,
  the build is skipped.
- Every run then regenerates the smaller database (a few seconds).

## Smaller database

`imdb-non-commercial-datasets-smaller.sqlite3` (under 10 MB) is a sample for
trying queries and tools. It holds the top N titles by `numVotes`, the 3
most-voted episodes of each series among them, every row that belongs to those
titles, and every name they reference. N is found by binary search: the largest
sample that fits under `--smaller-max-mb` (default 10; about 620 titles as of
2026-11, found in about 15 seconds). The build fails if any table in it would be
empty.

What is complete in the sample:

- Each kept title has all of its rows: alternate titles, rating, crew, genres,
  cast and crew, directors and writers.
- A kept series has only its 3 most-voted episodes.
- A kept name has all of its professions, but only the credits and "known for"
  links that belong to kept titles.
It has the same tables, indexes and foreign keys as the full database, so every
foreign key holds, but no build metadata tables (`_meta`, `_build`, `_orphans`).

## Schema

The full DDL is in [`.schema.sql`](.schema.sql). Tables are `STRICT` and
`WITHOUT ROWID`, and the database uses `auto_vacuum = FULL`.

One table per file (`.` → `_`), with the original column names. `\N` becomes
`NULL`; years, counts, `ordering` and flags are `INTEGER`; `averageRating` is `REAL`.

| Table | Primary key | Rows (2026-11) |
|---|---|---|
| `title_basics` | `tconst` | 13.0M |
| `title_akas` | `titleId, ordering` | 60.7M |
| `title_crew` | `tconst` | 13.0M |
| `title_episode` | `tconst` | 10.1M |
| `title_principals` | `tconst, ordering` | 103.1M |
| `title_ratings` | `tconst` | 1.7M |
| `name_basics` | `nconst` | 15.9M |

Junction tables split the comma-separated list columns into rows. `ordinal` is the
1-based position in the original list.

| Table | Columns | From |
|---|---|---|
| `title_genre` | `tconst, genre, ordinal` | `title_basics.genres` |
| `title_director` | `tconst, nconst, ordinal` | `title_crew.directors` |
| `title_writer` | `tconst, nconst, ordinal` | `title_crew.writers` |
| `name_profession` | `nconst, profession, ordinal` | `name_basics.primaryProfession` |
| `name_known_for` | `nconst, tconst, ordinal` | `name_basics.knownForTitles` |

### Foreign keys

Every `tconst` and `nconst` reference is declared as a foreign key to
`title_basics.tconst` or `name_basics.nconst`, so database tools can show the
relationships. They are declared `ON DELETE CASCADE`. SQLite enforces them
only on connections that run `PRAGMA foreign_keys = ON`; with that on, deleting
a title or name also deletes every row that references it, which is a quick
way to trim a copy of either database.

A small number of references point to titles or names that are not in the
datasets (as of 2026-11: 7,858 `title_principals.nconst`, 1,190
`title_writer.nconst`, 454 `title_director.nconst`, 16 `name_known_for.tconst`,
7 `title_episode.parentTconst`).

- **Default:** those rows are deleted after loading, so every foreign key holds
  and `PRAGMA foreign_key_check` returns nothing. The counts are recorded in
  `_orphans`. The raw list columns (`title_crew.directors`, `title_crew.writers`,
  `name_basics.knownForTitles`) are left as published and may still contain the
  missing IDs.
- **`--keep-orphans`:** those rows are kept. `PRAGMA foreign_key_check` lists them.

### Metadata

- `_meta`: each source file's `Last-Modified`, the rows loaded from it and when.
- `_build`: build options (`drop_orphans` = `0` or `1`).
- `_orphans`: rows deleted per foreign key (not present with `--keep-orphans`).

## Example

```sql
-- Top-rated feature films directed by Christopher Nolan
SELECT b.primaryTitle, b.startYear, r.averageRating
  FROM name_basics n
  JOIN title_director d ON d.nconst = n.nconst
  JOIN title_basics b   ON b.tconst = d.tconst
  JOIN title_ratings r  ON r.tconst = b.tconst
 WHERE n.primaryName = 'Christopher Nolan' AND b.titleType = 'movie'
 ORDER BY r.averageRating DESC;
```

## Data license

The data is for personal and non-commercial use only. See the
[IMDb terms](https://developer.imdb.com/non-commercial-datasets/).
