# Travel Rebooking Agent (`travel_rebooking_agent`)

A disruption-aware, multi-agent travel concierge and policy-safe rebooking system built with **Python** and **Google Agent Development Kit (ADK)**.

> **Strictly Synthetic Project:** All flights (`TP-*`), bookings (`FLT-*`), hotels (`HTL-*`), and traveler profiles are synthetic fixtures stored in `data/synthetic_travel_data.json`. No real credentials, external airline APIs, or proprietary data are included.

---

## Documentation
- **Product Use Cases (6 simple, testable scenarios):** [`USE_CASES.md`](./USE_CASES.md)
- **Solution Architecture & 95-Point AgentOps Traceability:** [`ARCHITECTURE.md`](./ARCHITECTURE.md)
- **Original PM Business Case Evaluation:** [`BUSINESS_USE_CASES.md`](./BUSINESS_USE_CASES.md)

---

## Key Capabilities
- **Multi-Agent ADK Orchestration:** Coordinator (`LlmAgent`) -> Sequential Recovery Pipeline (`ParallelAgent` for flight + hotel lookup -> `gemini-2.5-pro` Itinerary Optimizer -> Policy Self-Eval Critic) + HITL-Gated Booking Executor.
- **Strategic Model Routing:** Routes fast lookup, routing, self-evaluation, and execution to `gemini-2.5-flash` while routing complex multi-constraint itinerary planning to `gemini-2.5-pro`.
- **Human-in-the-Loop (HITL) Gates:** Paid flight rebookings and penalty hotel cancellations pause via ADK `ToolContext.request_confirmation()` + `ResumabilityConfig(is_resumable=True)` until explicitly approved.
- **Context & Memory:** Constitutional system instructions, ADK `EventsCompactionConfig` + token-budget `HistoryCompactor`, persistent SQLite session/memory store (`DatabaseSessionService` + semantic memory search), and non-blocking `AsyncMemoryConsolidator`.
- **Observability & Security:** Structured JSON logging (`structlog`), paired pre-execution `tool.intent` and post-execution `tool.outcome` logs, OpenTelemetry distributed spans, active PII redaction (Cloud DLP + deterministic local fallback), `PolicyGuardrailPlugin`, and Google Cloud Secret Manager integration.
- **Automated Tests, Golden Evals & IaC:** Full `pytest` suite mapped 1-to-1 to `UC-01`..`UC-06`, golden regression dataset (`evals/run_evals.py` + ADK `.evalset.json`), Terraform IaC (`infra/terraform/`), and GitHub Actions CI.

---

## Quickstart

### 1. Create a virtual environment and install dependencies
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Configure environment placeholders (optional for running tests)
```bash
cp .env.example .env
# Edit local `.env` (gitignored) with your Gemini API key or Vertex AI project ID.
```

### 3. Run automated use-case tests and golden evaluations (no API key required)
```bash
pytest -v
python -m evals.run_evals
```

### 4. Inspect tool JSON schemas or launch via ADK CLI
```bash
travel-rebooking-agent verify-config
travel-rebooking-agent export-schemas

# Launch interactive ADK Web UI (requires configured `.env` or Vertex AI ADC)
adk web src
```

### 5. Provision Cloud Infrastructure (Terraform)
```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
terraform init
terraform plan
```
