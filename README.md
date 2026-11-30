# imdb-non-commercial-datasets-db

Builds a SQLite database (`imdb-non-commercial-datasets.sqlite3`) from the
[IMDb non-commercial datasets](https://data.imdb.com/non-commercial-datasets/)
published at <https://datasets.imdbws.com/>.

> **The code here is MIT-licensed. The data is not.** The databases this script
> builds contain IMDb data and may be used only for **individual, personal and
> non-commercial** purposes under IMDb's terms. Do not share or publish them.
> See [Licenses](#licenses).

Information courtesy of IMDb (https://www.imdb.com). Used with permission.

## Requirements

- Python 3.9+ with SQLite 3.37+ (for `STRICT` tables). No third-party packages.
- Disk: about 2 GB for `downloads/` and 23 GB for the database. A rebuild keeps
  the old database until the new one is ready, and vacuuming writes a compacted
  copy before replacing it, so allow about 50 GB in total.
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

The full DDL is in [`.schema.sql`](.schema.sql). All tables are `STRICT` and
`WITHOUT ROWID`, and the database uses `auto_vacuum = FULL`. The tables fall into
three groups.

### 1. Dataset tables (loaded from the files)

One table per file (`.` → `_`), with the original columns and names, loaded as
published. `\N` becomes `NULL`; years, counts, `ordering` and flags are
`INTEGER`; `averageRating` is `REAL`. List columns such as `genres` stay as the
original comma-separated text.

| Table | Source file | Primary key | Rows (2026-11) | Contents |
|---|---|---|---|---|
| `title_basics` | `title.basics.tsv.gz` | `tconst` | 13.0M | Every title: movies, series, episodes, shorts, games… |
| `title_akas` | `title.akas.tsv.gz` | `titleId, ordering` | 60.7M | Alternate titles by region and language |
| `title_crew` | `title.crew.tsv.gz` | `tconst` | 13.0M | Directors and writers, as comma-separated lists |
| `title_episode` | `title.episode.tsv.gz` | `tconst` | 10.1M | Episode → series, season and episode number |
| `title_principals` | `title.principals.tsv.gz` | `tconst, ordering` | 103.1M | Principal cast and crew per title |
| `title_ratings` | `title.ratings.tsv.gz` | `tconst` | 1.7M | Average rating and vote count |
| `name_basics` | `name.basics.tsv.gz` | `nconst` | 15.9M | Every person: cast, crew… |

`title_basics` and `name_basics` are the two roots: every other table refers to
one or both of them.

### 2. Derived junction tables (built from list columns)

Not in the datasets. The build splits each comma-separated list column into one
row per value, so the lists can be joined and indexed. `ordinal` is the 1-based
position in the original list; a value repeated within one list is kept once.

| Table | Columns | Split from | Rows (2026-11) | Joins |
|---|---|---|---|---|
| `title_genre` | `tconst, genre, ordinal` | `title_basics.genres` | 20.3M | title → genres |
| `title_director` | `tconst, nconst, ordinal` | `title_crew.directors` | 9.6M | title ↔ name |
| `title_writer` | `tconst, nconst, ordinal` | `title_crew.writers` | 15.3M | title ↔ name |
| `name_profession` | `nconst, profession, ordinal` | `name_basics.primaryProfession` | 17.6M | name → professions |
| `name_known_for` | `nconst, tconst, ordinal` | `name_basics.knownForTitles` | 25.6M | name ↔ title |

The source list columns are kept unchanged in the dataset tables.

### 3. Build metadata tables

Written by `build.py`, not in the smaller database.

| Table | Contents |
|---|---|
| `_meta` | Each source file's `Last-Modified`, the rows loaded from it and when |
| `_build` | Build options (`drop_orphans` = `0` or `1`) |
| `_orphans` | Rows deleted per foreign key (not present with `--keep-orphans`) |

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

## Licenses

### This repository: MIT

The source code and documentation in this repository (`build.py`, `README.md`,
`.schema.sql` and so on) are released under the [MIT License](LICENSE). You may
use, modify and redistribute them freely, including commercially.

This repository contains no IMDb data. The downloaded files (`downloads/`) and
the generated databases (`*.sqlite3`) are excluded by `.gitignore`.

### The IMDb data: personal and non-commercial use only

The datasets, and every database built from them by this script (including the
smaller sample), are IMDb data and remain subject to IMDb's terms, not to the
MIT License. Whoever runs the script and uses the databases must follow:

- [IMDb Non-Commercial Datasets](https://data.imdb.com/non-commercial-datasets/):
  "Subsets of IMDb data are available for access to customers for personal and
  non-commercial use. You can hold local copies of this data, and it is subject
  to our terms and conditions."
- [Can I use IMDb data in my software?](https://help.imdb.com/article/imdb/general-information/can-i-use-imdb-data-in-my-software/G5JTRESSHJBBHTGX)
  (IMDb's non-commercial licensing terms)
- [IMDb Conditions of Use](https://www.imdb.com/conditions)

In summary (read the pages above for the authoritative text, as of 2026-11):

- **Personal and non-commercial use only.** "The data can only be used for
  personal and non-commercial use and must not be altered/republished/resold/
  repurposed to create any kind of online/offline database of movie information
  (except for individual personal use)."
- **Do not redistribute the databases.** Building them for your own use is
  covered by the personal-use exception; sharing or publishing them, including
  `imdb-non-commercial-datasets-smaller.sqlite3`, is not.
- **Attribution is required.** Anything you make with the data must include:
  "Information courtesy of IMDb (https://www.imdb.com). Used with permission."
- **Use only the published datasets.** No scraping or robots on the IMDb site;
  data not in the datasets is not available for non-commercial use.
- **Permission can be withdrawn.** "IMDb reserves the right to withdraw
  permission to use the data at any time at our discretion."
- **Commercial use needs a license from IMDb.** See
  [IMDb licensing](https://www.imdb.com/licensing/) or
  <https://developer.imdb.com/>.

This summary is not legal advice. IMDb's terms take precedence over anything
written here.
