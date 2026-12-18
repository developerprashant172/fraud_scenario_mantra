import os
import json
import time
import pandas as pd
from fastembed import TextEmbedding

SOURCE_PATH = "fraud_scenarios.xlsx"
CACHE_PATH = "fraud_scenarios_cache.json"

def build_cache():
    print(f"Reading {SOURCE_PATH}...")
    df = pd.read_excel(SOURCE_PATH)
    df.columns = [str(c).strip() for c in df.columns]

    records = []
    texts_to_embed = []

    for idx, row in df.iterrows():
        f_type = str(row.get("type", "")).strip()
        f_method = str(row.get("method", "")).strip()
        amount = str(row.get("Amount", "")).strip()
        pay_method = str(row.get("payment method", "")).strip()
        category = str(row.get("category", "")).strip()
        
        reached = str(row.get("how fraudster reached?", "")).strip()
        convinced = str(row.get("how convinced user?", "")).strip()
        stole = str(row.get("how stole money?", "")).strip()
        identified = str(row.get("how user identified fraud? ", "")).strip()

        summary_parts = [p for p in [reached, convinced, stole, identified] if p and p != "nan"]
        summary = " ".join(summary_parts)

        title = f"{f_type} - {f_method}" if f_method else f_type

        meta = {
            "title": title,
            "type": f_type,
            "method": f_method,
            "amount": amount,
            "payment_method": pay_method,
            "category": category,
            "summary": summary
        }

        embed_text = f"Title: {title}\nType: {f_type}\nMethod: {f_method}\nPayment Method: {pay_method}\nDetails: {summary}"
        
        records.append({
            "id": str(idx),
            "metadata": meta
        })
        texts_to_embed.append(embed_text)

    print(f"Loading fastembed local model BAAI/bge-small-en-v1.5...")
    model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")

    t0 = time.time()
    embeddings = list(model.embed(texts_to_embed))
    t1 = time.time()
    print(f"Embedded {len(embeddings)} scenarios locally in {(t1 - t0)*1000:.1f} ms!")

    for i, emb in enumerate(embeddings):
        records[i]["vector"] = emb.tolist()

    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(records, f)

    print(f"Successfully cached {len(records)} scenarios to {CACHE_PATH}")

COMP_SOURCE_PATH = "Bank_Compensation_Policy_Guide.xlsx"
COMP_CACHE_PATH = "compensation_rules_cache.json"

COMP_EMBED_KEYWORDS = {
    "Failed UPI P2P Transfer": "Google Pay PhonePe Paytm BHIM friend family brother sister roommate cousin person to person P2P VPA money debited not received failed UPI transfer",
    "Failed UPI P2M (Merchant)": "QR code scan shopkeeper merchant store Reliance Swiggy Zomato Amazon IRCTC petrol pump restaurant soundbox P2M order failed",
    "Failed IMPS": "IMPS netbanking YONO mobile banking instant fund transfer beneficiary account not credited",
    "Failed ATM Cash Withdrawal": "ATM cash withdrawal no cash dispensed machine out of cash debit card ATM failure",
    "NACH/APBS - Credit Delay": "NACH APBS Aadhaar scholarship LPG subsidy pension dividend salary credit delay",
    "NACH - Debit Despite Mandate Revocation": "NACH ECS auto-debit SIP EMI mandate cancelled revoked stopped still debited",
    "Cheque Paid After Stop-Payment": "cheque stop payment acknowledged cleared paid anyway",
    "Unauthorized Electronic Txn - Zero Liability": "unauthorized electronic fraud cloned card stolen money without OTP third-party breach reported within 3 days",
    "Credit Card - Delayed Closure": "credit card closure cancel closed zero dues outstanding balance",
    "CIR / Credit-Report Correction Delay": "CIBIL Experian credit report score CIR dispute overdue error correction delay",
    "ATM Failure - POS/E-Commerce Card Txn": "POS card swipe terminal Croma mall e-commerce Flipkart checkout payment gateway card debited merchant failed",
    "Card to Card Transfer Failure": "card to card transfer Visa Mastercard bill payment target card not credited",
}

def build_comp_cache(model=None):
    print(f"Reading {COMP_SOURCE_PATH}...")
    df = pd.read_excel(COMP_SOURCE_PATH)
    df.columns = [str(c).strip() for c in df.columns]

    records = []
    texts_to_embed = []

    for idx, row in df.iterrows():
        comp_type = str(row.get("Compensation Type", "")).strip()
        eligibility = str(row.get("Eligibility Criteria", "")).strip()
        calc_method = str(row.get("Calculation Method", "")).strip()
        example = str(row.get("Example", "")).strip()
        exceptions = str(row.get("Exceptions", "")).strip()

        meta = {
            "compensation_type": comp_type,
            "eligibility": eligibility,
            "calculation_method": calc_method,
            "example": example,
            "exceptions": exceptions,
        }

        keywords = COMP_EMBED_KEYWORDS.get(comp_type, "")
        embed_text = (
            f"Compensation Type: {comp_type}\n"
            f"Keywords: {keywords}\n"
            f"Eligibility: {eligibility}\n"
            f"Calculation: {calc_method}\n"
            f"Example: {example}\n"
            f"Exceptions: {exceptions}"
        )

        records.append({"id": str(idx), "metadata": meta})
        texts_to_embed.append(embed_text)

    if model is None:
        print("Loading fastembed local model BAAI/bge-small-en-v1.5...")
        model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")

    t0 = time.time()
    embeddings = list(model.embed(texts_to_embed))
    t1 = time.time()
    print(f"Embedded {len(embeddings)} compensation rules locally in {(t1 - t0)*1000:.1f} ms!")

    for i, emb in enumerate(embeddings):
        records[i]["vector"] = emb.tolist()

    with open(COMP_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(records, f)

    print(f"Successfully cached {len(records)} compensation rules to {COMP_CACHE_PATH}")


if __name__ == "__main__":
    shared_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
    build_cache()
    build_comp_cache(shared_model)
