"""Operational app for pharmacies: Counter view (seller) and Manager view (audit & vouchers).

Reads the dbt marts directly from DuckDB (read-only):  streamlit run app/app_counter.py
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import plotly.express as px
import streamlit as st

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "pharma_warehouse.duckdb"

st.set_page_config(page_title="Pharma Inventory · Counter", page_icon="💊", layout="wide")


@st.cache_data(ttl=300, show_spinner=False)
def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        return con.execute(sql, list(params)).df()
    finally:
        con.close()


if not DB_PATH.exists():
    st.error(f"{DB_PATH} does not exist. Run `make ingest` and `make dbt-build` first.")
    st.stop()

branches = query("select branch_id, branch_name from analytics.dim_branches order by 1")
names = dict(zip(branches.branch_id, branches.branch_name))
snapshot_date = query("select max(snapshot_date) as d from analytics.mart_counter_traffic_light")["d"].iloc[0]

st.title("💊 Pharma Inventory · Ghost stock & vouchers")
st.caption(f"Stock snapshot as of **{pd.Timestamp(snapshot_date):%Y-%m-%d}** · system stock vs. estimated real stock")

tab_counter, tab_manager = st.tabs(["🔎 Counter Lookup", "📋 Audit & Vouchers Panel"])

# ───────────────────────────── Tab 1: Counter ─────────────────────────────
with tab_counter:
    c1, c2 = st.columns([1, 3])
    my_branch = c1.selectbox("My branch", branches.branch_id, format_func=lambda i: names[i])
    text = c2.text_input("Brand name or active ingredient", placeholder="E.g.: ibuprofen, tafirol, clonazepam…")

    if not text.strip():
        st.info("Type a brand name or an active ingredient to check the other branches.")
    else:
        pattern = f"%{text.strip()}%"
        prods = query(
            """select product_code, brand_name, active_ingredient from analytics.dim_products
               where brand_name ilike ? or active_ingredient ilike ? order by active_ingredient, brand_name limit 200""",
            (pattern, pattern),
        )
        if prods.empty:
            st.warning("No results.")
        else:
            indexed = prods.set_index("product_code")
            sel = st.selectbox(
                f"{len(prods)} product(s) found",
                prods.product_code,
                format_func=lambda c: f"{indexed.loc[c, 'brand_name']}  ·  {indexed.loc[c, 'active_ingredient'].title()}",
            )
            df = query(
                """select branch_name as "Branch", branch_id, system_stock as "System Stock",
                          estimated_real_stock as "Estimated Real Stock", reliability_level as "Traffic Light",
                          last_sale as "Last Sale", ghost_stock_score as "Score",
                          seller_action as "Recommended Action", reasons as "Reasons"
                   from analytics.mart_counter_traffic_light where product_code = ? order by branch_id""",
                (int(sel),),
            )
            own = df[df.branch_id == my_branch].iloc[0]
            others = df[df.branch_id != my_branch].drop(columns="branch_id")

            k1, k2 = st.columns(2)
            k1.metric(f"Stock at {names[my_branch]} (system)", int(own["System Stock"]))
            k2.metric("Own estimated real stock", int(own["Estimated Real Stock"]))

            st.subheader("Other branches")
            st.dataframe(others, hide_index=True, width="stretch",
                         column_config={"Last Sale": st.column_config.DateColumn(format="YYYY-MM-DD"),
                                        "Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d")})

            ingredient = indexed.loc[int(sel), "active_ingredient"]
            alt = query(
                """select p.brand_name as "Alternative", p.laboratory as "Laboratory",
                          min(case when s.branch_id = ? then s.system_stock end) as "My Branch Stock",
                          count(*) filter (where s.branch_id <> ? and s.reliability_level like '🟢%') as "Branches 🟢",
                          count(*) filter (where s.branch_id <> ? and s.reliability_level like '🟡%') as "Branches 🟡"
                   from analytics.mart_counter_traffic_light s join analytics.dim_products p using (product_code)
                   where p.active_ingredient = ? and p.product_code <> ?
                   group by 1, 2 order by 4 desc, 3 desc""",
                (my_branch, my_branch, my_branch, ingredient, int(sel)),
            )
            if not alt.empty:
                st.subheader(f"Alternatives with the same active ingredient ({ingredient.title()})")
                st.dataframe(alt, hide_index=True, width="stretch")

# ───────────────────────────── Tab 2: Manager ─────────────────────────────
with tab_manager:
    f1, f2 = st.columns([1, 1])
    branch_filter = f1.selectbox("Branch", [0] + list(branches.branch_id), format_func=lambda i: "All" if i == 0 else names[i], key="branch_mgr")
    days = f2.slider("KPI period (days)", 7, 365, 90)

    kpi = query(
        """select sum(rescued_sales_amount) as rescued, sum(total_orders) as orders,
                  sum(rejected_no_stock_orders) as rejections, sum(avoidable_rejections) as avoidable,
                  sum(total_wait_minutes) * 1.0 / sum(total_orders) as wait
           from analytics.fct_cart_efficiency
           where metric_date > (select max(metric_date) from analytics.fct_cart_efficiency) - ? * interval 1 day
             and (? = 0 or requesting_branch = ? or supplying_branch = ?)""",
        (days, branch_filter, branch_filter, branch_filter),
    ).iloc[0]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Sales rescued by vouchers", f"$ {kpi.rescued or 0:,.0f}")
    m2.metric("Cart rejections", f"{int(kpi.rejections or 0):,}", f"{(kpi.rejections or 0) / max(kpi.orders or 1, 1):.1%} of orders", delta_color="off")
    m3.metric("% avoidable rejections", f"{(kpi.avoidable or 0) / max(kpi.rejections or 1, 1):.1%}",
              help="Rejections the traffic light (score ≥ 30) would have flagged before the order was loaded.")
    m4.metric("Avg cart wait", f"{kpi.wait or 0:.1f} min")

    wait = query(
        """select s.branch_name as "Requesting branch",
                  sum(total_wait_minutes) * 1.0 / sum(total_orders) as "Avg minutes"
           from analytics.fct_cart_efficiency c join analytics.dim_branches s on s.branch_id = c.requesting_branch
           where metric_date > (select max(metric_date) from analytics.fct_cart_efficiency) - ? * interval 1 day
           group by 1 order by 1""",
        (days,),
    )
    st.plotly_chart(px.bar(wait, x="Requesting branch", y="Avg minutes", title="Average cart response time by branch", text_auto=".1f"), width="stretch")

    aud = query("select * from analytics.mart_audit_and_pending_vouchers where (? = 0 or branch_id = ?)", (branch_filter, branch_filter))
    st.subheader("Pending vouchers")
    vouchers = aud[aud.item_type.isin(["PENDING_VOUCHER", "SALE_WITHOUT_VOUCHER"])].copy()
    vouchers["Counterpart branch"] = vouchers.counterpart_branch_id.map(names)
    vouchers = vouchers.rename(columns={"branch_name": "Responsible branch", "item_type": "Type", "reference": "Voucher / Ticket",
                                        "brand_name": "Product", "units": "Units", "hours_open": "Hours open",
                                        "miscalibrates_stock_today": "Miscalibrates stock today", "recommended_action": "Action"})
    cols_v = ["Responsible branch", "Type", "Voucher / Ticket", "Product", "Units", "Counterpart branch", "Hours open", "Miscalibrates stock today", "Action"]
    vouchers = vouchers.sort_values(["Miscalibrates stock today", "Hours open"], ascending=False)[cols_v]
    st.dataframe(vouchers, hide_index=True, width="stretch", height=320)
    st.download_button("⬇️ Download pending vouchers (CSV)", vouchers.to_csv(index=False).encode("utf-8-sig"), "pending_vouchers.csv", "text/csv")

    st.subheader("Priority physical count (Top 15 per branch)")
    count_list = aud[aud.item_type == "PHYSICAL_COUNT"].rename(
        columns={"branch_name": "Branch", "priority_rank": "Priority", "brand_name": "Product", "system_stock": "System Stock",
                 "estimated_real_stock": "Estimated Real Stock", "ghost_stock_score": "Score", "reliability_level": "Traffic Light",
                 "recommended_action": "Reason / Action"}
    )[["Branch", "Priority", "Product", "System Stock", "Estimated Real Stock", "Score", "Traffic Light", "Reason / Action"]].sort_values(["Branch", "Priority"])
    st.dataframe(count_list, hide_index=True, width="stretch", height=320)
    st.download_button("⬇️ Download count list (CSV)", count_list.to_csv(index=False).encode("utf-8-sig"), "priority_physical_count.csv", "text/csv")
