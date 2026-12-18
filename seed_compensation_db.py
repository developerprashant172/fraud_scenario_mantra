"""
Idempotent PostgreSQL seed script for mantra_compensation.

Usage:
    python seed_compensation_db.py --apply-schema
    python seed_compensation_db.py
"""

import argparse
import asyncio
import json
import os
import re
from pathlib import Path
from typing import Optional

import pandas as pd
from dotenv import load_dotenv
from fastembed import TextEmbedding
from sqlalchemy import text

from app.db import close_db, get_session, init_db
from app.utils import BANK_ALIASES
from build_local_cache import COMP_EMBED_KEYWORDS

load_dotenv()

SCHEMA_PATH = Path("db/schema.sql")
RULES_XLSX_PATH = Path("Bank_Compensation_Policy_Guide.xlsx")
READINESS_CSV_PATH = Path("compensation_scenarios_readiness.csv")
BANK_POLICY_CSV_PATH = Path("bank_policy.csv")

BASELINE_FINANCIAL_RATES = [
    {
        "rate_key": "rbi_repo_rate",
        "value": 0.0650,
        "unit": "ratio_pa",
        "description": "Current RBI Repo Rate (used for NEFT/RTGS/SGB Repo + 2% p.a. penal interest)",
        "source_ref": "compensation_missing_data_requirements.csv",
    },
    {
        "rate_key": "default_sb_rate",
        "value": 0.0300,
        "unit": "ratio_pa",
        "description": "Default Savings Bank interest rate p.a. when bank-specific rate is unavailable",
        "source_ref": "compensation_missing_data_requirements.csv",
    },
    {
        "rate_key": "default_fd_rate",
        "value": 0.0550,
        "unit": "ratio_pa",
        "description": "Default short-term Fixed Deposit rate p.a. for duplicate DD / cheque delay",
        "source_ref": "compensation_missing_data_requirements.csv",
    },
    {
        "rate_key": "card_liability_cap_bsbd",
        "value": 5000.0000,
        "unit": "inr",
        "description": "Max customer liability for BSBD / PMJDY Jan Dhan accounts (4-7 day reporting)",
        "source_ref": "RBI Zero/Limited Liability Circular",
    },
    {
        "rate_key": "card_liability_cap_savings",
        "value": 10000.0000,
        "unit": "inr",
        "description": "Max customer liability for Regular Savings / Credit Card <= Rs 5L (4-7 day reporting)",
        "source_ref": "RBI Zero/Limited Liability Circular",
    },
    {
        "rate_key": "card_liability_cap_current",
        "value": 25000.0000,
        "unit": "inr",
        "description": "Max customer liability for Current / OD / Credit Card > Rs 5L (4-7 day reporting)",
        "source_ref": "RBI Zero/Limited Liability Circular",
    },
    {
        "rate_key": "cheque_lost_doc_fee_cap",
        "value": 250.0000,
        "unit": "inr",
        "description": "Max reimbursable stop-payment / duplicate issue fee for Cheque Lost in Transit",
        "source_ref": "compensation_missing_data_requirements.csv",
    },
    {
        "rate_key": "loan_doc_delay_daily_penalty",
        "value": 5000.0000,
        "unit": "inr",
        "description": "RBI Sept 2023 Master Directive penalty per day beyond 30 calendar days for loan security docs",
        "source_ref": "RBI Sept 2023 Master Directive",
    },
]


def _slugify(value: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", value.lower().strip()).strip("_")
    return s[:95]


def _clean_str(val) -> Optional[str]:
    if val is None or pd.isna(val):
        return None
    s = str(val).strip()
    return s if s and s.lower() != "nan" else None


def _clean_url(val, bank_name: str, field_name: str) -> Optional[str]:
    s = _clean_str(val)
    if not s:
        return None
    if re.match(r"^https?://", s, re.IGNORECASE):
        return s
    print(f"  [warn] Skipping non-URL {field_name} for '{bank_name}': {s}")
    return None


async def apply_schema() -> None:
    if not SCHEMA_PATH.exists():
        raise FileNotFoundError(f"Schema file not found: {SCHEMA_PATH}")
    sql_text = SCHEMA_PATH.read_text(encoding="utf-8")
    # Split statements safely outside $$ blocks
    statements = []
    current = []
    in_dollar_block = False
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        if "$$" in line:
            in_dollar_block = not in_dollar_block
        current.append(line)
        if not in_dollar_block and stripped.endswith(";"):
            stmt = "\n".join(current).strip()
            if stmt.upper() not in {"BEGIN;", "COMMIT;"}:
                statements.append(stmt)
            current = []

    async with get_session() as session:
        async with session.begin():
            for stmt in statements:
                await session.execute(text(stmt))
    print(f"Applied schema from {SCHEMA_PATH} ({len(statements)} statements).")


async def seed_rules() -> int:
    df = pd.read_excel(RULES_XLSX_PATH)
    df.columns = [str(c).strip() for c in df.columns]

    readiness_map = {}
    if READINESS_CSV_PATH.exists():
        rdf = pd.read_csv(READINESS_CSV_PATH)
        for _, r in rdf.iterrows():
            ct = _clean_str(r.get("Compensation Type"))
            if ct:
                readiness_map[ct.lower()] = {
                    "category": _clean_str(r.get("Category")),
                    "readiness_status": _clean_str(r.get("Readiness Status")),
                    "tat_text": _clean_str(r.get("Turn Around Time (TAT)")),
                    "formula_type": _clean_str(r.get("Formula Type")),
                }

    texts_to_embed = []
    rows_payload = []

    for _, row in df.iterrows():
        comp_type = _clean_str(row.get("Compensation Type"))
        if not comp_type:
            continue
        eligibility = _clean_str(row.get("Eligibility Criteria")) or ""
        calc_method = _clean_str(row.get("Calculation Method")) or ""
        example = _clean_str(row.get("Example"))
        bank_variations = _clean_str(row.get("Bank Variations"))
        exceptions = _clean_str(row.get("Exceptions"))
        keywords = COMP_EMBED_KEYWORDS.get(comp_type, "")

        extra = readiness_map.get(comp_type.lower(), {})
        embed_text = (
            f"Compensation Type: {comp_type}\n"
            f"Keywords: {keywords}\n"
            f"Eligibility: {eligibility}\n"
            f"Calculation: {calc_method}\n"
            f"Example: {example or ''}\n"
            f"Exceptions: {exceptions or ''}"
        )
        texts_to_embed.append(embed_text)
        rows_payload.append(
            {
                "rule_code": _slugify(comp_type),
                "category": extra.get("category"),
                "compensation_type": comp_type,
                "eligibility_criteria": eligibility,
                "calculation_method": calc_method,
                "formula_type": extra.get("formula_type"),
                "tat_text": extra.get("tat_text"),
                "example": example,
                "bank_variations": bank_variations,
                "exceptions": exceptions,
                "embed_keywords": keywords or None,
                "readiness_status": extra.get("readiness_status"),
            }
        )

    print("Generating local FastEmbed embeddings (BAAI/bge-small-en-v1.5)...")
    model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
    embeddings = list(model.embed(texts_to_embed))

    upsert_sql = text(
        """
        INSERT INTO compensation_rules (
            rule_code, category, compensation_type, eligibility_criteria,
            calculation_method, formula_type, tat_text, example,
            bank_variations, exceptions, embed_keywords, readiness_status,
            embedding, embedding_model, is_active
        ) VALUES (
            :rule_code, :category, :compensation_type, :eligibility_criteria,
            :calculation_method, :formula_type, :tat_text, :example,
            :bank_variations, :exceptions, :embed_keywords, :readiness_status,
            CAST(:embedding AS JSONB), 'BAAI/bge-small-en-v1.5', TRUE
        )
        ON CONFLICT (rule_code) DO UPDATE SET
            category = EXCLUDED.category,
            compensation_type = EXCLUDED.compensation_type,
            eligibility_criteria = EXCLUDED.eligibility_criteria,
            calculation_method = EXCLUDED.calculation_method,
            formula_type = EXCLUDED.formula_type,
            tat_text = EXCLUDED.tat_text,
            example = EXCLUDED.example,
            bank_variations = EXCLUDED.bank_variations,
            exceptions = EXCLUDED.exceptions,
            embed_keywords = EXCLUDED.embed_keywords,
            readiness_status = EXCLUDED.readiness_status,
            embedding = EXCLUDED.embedding,
            embedding_model = EXCLUDED.embedding_model,
            is_active = TRUE
        """
    )

    async with get_session() as session:
        async with session.begin():
            for payload, emb in zip(rows_payload, embeddings):
                payload["embedding"] = json.dumps(emb.tolist())
                await session.execute(upsert_sql, payload)

    print(f"Seeded {len(rows_payload)} compensation rules.")
    return len(rows_payload)


async def seed_banks_and_aliases() -> tuple[int, int]:
    df = pd.read_csv(BANK_POLICY_CSV_PATH)
    df.columns = [str(c).strip() for c in df.columns]

    upsert_bank = text(
        """
        INSERT INTO banks (
            canonical_name,
            compensation_policy_url, compensation_policy_updated,
            customer_support_policy_url, customer_support_policy_updated,
            grievance_policy_url, grievance_policy_updated,
            customer_support_email, grievance_email, nodal_officer_email,
            is_active
        ) VALUES (
            :canonical_name,
            :compensation_policy_url, :compensation_policy_updated,
            :customer_support_policy_url, :customer_support_policy_updated,
            :grievance_policy_url, :grievance_policy_updated,
            :customer_support_email, :grievance_email, :nodal_officer_email,
            TRUE
        )
        ON CONFLICT (canonical_name) DO UPDATE SET
            compensation_policy_url = EXCLUDED.compensation_policy_url,
            compensation_policy_updated = EXCLUDED.compensation_policy_updated,
            customer_support_policy_url = EXCLUDED.customer_support_policy_url,
            customer_support_policy_updated = EXCLUDED.customer_support_policy_updated,
            grievance_policy_url = EXCLUDED.grievance_policy_url,
            grievance_policy_updated = EXCLUDED.grievance_policy_updated,
            customer_support_email = EXCLUDED.customer_support_email,
            grievance_email = EXCLUDED.grievance_email,
            nodal_officer_email = EXCLUDED.nodal_officer_email,
            is_active = TRUE
        RETURNING id, canonical_name
        """
    )

    bank_id_by_lower: dict[str, int] = {}
    bank_count = 0

    async with get_session() as session:
        async with session.begin():
            for _, row in df.iterrows():
                name = _clean_str(row.get("Bank Name"))
                if not name:
                    continue
                res = await session.execute(
                    upsert_bank,
                    {
                        "canonical_name": name,
                        "compensation_policy_url": _clean_url(
                            row.get("Compensataion Policy Link"), name, "compensation_policy_url"
                        ),
                        "compensation_policy_updated": _clean_str(row.get("Last updated")),
                        "customer_support_policy_url": _clean_url(
                            row.get("Customer Support Policy"), name, "customer_support_policy_url"
                        ),
                        "customer_support_policy_updated": _clean_str(row.get("Last updated.1")),
                        "grievance_policy_url": _clean_url(
                            row.get("Grievance redressal policy"), name, "grievance_policy_url"
                        ),
                        "grievance_policy_updated": _clean_str(row.get("Last updated.2")),
                        "customer_support_email": _clean_str(row.get("Custmoer Support Email")),
                        "grievance_email": _clean_str(row.get("Grievance Email")),
                        "nodal_officer_email": _clean_str(row.get("Nodel Office Email")),
                    },
                )
                bid, bname = res.fetchone()
                bank_id_by_lower[bname.lower().strip()] = int(bid)
                bank_count += 1

            alias_count = 0
            upsert_alias = text(
                """
                INSERT INTO bank_aliases (alias, bank_id)
                VALUES (:alias, :bank_id)
                ON CONFLICT (alias) DO UPDATE SET bank_id = EXCLUDED.bank_id
                """
            )
            for alias, canonical_target in BANK_ALIASES.items():
                target_id = bank_id_by_lower.get(canonical_target.lower().strip())
                if target_id is None:
                    print(f"  [warn] Alias '{alias}' -> '{canonical_target}' has no matching bank row.")
                    continue
                await session.execute(
                    upsert_alias,
                    {"alias": alias.lower().strip(), "bank_id": target_id},
                )
                alias_count += 1

    print(f"Seeded {bank_count} banks and {alias_count} aliases.")
    return bank_count, alias_count


async def seed_financial_rates() -> int:
    upsert_rate = text(
        """
        INSERT INTO financial_rates (
            rate_key, value, unit, description, source_ref, effective_from, is_active
        ) VALUES (
            :rate_key, :value, :unit, :description, :source_ref, CURRENT_DATE, TRUE
        )
        ON CONFLICT (rate_key, effective_from) DO UPDATE SET
            value = EXCLUDED.value,
            unit = EXCLUDED.unit,
            description = EXCLUDED.description,
            source_ref = EXCLUDED.source_ref,
            is_active = TRUE
        """
    )

    async with get_session() as session:
        async with session.begin():
            for rate in BASELINE_FINANCIAL_RATES:
                await session.execute(upsert_rate, rate)

    print(f"Seeded {len(BASELINE_FINANCIAL_RATES)} financial rates.")
    return len(BASELINE_FINANCIAL_RATES)


async def main(apply_schema_flag: bool) -> None:
    if not init_db():
        raise RuntimeError("DATABASE_URL is not configured or asyncpg is not installed.")
    try:
        if apply_schema_flag:
            await apply_schema()
        await seed_rules()
        await seed_banks_and_aliases()
        await seed_financial_rates()
        print("Database seeding complete.")
    finally:
        await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed mantra_compensation PostgreSQL database.")
    parser.add_argument(
        "--apply-schema",
        action="store_true",
        help="Execute db/schema.sql before seeding data.",
    )
    args = parser.parse_args()
    asyncio.run(main(args.apply_schema))
