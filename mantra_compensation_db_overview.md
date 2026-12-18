# `mantra_compensation` — PostgreSQL Data & Production Readiness Overview

## 1. How Data Flows with PostgreSQL

1. **Startup & Hydration (`main.py` -> `app/db.py` + `app/compensation_repo.py`)**
   - On FastAPI startup, `init_db()` creates an async SQLAlchemy 2.0 (`asyncpg`) connection pool using `DATABASE_URL`.
   - `hydrate_compensation_caches_from_db()` loads active rules (with 384-dim embeddings), banks, bank aliases, and active financial rates from PostgreSQL into memory for sub-millisecond search and lookup.
   - `POST /admin/compensation/reload` hot-reloads these caches from PostgreSQL without restarting the server.

2. **Per-Request Execution (`POST /mantra_compensation`)**
   - Embeds `user_message` locally via FastEmbed (`BAAI/bge-small-en-v1.5`).
   - Searches top-5 rules in-memory from the Postgres-hydrated `comp_vector_store`.
   - Formats the candidate rules (including `tat_text` and `bank_variations`) plus active `financial_rates` and `Asia/Kolkata` (IST) date into a single-pass Groq LLM call.
   - Resolves `bank_name` -> `(bank_id, links)` using the Postgres-hydrated `bank_policy_cache`.
   - Persists the request, extracted fields, result, timings, and top-5 candidate matches to PostgreSQL (non-fatal if an audit write fails).

---

## 2. What Data Is Saved in PostgreSQL (`db/schema.sql`)

| Table | Purpose | Key Data Stored |
| --- | --- | --- |
| `compensation_rules` | Master RBI compensation rules | `rule_code`, `category`, `compensation_type`, `eligibility_criteria`, `calculation_method`, `formula_type`, `tat_text`, `example`, `bank_variations`, `exceptions`, `embed_keywords`, `readiness_status`, `embedding` (384-dim JSONB), `version`, `is_active` |
| `banks` | Bank directory & policy links | `canonical_name`, `compensation_policy_url`, `customer_support_policy_url`, `grievance_policy_url`, support/grievance/nodal emails, optional `default_sb_rate`, `default_fd_rate`, `locker_cap_amount` |
| `bank_aliases` | Bank name normalization | `alias` (lowercased/trimmed) -> `bank_id` |
| `financial_rates` | Dynamic regulatory/policy constants | `rate_key` (e.g., `rbi_repo_rate`, `default_sb_rate`, `default_fd_rate`, card liability caps), `value`, `unit`, `effective_from`, `effective_to`, `is_active` |
| `compensation_requests` | Full request/response audit log | `id` (UUID), `request_id`, `user_id`, `session_id`, `user_message`, `matched_rule_id`, `matched_rule_code`, `matched_similarity`, `extracted_amount`, `extracted_date`, `bank_id`, `raw_bank_name`, `compensation_eligible`, `compensation_amount`, `other_info`, `links_json`, `llm_provider`, `llm_model`, `raw_llm_output`, `embed_ms`, `search_ms`, `llm_ms`, `total_ms`, `http_status`, `error_message`, `created_at` |
| `compensation_top_matches` | Candidate rules per request | `request_id` -> `rule_id`, `rank` (1–5), `similarity` |
| `compensation_feedback` | QA / user feedback loop | `request_id`, `is_helpful`, `corrected_rule_id`, `corrected_eligible`, `notes`, `created_at` |

---

## 3. Production Readiness Status

**Yes — `/mantra_compensation` is production-ready for PostgreSQL-backed deployment**, with:
- Async connection pooling (`asyncpg`, `pool_pre_ping=True`, `pool_recycle`, SSL support).
- Idempotent schema (`db/schema.sql`) and seed script (`seed_compensation_db.py`).
- Health & readiness probes (`GET /health`, `GET /ready`).
- Zero-downtime cache reload (`POST /admin/compensation/reload`, optionally protected by `ADMIN_API_KEY`).
- Non-fatal audit logging and feedback capture (`POST /mantra_compensation/feedback`).
- IST (`Asia/Kolkata`) date handling.
