import os
import re
import json
import time
import uuid
import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager
from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import StreamingResponse
from dotenv import load_dotenv

from app.models import (
    FraudQuery,
    FraudResponse,
    CompensationQuery,
    CompensationResponse,
    CompensationFeedbackRequest,
)
from app.db import check_db_health, close_db, init_db, is_db_configured, is_db_ready
from app.compensation_repo import (
    bank_policy_cache,
    financial_rates_cache,
    hydrate_compensation_caches_from_db,
    log_compensation_request,
    save_compensation_feedback,
)
from app.utils import (
    zilliz_search_async,
    zilliz_search,
    format_top_matches_for_prompt,
    lookup_bank_links,
    compute_probability_from_scores,
    shared_http_client
)
from app.vector_store import comp_vector_store
from app.llm_client import (
    get_embedding_async,
    get_local_embedding_async,
    get_local_embed_model,
    run_llm_async,
    stream_llm_async,
    run_compensation_groq_async,
    prewarm_openai_connections,
    async_client,
    LLM_MODEL,
    GROQ_MODEL,
    EMBEDDING_MODEL
)

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("fraud_api")

COLLECTION = os.getenv("MILVUS_COLLECTION", "fraud_scenarios")
COMP_COLLECTION = os.getenv("COMP_COLLECTION", "bank_compensation_rules")
ZILLIZ_ENDPOINT = os.getenv("ZILLIZ_ENDPOINT")
ZILLIZ_TOKEN = os.getenv("ZILLIZ_API_KEY")


# ----------------------------------------------------
# Background Warmup on Server Startup
# ----------------------------------------------------
async def warmup_services():
    """Pre-warms local FastEmbed model and external connections in the background."""
    logger.info("Pre-warming local embedder and connections in background...")
    try:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, get_local_embed_model)
        logger.info("Local FastEmbed model pre-warmed.")
    except Exception as e:
        logger.warning(f"Local embedder warmup notice: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: initialize PostgreSQL and hydrate compensation caches
    db_ok = init_db()
    if db_ok:
        try:
            stats = await hydrate_compensation_caches_from_db(comp_vector_store)
            logger.info(f"Hydrated compensation caches from PostgreSQL: {stats}")
        except Exception as e:
            logger.error(f"Failed to hydrate compensation caches from PostgreSQL: {e}")

    # Trigger local embedder warmup without blocking server boot
    asyncio.create_task(warmup_services())
    yield
    # Shutdown: cleanly close DB pool & HTTP client
    await close_db()
    await shared_http_client.aclose()


app = FastAPI(
    title="Fraud Detection RAG API",
    version="3.0",
    description="High-Speed Fraud Detection powered by OpenAI gpt-4o-mini and Zilliz Cloud DB",
    lifespan=lifespan
)


# ----------------------------------------------------
# Endpoint: /fraud-assess (Optimized JSON Response)
# ----------------------------------------------------
@app.post("/fraud-assess", response_model=FraudResponse)
async def fraud_assess(request: FraudQuery, response: Response):
    """
    High-Performance Fraud Assessment (OpenAI + Zilliz Cloud DB):
    1. Async OpenAI Embedding (text-embedding-3-small, ~300ms)
    2. Async Zilliz Cloud Search with connection pooling (~200ms)
    3. Probability calculation (<1ms)
    4. Async OpenAI LLM generation (gpt-4o-mini, ~2.5s)
    """
    if not request.user_story.strip():
        raise HTTPException(status_code=400, detail="User story cannot be empty")

    t_total_0 = time.time()
    top_k = request.top_k or 5

    # 1. Async OpenAI Embedding (~300ms)
    t_emb_0 = time.time()
    emb = await get_embedding_async(request.user_story)
    t_emb = (time.time() - t_emb_0) * 1000

    # 2. Async Zilliz Cloud Search with keep-alive connection (~200ms)
    t_search_0 = time.time()
    results = await zilliz_search_async(COLLECTION, emb, top_k=top_k)
    t_search = (time.time() - t_search_0) * 1000

    if not results:
        raise HTTPException(404, "No similar scenarios found in Zilliz Cloud")

    # 3. Calculate true probability & format prompt context
    scores = [m.get("similarity", 0.0) for m in results]
    probability = compute_probability_from_scores(scores)
    formatted = format_top_matches_for_prompt(results)

    # 4. Async OpenAI LLM generation (gpt-4o-mini, ~2.5s)
    t_llm_0 = time.time()
    markdown = await run_llm_async(request.user_story, formatted)
    t_llm = (time.time() - t_llm_0) * 1000

    total_time = (time.time() - t_total_0) * 1000

    # Latency diagnostic headers
    response.headers["X-Embedding-Time-Ms"] = f"{t_emb:.1f}"
    response.headers["X-Search-Time-Ms"] = f"{t_search:.1f}"
    response.headers["X-LLM-Time-Ms"] = f"{t_llm:.1f}"
    response.headers["X-Total-Time-Ms"] = f"{total_time:.1f}"
    response.headers["X-Vector-DB"] = "Zilliz-Cloud"
    response.headers["X-LLM-Model"] = LLM_MODEL

    logger.info(
        f"[/fraud-assess] Total: {total_time:.1f}ms | "
        f"Embed (OpenAI): {t_emb:.1f}ms | Search (Zilliz Cloud): {t_search:.1f}ms | "
        f"LLM (OpenAI/{LLM_MODEL}): {t_llm:.1f}ms"
    )

    return FraudResponse(
        probability=probability,
        top_matches=results,
        markdown=markdown
    )


# ----------------------------------------------------
# Endpoint: /fraud-assess/stream (Live Token Streaming)
# ----------------------------------------------------
@app.post("/fraud-assess/stream")
async def fraud_assess_stream(request: FraudQuery):
    """
    Live streaming endpoint for UI (Time-to-First-Token < 800ms).
    """
    if not request.user_story.strip():
        raise HTTPException(status_code=400, detail="User story cannot be empty")

    top_k = request.top_k or 5
    emb = await get_embedding_async(request.user_story)
    results = await zilliz_search_async(COLLECTION, emb, top_k=top_k)

    if not results:
        raise HTTPException(404, "No similar scenarios found in Zilliz Cloud")

    formatted = format_top_matches_for_prompt(results)

    async def token_generator():
        async for chunk in stream_llm_async(request.user_story, formatted):
            yield chunk

    return StreamingResponse(token_generator(), media_type="text/plain")


# ----------------------------------------------------
# Health & Readiness Endpoints
# ----------------------------------------------------
@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/ready")
async def ready():
    db_configured = is_db_configured()
    db_healthy = await check_db_health() if is_db_ready() else False
    rules_ready = comp_vector_store.is_ready()
    return {
        "status": "ready" if rules_ready and (not db_configured or db_healthy) else "degraded",
        "db_configured": db_configured,
        "db_healthy": db_healthy,
        "compensation_rules_loaded": len(comp_vector_store.scenarios),
        "compensation_vector_source": comp_vector_store.source,
        "banks_loaded": bank_policy_cache.count(),
        "bank_source": bank_policy_cache.source,
    }


# ----------------------------------------------------
# Compensation Engine Endpoints (PostgreSQL + Local FastEmbed + Groq)
# ----------------------------------------------------
def format_comp_rules_for_prompt(matches):
    parts = []
    for idx, match in enumerate(matches, 1):
        meta = match.get("metadata", {})
        block = (
            f"[Rule {idx} | sim={match.get('similarity', 0)}]\n"
            f"Type: {meta.get('compensation_type', '-')}\n"
            f"Eligibility: {meta.get('eligibility', '-')}\n"
            f"Calculation: {meta.get('calculation_method', '-')}\n"
            f"Exceptions: {meta.get('exceptions', '-')}"
        )
        if meta.get("tat_text"):
            block += f"\nTAT: {meta['tat_text']}"
        if meta.get("bank_variations"):
            block += f"\nBank Variations: {meta['bank_variations']}"
        parts.append(block)
    return "\n\n".join(parts)


@app.post("/mantra_compensation", response_model=CompensationResponse)
async def mantra_compensation(request: CompensationQuery, response: Response):
    """
    Compensation Eligibility Engine using PostgreSQL-hydrated FastEmbed Cache + Groq LPU:
    1. Local CPU embedding (~10ms)
    2. In-memory cosine search across RBI compensation rules (<1ms)
    3. Single-pass Groq JSON reasoning with IST date, DB financial rates & exception checking
    4. Bank policy links lookup from PostgreSQL-hydrated cache (with CSV fallback)
    5. Non-blocking audit logging to PostgreSQL
    """
    if not request.user_message.strip():
        raise HTTPException(status_code=400, detail="User message cannot be empty")

    request_id = str(uuid.uuid4())
    t_total_0 = time.time()

    # Step 1: Local embedding (~10ms, zero OpenAI call)
    t_emb_0 = time.time()
    emb = await get_local_embedding_async(request.user_message)
    t_emb = (time.time() - t_emb_0) * 1000

    # Step 2: In-memory vector search (<1ms, hydrated from Postgres or local JSON fallback)
    t_search_0 = time.time()
    if not comp_vector_store.is_ready():
        raise HTTPException(
            status_code=503,
            detail="Compensation rules not loaded. Seed PostgreSQL or run build_local_cache.py first."
        )
    results = comp_vector_store.search(emb, top_k=5)
    t_search = (time.time() - t_search_0) * 1000

    if not results:
        total_time = (time.time() - t_total_0) * 1000
        await log_compensation_request(
            request_id=request_id,
            user_id=request.user_id,
            session_id=request.session_id,
            user_message=request.user_message,
            compensation_eligible=False,
            compensation_amount="none",
            other_info="No matching compensation policy found",
            embed_ms=t_emb,
            search_ms=t_search,
            total_ms=total_time,
            http_status=200,
        )
        response.headers["X-Request-Id"] = request_id
        return {
            "transaction_amount": "none",
            "transaction_date": "none",
            "compensation_eligible": False,
            "compensation_amount": "none",
            "other_info": "No matching compensation policy found",
            "bank_name": None,
            "links": None,
            "request_id": request_id,
            "matched_rule_code": None,
        }

    top_match = results[0]
    matched_rule_id = top_match.get("rule_id")
    matched_rule_code = top_match.get("rule_code")
    matched_similarity = top_match.get("similarity")

    # Step 3: Format top-5 candidate rules & DB financial rates for Groq
    rules_block = format_comp_rules_for_prompt(results)
    rates_block = financial_rates_cache.format_for_prompt()
    current_date = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y")

    # Step 4: Single-pass Groq JSON evaluation (eligibility + calculation + bank_name)
    t_llm_0 = time.time()
    llm_json = await run_compensation_groq_async(
        request.user_message,
        rules_block,
        current_date,
        rates_block=rates_block,
    )
    t_llm = (time.time() - t_llm_0) * 1000

    try:
        parsed = json.loads(llm_json)
    except Exception:
        m = re.search(r"\{.*\}", llm_json, re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
            except Exception:
                parsed = None
        else:
            parsed = None
        if parsed is None:
            parsed = {
                "transaction_amount": "none",
                "transaction_date": "none",
                "compensation_eligible": False,
                "compensation_amount": "none",
                "bank_name": None,
                "other_info": llm_json
            }

    raw_bank = parsed.get("bank_name")
    bank_name = None
    if raw_bank and str(raw_bank).strip().lower() not in {"none", "null", "n/a", ""}:
        bank_name = str(raw_bank).strip()

    # Step 5: Lookup policy links (Postgres cache first, CSV fallback)
    bank_id = None
    links = None
    if bank_name:
        if bank_policy_cache.is_ready():
            bank_id, links = bank_policy_cache.lookup(bank_name)
        else:
            links = lookup_bank_links(bank_name)

    tx_amount = str(parsed.get("transaction_amount") or "none")
    tx_date = str(parsed.get("transaction_date") or "none")
    comp_eligible = bool(parsed.get("compensation_eligible", False))
    comp_amount = str(parsed.get("compensation_amount") or "none")
    other_info = str(parsed.get("other_info") or "")

    total_time = (time.time() - t_total_0) * 1000

    # Step 6: Persist audit log to PostgreSQL (non-fatal)
    await log_compensation_request(
        request_id=request_id,
        user_id=request.user_id,
        session_id=request.session_id,
        user_message=request.user_message,
        matched_rule_id=matched_rule_id,
        matched_rule_code=matched_rule_code,
        matched_similarity=matched_similarity,
        extracted_amount=tx_amount,
        extracted_date=tx_date,
        bank_id=bank_id,
        raw_bank_name=bank_name,
        compensation_eligible=comp_eligible,
        compensation_amount=comp_amount,
        other_info=other_info,
        links=links,
        llm_provider="groq",
        llm_model=GROQ_MODEL,
        raw_llm_output=llm_json,
        embed_ms=t_emb,
        search_ms=t_search,
        llm_ms=t_llm,
        total_ms=total_time,
        http_status=200,
        top_matches=results,
    )

    response.headers["X-Request-Id"] = request_id
    response.headers["X-Embedding-Time-Ms"] = f"{t_emb:.1f}"
    response.headers["X-Search-Time-Ms"] = f"{t_search:.1f}"
    response.headers["X-LLM-Time-Ms"] = f"{t_llm:.1f}"
    response.headers["X-Total-Time-Ms"] = f"{total_time:.1f}"
    response.headers["X-Vector-DB"] = comp_vector_store.source
    response.headers["X-Bank-Source"] = bank_policy_cache.source if bank_policy_cache.is_ready() else "CSV-Fallback"
    response.headers["X-LLM-Provider"] = "groq"
    response.headers["X-LLM-Model"] = GROQ_MODEL

    return {
        "transaction_amount": tx_amount,
        "transaction_date": tx_date,
        "compensation_eligible": comp_eligible,
        "compensation_amount": comp_amount,
        "other_info": other_info,
        "bank_name": bank_name,
        "links": links,
        "request_id": request_id,
        "matched_rule_code": matched_rule_code,
    }


@app.post("/mantra_compensation/feedback")
async def mantra_compensation_feedback(payload: CompensationFeedbackRequest):
    if not is_db_ready():
        raise HTTPException(status_code=503, detail="PostgreSQL is not configured or ready.")
    ok = await save_compensation_feedback(
        request_id=payload.request_id,
        is_helpful=payload.is_helpful,
        corrected_rule_code=payload.corrected_rule_code,
        corrected_eligible=payload.corrected_eligible,
        notes=payload.notes,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="request_id not found")
    return {"status": "recorded", "request_id": payload.request_id}


@app.post("/admin/compensation/reload")
async def admin_reload_compensation_caches(x_admin_key: str | None = Header(default=None)):
    expected_key = os.getenv("ADMIN_API_KEY")
    if expected_key and x_admin_key != expected_key:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Key")
    if not is_db_ready():
        raise HTTPException(status_code=503, detail="PostgreSQL is not configured or ready.")
    stats = await hydrate_compensation_caches_from_db(comp_vector_store)
    return {"status": "reloaded", **stats}
