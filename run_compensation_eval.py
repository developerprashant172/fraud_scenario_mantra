import json
import time
from collections import defaultdict
from fastapi.testclient import TestClient
from main import app

INPUT_FILE = "compensation_test_cases_100.json"
OUTPUT_FILE = "compensation_api_responses_100.json"
PACE_SECONDS = 4.2


def main():
    with open(INPUT_FILE, "r", encoding="utf-8") as f:
        test_cases = json.load(f)

    results = []
    latencies = []
    success_count = 0
    error_count = 0
    eligibility_matches = 0
    per_scenario = defaultdict(lambda: {"total": 0, "success": 0, "eligible_matched": 0})

    with TestClient(app) as client:
        for i, tc in enumerate(test_cases, 1):
            t0 = time.time()
            try:
                resp = client.post("/mantra_compensation", json={"user_message": tc["user_message"]})
                latency_ms = round((time.time() - t0) * 1000, 1)
                status_code = resp.status_code
                body = resp.json() if status_code == 200 else {"error": resp.text}
            except Exception as exc:
                latency_ms = round((time.time() - t0) * 1000, 1)
                status_code = 500
                body = {"error": str(exc)}
                resp = None

            if status_code == 200:
                success_count += 1
                latencies.append(latency_ms)
                matched_elig = (body.get("compensation_eligible") == tc["expected_eligible"])
                if matched_elig:
                    eligibility_matches += 1
            else:
                error_count += 1
                matched_elig = False

            sid = tc["scenario_id"]
            per_scenario[sid]["total"] += 1
            if status_code == 200:
                per_scenario[sid]["success"] += 1
            if matched_elig:
                per_scenario[sid]["eligible_matched"] += 1

            record = {
                "test_id": tc["test_id"],
                "scenario_id": tc["scenario_id"],
                "scenario_name": tc["scenario_name"],
                "variation_type": tc["variation_type"],
                "expected_eligible": tc["expected_eligible"],
                "user_message": tc["user_message"],
                "http_status": status_code,
                "eligibility_match": matched_elig,
                "latency_ms": latency_ms,
                "timing_headers": {
                    "embed_ms": resp.headers.get("X-Embedding-Time-Ms") if resp else None,
                    "search_ms": resp.headers.get("X-Search-Time-Ms") if resp else None,
                    "llm_ms": resp.headers.get("X-LLM-Time-Ms") if resp else None,
                },
                "api_response": body,
            }
            results.append(record)

            print(
                f"[{i}/100] ID={tc['test_id']} Scen={sid} status={status_code} "
                f"elig={body.get('compensation_eligible') if isinstance(body, dict) else 'ERR'} "
                f"(exp={tc['expected_eligible']}) time={latency_ms}ms",
                flush=True
            )

            # Periodic checkpoint every 10 records
            if i % 10 == 0 or i == len(test_cases):
                output_payload = {
                    "summary": {
                        "total_cases": len(test_cases),
                        "completed_cases": len(results),
                        "success_count": success_count,
                        "error_count": error_count,
                        "eligibility_match_count": eligibility_matches,
                        "eligibility_accuracy_pct": round(100.0 * eligibility_matches / len(results), 2) if results else 0.0,
                        "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
                        "min_latency_ms": round(min(latencies), 1) if latencies else 0.0,
                        "max_latency_ms": round(max(latencies), 1) if latencies else 0.0,
                        "per_scenario": {str(k): v for k, v in sorted(per_scenario.items())},
                    },
                    "results": results,
                }
                with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
                    json.dump(output_payload, f, indent=2, ensure_ascii=False)

            if i < len(test_cases):
                time.sleep(PACE_SECONDS)

    print(f"DONE! Saved all {len(results)} responses to {OUTPUT_FILE}", flush=True)


if __name__ == "__main__":
    main()
