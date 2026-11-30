# imdb-non-commercial-datasets-db

Builds a SQLite database (`imdb-non-commercial-datasets.sqlite3`) from the
[IMDb non-commercial datasets](https://developer.imdb.com/non-commercial-datasets/)
published at <https://datasets.imdbws.com/>.

Requires Python 3.9+ and SQLite 3.37+ (for `STRICT` tables). No third-party packages.

## Usage

```sh
python3 build.py                 # download changed files; rebuild if any source changed
python3 build.py --force         # rebuild even if nothing changed
python3 build.py --no-download   # build from what is already in downloads/
python3 build.py --db other.sqlite3  # write somewhere else
```

- Downloads use `If-Modified-Since`, so unchanged files are not fetched again.
  Each file is gzip-verified before it replaces the previous copy.
- The database is built as `imdb-non-commercial-datasets.sqlite3.building` and renamed over `imdb-non-commercial-datasets.sqlite3` only
  after every table has loaded and passed validation. A failed run leaves the
  old database untouched.
- If the sources match the `_meta` of the current database, the build is skipped.

## Schema

One table per file (`.` → `_`), with the original column names. `\N` becomes
`NULL`; years, counts, `ordering` and flags are `INTEGER`; `averageRating` is `REAL`.

| Table | Primary key |
|---|---|
| `title_basics` | `tconst` |
| `title_akas` | `titleId, ordering` |
| `title_crew` | `tconst` |
| `title_episode` | `tconst` |
| `title_principals` | `tconst, ordering` |
| `title_ratings` | `tconst` |
| `name_basics` | `nconst` |

Junction tables split the comma-separated list columns into rows. `ordinal` is the
1-based position in the original list.

| Table | Columns | From |
|---|---|---|
| `title_genre` | `tconst, genre, ordinal` | `title_basics.genres` |
| `title_director` | `tconst, nconst, ordinal` | `title_crew.directors` |
| `title_writer` | `tconst, nconst, ordinal` | `title_crew.writers` |
| `name_profession` | `nconst, profession, ordinal` | `name_basics.primaryProfession` |
| `name_known_for` | `nconst, tconst, ordinal` | `name_basics.knownForTitles` |

`_meta` records each source file's `Last-Modified`, its row count and when it was loaded.

No foreign keys are declared: the datasets contain many references to titles
and names that are not in the other files.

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
