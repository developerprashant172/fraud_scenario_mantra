import os
import time
import logging
import asyncio
from typing import AsyncGenerator
import httpx
from dotenv import load_dotenv
from openai import AsyncOpenAI

load_dotenv()

logger = logging.getLogger(__name__)

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")
GROQ_MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")

if not OPENAI_API_KEY and not GROQ_API_KEY:
    raise RuntimeError("At least one of OPENAI_API_KEY or GROQ_API_KEY must be set in .env")

# High-performance shared HTTP client with persistent connection pool & keep-alive
shared_openai_http_client = httpx.AsyncClient(
    limits=httpx.Limits(max_keepalive_connections=20, max_connections=50, keepalive_expiry=60.0),
    timeout=httpx.Timeout(30.0, connect=5.0)
)

async_client = AsyncOpenAI(
    api_key=OPENAI_API_KEY or "missing",
    http_client=shared_openai_http_client
)

groq_async_client = (
    AsyncOpenAI(
        base_url="https://api.groq.com/openai/v1",
        api_key=GROQ_API_KEY.strip(),
        http_client=shared_openai_http_client,
        max_retries=0  # Handled explicitly in run_compensation_groq_async for clean 429 pacing
    )
    if GROQ_API_KEY and GROQ_API_KEY.strip()
    else None
)

# Local FastEmbed model (zero network, ~10ms per query)
_local_embed_model = None


def get_local_embed_model():
    global _local_embed_model
    if _local_embed_model is None:
        from fastembed import TextEmbedding
        _local_embed_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        logger.info("Loaded local FastEmbed (BAAI/bge-small-en-v1.5) for compensation search.")
    return _local_embed_model


def get_local_embedding(text: str) -> list:
    """Synchronous local CPU embedding (~10ms)."""
    model = get_local_embed_model()
    emb = list(model.embed([text]))[0]
    return emb.tolist()


async def get_local_embedding_async(text: str) -> list:
    """Non-blocking local CPU embedding via thread executor (~10ms)."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, get_local_embedding, text)


async def get_embedding_async(text: str) -> list:
    """Non-blocking async text embedding with persistent keep-alive connection."""
    resp = await async_client.embeddings.create(
        model=EMBEDDING_MODEL,
        input=text
    )
    return resp.data[0].embedding


def build_fraud_prompt(user_query: str, similar_blocks: str) -> str:
    return f"""You are an expert Indian digital payment fraud analyst.

Task:
Analyse the user's fraud report against the retrieved known scenarios from Zilliz Cloud, and generate a concise, structured Markdown report.

Guidelines:
- Be direct, highly actionable, and precise.
- Use concise bullet points for action steps.
- Avoid conversational fluff or introductory essays.
- Follow the exact markdown headings below.

---

## 🧾 User Query:
{user_query}

---

## 🔍 Retrieved Similar Scenarios:
{similar_blocks}

---

## 📝 REQUIRED OUTPUT FORMAT (MANDATORY)

Produce the answer ONLY in **Markdown**, following this exact structure:

### 🔥 Fraud Probability (0–100%)
State percentage and 1-line summary.

### 🏷 Most Likely Fraud Type
Category based on scenarios.

### 🧩 Matching Scenario
Name the closest pattern.

### 🤖 Reasoning
2-3 bullet points explaining why.

### 🛠 Action Plan
3 immediate steps (freeze card/UPI, alert bank, file dispute).

### 📄 Evidence Collection
What to save (SMS screenshots, UTR/Ref number, call logs).

### 🚨 Cybercrime Reporting Steps
Helpline 1930 (Golden Hour) & cybercrime.gov.in complaint steps.

### 🏦 Bank Dispute Steps
Dispute turnaround, Nodal Officer, and RBI Banking Ombudsman.

### 🛡 Safety Checklist
2 preventive rules.

---

## 🧪 MOST SIMILAR SCENARIO (MANDATORY)
**“There has been a similar scenario in which: <WRITE TOP MATCH TITLE HERE>”**
"""


async def run_llm_async(user_query: str, similar_blocks: str) -> str:
    """Non-blocking async chat completion with gpt-4o-mini."""
    prompt = build_fraud_prompt(user_query, similar_blocks)

    res = await async_client.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=450
    )
    return res.choices[0].message.content


async def stream_llm_async(user_query: str, similar_blocks: str) -> AsyncGenerator[str, None]:
    """Async token stream for Server-Sent Events (SSE) live typing."""
    prompt = build_fraud_prompt(user_query, similar_blocks)

    stream = await async_client.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=450,
        stream=True
    )
    async for chunk in stream:
        delta = chunk.choices[0].delta.content if chunk.choices else None
        if delta:
            yield delta


async def prewarm_openai_connections():
    """Warms up TLS handshake and HTTP/2 connections on startup."""
    try:
        await asyncio.gather(
            async_client.embeddings.create(model=EMBEDDING_MODEL, input="ping"),
            async_client.chat.completions.create(
                model=LLM_MODEL,
                messages=[{"role": "user", "content": "1"}],
                max_tokens=1
            )
        )
        logger.info("OpenAI connection pool successfully pre-warmed.")
    except Exception as e:
        logger.warning(f"OpenAI prewarm notice: {e}")


async def run_compensation_groq_async(
    user_message: str,
    matched_rules_block: str,
    current_date: str,
    rates_block: str = "",
    max_attempts: int = 5
) -> str:
    """
    Single-pass Groq JSON evaluation for /mantra_compensation.
    Extracts amount, date, bank_name, checks TAT/exceptions vs current_date,
    and computes exact compensation in one call to minimize latency and tokens.
    """
    if groq_async_client is None:
        raise RuntimeError("GROQ_API_KEY is not set in .env")

    rates_section = f"\nReference Financial Rates & Caps:\n{rates_block}\n" if rates_block else ""

    prompt = f"""You are an Indian banking compensation eligibility engine (RBI rules).
Today's Date (IST): {current_date}

User Complaint:
{user_message}

Candidate Policy Rules:
{matched_rules_block}
{rates_section}
Instructions:
1. Pick the single best matching rule for the complaint.
2. Extract transaction_amount (or "none" if missing; for Credit Card Delayed Closure with zero dues, "0" is acceptable).
3. Extract transaction_date (or "none" if missing).
4. Extract bank_name (canonical short or full name if mentioned, else "none").
5. Determine compensation_eligible (true/false):
   - Must be false if date is missing, or if amount is missing (except zero-dues Credit Card Delayed Closure).
   - Must be false if TAT deadline from transaction_date to {current_date} has NOT yet passed (e.g. within T+1, T+5, T+7 working days, or 30 days).
   - Must be false if an Exception applies (e.g. wrong VPA/card number, OTP shared/customer negligence, >30 days ATM complaint, international ATM, outstanding dues on card closure, score-model disagreement, verbal mandate stop, stop-payment given after cheque cleared).
6. If eligible, compute exact compensation_amount using the rule formula & exact calendar days elapsed from transaction_date + TAT until {current_date} (e.g., "Rs 900 (9 days x Rs 100/day)" or "Full reversal of Rs 48000"); otherwise "none".
7. other_info: concise 1-2 sentence summary naming the matched rule, missing info or exception if any, and exact reason.

Return ONLY valid JSON:
{{
 "transaction_amount": "...",
 "transaction_date": "...",
 "compensation_eligible": true,
 "compensation_amount": "...",
 "bank_name": "... or none",
 "other_info": "..."
}}"""

    use_json_mode = True
    for attempt in range(1, max_attempts + 1):
        try:
            kwargs = {
                "model": GROQ_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "max_tokens": 700,
            }
            if use_json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            res = await groq_async_client.chat.completions.create(**kwargs)
            return res.choices[0].message.content
        except Exception as e:
            err_str = str(e)
            if "json_validate_failed" in err_str and use_json_mode and attempt < max_attempts:
                logger.warning("Groq json_validate_failed; retrying without strict response_format...")
                use_json_mode = False
                continue
            if ("429" in err_str or "rate_limit" in err_str.lower()) and attempt < max_attempts:
                wait_sec = 8 * attempt
                logger.warning(f"Groq 429 rate limit on attempt {attempt}/{max_attempts}; retrying in {wait_sec}s...")
                await asyncio.sleep(wait_sec)
                continue
            raise e
