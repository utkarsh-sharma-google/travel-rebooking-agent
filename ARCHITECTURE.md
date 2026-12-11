# Solution Architecture — Travel Rebooking Agent (`travel_rebooking_agent`)

> **Role:** Solution Architect Blueprint aligned to the **AI in 5 Days Assessment Agent — AgentOps Code Review Matrix (95 Points)**.
>
> **Companion Docs:** [`BUSINESS_USE_CASES.md`](./BUSINESS_USE_CASES.md) | [`USE_CASES.md`](./USE_CASES.md)

---

## 1. System Overview & Multi-Agent Topology

`travel_rebooking_agent` is built in Python on **Google Agent Development Kit (ADK)**. Rather than using a monolithic prompt/agent, it decomposes disruption recovery into specialized sub-agents orchestrated via **Coordinator**, **Parallel**, and **Sequential** patterns with **Strategic Model Routing** (`Flash` vs. `Pro`), global **ADK Plugins** for security guardrails and observability, **persistent SQLite/database session & memory services**, and **Human-in-the-Loop (HITL)** confirmation gates on financial/cancellation commits.

```mermaid
flowchart TD
    User["Traveler Request"] --> App["ADK App (ResumabilityConfig + EventsCompactionConfig)"]
    App --> GuardPlugin["PolicyGuardrailPlugin (Prompt Injection, Budget Cap, Output Self-Eval)"]
    App --> ObsPlugin["ObservabilityPlugin (Structlog JSON, Intent vs. Outcome, OTel Spans, PII Redaction)"]

    App --> Coord["travel_rebooking_coordinator (LlmAgent - Flash)"]
    Coord --> SeqPipe["recovery_planning_pipeline (SequentialAgent)"]
    Coord --> ExecAgent["booking_execution_agent (LlmAgent - Flash)"]

    subgraph SeqPipe ["recovery_planning_pipeline (SequentialAgent)"]
        ParResearch["disruption_research_parallel (ParallelAgent)"]
        ParResearch --> FlightAgent["flight_options_agent (Flash)"]
        ParResearch --> HotelAgent["lodging_policy_agent (Flash)"]
        FlightAgent --> Optimizer["itinerary_optimizer_agent (Pro)"]
        HotelAgent --> Optimizer
        Optimizer --> SelfEval["policy_self_eval_agent (Flash)"]
    end

    ExecAgent --> HitlGate["HITL Confirmation Hook (ToolContext.request_confirmation + HitlApprovalGate)"]
    HitlGate -->|"Approved"| Store["Persistent SQLite / Cloud Firestore Store"]
    Coord -.->|"Non-blocking asyncio task"| AsyncMem["AsyncMemoryConsolidator (PII-Scrubbed Preference Store)"]
    AsyncMem --> Store
```

---

## 2. AgentOps 95-Point Code Review Matrix Traceability

Every criterion from the assessment rubric is implemented as a first-class module with dedicated automated tests:

| Category | Criteria (Pts) | Concrete Implementation | Primary Files |
| :--- | :--- | :--- | :--- |
| **1. Tool & Interface Design (20)** | Comprehensive Tool Docstrings (5) | Full Google-style docstrings detailing purpose, usage rules, parameter specs, return schema, and recovery codes | `src/travel_rebooking_agent/tools/*.py` |
| | Descriptive Naming (5) | Domain-specific verbs/nouns (`fetch_flight_disruption_status`, `calculate_rebooking_cost_delta`, `commit_flight_rebooking`, `cancel_hotel_reservation_with_penalty`) | `src/travel_rebooking_agent/tools/*.py` |
| | Explicit JSON Schemas (5) | Strict Pydantic v2 `extra="forbid"` tool request/response models, ADK `output_schema=PolicySelfEvalOutput`, and JSON schema export helper | `src/travel_rebooking_agent/models/schemas.py`, `agents/orchestrator.py` |
| | Guided Error Handling (5) | Structured `ToolErrorResponse` via `ToolExecutionHelper` with `error_code`, `recovery_instructions`, `suggested_next_tool` | `src/travel_rebooking_agent/tools/errors.py`, `tools/helpers.py` |
| **2. Context & Memory (20)** | Robust System Instructions (5) | Constitutional prompts per agent defining persona, travel policy rules, injection defense, and refusal boundaries | `src/travel_rebooking_agent/prompts/constitution.py` |
| | History Compaction (5) | ADK `EventsCompactionConfig` on `App` + token-budget `HistoryCompactor` wired live into `SessionInteractionHelper` | `src/travel_rebooking_agent/memory/compaction.py`, `agents/session_helper.py`, `agents/app.py` |
| | Persistent Session State (5) | ADK `DatabaseSessionService` (`sqlite+aiosqlite`) + persistent `TravelMemoryStore` (`SqliteDatabaseHelper` + `TextSimilarityHelper`; Firestore ready in TF) | `src/travel_rebooking_agent/memory/persistent_store.py`, `memory/db_helper.py`, `agents/app.py` |
| | Async Memory Operations (5) | Background `asyncio` queue worker (`AsyncMemoryConsolidator`) consolidating traveler preferences post-turn without blocking responses | `src/travel_rebooking_agent/memory/async_consolidator.py` |
| **3. Orchestration & Logic (20)** | Multi-Agent Patterns (5) | ADK Coordinator (`LlmAgent`) + `SequentialAgent` + `ParallelAgent` + specialized execution & critic sub-agents | `src/travel_rebooking_agent/agents/orchestrator.py` |
| | Strategic Model Routing (5) | `ModelRouter` mapping task tiers (`PARALLEL_LOOKUP`, `SELF_EVAL`, `EXECUTION` -> `gemini-2.5-flash`; `COMPLEX_PLANNING` -> `gemini-2.5-pro`) | `src/travel_rebooking_agent/agents/model_router.py` |
| | Guardrails & Policy Plugins (5) | `PolicyGuardrailPlugin(BasePlugin)` (`before_model_callback`, `before_tool_callback`, `after_model_callback`) + `policy_self_eval_agent` | `src/travel_rebooking_agent/guardrails/policy_plugin.py` |
| | Human-in-the-Loop Hooks (5) | ADK `ResumabilityConfig(is_resumable=True)` + `ToolContext.request_confirmation()` + `HitlApprovalGate` on paid/penalty tools | `src/travel_rebooking_agent/guardrails/hitl.py`, `tools/booking_tools.py` |
| **4. Observability & Tracing (20)** | Structured JSON Logging (5) | `structlog` JSON processor pipeline with UTC ISO timestamps, log level, trace/span IDs, and PII scrubbing (zero `print` in library code) | `src/travel_rebooking_agent/observability/logging_config.py` |
| | Intent vs. Outcome Capture (5) | `ToolExecutionHelper` + `ObservabilityPlugin` + `IntentOutcomeTracker` logging paired `tool.intent` (pre-exec) and `tool.outcome` (post-exec) events without duplicates | `src/travel_rebooking_agent/observability/intent_outcome.py`, `tools/helpers.py` |
| | Distributed Tracing (5) | OpenTelemetry `TracerProvider` linking parent request spans -> sub-agent spans -> tool spans (OTLP Cloud Trace ready + in-memory test exporter) | `src/travel_rebooking_agent/observability/tracing.py` |
| | PII Redaction (5) | `PiiRedactor` scrubbing emails, phones, passports, cards, SSNs, and street addresses in logs & memory (optional Google Cloud DLP backend + local deterministic scrubber) | `src/travel_rebooking_agent/observability/pii_redactor.py` |
| **5. Infrastructure & CI/CD (15)** | Automated Evaluation Suites (5) | Golden dataset (`data/golden_eval_dataset.json`), ADK `.evalset.json`, regression runner (`evals/run_evals.py`), and `pytest` suite (`tests/`) | `evals/`, `tests/`, `data/golden_eval_dataset.json` |
| | Infrastructure as Code (5) | Parameterized Terraform (`infra/terraform/`) provisioning Cloud Run, Secret Manager, Artifact Registry, Firestore, IAM + `Dockerfile`, `Makefile`, GitHub Actions CI | `infra/terraform/`, `.github/workflows/ci.yml`, `Makefile` |
| | Secure Secret Management (5) | Zero hardcoded keys; `.env.example` placeholders only; `SecretProvider` loading from Google Cloud Secret Manager with safe local env fallback | `src/travel_rebooking_agent/config/secrets.py`, `.env.example` |

---

## 3. Strategic Model Routing Policy

| Sub-Agent | Task Complexity Tier | Default Model | Rationale |
| :--- | :--- | :--- | :--- |
| `travel_rebooking_coordinator` | `ROUTING_COORDINATION` | `gemini-2.5-flash` | Low-latency intent classification & delegation |
| `flight_options_agent` | `PARALLEL_LOOKUP` | `gemini-2.5-flash` | High-throughput tool calls & structured extraction |
| `lodging_policy_agent` | `PARALLEL_LOOKUP` | `gemini-2.5-flash` | Fast policy field extraction & check-in cutoff checks |
| `itinerary_optimizer_agent` | `COMPLEX_PLANNING` | `gemini-2.5-pro` | Multi-constraint trade-off reasoning (waivers, hotel no-show math, arrival windows, personal preferences) |
| `policy_self_eval_agent` | `SELF_EVAL` | `gemini-2.5-flash` | Fast checklist verification against budget, transparency, and policy rules |
| `booking_execution_agent` | `EXECUTION` | `gemini-2.5-flash` | Deterministic tool invocation strictly gated by HITL confirmation |

---

## 4. Data, Memory & Security Architecture

### 4.1 Synthetic Data Isolation
- All flights (`TP-402`, `TP-410`, `TP-412`, `TP-505`, `TP-610`), hotels (`HTL-9001`), reservations (`FLT-1001`), and traveler profiles (`traveler_001`) are loaded from `data/synthetic_travel_data.json` into a local SQLite database on initialization.
- Zero external airline/payment integrations and zero proprietary/internal endpoints.

### 4.2 Defense-in-Depth Security & PII Flow
1. **Ingress (`before_model_callback`):** Inspects incoming prompt content for prompt-injection signatures (e.g., policy override / confirmation bypass attempts) and blocks immediately.
2. **Tool Execution (`before_tool_callback` + `HitlApprovalGate`):** Enforces strict Pydantic schemas, policy spend ceiling (`MAX_AUTONOMOUS_BUDGET_USD`), and mandatory explicit human approval before any paid rebooking (`cost_delta_usd > 0`) or penalty cancellation (`penalty_usd > 0`).
3. **Logging & Memory Egress (`PiiRedactor`):** Every structlog event and every memory/preference write passes through `PiiRedactor` before hitting stdout or SQLite/Firestore. When `USE_CLOUD_DLP=true`, delegates inspection to Google Cloud DLP with automatic fallback to local deterministic regex scrubbers.
4. **Secret Injection (`SecretProvider`):** Fetches `GOOGLE_API_KEY` (when using Gemini API instead of Vertex AI ADC) via Google Cloud Secret Manager (`USE_SECRET_MANAGER=true`) or environment variables locally. Never reads or stores credentials in source code, Terraform state, or logs.

---

## 5. Deployment & Developer Operations

- **Local Testing (Zero API Key Needed):**
  ```bash
  pytest -v
  python -m evals.run_evals
  ```
- **ADK CLI & Interactive Runner (Requires configured `.env` or Vertex AI ADC):**
  ```bash
  cp .env.example .env
  # Fill placeholder credentials in local .env (gitignored)
  adk web src/travel_rebooking_agent
  ```
- **Cloud Provisioning (Terraform):**
  ```bash
  cd infra/terraform
  cp terraform.tfvars.example terraform.tfvars
  terraform init && terraform plan
  ```
