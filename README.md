# Pharma Inventory & Voucher Reconciliation Analytics

An Analytics Engineering pipeline (Python → DuckDB → dbt → Streamlit) that reconciles the **internal voucher** circuit across a 5-pharmacy chain, detects **ghost stock** before the seller promises a product, and produces daily **physical audit** lists.

## The problem at the counter

When Branch A is out of a medicine, the seller checks the POS theoretical stock at the other branches:

| Situation | What really happens | Consequence |
|---|---|---|
| **Critical zone** (`theoretical_stock` 1–3) | Ghost boxes: scanning errors, undeclared shrinkage, reservations | The seller promises something that does not exist |
| **Internal order cart** | B rejects for lack of physical stock (`rejected_no_stock`) and, in the rush, **does not adjust stock to 0** | The ghost stays visible to every other branch |
| **Cross-branch invoicing + voucher** | A invoices (goes to `-1`), requests the voucher from B, the customer picks up with a photo of the ticket. When the voucher is closed both stocks offset each other | If B hands over the box and **never closes the voucher**, A stays at `-1` and B at a non-existent `+1` |

## Architecture

```mermaid
flowchart LR
    subgraph ING[Ingestion · Python]
        G[generate_and_load_pharma.py<br/>seed=42 · 365 days]
    end
    subgraph RAW[DuckDB · raw schema]
        R1[product_master]
        R2[counter_sales]
        R3[cart_orders]
        R4[internal_vouchers]
        R5[daily_branch_stock]
    end
    subgraph STG[dbt · staging · views]
        S1[stg_products]
        S2[stg_sales]
        S3[stg_cart_orders]
        S4[stg_internal_vouchers]
        S5[stg_daily_stock]
    end
    subgraph INT[dbt · intermediate · incremental]
        I1[int_voucher_reconciliation]
        I2[int_stock_rotation_metrics]
    end
    subgraph MART[dbt · marts · analytics schema]
        M0[dim_products]
        M1[fct_branch_sales]
        M2[fct_cart_efficiency]
        M3[mart_counter_traffic_light]
        M4[mart_audit_and_pending_vouchers]
    end
    APP[Streamlit<br/>Counter + Manager]

    G --> R1 & R2 & R3 & R4 & R5
    R1 --> S1
    R2 --> S2
    R3 --> S3
    R4 --> S4
    R5 --> S5
    S2 & S4 & S3 & S1 --> I1
    S5 & S2 & S3 & S4 --> I2
    S1 --> M0
    S2 & M0 --> M1
    S3 & I1 & I2 & M0 --> M2
    I2 & M0 --> M3
    M3 & I1 --> M4
    M2 & M3 & M4 --> APP
```

## How to run

```bash
make setup        # create .venv and install dependencies (once)
make all          # ingest + dbt deps + dbt build (69 nodes: seed, models and tests)
make app          # http://localhost:8501
```

Individual targets: `make ingest`, `make dbt-deps`, `make dbt-build`, `make clean`.
`profiles.yml` uses the relative path `../data/pharma_warehouse.duckdb`, so no environment variables are needed.

## Synthetic data (`raw`)

The generator simulates operations day by day (physical stock, ghost stock and voucher distortion), is deterministic (`seed=42`) and runs in ~1 s:
~59,000 tickets, 300 Argentine pharmaceutical products (active ingredient, presentation, laboratory), 5 branches, ~7,000 cart orders, ~5,200 vouchers and 547,500 daily stock snapshots.
Injected anomalies (printed when the load finishes):

- Critical zone: **~35%** of orders end as `rejected_no_stock`; in 70% of those rejections stock is not adjusted to 0 until a later count.
- **15%** of vouchers stay `pending_close` (`-q` at the invoicing branch, phantom `+q` at the delivering one).
- ~3% of cross-branch sales are invoiced without issuing a voucher.

## dbt modeling

- **staging** (views): typing and cleaning (normalized active ingredient), `response_time_minutes`, `is_critical_zone`, `hours_open`.
- **intermediate** (incremental, 3-day lookback):
  - `int_voucher_reconciliation` → `balanced_ok` / `voucher_pending_close` / `sale_without_voucher`. Also reprocesses vouchers that close late.
  - `int_stock_rotation_metrics` → window functions (`LAG`, `MAX/SUM … ROWS BETWEEN n PRECEDING`): `days_since_last_sale`, `cart_rejections_last_15d`, `units_committed_pending_vouchers`, `estimated_real_stock = greatest(0, theoretical_stock - committed)`. It reads 60 days of history so windows are correct on every incremental run (verified: full-refresh and incremental give identical results).
- **marts**: `mart_counter_traffic_light` (0–100 score via the `calculate_ghost_stock_score` macro), `mart_audit_and_pending_vouchers`, `fct_cart_efficiency`, `fct_branch_sales`, `dim_products`.
- **tests**: generic (`dbt_utils`, `dbt_expectations`) and domain tests: `assert_closed_vouchers_balance_stock`, `assert_no_psychotropics_without_prescription`.

### Ghost-stock score

| Rule | Points |
|---|---|
| Cart rejection (15 d) without a later inventory adjustment | +45 |
| Stock 1–3 and no sales for > 20 d (high rotation) / > 45 d (medium) | +35 |
| Units in pending vouchers consuming theoretical stock | +30 |
| Confirmed sales in the last 48 h | −30 |

`≥ 60` 🔴 probable ghost stock · `30–59` 🟡 medium risk (phone first) · `< 30` 🟢 reliable.

## Design decisions worth knowing

- **Reproducible reference time:** instead of `current_timestamp`, `hours_open` uses the `reference_now()` macro, which reads the `as_of_ts` var (`2026-12-06`, end of the dataset). With `--vars '{as_of_ts: null}'` it falls back to `current_timestamp`.
- **Voucher validity (45 days):** after that, an open voucher is assumed to have been regularized by a physical count; it stays open administratively and is listed as "close administratively".
- **No stock in system (`≤ 0`):** shown as ⚪ in the traffic light, before the score is applied.
- **Avoidable rejections (KPI):** rejected orders whose previous-day score was already ≥ 30.
- All dbt output goes to the `analytics` schema (`generate_schema_name` macro).
- The app opens DuckDB read-only; do not run `dbt build` while another process holds the file open.

## Layout

```text
ingestion/   generator + load to raw        dbt_pharma/  seeds, models, macros, tests
app/         Streamlit                      .github/     CI (dbt build + second incremental run)
```
