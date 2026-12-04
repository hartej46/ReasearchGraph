-- ResearchGraph PostgreSQL Schema
-- Mirrors Backend/core/db.py (init_db)

-- 1. USERS: Researcher accounts
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 2. SESSIONS: Active JWT / opaque authentication sessions
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TIMESTAMP DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 3. WORKSPACES: Multiple independent workspaces with save & resume
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 4. NODES: Papers, datasets, code, experiments, results, notes, and topic groups
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    type TEXT NOT NULL CHECK (
        type IN ('paper', 'question', 'dataset', 'code', 'experiment', 'result', 'error_fix', 'note', 'group')
    ),
    title TEXT NOT NULL,
    url TEXT DEFAULT '',
    content TEXT DEFAULT '',              -- Summary, note text, or code snippet
    metadata_json TEXT DEFAULT '{}',      -- Flexible JSON (metrics, hyperparameters, preview)
    tags_json TEXT DEFAULT '[]',          -- JSON array of tags, e.g. ["smote", "baseline"]
    group_id TEXT DEFAULT NULL REFERENCES nodes(id) ON DELETE SET NULL,
    pos_x DOUBLE PRECISION DEFAULT 0.0,   -- Canvas X coordinate
    pos_y DOUBLE PRECISION DEFAULT 0.0,   -- Canvas Y coordinate
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 5. EDGES: Semantic relationships between nodes (supports AI suggestions & user overrides)
CREATE TABLE IF NOT EXISTS edges (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    label TEXT DEFAULT '',                -- e.g., "reproduces", "answers", "failed_with", "fixed_by"
    is_ai_suggested BOOLEAN DEFAULT FALSE,
    status TEXT DEFAULT 'accepted' CHECK (status IN ('pending', 'accepted', 'rejected')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 6. AGENTS: The evolving AI agent team and their ratings
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,                   -- e.g., 'reader', 'clusterer', 'coder', 'debugger', 'planner'
    status TEXT DEFAULT 'idle' CHECK (status IN ('idle', 'working', 'paused', 'waiting_approval')),
    rating_score DOUBLE PRECISION DEFAULT 1.0,
    tasks_completed INTEGER DEFAULT 0,
    is_active BOOLEAN DEFAULT TRUE,       -- TRUE = active, FALSE = retired specialist
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 7. AGENT LOGS: Conversational activity, human-in-the-loop approvals, and timeline replay
CREATE TABLE IF NOT EXISTS agent_logs (
    id SERIAL PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    node_id TEXT DEFAULT NULL REFERENCES nodes(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    reasoning TEXT DEFAULT '',
    payload_json TEXT DEFAULT '{}',
    approval_status TEXT DEFAULT 'auto' CHECK (
        approval_status IN ('auto', 'pending', 'approved', 'rejected', 'redirected')
    ),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 8. RESEARCH MEMORY: Tracks experiment successes, failures, and fixes
CREATE TABLE IF NOT EXISTS research_memory (
    id SERIAL PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    experiment_node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    agent_id TEXT DEFAULT NULL REFERENCES agents(id) ON DELETE SET NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('success', 'failure', 'fix')),
    error_signature TEXT DEFAULT '',      -- e.g., "ModuleNotFoundError: imblearn"
    resolution TEXT DEFAULT '',           -- What fixed it or what was learned
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 9. WORKSPACE SHARES: Shareable frozen snapshots and live invite links
CREATE TABLE IF NOT EXISTS workspace_shares (
    share_token TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    role TEXT DEFAULT 'viewer',
    snapshot_json TEXT DEFAULT NULL,
    shared_by_name TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 10. WORKSPACE COLLABORATORS: Per-workspace collaborator access control
CREATE TABLE IF NOT EXISTS workspace_collaborators (
    id SERIAL PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_email TEXT NOT NULL,
    role TEXT DEFAULT 'editor' CHECK (role IN ('viewer', 'editor')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (workspace_id, user_email)
);

-- SEED DATA: Default Agent Team
INSERT INTO agents (id, name, role) VALUES
    ('agent_reader', 'Reader Agent', 'reader'),
    ('agent_clusterer', 'Clusterer Agent', 'clusterer'),
    ('agent_coder', 'Experiment Agent', 'coder'),
    ('agent_debugger', 'Debugger Agent', 'debugger'),
    ('agent_verifier', 'Logical Verifier Bot', 'verifier'),
    ('agent_planner', 'Harness Agent', 'planner')
ON CONFLICT (id) DO NOTHING;
