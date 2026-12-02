-- One row per UTC day and status filter: how many searches ran and how many
-- returned nothing. Counts only. A query is written by an agent in the middle of a
-- conversation, so it can carry private names or pasted values, and only reviewed
-- recipes may be stored here. The local transcript already keeps the words.
CREATE TABLE IF NOT EXISTS search_days (
  day            TEXT NOT NULL,
  status         TEXT NOT NULL
                 CHECK(status IN ('Candidate', 'Approved', 'Contradicted', 'Superseded', 'Stale')),
  searches       INTEGER NOT NULL DEFAULT 0,
  empty_searches INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(day, status)
);
