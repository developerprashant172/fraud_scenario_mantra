from pydantic import BaseModel
from typing import List, Optional, Dict

class FraudQuery(BaseModel):
    user_story: str
    top_k: Optional[int] = 5

class TopMatch(BaseModel):
    id: str
    similarity: float
    metadata: Dict

class FraudResponse(BaseModel):
    probability: float
    top_matches: List[TopMatch]
    markdown: str



# ---------- REQUEST ----------
class CompensationQuery(BaseModel):
    user_message: str
    user_id: Optional[str] = None
    session_id: Optional[str] = None


# ---------- RESPONSE ----------
class CompensationResponse(BaseModel):
    transaction_amount: str
    transaction_date: str
    compensation_eligible: bool
    compensation_amount: str
    other_info: str
    bank_name: Optional[str] = None
    links: Optional[dict] = None
    request_id: Optional[str] = None
    matched_rule_code: Optional[str] = None


class CompensationFeedbackRequest(BaseModel):
    request_id: str
    is_helpful: Optional[bool] = None
    corrected_rule_code: Optional[str] = None
    corrected_eligible: Optional[bool] = None
    notes: Optional[str] = None


