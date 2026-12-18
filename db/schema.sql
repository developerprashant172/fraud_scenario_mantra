-- ============================================================================
-- mantra_compensation — Production PostgreSQL Schema
-- Compatible with PostgreSQL 13+ (gen_random_uuid() is built-in)
-- Idempotent: safe to run multiple times
--
-- Optional pgvector note:
--   By default, rule embeddings are stored as JSONB float arrays (384 dims)
--   so this schema works on any PostgreSQL instance without extra extensions.
--   If you later migrate to in-DB vector search with pgvector:
--     CREATE EXTENSION IF NOT EXISTS vector;
--     ALTER TABLE compensation_rules ADD COLUMN embedding_vec vector(384);
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- Shared trigger function to maintain updated_at timestamps
-- ----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ----------------------------------------------------------------------------
-- 1. compensation_rules
--    Replaces Bank_Compensation_Policy_Guide.xlsx, compensation_rules_cache.json,
--    and compensation_scenarios_readiness.csv (including Bank Variations).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS compensation_rules (
    id                      BIGSERIAL PRIMARY KEY,
    rule_code               VARCHAR(100) NOT NULL UNIQUE,
    category                VARCHAR(150),
    compensation_type       VARCHAR(255) NOT NULL,
    eligibility_criteria    TEXT NOT NULL,
    calculation_method      TEXT NOT NULL,
    formula_type            VARCHAR(150),
    tat_text                VARCHAR(150),
    example                 TEXT,
    bank_variations         TEXT,
    exceptions              TEXT,
    embed_keywords          TEXT,
    readiness_status        VARCHAR(100),
    embedding               JSONB,                      -- 384-dim float array (BAAI/bge-small-en-v1.5)
    embedding_model         VARCHAR(150) DEFAULT 'BAAI/bge-small-en-v1.5',
    version                 INTEGER NOT NULL DEFAULT 1,
    is_active               BOOLEAN NOT NULL DEFAULT TRUE,
    effective_from          DATE NOT NULL DEFAULT CURRENT_DATE,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_comp_rules_active
    ON compensation_rules (is_active)
    WHERE is_active = TRUE;

CREATE INDEX IF NOT EXISTS idx_comp_rules_category
    ON compensation_rules (category);

DROP TRIGGER IF EXISTS trg_comp_rules_updated_at ON compensation_rules;
CREATE TRIGGER trg_comp_rules_updated_at
    BEFORE UPDATE ON compensation_rules
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ----------------------------------------------------------------------------
-- 2. banks
--    Replaces bank_policy.csv and adds optional bank-specific rate/cap defaults.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS banks (
    id                              BIGSERIAL PRIMARY KEY,
    canonical_name                  VARCHAR(150) NOT NULL UNIQUE,
    compensation_policy_url         TEXT,
    compensation_policy_updated     VARCHAR(50),
    customer_support_policy_url     TEXT,
    customer_support_policy_updated VARCHAR(50),
    grievance_policy_url            TEXT,
    grievance_policy_updated        VARCHAR(50),
    customer_support_email          VARCHAR(255),
    grievance_email                 VARCHAR(255),
    nodal_officer_email             VARCHAR(255),
    default_sb_rate                 NUMERIC(6, 4),      -- e.g. 0.0300 for 3.00% p.a.
    default_fd_rate                 NUMERIC(6, 4),      -- e.g. 0.0550 for 5.50% p.a.
    locker_cap_amount               NUMERIC(12, 2),     -- bank policy cap if applicable
    is_active                       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_banks_active_name
    ON banks (LOWER(canonical_name))
    WHERE is_active = TRUE;

DROP TRIGGER IF EXISTS trg_banks_updated_at ON banks;
CREATE TRIGGER trg_banks_updated_at
    BEFORE UPDATE ON banks
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ----------------------------------------------------------------------------
-- 3. bank_aliases
--    Replaces hardcoded BANK_ALIASES dict in app/utils.py.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank_aliases (
    id          BIGSERIAL PRIMARY KEY,
    alias       VARCHAR(150) NOT NULL UNIQUE,           -- stored lowercase & trimmed
    bank_id     BIGINT NOT NULL REFERENCES banks(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_bank_alias_lower CHECK (alias = LOWER(BTRIM(alias)) AND alias <> '')
);

CREATE INDEX IF NOT EXISTS idx_bank_aliases_bank_id
    ON bank_aliases (bank_id);

-- ----------------------------------------------------------------------------
-- 4. financial_rates
--    Stores dynamic regulatory/policy constants (RBI Repo Rate, caps, etc.)
--    identified in compensation_missing_data_requirements.csv.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS financial_rates (
    id              BIGSERIAL PRIMARY KEY,
    rate_key        VARCHAR(100) NOT NULL,
    value           NUMERIC(14, 4) NOT NULL,
    unit            VARCHAR(40) NOT NULL DEFAULT 'rate', -- e.g. 'ratio_pa', 'inr'
    description     TEXT,
    source_ref      TEXT,
    effective_from  DATE NOT NULL DEFAULT CURRENT_DATE,
    effective_to    DATE,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_financial_rates_key_effective UNIQUE (rate_key, effective_from),
    CONSTRAINT chk_financial_rates_dates CHECK (effective_to IS NULL OR effective_to >= effective_from)
);

CREATE INDEX IF NOT EXISTS idx_financial_rates_active_key
    ON financial_rates (rate_key, effective_from DESC)
    WHERE is_active = TRUE;

DROP TRIGGER IF EXISTS trg_financial_rates_updated_at ON financial_rates;
CREATE TRIGGER trg_financial_rates_updated_at
    BEFORE UPDATE ON financial_rates
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ----------------------------------------------------------------------------
-- 5. compensation_requests
--    Full audit log for every /mantra_compensation call.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS compensation_requests (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id              VARCHAR(64) NOT NULL UNIQUE,
    user_id                 VARCHAR(128),
    session_id              VARCHAR(128),
    user_message            TEXT NOT NULL,
    matched_rule_id         BIGINT REFERENCES compensation_rules(id) ON DELETE SET NULL,
    matched_rule_code       VARCHAR(100),
    matched_similarity      REAL,
    extracted_amount        VARCHAR(100),
    extracted_date          VARCHAR(100),
    bank_id                 BIGINT REFERENCES banks(id) ON DELETE SET NULL,
    raw_bank_name           VARCHAR(150),
    compensation_eligible   BOOLEAN NOT NULL DEFAULT FALSE,
    compensation_amount     TEXT,
    other_info              TEXT,
    links_json              JSONB,
    llm_provider            VARCHAR(50),
    llm_model               VARCHAR(100),
    raw_llm_output          TEXT,
    embed_ms                REAL,
    search_ms               REAL,
    llm_ms                  REAL,
    total_ms                REAL,
    http_status             SMALLINT NOT NULL DEFAULT 200,
    error_message           TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_comp_requests_created_at
    ON compensation_requests (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_comp_requests_user_id
    ON compensation_requests (user_id)
    WHERE user_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_comp_requests_session_id
    ON compensation_requests (session_id)
    WHERE session_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_comp_requests_bank_id
    ON compensation_requests (bank_id)
    WHERE bank_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_comp_requests_matched_rule_id
    ON compensation_requests (matched_rule_id)
    WHERE matched_rule_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_comp_requests_status
    ON compensation_requests (http_status);

-- ----------------------------------------------------------------------------
-- 6. compensation_top_matches
--    Stores candidate rules retrieved for each request (for evaluation/tuning).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS compensation_top_matches (
    id          BIGSERIAL PRIMARY KEY,
    request_id  UUID NOT NULL REFERENCES compensation_requests(id) ON DELETE CASCADE,
    rule_id     BIGINT REFERENCES compensation_rules(id) ON DELETE SET NULL,
    rank        SMALLINT NOT NULL,
    similarity  REAL NOT NULL,
    CONSTRAINT uq_comp_top_matches_req_rank UNIQUE (request_id, rank)
);

CREATE INDEX IF NOT EXISTS idx_comp_top_matches_rule_id
    ON compensation_top_matches (rule_id);

-- ----------------------------------------------------------------------------
-- 7. compensation_feedback
--    Captures QA/user feedback on eligibility and rule matching accuracy.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS compensation_feedback (
    id                  BIGSERIAL PRIMARY KEY,
    request_id          UUID NOT NULL REFERENCES compensation_requests(id) ON DELETE CASCADE,
    is_helpful          BOOLEAN,
    corrected_rule_id   BIGINT REFERENCES compensation_rules(id) ON DELETE SET NULL,
    corrected_eligible  BOOLEAN,
    notes               TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_comp_feedback_request_id
    ON compensation_feedback (request_id);

COMMIT;
