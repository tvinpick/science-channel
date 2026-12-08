CREATE TABLE IF NOT EXISTS callbacks (
  id INTEGER PRIMARY KEY,
  payload TEXT,
  created INTEGER NOT NULL,
  done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0,1))
);
CREATE INDEX IF NOT EXISTS callbacks_pending ON callbacks(done,id);
