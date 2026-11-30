CREATE TABLE _meta (file TEXT PRIMARY KEY, last_modified TEXT NOT NULL, table_name TEXT NOT NULL, row_count INTEGER NOT NULL, loaded_at TEXT NOT NULL) STRICT;
CREATE TABLE _build (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
CREATE TABLE "title_basics" (
  "tconst" TEXT NOT NULL,
  "titleType" TEXT,
  "primaryTitle" TEXT,
  "originalTitle" TEXT,
  "isAdult" INTEGER,
  "startYear" INTEGER,
  "endYear" INTEGER,
  "runtimeMinutes" INTEGER,
  "genres" TEXT,
  PRIMARY KEY ("tconst")
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_genre" (
  "tconst" TEXT NOT NULL,
  "genre" TEXT NOT NULL,
  "ordinal" INTEGER NOT NULL,
  PRIMARY KEY ("tconst", "genre"),
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_akas" (
  "titleId" TEXT NOT NULL,
  "ordering" INTEGER NOT NULL,
  "title" TEXT,
  "region" TEXT,
  "language" TEXT,
  "types" TEXT,
  "attributes" TEXT,
  "isOriginalTitle" INTEGER,
  PRIMARY KEY ("titleId", "ordering"),
  FOREIGN KEY ("titleId") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_crew" (
  "tconst" TEXT NOT NULL,
  "directors" TEXT,
  "writers" TEXT,
  PRIMARY KEY ("tconst"),
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_director" (
  "tconst" TEXT NOT NULL,
  "nconst" TEXT NOT NULL,
  "ordinal" INTEGER NOT NULL,
  PRIMARY KEY ("tconst", "nconst"),
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE,
  FOREIGN KEY ("nconst") REFERENCES "name_basics" ("nconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_writer" (
  "tconst" TEXT NOT NULL,
  "nconst" TEXT NOT NULL,
  "ordinal" INTEGER NOT NULL,
  PRIMARY KEY ("tconst", "nconst"),
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE,
  FOREIGN KEY ("nconst") REFERENCES "name_basics" ("nconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_episode" (
  "tconst" TEXT NOT NULL,
  "parentTconst" TEXT,
  "seasonNumber" INTEGER,
  "episodeNumber" INTEGER,
  PRIMARY KEY ("tconst"),
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE,
  FOREIGN KEY ("parentTconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_principals" (
  "tconst" TEXT NOT NULL,
  "ordering" INTEGER NOT NULL,
  "nconst" TEXT,
  "category" TEXT,
  "job" TEXT,
  "characters" TEXT,
  PRIMARY KEY ("tconst", "ordering"),
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE,
  FOREIGN KEY ("nconst") REFERENCES "name_basics" ("nconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "title_ratings" (
  "tconst" TEXT NOT NULL,
  "averageRating" REAL,
  "numVotes" INTEGER,
  PRIMARY KEY ("tconst"),
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "name_basics" (
  "nconst" TEXT NOT NULL,
  "primaryName" TEXT,
  "birthYear" INTEGER,
  "deathYear" INTEGER,
  "primaryProfession" TEXT,
  "knownForTitles" TEXT,
  PRIMARY KEY ("nconst")
) STRICT, WITHOUT ROWID;
CREATE TABLE "name_profession" (
  "nconst" TEXT NOT NULL,
  "profession" TEXT NOT NULL,
  "ordinal" INTEGER NOT NULL,
  PRIMARY KEY ("nconst", "profession"),
  FOREIGN KEY ("nconst") REFERENCES "name_basics" ("nconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE "name_known_for" (
  "nconst" TEXT NOT NULL,
  "tconst" TEXT NOT NULL,
  "ordinal" INTEGER NOT NULL,
  PRIMARY KEY ("nconst", "tconst"),
  FOREIGN KEY ("nconst") REFERENCES "name_basics" ("nconst") ON DELETE CASCADE,
  FOREIGN KEY ("tconst") REFERENCES "title_basics" ("tconst") ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE TABLE _orphans (table_name TEXT NOT NULL, column_name TEXT NOT NULL, parent_table TEXT NOT NULL, dropped INTEGER NOT NULL, PRIMARY KEY (table_name, column_name)) STRICT;
CREATE TABLE sqlite_stat1(tbl,idx,stat);
CREATE TABLE sqlite_stat4(tbl,idx,neq,nlt,ndlt,sample);
CREATE INDEX "ix_title_basics_titleType" ON "title_basics" ("titleType");
CREATE INDEX "ix_title_basics_startYear" ON "title_basics" ("startYear");
CREATE INDEX "ix_title_basics_primaryTitle" ON "title_basics" ("primaryTitle");
CREATE INDEX "ix_title_akas_title" ON "title_akas" ("title");
CREATE INDEX "ix_title_akas_region" ON "title_akas" ("region");
CREATE INDEX "ix_title_episode_parentTconst_seasonNumber_episodeNumber" ON "title_episode" ("parentTconst", "seasonNumber", "episodeNumber");
CREATE INDEX "ix_title_principals_nconst" ON "title_principals" ("nconst");
CREATE INDEX "ix_title_ratings_numVotes" ON "title_ratings" ("numVotes");
CREATE INDEX "ix_name_basics_primaryName" ON "name_basics" ("primaryName");
CREATE INDEX "ix_title_genre_genre" ON "title_genre" ("genre");
CREATE INDEX "ix_title_director_nconst" ON "title_director" ("nconst");
CREATE INDEX "ix_title_writer_nconst" ON "title_writer" ("nconst");
CREATE INDEX "ix_name_profession_profession" ON "name_profession" ("profession");
CREATE INDEX "ix_name_known_for_tconst" ON "name_known_for" ("tconst");
