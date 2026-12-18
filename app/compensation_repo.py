import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.db import get_session, is_db_ready

logger = logging.getLogger(__name__)


class BankPolicyCache:
    """
    In-memory bank link & alias lookup table hydrated from PostgreSQL.
    Keeps per-request lookup sub-millisecond while allowing hot reloads from DB.
    """

    def __init__(self) -> None:
        self.banks: List[Dict[str, Any]] = []
        self.by_clean_name: Dict[str, Dict[str, Any]] = {}
        self.aliases: Dict[str, Dict[str, Any]] = {}
        self.source: str = "unloaded"

    def is_ready(self) -> bool:
        return len(self.banks) > 0

    def count(self) -> int:
        return len(self.banks)

    def load_rows(
        self,
        bank_rows: List[Dict[str, Any]],
        alias_rows: List[Dict[str, Any]],
        source: str = "Postgres",
    ) -> None:
        new_banks: List[Dict[str, Any]] = []
        new_by_name: Dict[str, Dict[str, Any]] = {}
        by_id: Dict[int, Dict[str, Any]] = {}

        for row in bank_rows:
            name = (row.get("canonical_name") or "").strip()
            if not name:
                continue
            entry = {
                "id": row.get("id"),
                "canonical_name": name,
                "name_clean": name.lower().strip(),
                "compensation_policy_url": row.get("compensation_policy_url"),
                "grievance_policy_url": row.get("grievance_policy_url"),
                "customer_support_policy_url": row.get("customer_support_policy_url"),
                "customer_support_email": row.get("customer_support_email"),
                "grievance_email": row.get("grievance_email"),
                "nodal_officer_email": row.get("nodal_officer_email"),
            }
            new_banks.append(entry)
            new_by_name[entry["name_clean"]] = entry
            if entry["id"] is not None:
                by_id[int(entry["id"])] = entry

        new_aliases: Dict[str, Dict[str, Any]] = {}
        for row in alias_rows:
            alias = (row.get("alias") or "").lower().strip()
            bank_id = row.get("bank_id")
            if alias and bank_id is not None and int(bank_id) in by_id:
                new_aliases[alias] = by_id[int(bank_id)]

        # Atomic swap of references
        self.banks = new_banks
        self.by_clean_name = new_by_name
        self.aliases = new_aliases
        self.source = source
        logger.info(
            f"Loaded {len(self.banks)} banks and {len(self.aliases)} aliases ({source})."
        )

    def lookup(self, bank_name: Optional[str]) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
        """
        Matches a user/LLM-extracted bank name to (bank_id, links_dict).
        Order: exact canonical -> alias -> substring in canonical -> reverse token/substring match.
        """
        if not self.banks or not bank_name:
            return None, None

        name_clean = bank_name.lower().strip()
        if not name_clean:
            return None, None

        match = self.by_clean_name.get(name_clean) or self.aliases.get(name_clean)

        # Fallback: alias lookup resolved to canonical target string (for safety)
        target = match["name_clean"] if match else name_clean

        if match is None:
            for entry in self.banks:
                if target in entry["name_clean"]:
                    match = entry
                    break

        if match is None:
            tokens = set(re.findall(r"[a-z0-9&]+", target))
            for entry in self.banks:
                cname = entry["name_clean"]
                if cname in tokens or (len(cname) >= 3 and cname in target):
                    match = entry
                    break

        if match is None:
            return None, None

        links = {
            "compensation_policy": match.get("compensation_policy_url"),
            "grievance_policy": match.get("grievance_policy_url"),
        }
        return match.get("id"), links


class FinancialRatesCache:
    """In-memory cache of active regulatory/policy financial constants from PostgreSQL."""

    def __init__(self) -> None:
        self.rates: List[Dict[str, Any]] = []
        self.source: str = "unloaded"

    def load_rows(self, rows: List[Dict[str, Any]], source: str = "Postgres") -> None:
        self.rates = list(rows)
        self.source = source
        logger.info(f"Loaded {len(self.rates)} financial rates ({source}).")

    def format_for_prompt(self) -> str:
        if not self.rates:
            return ""
        lines = []
        for r in self.rates:
            desc = r.get("description") or r.get("rate_key")
            val = r.get("value")
            unit = r.get("unit") or ""
            if unit == "ratio_pa":
                try:
                    lines.append(f"- {r['rate_key']}: {float(val) * 100:.2f}% p.a. ({desc})")
                except Exception:
                    lines.append(f"- {r['rate_key']}: {val} ({desc})")
            elif unit == "inr":
                lines.append(f"- {r['rate_key']}: Rs {float(val):,.2f} ({desc})")
            else:
                lines.append(f"- {r['rate_key']}: {val} {unit} ({desc})".strip())
        return "\n".join(lines)


# Global singleton caches
bank_policy_cache = BankPolicyCache()
financial_rates_cache = FinancialRatesCache()


async def fetch_active_rules_from_db() -> List[Dict[str, Any]]:
    sql = text(
        """
        SELECT
            id,
            rule_code,
            category,
            compensation_type,
            eligibility_criteria,
            calculation_method,
            formula_type,
            tat_text,
            example,
            bank_variations,
            exceptions,
            readiness_status,
            embedding,
            version
        FROM compensation_rules
        WHERE is_active = TRUE
          AND embedding IS NOT NULL
        ORDER BY id ASC
        """
    )
    async with get_session() as session:
        res = await session.execute(sql)
        records: List[Dict[str, Any]] = []
        for row in res.mappings():
            emb = row["embedding"]
            if isinstance(emb, str):
                emb = json.loads(emb)
            if not emb:
                continue
            records.append(
                {
                    "id": str(row["id"]),
                    "rule_id": int(row["id"]),
                    "rule_code": row["rule_code"],
                    "vector": emb,
                    "metadata": {
                        "rule_code": row["rule_code"],
                        "category": row["category"] or "",
                        "compensation_type": row["compensation_type"],
                        "eligibility": row["eligibility_criteria"],
                        "calculation_method": row["calculation_method"],
                        "formula_type": row["formula_type"] or "",
                        "tat_text": row["tat_text"] or "",
                        "example": row["example"] or "",
                        "bank_variations": row["bank_variations"] or "",
                        "exceptions": row["exceptions"] or "",
                        "readiness_status": row["readiness_status"] or "",
                        "version": row["version"],
                    },
                }
            )
        return records


async def fetch_banks_and_aliases_from_db() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    banks_sql = text(
        """
        SELECT
            id,
            canonical_name,
            compensation_policy_url,
            customer_support_policy_url,
            grievance_policy_url,
            customer_support_email,
            grievance_email,
            nodal_officer_email
        FROM banks
        WHERE is_active = TRUE
        ORDER BY id ASC
        """
    )
    aliases_sql = text(
        """
        SELECT alias, bank_id
        FROM bank_aliases
        """
    )
    async with get_session() as session:
        banks_res = await session.execute(banks_sql)
        aliases_res = await session.execute(aliases_sql)
        bank_rows = [dict(r) for r in banks_res.mappings()]
        alias_rows = [dict(r) for r in aliases_res.mappings()]
    return bank_rows, alias_rows


async def fetch_financial_rates_from_db() -> List[Dict[str, Any]]:
    sql = text(
        """
        SELECT DISTINCT ON (rate_key)
            rate_key,
            value,
            unit,
            description,
            source_ref,
            effective_from
        FROM financial_rates
        WHERE is_active = TRUE
          AND effective_from <= CURRENT_DATE
          AND (effective_to IS NULL OR effective_to >= CURRENT_DATE)
        ORDER BY rate_key, effective_from DESC
        """
    )
    async with get_session() as session:
        res = await session.execute(sql)
        return [dict(r) for r in res.mappings()]


async def hydrate_compensation_caches_from_db(vector_store) -> Dict[str, Any]:
    """
    Loads active compensation rules (with embeddings), banks + aliases,
    and financial rates from PostgreSQL into in-memory caches.
    """
    if not is_db_ready():
        raise RuntimeError("PostgreSQL is not ready.")

    rules = await fetch_active_rules_from_db()
    bank_rows, alias_rows = await fetch_banks_and_aliases_from_db()
    rate_rows = await fetch_financial_rates_from_db()

    if rules:
        vector_store.load_from_records(rules, source="Postgres-Hydrated-Memory")
    else:
        logger.warning("No active compensation rules with embeddings found in PostgreSQL.")

    if bank_rows:
        bank_policy_cache.load_rows(bank_rows, alias_rows, source="Postgres")
    else:
        logger.warning("No active banks found in PostgreSQL.")

    financial_rates_cache.load_rows(rate_rows, source="Postgres")

    return {
        "rules_loaded": len(rules),
        "banks_loaded": len(bank_rows),
        "aliases_loaded": len(alias_rows),
        "rates_loaded": len(rate_rows),
    }


async def log_compensation_request(
    *,
    request_id: str,
    user_message: str,
    compensation_eligible: bool,
    compensation_amount: str,
    other_info: str,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    matched_rule_id: Optional[int] = None,
    matched_rule_code: Optional[str] = None,
    matched_similarity: Optional[float] = None,
    extracted_amount: Optional[str] = None,
    extracted_date: Optional[str] = None,
    bank_id: Optional[int] = None,
    raw_bank_name: Optional[str] = None,
    links: Optional[Dict[str, Any]] = None,
    llm_provider: Optional[str] = None,
    llm_model: Optional[str] = None,
    raw_llm_output: Optional[str] = None,
    embed_ms: Optional[float] = None,
    search_ms: Optional[float] = None,
    llm_ms: Optional[float] = None,
    total_ms: Optional[float] = None,
    http_status: int = 200,
    error_message: Optional[str] = None,
    top_matches: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    """
    Persists an audit record to compensation_requests and candidate matches to
    compensation_top_matches. Non-fatal on error so DB audit hiccups do not break API calls.
    """
    if not is_db_ready():
        return None

    insert_req = text(
        """
        INSERT INTO compensation_requests (
            request_id, user_id, session_id, user_message,
            matched_rule_id, matched_rule_code, matched_similarity,
            extracted_amount, extracted_date, bank_id, raw_bank_name,
            compensation_eligible, compensation_amount, other_info, links_json,
            llm_provider, llm_model, raw_llm_output,
            embed_ms, search_ms, llm_ms, total_ms,
            http_status, error_message
        ) VALUES (
            :request_id, :user_id, :session_id, :user_message,
            :matched_rule_id, :matched_rule_code, :matched_similarity,
            :extracted_amount, :extracted_date, :bank_id, :raw_bank_name,
            :compensation_eligible, :compensation_amount, :other_info, CAST(:links_json AS JSONB),
            :llm_provider, :llm_model, :raw_llm_output,
            :embed_ms, :search_ms, :llm_ms, :total_ms,
            :http_status, :error_message
        )
        RETURNING id
        """
    )

    insert_match = text(
        """
        INSERT INTO compensation_top_matches (request_id, rule_id, rank, similarity)
        VALUES (:req_uuid, :rule_id, :rank, :similarity)
        ON CONFLICT (request_id, rank) DO NOTHING
        """
    )

    try:
        async with get_session() as session:
            async with session.begin():
                res = await session.execute(
                    insert_req,
                    {
                        "request_id": request_id,
                        "user_id": user_id,
                        "session_id": session_id,
                        "user_message": user_message,
                        "matched_rule_id": matched_rule_id,
                        "matched_rule_code": matched_rule_code,
                        "matched_similarity": matched_similarity,
                        "extracted_amount": extracted_amount,
                        "extracted_date": extracted_date,
                        "bank_id": bank_id,
                        "raw_bank_name": raw_bank_name,
                        "compensation_eligible": compensation_eligible,
                        "compensation_amount": compensation_amount,
                        "other_info": other_info,
                        "links_json": json.dumps(links) if links is not None else None,
                        "llm_provider": llm_provider,
                        "llm_model": llm_model,
                        "raw_llm_output": raw_llm_output,
                        "embed_ms": embed_ms,
                        "search_ms": search_ms,
                        "llm_ms": llm_ms,
                        "total_ms": total_ms,
                        "http_status": http_status,
                        "error_message": error_message,
                    },
                )
                req_uuid = res.scalar_one()

                if top_matches:
                    for rank, m in enumerate(top_matches, start=1):
                        rule_id = m.get("rule_id")
                        if rule_id is None:
                            continue
                        await session.execute(
                            insert_match,
                            {
                                "req_uuid": req_uuid,
                                "rule_id": int(rule_id),
                                "rank": rank,
                                "similarity": float(m.get("similarity", 0.0)),
                            },
                        )
        return str(req_uuid)
    except Exception as e:
        logger.error(f"Failed to log compensation request {request_id}: {e}")
        return None


async def save_compensation_feedback(
    *,
    request_id: str,
    is_helpful: Optional[bool] = None,
    corrected_rule_code: Optional[str] = None,
    corrected_eligible: Optional[bool] = None,
    notes: Optional[str] = None,
) -> bool:
    if not is_db_ready():
        raise RuntimeError("PostgreSQL is not configured or ready.")

    async with get_session() as session:
        async with session.begin():
            req_res = await session.execute(
                text("SELECT id FROM compensation_requests WHERE request_id = :rid"),
                {"rid": request_id},
            )
            req_uuid = req_res.scalar_one_or_none()
            if req_uuid is None:
                return False

            corrected_rule_id = None
            if corrected_rule_code:
                rule_res = await session.execute(
                    text("SELECT id FROM compensation_rules WHERE rule_code = :code"),
                    {"code": corrected_rule_code},
                )
                corrected_rule_id = rule_res.scalar_one_or_none()

            await session.execute(
                text(
                    """
                    INSERT INTO compensation_feedback (
                        request_id, is_helpful, corrected_rule_id, corrected_eligible, notes
                    ) VALUES (
                        :req_uuid, :is_helpful, :corrected_rule_id, :corrected_eligible, :notes
                    )
                    """
                ),
                {
                    "req_uuid": req_uuid,
                    "is_helpful": is_helpful,
                    "corrected_rule_id": corrected_rule_id,
                    "corrected_eligible": corrected_eligible,
                    "notes": notes,
                },
            )
    return True
