#!/usr/bin/env python3
"""Download the IMDb non-commercial datasets and (re)build a SQLite database.

    python3 build.py                  # download changed files, rebuild if anything changed
    python3 build.py --force          # rebuild even if nothing changed
    python3 build.py --no-download    # build from files already in downloads/
    python3 build.py --keep-orphans   # keep rows whose foreign keys have no target
    python3 build.py --smaller-max-mb 5   # keep the smaller database under 5 MB
    python3 build.py --no-smaller     # don't create the smaller database

The database is built into a temporary file and atomically renamed over
imdb-non-commercial-datasets.sqlite3 only after every table loads and validates,
so a failed run leaves the existing database untouched. It is then vacuumed, and
a small sample (imdb-non-commercial-datasets-smaller.sqlite3) is extracted from it.

Source and format: https://developer.imdb.com/non-commercial-datasets/
"""

from __future__ import annotations

import argparse
import email.utils
import gzip
import os
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = "https://datasets.imdbws.com/"
ROOT = Path(__file__).resolve().parent
DOWNLOAD_DIR = ROOT / "downloads"
DB_PATH = ROOT / "imdb-non-commercial-datasets.sqlite3"
BATCH = 50_000
SMALLER_MAX_MB = 10  # size limit of the smaller database
SMALLER_EPISODES = 3  # most-voted episodes kept per series in the smaller database

# Column converters
T = str  # text


def I(v: str) -> int:  # integer
    return int(v)


def R(v: str) -> float:  # real
    return float(v)


def B(v: str) -> int:  # boolean as 0/1
    return int(v)


# file -> (table, [(column, sql type, converter)], primary key, secondary indexes)
DATASETS = {
    "title.basics.tsv.gz": (
        "title_basics",
        [
            ("tconst", "TEXT NOT NULL", T),
            ("titleType", "TEXT", T),
            ("primaryTitle", "TEXT", T),
            ("originalTitle", "TEXT", T),
            ("isAdult", "INTEGER", B),
            ("startYear", "INTEGER", I),
            ("endYear", "INTEGER", I),
            ("runtimeMinutes", "INTEGER", I),
            ("genres", "TEXT", T),
        ],
        ["tconst"],
        [["titleType"], ["startYear"], ["primaryTitle"]],
    ),
    "title.akas.tsv.gz": (
        "title_akas",
        [
            ("titleId", "TEXT NOT NULL", T),
            ("ordering", "INTEGER NOT NULL", I),
            ("title", "TEXT", T),
            ("region", "TEXT", T),
            ("language", "TEXT", T),
            ("types", "TEXT", T),
            ("attributes", "TEXT", T),
            ("isOriginalTitle", "INTEGER", B),
        ],
        ["titleId", "ordering"],
        [["title"], ["region"]],
    ),
    "title.crew.tsv.gz": (
        "title_crew",
        [
            ("tconst", "TEXT NOT NULL", T),
            ("directors", "TEXT", T),
            ("writers", "TEXT", T),
        ],
        ["tconst"],
        [],
    ),
    "title.episode.tsv.gz": (
        "title_episode",
        [
            ("tconst", "TEXT NOT NULL", T),
            ("parentTconst", "TEXT", T),
            ("seasonNumber", "INTEGER", I),
            ("episodeNumber", "INTEGER", I),
        ],
        ["tconst"],
        [["parentTconst", "seasonNumber", "episodeNumber"]],
    ),
    "title.principals.tsv.gz": (
        "title_principals",
        [
            ("tconst", "TEXT NOT NULL", T),
            ("ordering", "INTEGER NOT NULL", I),
            ("nconst", "TEXT", T),
            ("category", "TEXT", T),
            ("job", "TEXT", T),
            ("characters", "TEXT", T),
        ],
        ["tconst", "ordering"],
        [["nconst"]],
    ),
    "title.ratings.tsv.gz": (
        "title_ratings",
        [
            ("tconst", "TEXT NOT NULL", T),
            ("averageRating", "REAL", R),
            ("numVotes", "INTEGER", I),
        ],
        ["tconst"],
        [["numVotes"]],
    ),
    "name.basics.tsv.gz": (
        "name_basics",
        [
            ("nconst", "TEXT NOT NULL", T),
            ("primaryName", "TEXT", T),
            ("birthYear", "INTEGER", I),
            ("deathYear", "INTEGER", I),
            ("primaryProfession", "TEXT", T),
            ("knownForTitles", "TEXT", T),
        ],
        ["nconst"],
        [["primaryName"]],
    ),
}

# Junction tables derived from comma-separated list columns, filled while the
# source file loads: junction table -> (source file, key column, list column, value column)
JUNCTIONS = {
    "title_genre": ("title.basics.tsv.gz", "tconst", "genres", "genre"),
    "title_director": ("title.crew.tsv.gz", "tconst", "directors", "nconst"),
    "title_writer": ("title.crew.tsv.gz", "tconst", "writers", "nconst"),
    "name_profession": ("name.basics.tsv.gz", "nconst", "primaryProfession", "profession"),
    "name_known_for": ("name.basics.tsv.gz", "nconst", "knownForTitles", "tconst"),
}


# Declared foreign keys: (child table, child column, parent table, parent column).
# By default, rows referencing titles/names missing from the datasets are deleted
# after loading so every key holds (--keep-orphans keeps them). SQLite enforces the
# keys, including ON DELETE CASCADE, only on connections that run
# PRAGMA foreign_keys = ON; the build itself never does.
FOREIGN_KEYS = [
    ("title_akas", "titleId", "title_basics", "tconst"),
    ("title_crew", "tconst", "title_basics", "tconst"),
    ("title_episode", "tconst", "title_basics", "tconst"),
    ("title_episode", "parentTconst", "title_basics", "tconst"),
    ("title_principals", "tconst", "title_basics", "tconst"),
    ("title_principals", "nconst", "name_basics", "nconst"),
    ("title_ratings", "tconst", "title_basics", "tconst"),
    ("title_genre", "tconst", "title_basics", "tconst"),
    ("title_director", "tconst", "title_basics", "tconst"),
    ("title_director", "nconst", "name_basics", "nconst"),
    ("title_writer", "tconst", "title_basics", "tconst"),
    ("title_writer", "nconst", "name_basics", "nconst"),
    ("name_profession", "nconst", "name_basics", "nconst"),
    ("name_known_for", "nconst", "name_basics", "nconst"),
    ("name_known_for", "tconst", "title_basics", "tconst"),
]


def fk_clauses(table: str) -> str:
    return "".join(
        f',\n  FOREIGN KEY ("{c}") REFERENCES "{pt}" ("{pc}") ON DELETE CASCADE'
        for t, c, pt, pc in FOREIGN_KEYS
        if t == table
    )


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# --------------------------------------------------------------------------- download


def download(name: str) -> bool:
    """Fetch one file if the server copy is newer. Returns True if downloaded."""
    dest = DOWNLOAD_DIR / name
    req = urllib.request.Request(BASE_URL + name, headers={"User-Agent": "imdb-datasets-db/1.0"})
    if dest.exists():
        req.add_header("If-Modified-Since", email.utils.formatdate(dest.stat().st_mtime, usegmt=True))
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            log(f"  {name}: not modified")
            return False
        raise
    part = dest.with_name(dest.name + ".part")
    with resp, open(part, "wb") as out:
        shutil.copyfileobj(resp, out, 1 << 20)
        last_modified = resp.headers.get("Last-Modified")
    verify_gzip(part)
    if last_modified:
        ts = email.utils.parsedate_to_datetime(last_modified).timestamp()
        os.utime(part, (ts, ts))
    part.replace(dest)
    log(f"  {name}: downloaded {dest.stat().st_size / 1e6:,.1f} MB")
    return True


def verify_gzip(path: Path) -> None:
    with gzip.open(path, "rb") as f:
        while f.read(1 << 24):
            pass


# --------------------------------------------------------------------------- build


def file_mtime_http(path: Path) -> str:
    return email.utils.formatdate(path.stat().st_mtime, usegmt=True)


def built_from(db: Path) -> tuple[dict[str, str], bool] | None:
    """Source Last-Modified values and orphan-dropping setting of an existing database."""
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            files = dict(con.execute("SELECT file, last_modified FROM _meta"))
            drop = con.execute("SELECT value FROM _build WHERE key = 'drop_orphans'").fetchone()
            return files, drop == ("1",)
        finally:
            con.close()
    except sqlite3.Error:
        return None


def create_table(con: sqlite3.Connection, table: str, cols, pk) -> None:
    coldefs = ",\n  ".join(f'"{c}" {t}' for c, t, _ in cols)
    pkdef = ", ".join(f'"{c}"' for c in pk)
    con.execute(
        f'CREATE TABLE "{table}" (\n  {coldefs},\n  PRIMARY KEY ({pkdef}){fk_clauses(table)}\n) STRICT, WITHOUT ROWID'
    )


def create_index(con: sqlite3.Connection, table: str, cols: list[str]) -> None:
    name = f"ix_{table}_" + "_".join(cols)
    collist = ", ".join(f'"{c}"' for c in cols)
    con.execute(f'CREATE INDEX "{name}" ON "{table}" ({collist})')


def create_junction(con: sqlite3.Connection, junction: str, key: str, valcol: str) -> None:
    con.execute(
        f'CREATE TABLE "{junction}" (\n  "{key}" TEXT NOT NULL,\n  "{valcol}" TEXT NOT NULL,\n'
        f'  "ordinal" INTEGER NOT NULL,\n  PRIMARY KEY ("{key}", "{valcol}"){fk_clauses(junction)}\n'
        ") STRICT, WITHOUT ROWID"
    )


def drop_orphans(con: sqlite3.Connection) -> None:
    """Delete rows whose foreign key value has no matching parent row."""
    con.execute(
        "CREATE TABLE _orphans (table_name TEXT NOT NULL, column_name TEXT NOT NULL, "
        "parent_table TEXT NOT NULL, dropped INTEGER NOT NULL, PRIMARY KEY (table_name, column_name)) STRICT"
    )
    for t, c, pt, pc in FOREIGN_KEYS:
        t0 = time.monotonic()
        con.execute("BEGIN")
        cur = con.execute(
            f'DELETE FROM "{t}" WHERE "{c}" IS NOT NULL '
            f'AND NOT EXISTS (SELECT 1 FROM "{pt}" p WHERE p."{pc}" = "{t}"."{c}")'
        )
        con.execute("INSERT INTO _orphans VALUES (?, ?, ?, ?)", (t, c, pt, cur.rowcount))
        con.execute("COMMIT")
        log(f"  {t}.{c}: dropped {cur.rowcount:,} ({time.monotonic() - t0:.0f}s)")


def load_table(con: sqlite3.Connection, path: Path, table: str, cols, junctions) -> int:
    """Load one TSV file into its table and its junction tables. Returns the row count."""
    names = [c for c, _, _ in cols]
    convs = [conv for _, _, conv in cols]
    n = len(cols)
    sql = f'INSERT INTO "{table}" VALUES ({", ".join("?" * n)})'
    # (insert sql, key column index, list column index, pending rows) per junction table.
    # OR IGNORE drops a value repeated within one list, keeping its first position.
    jspecs = [
        (f'INSERT OR IGNORE INTO "{j}" VALUES (?, ?, ?)', names.index(key), names.index(listcol), [])
        for j, key, listcol in junctions
    ]
    count = 0

    def flush(batch):
        con.executemany(sql, batch)
        batch.clear()
        for jsql, _, _, jbatch in jspecs:
            con.executemany(jsql, jbatch)
            jbatch.clear()

    # newline="\n": rows are LF-terminated; don't let stray CRs split rows.
    # No quote processing at all: fields may contain unescaped '"'.
    with gzip.open(path, "rt", encoding="utf-8", newline="\n") as f:
        header = f.readline().rstrip("\n").split("\t")
        if header != names:
            raise ValueError(f"{path.name}: unexpected header {header}, expected {names}")
        batch = []
        for lineno, line in enumerate(f, start=2):
            fields = line.rstrip("\n").split("\t")
            if len(fields) != n:
                raise ValueError(f"{path.name}:{lineno}: expected {n} fields, got {len(fields)}: {line!r}")
            try:
                batch.append([None if v == "\\N" else conv(v) for v, conv in zip(fields, convs)])
            except ValueError as e:
                raise ValueError(f"{path.name}:{lineno}: {e}: {line!r}") from None
            for _, ki, li, jbatch in jspecs:
                lst = fields[li]
                if lst != "\\N" and lst:
                    k = fields[ki]
                    jbatch.extend((k, v, i) for i, v in enumerate(lst.split(","), start=1) if v)
            if len(batch) >= BATCH:
                count += len(batch)
                flush(batch)
        count += len(batch)
        flush(batch)
    return count


def build(tmp: Path, drop: bool) -> None:
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp, isolation_level=None)
    try:
        con.executescript(
            """
            PRAGMA journal_mode = OFF;
            PRAGMA synchronous = OFF;
            PRAGMA cache_size = -1048576;  -- 1 GiB
            PRAGMA page_size = 8192;
            -- Must be set before the first table is created to take effect without a VACUUM.
            PRAGMA auto_vacuum = FULL;
            """
        )
        con.execute(
            "CREATE TABLE _meta (file TEXT PRIMARY KEY, last_modified TEXT NOT NULL, "
            "table_name TEXT NOT NULL, row_count INTEGER NOT NULL, loaded_at TEXT NOT NULL) STRICT"
        )
        con.execute("CREATE TABLE _build (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT")
        con.execute("INSERT INTO _build VALUES ('drop_orphans', ?)", (str(int(drop)),))

        for name, (table, cols, pk, _) in DATASETS.items():
            path = DOWNLOAD_DIR / name
            t0 = time.monotonic()
            junctions = [(j, key, listcol) for j, (src, key, listcol, _) in JUNCTIONS.items() if src == name]
            create_table(con, table, cols, pk)
            for j, (src, key, _, valcol) in JUNCTIONS.items():
                if src == name:
                    create_junction(con, j, key, valcol)
            con.execute("BEGIN")
            count = load_table(con, path, table, cols, junctions)
            con.execute(
                "INSERT INTO _meta VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))",
                (name, file_mtime_http(path), table, count),
            )
            con.execute("COMMIT")
            log(f"  {table}: {count:,} rows ({time.monotonic() - t0:.0f}s)")

        if drop:
            log("Dropping orphan rows")
            drop_orphans(con)

        log("Creating indexes")
        con.execute("BEGIN")
        for _, (table, _, _, indexes) in DATASETS.items():
            for cols in indexes:
                create_index(con, table, cols)
        for junction, (_, _, _, valcol) in JUNCTIONS.items():
            create_index(con, junction, [valcol])
        con.execute("COMMIT")

        log("Validating")
        result = con.execute("PRAGMA quick_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"quick_check failed: {result}")
        dropped = (
            "(SELECT coalesce(sum(dropped), 0) FROM _orphans o WHERE o.table_name = m.table_name)" if drop else "0"
        )
        rows = con.execute(f"SELECT table_name, row_count - {dropped} FROM _meta m").fetchall()
        for table, expected in rows:
            actual = con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            if actual != expected:
                raise RuntimeError(f"{table}: {actual} rows, expected {expected}")
        con.execute("ANALYZE")
        con.execute("PRAGMA journal_mode = DELETE")
    finally:
        con.close()


def vacuum(db: Path) -> None:
    """Compact db by writing a vacuumed copy next to it and renaming it into place.

    VACUUM INTO needs space for one copy; a plain VACUUM would need a temporary
    copy plus a rollback journal of the same size.
    """
    tmp = db.with_name(db.name + ".vacuuming")
    tmp.unlink(missing_ok=True)
    try:
        con = sqlite3.connect(db, isolation_level=None)
        try:
            con.execute("VACUUM INTO ?", (str(tmp),))
        finally:
            con.close()
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(db)


def make_smaller(src: Path, dest: Path, top_n: int) -> None:
    """Extract the top_n titles by numVotes, and every row tied to them, into dest.

    Also adds the SMALLER_EPISODES most-voted episodes of each series among them,
    so title_episode is not empty. Includes every name those titles reference, so
    all foreign keys hold. Build metadata tables (_meta, _build, _orphans) are not
    copied. Fails if any table ends up empty.
    """
    tmp = dest.with_name(dest.name + ".building")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp, isolation_level=None)
    try:
        con.execute("PRAGMA auto_vacuum = FULL")  # takes effect when the first table is created
        con.execute("ATTACH DATABASE ? AS src", (f"file:{src.resolve()}?mode=ro",))
        ddl = con.execute(
            "SELECT type, sql FROM src.sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "AND substr(tbl_name, 1, 1) <> '_' ORDER BY type = 'index', rowid"
        ).fetchall()
        for typ, sql in ddl:
            if typ == "table":
                con.execute(sql)
        con.execute(
            "CREATE TEMP TABLE t AS SELECT tconst FROM src.title_ratings ORDER BY numVotes DESC, tconst LIMIT ?",
            (top_n,),
        )
        con.execute(
            """
            CREATE TEMP TABLE e AS
            SELECT tconst FROM (
                SELECT ep.tconst, row_number() OVER (
                           PARTITION BY ep.parentTconst ORDER BY r.numVotes DESC, ep.tconst) AS rn
                  FROM src.title_episode ep
                  JOIN src.title_ratings r ON r.tconst = ep.tconst
                 WHERE ep.parentTconst IN t
            ) WHERE rn <= ?
            """,
            (SMALLER_EPISODES,),
        )
        con.executescript(
            """
            INSERT INTO t SELECT tconst FROM e WHERE tconst NOT IN t;
            CREATE TEMP TABLE n AS
                  SELECT nconst FROM src.title_principals WHERE tconst IN t AND nconst IS NOT NULL
            UNION SELECT nconst FROM src.title_director   WHERE tconst IN t
            UNION SELECT nconst FROM src.title_writer     WHERE tconst IN t;
            BEGIN;
            INSERT INTO main.title_basics     SELECT * FROM src.title_basics     WHERE tconst  IN t;
            INSERT INTO main.name_basics      SELECT * FROM src.name_basics      WHERE nconst  IN n;
            INSERT INTO main.title_akas       SELECT * FROM src.title_akas       WHERE titleId IN t;
            INSERT INTO main.title_crew       SELECT * FROM src.title_crew       WHERE tconst  IN t;
            INSERT INTO main.title_episode    SELECT * FROM src.title_episode    WHERE tconst  IN t
                                                AND (parentTconst IS NULL OR parentTconst IN t);
            INSERT INTO main.title_principals SELECT * FROM src.title_principals WHERE tconst  IN t;
            INSERT INTO main.title_ratings    SELECT * FROM src.title_ratings    WHERE tconst  IN t;
            INSERT INTO main.title_genre      SELECT * FROM src.title_genre      WHERE tconst  IN t;
            INSERT INTO main.title_director   SELECT * FROM src.title_director   WHERE tconst  IN t;
            INSERT INTO main.title_writer     SELECT * FROM src.title_writer     WHERE tconst  IN t;
            INSERT INTO main.name_profession  SELECT * FROM src.name_profession  WHERE nconst  IN n;
            INSERT INTO main.name_known_for   SELECT * FROM src.name_known_for   WHERE nconst  IN n AND tconst IN t;
            COMMIT;
            """
        )
        for typ, sql in ddl:
            if typ == "index":
                con.execute(sql)
        con.execute("DETACH DATABASE src")
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        empty = [t for t in tables if con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] == 0]
        if empty:
            raise RuntimeError(f"{tmp.name}: empty tables: {', '.join(empty)}")
        bad = con.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"{tmp.name}: foreign_key_check failed: {bad[:5]}")
        con.execute("ANALYZE")
        con.execute("VACUUM")
        con.close()
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)


def fit_smaller(src: Path, dest: Path, max_bytes: int) -> int:
    """Create dest with the largest top-N sample that fits in max_bytes. Returns N.

    Doubles N until the file is too big, then bisects. Each try takes about a second.
    """
    trial = dest.with_name(dest.name + ".trial")
    best = dest.with_name(dest.name + ".best")
    best.unlink(missing_ok=True)

    def fits(n: int) -> bool:
        make_smaller(src, trial, n)
        size = trial.stat().st_size
        log(f"  top {n:,} titles: {size / 1e6:.2f} MB")
        if size > max_bytes:
            trial.unlink()
            return False
        trial.replace(best)
        return True

    try:
        lo, hi = 0, 256  # lo fits (0 = nothing yet); hi is the next candidate
        while fits(hi):
            lo, hi = hi, hi * 2
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if fits(mid):
                lo = mid
            else:
                hi = mid
        if lo == 0:
            raise RuntimeError(f"even the top 1 title does not fit in {max_bytes / 1e6:.1f} MB")
        best.replace(dest)  # lo only grows when a try fits, so best holds the sample for lo
        return lo
    finally:
        trial.unlink(missing_ok=True)
        best.unlink(missing_ok=True)


# --------------------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-download", action="store_true", help="use files already in downloads/")
    ap.add_argument("--force", action="store_true", help="rebuild even if the sources are unchanged")
    ap.add_argument(
        "--keep-orphans",
        action="store_true",
        help="keep rows whose foreign keys reference missing titles/names (by default they are deleted)",
    )
    ap.add_argument("--db", type=Path, default=DB_PATH, help=f"database path (default: {DB_PATH.name})")
    ap.add_argument(
        "--smaller-max-mb",
        type=float,
        default=SMALLER_MAX_MB,
        metavar="MB",
        help=f"size limit of the smaller database (default: {SMALLER_MAX_MB})",
    )
    ap.add_argument("--no-smaller", action="store_true", help="don't create the smaller database")
    args = ap.parse_args()
    smaller = args.db.with_name(f"{args.db.stem}-smaller{args.db.suffix}")

    DOWNLOAD_DIR.mkdir(exist_ok=True)
    if not args.no_download:
        log("Downloading")
        for name in DATASETS:
            download(name)

    missing = [n for n in DATASETS if not (DOWNLOAD_DIR / n).exists()]
    if missing:
        log(f"Missing source files: {', '.join(missing)}")
        return 1

    current = {n: file_mtime_http(DOWNLOAD_DIR / n) for n in DATASETS}
    drop = not args.keep_orphans
    if not args.force and built_from(args.db) == (current, drop):
        log(f"{args.db.name} is already up to date (use --force to rebuild)")
    else:
        tmp = args.db.with_name(args.db.name + ".building")
        log(f"Building {tmp.name}")
        t0 = time.monotonic()
        try:
            build(tmp, drop)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(args.db)
        log(f"Built {args.db.name} ({(time.monotonic() - t0) / 60:.1f} min)")
        t0 = time.monotonic()
        log("Vacuuming")
        vacuum(args.db)
        log(f"Done: {args.db} ({args.db.stat().st_size / 1e9:.1f} GB, vacuum {(time.monotonic() - t0) / 60:.1f} min)")

    if not args.no_smaller:  # takes seconds, so always regenerate
        log(f"Creating {smaller.name} (up to {args.smaller_max_mb:g} MB)")
        n = fit_smaller(args.db, smaller, int(args.smaller_max_mb * 1_000_000))
        log(f"Done: {smaller} (top {n:,} titles, {smaller.stat().st_size / 1e6:.2f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
