# LakeForge — End-to-End Modern Data Stack Lakehouse

**Author:** Ragada Rahmansyah  
**Architecture:** Incremental ELT · Custom DAG Orchestrator · Automated Data Quality Circuit Breaker · `sqlglot` AST Column-Level Lineage · Multi-Tenant Governance Catalog & Safe SQL Workbench

LakeForge is a zero-friction, production-grade **Modern Data Stack (MDS) Lakehouse** engineered in Python (`Polars`, `PyArrow`, `DuckDB`, `sqlglot`, `FastAPI`, `SQLAlchemy 2.0`) with an interactive **React + TypeScript Control Plane UI**. It runs 100% locally with real Hive-partitioned Parquet storage, atomic staging-to-commit writes, ACID metadata persistence, cryptographic append-only audit logging, and built-in chaos injection.

---

## Architecture Overview

```mermaid
flowchart LR
    GEN["Chaos & Synthetic Source Feed"] --> ING["Incremental High-Watermark Ingestion (Polars)"]
    ING -->|"Schema Registry + Row Contracts"| BRZ["Bronze Layer (Hive-Partitioned Parquet)"]
    ING -->|"Corrupt / Breaking Drift Rows"| DLQ["Dead Letter Queue (Quarantine Parquet)"]
    BRZ --> SIL["Silver Layer (DuckDB SQL: Dedup, SCD Type 2, FX Normalization)"]
    SIL --> QG{"Automated Quality Gate (Circuit Breaker)"}
    QG -->|"CRITICAL Failure"| HALT["Block Downstream Gold + Audit Ledger Entry"]
    QG -->|"PASS / WARN"| GLD["Gold Layer (Star Schema Facts, Dims & Executive Marts)"]
    GLD --> AST["sqlglot AST Column-Level Lineage & Blast Radius"]
    GLD --> UI["Control Plane UI & AST-Validated Read-Only SQL Workbench"]
```

---

## Key Senior Data Engineering Capabilities

1. **Incremental High-Watermark ELT & Schema Evolution (`ingestion_service.py`)**
   - ACID-persisted extraction cursors per `(tenant_id, source_table)`.
   - Declarative column contracts validating nulls, types, numeric bounds, and accepted domain values via Polars/PyArrow.
   - Schema Registry supporting `ADDITIVE_EVOLVE` (auto-registers `vN+1` with column diff), `STRICT`, and `QUARANTINE_DRIFT` policies.
   - **Dead Letter Queue (DLQ):** Invalid rows or breaking schema batches are isolated to `data_lake/tenant={id}/quarantine/` with exact error reason codes and an interactive Approve/Discard/Reprocess workflow.

2. **Medallion DuckDB SQL Engine & SCD Type 2 (`sql_models/`)**
   - **Silver:** Idempotent deduplication (`ROW_NUMBER()`), multi-currency USD normalization, payment settlement reconciliation, append-only inventory running-balance ledger, and **`silver.dim_customers_scd2`** (MD5 row hashing, `valid_from`/`valid_to`, `is_current`, `version_num`).
   - **Gold (OLAP Star Schema):** `dim_date`, point-in-time joined `fact_orders` (`order_ts >= valid_from AND order_ts < valid_to`), `fact_inventory_ledger`, `mart_revenue_daily`, and `mart_customer_ltv_cohorts`.
   - **Atomic Commits:** All Silver/Gold Parquet snapshots stage to `.tmp` and atomically swap via `os.replace`.

3. **Topological DAG Orchestrator & Quality Circuit Breaker (`orchestrator_service.py`, `quality_service.py`)**
   - Kahn's algorithm topological sort with cycle detection, per-task retries, and SLA breach tracking.
   - Evaluates PK uniqueness, SCD2 single-current-row invariant, orphan foreign keys, financial range checks, payment settlement gaps, and **statistical Z-score volume anomalies**.
   - Any `CRITICAL` failure trips the circuit breaker, freezing Gold BI marts on their last known-good snapshot.

4. **AST-Powered Column-Level Lineage & Blast Radius (`lineage_service.py`)**
   - Parses the actual DuckDB SQL transformation models with **`sqlglot`** (resolving multi-CTE projections and joins).
   - Computes full upstream provenance, PII propagation, and downstream Gold mart blast radius for any table or column (e.g., `bronze.orders.gross_amount -> silver.stg_orders.gross_amount_usd -> gold.fact_orders.gross_amount_usd -> gold.mart_revenue_daily.gross_revenue_usd`).

5. **Live GitHub REST API Connector & DORA Engineering Metrics (`github_extractor_service.py`)**
   - Extracts live Pull Requests and Commits from `https://api.github.com` (`POST /api/v1/pipelines/sync-github` or directly from the DAG Orchestrator UI).
   - Implements strict **anti-SSRF** repo validation & host pinning, HTTP `Link`-header pagination, `?since=` high-watermark incremental sync, conditional `ETag` (`304 Not Modified`) caching, and HTTP `429`/rate-limit exponential backoff.
   - Materializes `silver.stg_github_prs` (PR cycle/lead time in hours), `silver.dim_contributors_scd2` (SCD Type 2 contributor association history + PII email masking), and `gold.mart_dora_engineering_metrics` (PR throughput, merge rate %, median & average lead time, active core maintainers).

6. **Zero-Leak Security, Multi-Tenant Isolation & Immutable Audit Ledger**
   - **Zero Cross-Tenant Leak:** Every metadata query scopes by `tenant_id`, and every Lakehouse path is canonicalized within `data_lake/tenant={tenant_id}/`.
   - **Auth & RBAC:** Bcrypt (cost 12) password hashing, HS256 JWT with expiry, 4 roles (`admin`, `data_engineer`, `analytics_engineer`, `viewer`) with dynamic **PII masking** on `email`, `phone`, and `full_name`.
   - **AST-Validated SQL Workbench:** Uses `sqlglot` AST inspection before DuckDB execution to reject DDL/DML (`DROP`, `DELETE`, `COPY`, `ATTACH`), multi-statement injection, and host file reads (`read_parquet`, `read_csv`, `glob`).
   - **Cryptographic Append-Only Audit Ledger:** SHA-256 hash-chained `pipeline_audit_ledger` (no `UPDATE`/`DELETE`) with on-demand chain integrity verification.

---

## Quickstart

### 1. Environment Configuration
Copy `.env.example` to `.env` (never commit `.env` to Git):
```powershell
copy .env.example .env
```

### 2. Run Automated Test Suite (Idempotency, Chaos/DLQ, SCD2, Lineage & Security)
```powershell
.\.venv\Scripts\python.exe -m pytest tests -v
```

### 3. Launch Backend API + Control Plane UI
Either double-click `run_lakeforge.bat`, or run in two terminals:

**Terminal 1 — FastAPI + DuckDB Control Plane:**
```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

**Terminal 2 — React Control Plane UI:**
```powershell
cd frontend
npm run dev
```

Open **http://localhost:5173** (API Swagger docs at **http://127.0.0.1:8000/docs**).

### Demo RBAC Principals (Seeded Locally on Startup)

| Role | Tenant | Email | Password |
| :--- | :--- | :--- | :--- |
| **Admin** (Unmasked PII) | `tenant_alpha` | `admin@alpha.lakeforge.io` | `LakeForgeAdmin#2026` |
| **Data Engineer** (Masked PII) | `tenant_alpha` | `de@alpha.lakeforge.io` | `LakeForgeDE#2026` |
| **Analytics Engineer** | `tenant_alpha` | `ae@alpha.lakeforge.io` | `LakeForgeAE#2026` |
| **Viewer** (Gold-only SQL) | `tenant_alpha` | `viewer@alpha.lakeforge.io` | `LakeForgeViewer#2026` |
| **Admin (Isolated Tenant)** | `tenant_beta` | `admin@beta.lakeforge.io` | `BetaAdmin#2026` |
