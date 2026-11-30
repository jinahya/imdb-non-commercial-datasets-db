#!/usr/bin/env python3
"""Download the IMDb non-commercial datasets and (re)build a SQLite database.

    python3 build.py                  # download changed files, rebuild if anything changed
    python3 build.py --force          # rebuild even if nothing changed
    python3 build.py --no-download    # build from files already in downloads/
    python3 build.py --keep-orphans   # keep rows whose foreign keys have no target

The database is built into a temporary file and atomically renamed over
imdb-non-commercial-datasets.sqlite3 only after every table loads and validates, so a failed run leaves
the existing database untouched.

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
# keys only on connections that run PRAGMA foreign_keys = ON.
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
        f',\n  FOREIGN KEY ("{c}") REFERENCES "{pt}" ("{pc}")' for t, c, pt, pc in FOREIGN_KEYS if t == table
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
        # No VACUUM: the database is built from scratch with no deletes, so it has
        # no free pages to reclaim, and VACUUM would need a full temp copy (~25 GB).
        con.execute("ANALYZE")
        con.execute("PRAGMA journal_mode = DELETE")
    finally:
        con.close()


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
    args = ap.parse_args()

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
        return 0

    tmp = args.db.with_name(args.db.name + ".building")
    log(f"Building {tmp.name}")
    t0 = time.monotonic()
    try:
        build(tmp, drop)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(args.db)
    log(f"Done: {args.db} ({args.db.stat().st_size / 1e9:.1f} GB, {(time.monotonic() - t0) / 60:.1f} min)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
