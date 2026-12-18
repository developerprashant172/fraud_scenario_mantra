# Data Saved in the `mantra_compensation` Database

This document summarizes all information stored in PostgreSQL for the banking compensation system:

- **RBI Compensation Rules**
  - Rule name, category, and unique rule identifier
  - Eligibility criteria and turnaround time (TAT) deadlines
  - Compensation calculation formula and worked examples
  - Bank-specific variations and policy exceptions
  - Search keywords and AI matching vectors for finding the right rule
  - Rule version, active status, and effective date

- **Bank Directory & Policy Links**
  - Official bank name and common aliases/short names (e.g., SBI, HDFC, ICICI)
  - Links to each bank's Compensation Policy, Customer Support Policy, and Grievance Redressal Policy
  - Customer support, grievance, and nodal officer email addresses (when available)
  - Bank-specific default Savings/FD interest rates and locker compensation caps (when applicable)

- **Financial & Regulatory Rates**
  - Current RBI Repo Rate
  - Default Savings Bank and Fixed Deposit interest rates
  - Customer liability caps by account/card type
  - Regulatory penalty amounts and document fee caps, along with effective dates

- **Customer Requests & Audit History**
  - Unique request ID, timestamp, and optional user/session ID
  - Original customer complaint message
  - Matched compensation rule and match confidence score
  - Extracted transaction amount, transaction date, and identified bank
  - Final eligibility decision (`true`/`false`), calculated compensation amount, and explanation
  - Policy links returned to the user
  - AI model used, processing time metrics, HTTP status, and any error details

- **Candidate Rule Matches (for Quality & Tuning)**
  - Top 5 candidate rules considered for each customer request and their similarity scores

- **User & QA Feedback**
  - Whether the response was helpful
  - Any corrected rule or eligibility flag submitted by reviewers, along with notes
