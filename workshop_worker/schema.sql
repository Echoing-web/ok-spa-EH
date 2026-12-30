CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL COLLATE NOCASE UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
    disabled INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL,
    github_id INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_github ON users(github_id) WHERE github_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS pairings (
    challenge TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pairings_expires ON pairings(expires);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created INTEGER NOT NULL,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires);

CREATE TABLE IF NOT EXISTS works (
    number INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL COLLATE NOCASE UNIQUE,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,
    schema INTEGER NOT NULL,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_works_owner ON works(owner_id);

CREATE TABLE IF NOT EXISTS versions (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    work_number INTEGER NOT NULL REFERENCES works(number) ON DELETE CASCADE,
    version TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL,
    minimum TEXT NOT NULL,
    tags TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','published','withdrawn','rejected')),
    reason TEXT NOT NULL DEFAULT '',
    bytes INTEGER NOT NULL,
    hash TEXT NOT NULL,
    author TEXT NOT NULL,
    downloads INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    UNIQUE(work_number, version)
);
CREATE INDEX IF NOT EXISTS idx_versions_work ON versions(work_number);
CREATE INDEX IF NOT EXISTS idx_versions_status ON versions(status);

CREATE TABLE IF NOT EXISTS covers (
    revision INTEGER PRIMARY KEY REFERENCES versions(revision) ON DELETE CASCADE,
    content_type TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS votes (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    work_number INTEGER NOT NULL REFERENCES works(number) ON DELETE CASCADE,
    key TEXT NOT NULL CHECK(key IN ('like','save','follow','star')),
    value INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    PRIMARY KEY (user_id, work_number, key)
);
CREATE INDEX IF NOT EXISTS idx_votes_work ON votes(work_number);

CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_number INTEGER NOT NULL REFERENCES works(number) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_comments_work ON comments(work_number, deleted);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter_id INTEGER NOT NULL REFERENCES users(id),
    target_type TEXT NOT NULL CHECK(target_type IN ('work','comment')),
    target_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    handled_by INTEGER REFERENCES users(id),
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status, created);
