# IT Procurement Intelligence Platform

**End-to-end automated software and hardware procurement** — from an invoice landing in a folder to a signed contract and matched payment. AI handles document ingestion, tax verification, and risk checks; humans step in only for approvals, signatures, and exceptions.

![Python](https://img.shields.io/badge/Python-FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-3178C6?logo=react&logoColor=white)
![Kafka](https://img.shields.io/badge/Kafka-Redpanda-E2231A?logo=apachekafka&logoColor=white)
![Temporal](https://img.shields.io/badge/Workflows-Temporal-000000)
![ML](https://img.shields.io/badge/ML-PaddleOCR%20·%20LayoutLMv3%20·%20scikit--learn-F7931E)
![Docker](https://img.shields.io/badge/Runs%20on-Docker%20Compose-2496ED?logo=docker&logoColor=white)

> **Project Context:** Student team prototype (Fractal Analytics, 2026–27) — fully functional and tested end to end.

---

## The Problem

Enterprise procurement is typically a slow chain of manual hand-offs: retyping invoices, chasing approvals over email, drafting contracts, waiting on signatures, and eyeballing three-way matches. That friction slows down routine purchases and makes high-impact risks — fraudulent invoices, altered bank accounts, and sanctioned or unreliable vendors — easy to miss.

## End-to-End Workflow

```mermaid
flowchart LR
    A["Invoice or Quote<br/>Upload · Email · Folder"] --> B["Document AI<br/>OCR · Classify · Extract"]
    B --> C["Vendor Due Diligence<br/>Match · Risk Score · Bank Guard"]
    C --> D["Purchase Request"]
    D --> E{"Spend-Tier<br/>Approval"}
    E --> F["Contract<br/>Generate & Send to Sign"]
    F --> G["Signed → Ordered"]
    G --> H["Goods / Licenses<br/>Received"]
    H --> I["3-Way Invoice<br/>Match"]
```

Every transition is automated. Human intervention is reserved for approvals, e-signatures, delivery confirmations, and low-confidence exceptions.

---

## System Architecture

Five specialized services share a single PostgreSQL database and coordinate asynchronously over **Kafka** using a transactional outbox pattern (ensuring state changes and events commit atomically) with automatic retries and a dead-letter queue. Long-running processes run on **Temporal** to survive service restarts.

```mermaid
flowchart TB
    U(["Browser"]) --> N["nginx Gateway + React App"]
    N --> D["Document & Vendor Agent"]
    N --> P["Approval & Inventory Agent"]
    N --> C["Contract & Risk Agent"]
    N --> M["Notification Agent"]
    N --> S["Auth Service"]

    D <-->|Events| K[("Kafka / Redpanda")]
    P <-->|Events| K
    C <-->|Events| K
    M <-->|Events| K

    D --- DB[("PostgreSQL")]
    P --- DB
    C --- DB
    M --- DB
    S --- DB

    P --- T["Temporal<br/>Approval & Renewal Workflows"]
    C --- T
    D --- O[("MinIO Object Storage")]
```

| Service | Core Responsibilities |
| :--- | :--- |
| **Document & Vendor** | Ingests files via upload, email, or watched folders; virus-scans, deskews, and extracts PDFs/scans (Docling, PaddleOCR, LayoutLMv3 cross-check); classifies invoices, POs, and quotes; converts foreign currency to INR; validates GST and signed e-invoice QRs; reconciles GSTR-2B; onboards and deduplicates vendors. |
| **Approval & Inventory** | Enforces spend-tier routing, department budgets, and separation of duties; manages the IT catalog and sealed-bid RFQs; tracks software licenses, hardware stock, partial deliveries, and reorder triggers; performs 3-way matching; calculates TDS and MSME 45-day payment deadlines. |
| **Contract & Risk** | Generates contracts, extracts clauses via Legal-BERT, collects e-signatures, and tracks notice deadlines and obligations (SLA credits, seat limits, warranties); screens vendors against sanctions lists; evaluates vendor risk with a deterministic 100-point scorecard and enforces fail-closed clearance. |
| **Notification** | Converts system events into customizable emails and an in-app activity feed; notification badges count only unread, high-priority items. |
| **Auth** | Manages user accounts, RBAC roles, and live-editable business rules. |

---

## Key Capabilities & Benchmarks

| Capability | Implementation & Verified Metrics |
| :--- | :--- |
| **Document AI** | Positional table-row parsing and total cross-checking lifted sample scanned invoice extraction confidence from **0.50 → 0.93**. |
| **Auditable Risk Scoring** | Deterministic 100-point vendor scorecard with exact historical replay. Passes 25 red-team profiles and ranks synthetic incidents at **ROC-AUC 0.738** (outperforming the retired ML model at 0.715). |
| **Contract Clause Extraction** | Legal-BERT evaluated on 102 held-out, lawyer-annotated contracts achieved **F1 0.85 / 0.80 / 0.91** (renewal / notice / expiry) vs. **0.50 / 0.19 / 0.02** for the legacy regex engine (retained as fallback). |
| **Fraud & Compliance Controls** | Dual-control approval for bank-detail changes; look-alike vendor name detection; screening against 25,000 sanctioned entities; automatic invoice holds until bank details are verified. |
| **Separation of Duties** | Strict enforcement preventing any user — including admins — from approving their own requests. |
| **Bulk Approvals & Mandates** | Approvers can batch-approve small, cleared, in-budget requests within strict count, item, and total caps. Finance can enable a revocable 90-day standing signing mandate for these batches *(off by default; internal authorization record only, not a legal e-signature; vendor-linked requests currently excluded)*. |
| **Indian Tax Compliance** | Automated GST split, rate, and arithmetic checks; offline signed e-invoice QR verification; reverse-charge handling for imported SaaS; GSTR-2B reconciliation; TDS tracking; MSME 45-day deadline alerts *(rates subject to CA confirmation)*. |
| **Observability & Control Panel** | End-to-end correlation IDs across logs and events (Grafana + Loki). Unified admin panel to inspect Input/Processed/Failed queues, live events, approval queues, contract PDFs (*Pending* vs. *Complete*), and email templates without code deployments. |
| **Test Coverage** | **1,330 unit tests** across six services, plus full gateway E2E suites: Invoice Lifecycle (**71/71**), GST (**44/44**), Risk (**49/49**), Assistant (**20/20**), and Demo (**28/28**). |

---

## Vendor Risk & Clearance Architecture

Vendor risk is evaluated by a pure, deterministic ruleset engine paired with a fail-closed, purpose-aware clearance gateway.

```mermaid
flowchart TD
    subgraph DataCollection["Phased Data Collection"]
        P0["Phase 0: Local DB & Country Checks"]
        P1["Phase 1: Format & Check-Digit Validation"]
        P2["Phase 2: External APIs via Circuit Breaker"]
        P0 --> P1 --> P2
    end

    subgraph ScorecardEngine["Deterministic Scorecard Engine"]
        Ruleset["Ruleset V2: 100 Integer Points"]
        Evaluator["Pure Rules Evaluator (Zero ML / Network)"]
        Ruleset --> Evaluator
    end

    subgraph ClearanceGateway["Fail-Closed Clearance Gateway"]
        Clearance["GET /vendors/{id}/clearance"]
        PettyCheck{"Petty Exception?<br/>≤ ₹50,000 and Petty Tier"}
        DecisionCheck{"Admin / Human<br/>Risk Acceptance?"}
    end

    DataCollection --> Evaluator
    Evaluator --> Clearance
    Clearance --> PettyCheck
    Clearance --> DecisionCheck
    PettyCheck -->|Yes| Cleared["Cleared = True"]
    DecisionCheck -->|Approved| Cleared
```

### Design Principles

1. **100-Point Deterministic Allocation**
    - Points are strictly integer values distributed across **Identity (39)**, **Performance (35)**, **Cyber (17)**, **Company Standing (6)**, and **Reputation (3)**.
    - **Bands:** Low (`0–24`), Medium (`25–49`), High (`50–100`). Hard overrides lock the band to **High**.

2. **Rating Status Contract (No False Lows)**
    - `not_rated`: 0% assessed due diligence share (score is `None`, band is `Unrated`).
    - `provisional`: Incomplete due diligence (`< 100%` share or missing tier-required checks). **A vendor with missing checks can never appear Low:** scores in `0–24` are forced to `Unrated`; scores in Medium/High are reported with `points_is_lower_bound = True`.
    - `assessed`: 100% assessed share with all tier-required signals satisfied (`assessed` or `not_applicable`).

3. **Purpose-Aware, Fail-Closed Clearance (`GET /vendors/{id}/clearance`)**
    - Downstream services never inspect `risk_band == 'Low'` directly; all purchase, contract, and payment flows must query `/clearance`.
    - **Activation Deadlock Prevention:** `purpose=activation` accepts `vendor.status in ('onboarding', 'active')` so vendors can clear due diligence before activation. `purpose in ('purchase', 'contract')` strictly requires `vendor.status == 'active'`.
    - Unscored vendors or unreachable endpoints always fail closed (`cleared=false`).

4. **Petty Exception & Non-Remediable Overrides**
    - Routine low-value purchases (`≤ ₹50,000`) with **petty**-tier vendors can clear provisionally (`cleared_under_petty_exception`) if no hard override or pending sanctions review exists.
    - **Non-remediable overrides** (sanctions match `R-SAN-01`, prohibited jurisdiction `R-JUR-01`) cannot be overridden by admins and permanently block contract signing. Both `/clearance` and contract signing share a single decision function (`clearance.py`). See [docs/index.html#risk](docs/index.html#risk) for red-team results and limits.

5. **Foreign Vendors**
    - `vendor.country` (ISO 3166-1 alpha-2) is mandatory at onboarding with no default.
    - Foreign entities trigger `R-GST-04` and `R-BNK-04` (`not_applicable`, 0 pts, 0 potential). *Accepted limitation:* Foreign vendors have a lower attainable point ceiling until foreign registry integrations are added.

6. **Circuit Breaker & Fast-Fail Execution**
    - External collectors (ClearTax, OpenCorporates, SecurityTrails, HaveIBeenPwned, NewsAPI) are wrapped in a sliding-window circuit breaker: 3 failures in 5 minutes opens the circuit for 15 minutes before a `HALF-OPEN` probe.
    - Non-remediable blocks immediately short-circuit Phase 2 external calls (`skipped_nonremediable_override`).

7. **Models Produce Observations, Never Points**
    - ML models (Legal-BERT, PaddleOCR, LayoutLMv3, NER) output structured observations (labels, entities, confidence scores) — never risk points. The risk evaluator contains zero ML inference or network I/O, guaranteeing deterministic audit replay.

8. **Signing Mandates Disclaimer**
    - Automated contract signing under a 90-day standing finance mandate produces a sealed PDF internal authorization record. Legal validity as an electronic signature with external counterparties or regulators must be confirmed with legal/finance counsel.

---

## Operational Hardening & Dual-Control

### Local HIBP Breach Catalogue
- **Zero Per-Vendor API Calls:** The verified Have I Been Pwned catalogue is synced locally into PostgreSQL (`breach_catalogue`, `breach_catalogue_meta`) with SHA-256 verification, eliminating HTTP 403 bot blocks and HTTP 429 rate limits.
- **Sync & Air-Gapped Support:** Refreshed daily via Temporal (`workflows/breach_catalogue_refresh.py`) with a FastAPI lifespan `asyncio` fallback and manual JSON import (`POST /admin/breach-catalogue/import`).
- **Deterministic Matching & Dual Control:** Matches strictly by domain/subdomain (`domain_match`) or fuzzy name (`name_candidate`, `token_set_ratio >= 85%`, rejecting short/common words `<= 4` chars). Candidate matches require confirmation via `POST /vendors/{id}/risk/breach-review` with strict reviewer separation (`reviewer != onboarder`; returns HTTP 403 otherwise).
- **Attribution:** Displays *"Breach data from Have I Been Pwned"* (CC BY 4.0) wherever breach scores appear.

### Offline GST Validation & Identity Matching
- **Structural Validation:** Verifies 15-character format, valid state codes (`01–37`), ISO/IEC 7064 Mod 11,10 check digits, and PAN entity-type consistency (e.g., 4th character `C` for Company, `P` for Individual).
- **Fuzzy Name Scoring (Capped at 20 pts):** Legal and trade names are compared via RapidFuzz:
  - `>= 90%` (Exact): `0 pts` (`R-GST-06`)
  - `75–89%` (Close): `4 pts` (`R-GST-07`) — flagged for independent compliance review (`POST /vendors/{id}/risk/gst-review`, `reviewer != onboarder`)
  - `< 75%` (Mismatch): `12 pts` (`R-GST-09`)
- **Honest Offline States:** When live verification is disabled, signals evaluate cleanly to `not_checked` / `not_assessed` without fabricated demo states.

### Transparent Scorecard UI & Direct Telemetry
- **Explicit Arithmetic:** Displays exact score composition:
  ```text
  Total = {assessed} assessed + {due_diligence_potential} due-diligence potential points = {maximum} maximum
  ```
- **Actionable Explanations:** Incomplete mandatory checks trigger explicit safety notices naming each blocking signal. Every narrative line is prefixed with its check label, group headers show completion ratios (`{completed} of {applicable} checks completed; up to {potential} points may be added`), and bare `"—"` placeholders are replaced with contextual guidance.
- **Direct TLS Telemetry:** Uses live TLS probe data (`web.cert_valid`, `web.tls_version`, `web.cert_days_left`, `web.hsts`) instead of synthetic SSL grades.
- **Certification Waivers:** Critical/High-tier vendors require ISO 27001 or SOC 2 reports. Time-bound admin waivers (up to 12 months) are tracked via `POST /vendors/{id}/risk/cert-waiver` under dual control (`R-CRT-07`).

### Multi-File & Recursive Batch Uploads
- **Session-Backed Processing:** Managed via `upload_batches` and `upload_batch_files` with endpoints to create (`POST /batches`), monitor (`GET /batches/{id}`), cancel (`POST /batches/{id}/cancel`), retry (`POST /batches/{id}/retry`), and export audit logs (`GET /batches/{id}/report.csv`).
- **Validation & Safety:** Enforces a 100-page limit per PDF and verifies file magic bytes (`%PDF-` for PDF, `PK\x03\x04` for DOCX, `II*\x00` / `MM\x00*` for TIFF) to block spoofed extensions.
