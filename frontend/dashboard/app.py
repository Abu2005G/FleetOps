"""FleetOps dashboard. Talks to the API only (never the DB directly).

Run:  streamlit run frontend/dashboard/app.py     (API_URL defaults to http://127.0.0.1:8000)
"""
from __future__ import annotations

import os
from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

API = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")

# Reference palette (validated): categorical slots, one sequential hue, reserved status colours.
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
INK, INK2, GRID = "#191919", "#666666", "#e7e7e7"
STATUS = {"HIGH": "#dc3c3d", "MEDIUM": "#f18a59", "LOW": "#0aac23"}
LEVEL_ICON = {"HIGH": "▲ High", "MEDIUM": "● Medium", "LOW": "▼ Low"}

st.set_page_config(page_title="FleetOps", page_icon="🚚", layout="wide")
st.markdown("""<style>
  .block-container {padding-top: 1.6rem; padding-bottom: 2rem;}
  [data-testid="stMetricValue"] {font-size: 1.7rem;}
  .tile {border:1px solid #e7e7e7; border-radius:8px; padding:12px 16px; background:#fff;}
  .tile .lbl {color:#666; font-size:.85rem;} .tile .val {font-size:1.6rem; font-weight:600; color:#191919;}
  .chip {display:inline-block; padding:1px 8px; border-radius:10px; color:#fff; font-size:.8rem; font-weight:600;}
</style>""", unsafe_allow_html=True)


# ------------------------------------------------------------------ API client
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _call(method: str, path: str, params=None, json=None):
    try:
        r = requests.request(method, f"{API}{path}", params=params, json=json, timeout=60)
    except requests.ConnectionError:
        raise ApiError(0, "API_UNREACHABLE", f"Cannot reach the API at {API}. Is uvicorn running?") from None
    if r.status_code >= 400:
        try:
            e = r.json()["error"]
            raise ApiError(r.status_code, e["code"], e["message"])
        except (ValueError, KeyError):
            raise ApiError(r.status_code, "HTTP_ERROR", r.text[:300]) from None
    return r.json()


@st.cache_data(ttl=15, show_spinner=False)
def get(path: str, params: tuple = ()):
    return _call("GET", path, params=list(params))


def write(method: str, path: str, json=None):
    out = _call(method, path, json=json)
    get.clear()  # any write invalidates every cached read
    return out


def show_error(e: ApiError) -> None:
    st.error(f"**{e.code}** — {e.message}")


# ------------------------------------------------------------------ chart helpers
def style(fig: go.Figure, height: int = 320, legend: bool = False) -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=8, r=8, t=8, b=8), plot_bgcolor="#fff", paper_bgcolor="#fff",
        font=dict(color=INK2, size=12), showlegend=legend, hoverlabel=dict(bgcolor="#fff", font_color=INK),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, font=dict(color=INK2)),
        bargap=0.25,
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID, tickfont=dict(color=INK2))
    fig.update_yaxes(gridcolor=GRID, zeroline=False, tickfont=dict(color=INK2))
    return fig


def hbar(df: pd.DataFrame, x: str, y: str, fmt: str, colors=None, height=None, hover_extra: str = "") -> go.Figure:
    fig = go.Figure(go.Bar(
        x=df[x], y=df[y], orientation="h", marker=dict(color=colors or BLUE, line=dict(color="#fff", width=2),
                                                        cornerradius=4),
        text=[fmt.format(v) if pd.notna(v) else "—" for v in df[x]], textposition="outside",
        textfont=dict(color=INK2), cliponaxis=False,
        hovertemplate=f"<b>%{{y}}</b><br>{x.replace('_', ' ')}: %{{x}}{hover_extra}<extra></extra>",
    ))
    fig.update_yaxes(autorange="reversed", gridcolor="rgba(0,0,0,0)")
    xmax = pd.to_numeric(df[x], errors="coerce").max()
    fig.update_xaxes(showgrid=True, gridcolor=GRID, range=[0, (xmax if pd.notna(xmax) and xmax > 0 else 1) * 1.22])
    return style(fig, height or max(220, 30 * len(df) + 40))


def tile(label: str, value, help_text: str = "") -> str:
    return f'<div class="tile" title="{help_text}"><div class="lbl">{label}</div><div class="val">{value}</div></div>'


def fmt_num(v, suffix: str = "", nd: int = 0) -> str:
    if v is None:
        return "—"
    return f"{v:,.{nd}f}{suffix}"


# ------------------------------------------------------------------ header + filters
try:
    meta = get("/meta")
except ApiError as e:
    st.title("FleetOps")
    show_error(e)
    st.stop()

st.markdown("## 🚚 FleetOps — Logistics & Delivery Intelligence")
st.caption(f"Reference date for overdue/pending: **{meta['as_of']}** · API: `{API}`")

dmin = date.fromisoformat(meta["date_range"]["min"]) if meta["date_range"]["min"] else date.today() - timedelta(days=90)
dmax = date.fromisoformat(meta["date_range"]["max"]) if meta["date_range"]["max"] else date.today()
agent_names = {a["agent_id"]: f"{a['agent_id']} · {a['name']}" for a in meta["agents"]}

fc = st.columns([1.4, 1, 1, 1.2, 1.2])
dr = fc[0].date_input("Shipment date range", (dmin, dmax), min_value=dmin, max_value=max(dmax, date.today()))
src = fc[1].multiselect("Source city", meta["cities"])
dst = fc[2].multiselect("Destination city", meta["cities"])
ags = fc[3].multiselect("Delivery agent", list(agent_names), format_func=lambda a: agent_names[a])
sts = fc[4].multiselect("Shipment status", meta["statuses"])

params: list[tuple[str, str]] = []
if isinstance(dr, (tuple, list)) and len(dr) == 2:
    params += [("date_from", dr[0].isoformat()), ("date_to", dr[1].isoformat())]
params += [("source_city", c) for c in src] + [("destination_city", c) for c in dst]
params += [("agent_id", a) for a in ags] + [("status", s) for s in sts]
P = tuple(params)

tabs = st.tabs(["Overview", "Analytics", "Risk monitoring", "Shipments", "Data pipeline"])

# ================================================================== OVERVIEW
with tabs[0]:
    try:
        ov = get("/analytics/overview", P)
        trends = pd.DataFrame(get("/analytics/trends", P))
        dist = pd.DataFrame(get("/analytics/status-distribution", P))
    except ApiError as e:
        show_error(e); st.stop()
    c = st.columns(4)
    c[0].markdown(tile("Total shipments", fmt_num(ov["total_shipments"])), unsafe_allow_html=True)
    c[1].markdown(tile("Successful deliveries", fmt_num(ov["successful_deliveries"])), unsafe_allow_html=True)
    c[2].markdown(tile("Delayed shipments", fmt_num(ov["delayed_shipments"]),
                       "Delivered after the expected date"), unsafe_allow_html=True)
    c[3].markdown(tile("Average delivery cost", "₹" + fmt_num(ov["avg_delivery_cost"], nd=2)), unsafe_allow_html=True)
    st.write("")
    c = st.columns(5)
    c[0].metric("Delivery success rate", fmt_num(ov["delivery_success_rate"], "%", 1), help="Delivered ÷ total × 100")
    c[1].metric("On-time rate", fmt_num(ov["on_time_rate"], "%", 1), help="Delivered on/before expected ÷ delivered")
    c[2].metric("Avg delivery time", fmt_num(ov["avg_delivery_days"], " days", 2))
    c[3].metric("Open & overdue", fmt_num(ov["overdue_open_shipments"]))
    c[4].metric("High-risk open", fmt_num(ov["high_risk_shipments"]))

    left, right = st.columns([2, 1])
    with left:
        st.markdown("#### Daily shipment trend")
        if trends.empty:
            st.info("No shipments match the filters.")
        else:
            fig = go.Figure()
            for col, color, name in (("shipments", BLUE, "Shipments created"), ("delivered", ORANGE, "Delivered"),
                                     ("delayed_deliveries", AQUA, "Delivered late")):
                fig.add_trace(go.Scatter(x=trends["date"], y=trends[col], name=name, mode="lines",
                                         line=dict(color=color, width=2)))
            fig.update_layout(hovermode="x unified")
            st.plotly_chart(style(fig, 330, legend=True), use_container_width=True)
    with right:
        st.markdown("#### Status distribution")
        st.plotly_chart(hbar(dist, "count", "status", "{:,.0f}", height=330,
                             hover_extra="<br>%{customdata:.1f}% of shipments").update_traces(
            customdata=dist["percent"]), use_container_width=True)

# ================================================================== ANALYTICS
with tabs[1]:
    try:
        cities = pd.DataFrame(get("/analytics/cities", P))
        ag = get("/analytics/agents", P)
        routes = pd.DataFrame(get("/analytics/routes", P + (("limit", "10"),)))
        eff = pd.DataFrame(get("/analytics/cost-efficiency", P))
    except ApiError as e:
        show_error(e); st.stop()
    a, b = st.columns(2)
    with a:
        st.markdown("#### Cities with the most delayed deliveries")
        if cities.empty:
            st.info("No data for these filters.")
        else:
            cd = cities.sort_values("delayed_deliveries", ascending=False)
            st.plotly_chart(hbar(cd, "delayed_deliveries", "city", "{:,.0f}",
                                 hover_extra="<br>delay rate: %{customdata:.1f}%").update_traces(
                customdata=cd["delay_rate"].fillna(0)), use_container_width=True)
    with b:
        st.markdown("#### Delivery agent ranking")
        agents_df = pd.DataFrame(ag["agents"])
        ranked = agents_df[agents_df["score"].notna()].copy() if not agents_df.empty else agents_df
        if ranked.empty:
            st.info("No agent has enough completed deliveries to rank.")
        else:
            ranked["label"] = ranked["agent_id"] + " · " + ranked["name"] + \
                ranked["high_failure"].map({True: "  ⚠ high failure", False: ""})
            colors = [STATUS["HIGH"] if h else BLUE for h in ranked["high_failure"]]
            st.plotly_chart(hbar(ranked, "score", "label", "{:.1f}", colors=colors,
                                 hover_extra="<br>failure rate: %{customdata:.1f}%").update_traces(
                customdata=ranked["failure_rate"]), use_container_width=True)
            st.caption(f"Score = {ag['rules']['score']}. Agents need ≥ {ag['rules']['min_completed_for_ranking']} "
                       f"completed jobs to be ranked. Red = failure rate above {ag['rules']['high_failure_rate_percent']:.0f}%.")

    st.markdown("#### City-wise delivery performance")
    if not cities.empty:
        st.dataframe(cities.rename(columns=lambda c: c.replace("_", " ")), hide_index=True, use_container_width=True)

    a, b = st.columns([3, 2])
    with a:
        st.markdown("#### Most frequent routes")
        if not routes.empty:
            st.dataframe(routes[["route", "shipments", "avg_distance_km", "avg_cost", "cost_per_km",
                                 "avg_delivery_days", "delayed_deliveries"]],
                         hide_index=True, use_container_width=True)
    with b:
        st.markdown("#### Cost efficiency by distance")
        if not eff.empty:
            st.plotly_chart(hbar(eff, "cost_per_km", "distance_band", "₹{:.2f}/km", height=260,
                                 hover_extra="<br>on-time: %{customdata:.1f}%").update_traces(
                customdata=eff["on_time_rate"].fillna(0)), use_container_width=True)
            st.caption("Short urban hops cost far more per km than long-haul lanes.")

    st.markdown("#### Agent performance detail")
    if not agents_df.empty:
        st.dataframe(agents_df[["rank", "agent_id", "name", "vehicle_type", "total", "delivered", "failed",
                                "failure_rate", "on_time_rate", "avg_delivery_days", "avg_cost", "score",
                                "high_failure"]], hide_index=True, use_container_width=True)

# ================================================================== RISK
with tabs[2]:
    try:
        rk = get("/analytics/risk", P + (("limit", "500"),))
        al = get("/analytics/alerts", P + (("limit", "100"),))
    except ApiError as e:
        show_error(e); st.stop()
    c = st.columns(4)
    for i, lvl in enumerate(("HIGH", "MEDIUM", "LOW")):
        c[i].markdown(tile(f'<span class="chip" style="background:{STATUS[lvl]}">{LEVEL_ICON[lvl]}</span> risk',
                           fmt_num(rk["counts"][lvl])), unsafe_allow_html=True)
    c[3].markdown(tile("Open shipments scored", fmt_num(rk["scored_open_shipments"])), unsafe_allow_html=True)
    with st.expander("How the risk score works (rule-based)"):
        st.dataframe(pd.DataFrame(rk["rules"]), hide_index=True, use_container_width=True)
        st.caption("Levels: 0–20 Low · 21–50 Medium · 51–100 High. Only open shipments are scored.")

    st.markdown("#### 🔴 High-risk shipments")
    rdf = pd.DataFrame(rk["shipments"])
    high = rdf[rdf["risk_level"] == "HIGH"] if not rdf.empty else rdf
    if high.empty:
        st.success("No high-risk shipments for these filters.")
    else:
        st.dataframe(high[["shipment_id", "status", "agent_id", "agent_name", "source_city", "destination_city",
                           "expected_date", "delay_days", "risk_score", "risk_factors"]],
                     hide_index=True, use_container_width=True,
                     column_config={"risk_score": st.column_config.ProgressColumn("risk score", min_value=0, max_value=100, format="%d")})

    a, b = st.columns(2)
    with a:
        st.markdown(f"#### ⏰ Delayed shipment alerts · {al['overdue_open']['total']} open & overdue")
        od = pd.DataFrame(al["overdue_open"]["items"])
        if od.empty:
            st.success("Nothing overdue.")
        else:
            st.dataframe(od[["shipment_id", "status", "agent_id", "destination_city", "expected_date", "delay_days"]],
                         hide_index=True, use_container_width=True, height=320)
        st.caption(f"{al['late_deliveries']['total']} shipments were delivered after their expected date.")
    with b:
        st.markdown(f"#### ✖ Failed delivery report · {al['failed']['total']} failed")
        fa = pd.DataFrame(al["failed"]["by_agent"])
        if fa.empty:
            st.success("No failed deliveries.")
        else:
            fa["label"] = fa["agent_id"] + " · " + fa["agent_name"].fillna("")
            st.plotly_chart(hbar(fa.head(10), "failed", "label", "{:,.0f}"), use_container_width=True)
    fl = pd.DataFrame(al["failed"]["items"])
    if not fl.empty:
        with st.expander("Failed shipments list"):
            st.dataframe(fl, hide_index=True, use_container_width=True)

# ================================================================== SHIPMENTS
with tabs[3]:
    a, b = st.columns([1, 1])
    with a:
        st.markdown("#### Find a shipment")
        sid = st.text_input("Shipment ID", placeholder="e.g. SHP000010").strip()
    detail = None
    if sid:
        try:
            detail = get(f"/shipments/{sid}")
        except ApiError as e:
            show_error(e)
    if detail:
        lvl = detail.get("risk_level")
        chip = f'<span class="chip" style="background:{STATUS[lvl]}">{LEVEL_ICON[lvl]} risk · {detail["risk_score"]}</span>' if lvl else ""
        st.markdown(f"### {detail['shipment_id']} &nbsp; `{detail['status']}` &nbsp; {chip}"
                    + ("&nbsp; ⏰ **delayed**" if detail["is_delayed"] else ""), unsafe_allow_html=True)
        c = st.columns(5)
        c[0].metric("Route", f"{detail['source_city']} → {detail['destination_city']}")
        c[1].metric("Agent", detail["agent_id"] or "unassigned")
        c[2].metric("Expected", detail["expected_date"], help=f"Shipped {detail['shipment_date']}")
        c[3].metric("Delivered", detail["actual_date"] or "—")
        c[4].metric("Cost", "₹" + fmt_num(detail["delivery_cost"], nd=2))
        if detail.get("risk_factors"):
            st.caption("Risk factors: " + detail["risk_factors"])

        h, f1, f2 = st.columns([1.3, 1, 1])
        with h:
            st.markdown("##### History")
            st.dataframe(pd.DataFrame(detail["history"])[["changed_at", "event_type", "from_status", "to_status",
                                                         "source", "note"]], hide_index=True, use_container_width=True)
        with f1:
            st.markdown("##### Update status")
            allowed = meta["transitions"][detail["status"]]
            if not allowed:
                st.info(f"{detail['status']} is terminal — no further changes.")
            with st.form("status_form", clear_on_submit=False):
                new_status = st.selectbox("New status", allowed or ["—"], disabled=not allowed)
                adate = st.date_input("Actual delivery date (for DELIVERED)", value=None)
                note = st.text_input("Note", max_chars=500)
                if st.form_submit_button("Apply status change", disabled=not allowed):
                    try:
                        write("PATCH", f"/shipments/{sid}/status",
                              {"status": new_status, "actual_date": adate.isoformat() if adate else None, "note": note or None})
                        st.success(f"Moved to {new_status}"); st.rerun()
                    except ApiError as e:
                        show_error(e)
        with f2:
            st.markdown("##### Edit details")
            with st.form("edit_form"):
                cost = st.number_input("Delivery cost", value=float(detail["delivery_cost"] or 0), step=10.0)
                dist_km = st.number_input("Distance (km)", value=float(detail["distance_km"] or 0), step=10.0)
                exp = st.date_input("Expected date", value=date.fromisoformat(detail["expected_date"]))
                agent = st.selectbox("Agent", list(agent_names), format_func=lambda x: agent_names[x],
                                     index=list(agent_names).index(detail["agent_id"]) if detail["agent_id"] in agent_names else 0)
                if st.form_submit_button("Save changes"):
                    try:
                        write("PUT", f"/shipments/{sid}", {"delivery_cost": cost, "distance_km": dist_km,
                                                           "expected_date": exp.isoformat(), "agent_id": agent})
                        st.success("Saved"); st.rerun()
                    except ApiError as e:
                        show_error(e)

    st.divider()
    with st.expander("➕ Register a new shipment"):
        with st.form("create_form", clear_on_submit=True):
            c = st.columns(3)
            new_id = c[0].text_input("Shipment ID (blank = auto)")
            cust = c[1].text_input("Customer ID", placeholder="C00001")
            agent = c[2].selectbox("Agent", [None, *agent_names], format_func=lambda x: "unassigned" if x is None else agent_names[x])
            c = st.columns(3)
            s_city = c[0].selectbox("Source city", meta["cities"])
            d_city = c[1].selectbox("Destination city", meta["cities"], index=1)
            sdate = c[2].date_input("Shipment date", value=date.today())
            c = st.columns(3)
            edate = c[0].date_input("Expected date", value=date.today() + timedelta(days=2))
            cost = c[1].number_input("Delivery cost", min_value=None, value=500.0, step=10.0)
            dist_km = c[2].number_input("Distance (km)", value=150.0, step=10.0)
            if st.form_submit_button("Register shipment"):
                try:
                    out = write("POST", "/shipments", {
                        "shipment_id": new_id or None, "customer_id": cust, "agent_id": agent,
                        "source_city": s_city, "destination_city": d_city, "shipment_date": sdate.isoformat(),
                        "expected_date": edate.isoformat(), "delivery_cost": cost, "distance_km": dist_km})
                    st.success(f"Registered {out['shipment_id']}")
                except ApiError as e:
                    show_error(e)

    st.markdown("#### All shipments")
    c = st.columns([1, 1, 1, 3])
    q = c[0].text_input("ID contains", key="q")
    risk_f = c[1].selectbox("Risk level", ["any", "HIGH", "MEDIUM", "LOW"])
    page = c[2].number_input("Page", min_value=1, value=1, step=1)
    lp = P + (("limit", "50"), ("offset", str((page - 1) * 50)))
    if q:
        lp += (("q", q),)
    if risk_f != "any":
        lp += (("risk_level", risk_f),)
    try:
        sp = get("/shipments", lp)
        st.caption(f"{sp['total']:,} shipments match · showing {len(sp['items'])}")
        if sp["items"]:
            st.dataframe(pd.DataFrame(sp["items"])[["shipment_id", "status", "source_city", "destination_city",
                                                    "agent_id", "shipment_date", "expected_date", "actual_date",
                                                    "delivery_cost", "is_delayed", "risk_level", "risk_score"]],
                         hide_index=True, use_container_width=True)
    except ApiError as e:
        show_error(e)

# ================================================================== PIPELINE
with tabs[4]:
    st.markdown("#### Data pipeline (bronze → silver → gold)")
    st.caption("Reads every CSV in `/data`. Safe to re-run: unchanged rows are skipped, rejects are never duplicated.")
    if st.button("▶ Run pipeline now", type="primary"):
        with st.spinner("Running pipeline…"):
            try:
                s = write("POST", "/pipeline/run")
                st.success(f"Run {s['run_id']} finished in {s['duration_seconds']}s — inserted {s['shipments']['inserted']}, "
                           f"updated {s['shipments']['updated']}, unchanged {s['shipments']['unchanged']}, "
                           f"rejected {s['rejected']} ({s['rejected_new']} new)")
                st.dataframe(pd.DataFrame(s["files"]), hide_index=True, use_container_width=True)
            except ApiError as e:
                show_error(e)
    try:
        runs = pd.DataFrame(get("/pipeline/runs"))
        rj = get("/pipeline/rejects", (("limit", "1000"),))
    except ApiError as e:
        show_error(e); st.stop()
    a, b = st.columns([1, 1])
    with a:
        st.markdown("##### Rejected records by reason")
        br = pd.DataFrame(rj["by_reason"])
        if br.empty:
            st.success("No rejected records.")
        else:
            br["label"] = br["reason_code"] + " (" + br["entity"] + ")"
            st.plotly_chart(hbar(br, "n", "label", "{:,.0f}"), use_container_width=True)
    with b:
        st.markdown("##### Run history")
        if not runs.empty:
            st.dataframe(runs, hide_index=True, use_container_width=True)
    st.markdown("##### Rejected records")
    items = pd.DataFrame(rj["items"])
    if not items.empty:
        reason = st.selectbox("Reason", ["all", *sorted(items["reason_code"].unique())])
        view = items if reason == "all" else items[items["reason_code"] == reason]
        view = view.assign(raw_data=view["raw_data"].astype(str))
        st.dataframe(view[["entity", "source_file", "row_number", "record_key", "reason_code", "reason_detail", "raw_data"]],
                     hide_index=True, use_container_width=True)
