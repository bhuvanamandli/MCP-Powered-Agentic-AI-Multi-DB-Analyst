import requests
import pandas as pd
import plotly.express as px
import streamlit as st

BASE_URL = "http://localhost:8000"
GENERATE_URL = f"{BASE_URL}/generate_sql"
EXECUTE_URL = f"{BASE_URL}/execute"

# Label shown to the user -> value sent to the backend
DB_OPTIONS = {"MySQL": "mysql", "PostgreSQL": "postgresql", "SQLite": "sqlite"}

st.set_page_config(
    page_title="AI Multi-DB Business Analyst",
    page_icon="📊",
    layout="wide"
)

# Custom CSS for a clean, modern dashboard look
st.markdown("""
<style>
    .main-header {
        font-size: 2.2rem;
        font-weight: 700;
        color: #1E3A8A;
        margin-bottom: 0.2rem;
    }
    .sub-header {
        font-size: 1.05rem;
        color: #4B5563;
        margin-bottom: 1.5rem;
    }
    .insight-box {
        background-color: #F0F9FF;
        border-left: 5px solid #0284C7;
        padding: 1rem 1.2rem;
        border-radius: 6px;
        color: #0F172A;
    }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------
# Session state = memory that survives button clicks
# ---------------------------------------------------------------
if "question_input" not in st.session_state:
    st.session_state.question_input = "Show the top 5 products by revenue this month."
if "pending" not in st.session_state:
    st.session_state.pending = None      # SQL waiting for user approval
if "result" not in st.session_state:
    st.session_state.result = None       # Final data after execution (or from cache)
if "edited_sql" not in st.session_state:
    st.session_state.edited_sql = ""
if "notice" not in st.session_state:
    st.session_state.notice = ""

# ---------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------
with st.sidebar:
    st.header("🗄️ Select Database")
    db_label = st.radio("Database", list(DB_OPTIONS.keys()), index=0, label_visibility="collapsed")  # MySQL is default
    db_type = DB_OPTIONS[db_label]

    use_cache = st.checkbox("⚡ Use cache", value=True, help="Untick to force a fresh LLM + MCP run.")

    st.divider()
    st.header("💡 Sample Questions")
    sample_questions = [
        "Show the top 5 products by revenue this month.",
        "Which product category generated the highest total revenue?",
        "Show total revenue by customer city.",
        "List all customers in the Enterprise segment and their total spend."
    ]
    for q in sample_questions:
        if st.button(q, use_container_width=True):
            st.session_state.question_input = q

    st.divider()
    st.markdown("### 🏗️ Multi-Agent Pipeline")
    st.markdown("""
    1. **Cache Check** *(instant answers)*
    2. **LangGraph Supervisor**
    3. **Query Understanding Agent**
    4. **Database Schema Agent** *(MCP)*
    5. **SQL Generation Agent**
    6. **SQL Validation Agent** *(Self-Correcting)*
    7. **👤 Human Approval**
    8. **MCP Server** *(Read-Only)*
    9. **Data Analysis Agent**
    10. **Report Generation Agent**
    """)


# ---------------------------------------------------------------
# Function that draws the final dashboard
# ---------------------------------------------------------------
def show_results(data):
    df = pd.DataFrame(data.get("sql_results", []))

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Database", db_name_map.get(data.get("db_type"), "MySQL"))
    col2.metric("Rows Returned", len(df))
    col3.metric("Data Source", "Cache ⚡" if data.get("from_cache") else "Live Database 🔴")
    col4.metric("Agent Steps Executed", len(data.get("agent_logs", [])))

    st.divider()

    left_col, right_col = st.columns([1.3, 1])

    with left_col:
        st.subheader("📈 Visual Analysis")
        chart_cfg = data.get("chart_config", {})
        x_col = chart_cfg.get("x_col")
        y_col = chart_cfg.get("y_col")

        if not df.empty and chart_cfg.get("chart_type") != "none" and x_col in df.columns and y_col in df.columns:
            title = chart_cfg.get("chart_title", "Results Chart")
            ctype = chart_cfg.get("chart_type", "bar")

            # Ensure numeric conversion for Y column
            df[y_col] = pd.to_numeric(df[y_col], errors="coerce")

            if ctype == "pie":
                fig = px.pie(df, names=x_col, values=y_col, title=title, hole=0.35)
            elif ctype == "line":
                fig = px.line(df, x=x_col, y=y_col, title=title, markers=True)
            else:
                fig = px.bar(df, x=x_col, y=y_col, title=title, color=x_col, text_auto=True)

            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("No chart available for this query.")

    with right_col:
        st.subheader("🧠 Business Insights")
        st.markdown(f'<div class="insight-box">{data.get("business_insights", "")}</div>', unsafe_allow_html=True)

        st.subheader("📄 Downloadable Report")
        st.download_button(
            label="⬇️ Download Executive Report (.md)",
            data=data.get("final_report_md", ""),
            file_name="analytics_report.md",
            mime="text/markdown",
            use_container_width=True
        )

    st.divider()

    res_col, sql_col = st.columns([1.2, 1])
    with res_col:
        st.subheader("🗃️ SQL Query Results")
        if not df.empty:
            st.dataframe(df, use_container_width=True)
        else:
            st.warning("Query returned 0 rows.")

    with sql_col:
        st.subheader("🔍 Approved Read-Only SQL")
        st.code(data.get("generated_sql", ""), language="sql")

    with st.expander("🕵️ View Step-by-Step LangGraph & MCP Agent Execution Trace"):
        for step in data.get("agent_logs", []):
            st.write(f"• {step}")


db_name_map = {"mysql": "MySQL", "postgresql": "PostgreSQL", "sqlite": "SQLite"}

# ---------------------------------------------------------------
# Main Page
# ---------------------------------------------------------------
st.markdown('<div class="main-header">📊 MCP-Powered Agentic AI Multi-DB Analyst</div>', unsafe_allow_html=True)
st.markdown('<div class="sub-header">Ask business questions in plain English — powered by LangGraph, MCP, FastAPI & your database.</div>', unsafe_allow_html=True)

if st.session_state.notice:
    st.info(st.session_state.notice)
    st.session_state.notice = ""

user_question = st.text_input("Ask a question about your sales data:", key="question_input")
st.caption(f"Selected database: **{db_label}**")

# ---------------------------------------------------------------
# STEP 1: Generate SQL
# ---------------------------------------------------------------
if st.button("🚀 Generate SQL", type="primary"):
    st.session_state.pending = None
    st.session_state.result = None

    with st.spinner("Checking cache, inspecting schema, generating & validating SQL..."):
        try:
            response = requests.post(
                GENERATE_URL,
                json={"question": user_question, "db_type": db_type, "use_cache": use_cache},
                timeout=120
            )
            if response.status_code != 200:
                st.error(f"Backend Error: {response.text}")
            else:
                data = response.json()
                if data.get("from_cache"):
                    # Same question was answered before -> show data directly
                    st.session_state.result = data
                else:
                    # New question -> wait for the human to approve the SQL
                    st.session_state.pending = data
                    st.session_state.edited_sql = data.get("generated_sql", "")
        except requests.exceptions.ConnectionError:
            st.error("Could not connect to FastAPI backend at http://localhost:8000. Make sure `uvicorn backend_api:app --reload` is running!")

# ---------------------------------------------------------------
# STEP 2: Human-in-the-Loop approval
# ---------------------------------------------------------------
pending = st.session_state.pending
if pending:
    st.divider()
    st.subheader("👤 Human Approval Required")
    st.markdown(f"**Database:** {db_name_map.get(pending.get('db_type'), 'MySQL')}")
    st.markdown(f"**How the AI understood your question:** {pending.get('intent_summary', '')}")

    if not pending.get("is_sql_valid"):
        st.error(f"The agents could not create a valid SQL after 3 attempts. Last error: {pending.get('validation_error')}")
        st.code(pending.get("generated_sql", ""), language="sql")
    else:
        st.success("SQL Safety Check Passed ✅ — please review the query below. You can edit it before approving.")
        st.text_area("Generated SQL (editable)", key="edited_sql", height=180)

        approve_col, reject_col = st.columns(2)
        approve = approve_col.button("✅ Approve & Execute", type="primary", use_container_width=True)
        reject = reject_col.button("❌ Reject", use_container_width=True)

        if approve:
            with st.spinner("Executing approved SQL via MCP and analyzing results..."):
                try:
                    response = requests.post(
                        EXECUTE_URL,
                        json={
                            "question": pending["question"],
                            "db_type": pending["db_type"],
                            "approved_sql": st.session_state.edited_sql,
                            "intent_summary": pending.get("intent_summary", ""),
                            "agent_logs": pending.get("agent_logs", []),
                        },
                        timeout=120
                    )
                    if response.status_code != 200:
                        st.error(f"Backend Error: {response.text}")
                    else:
                        st.session_state.result = response.json()
                        st.session_state.pending = None
                        st.rerun()
                except requests.exceptions.ConnectionError:
                    st.error("Could not connect to FastAPI backend at http://localhost:8000.")

        if reject:
            st.session_state.pending = None
            st.session_state.notice = "SQL rejected. Nothing was executed. Change your question and click Generate SQL again."
            st.rerun()

# ---------------------------------------------------------------
# STEP 3: Show results
# ---------------------------------------------------------------
if st.session_state.result:
    st.divider()
    show_results(st.session_state.result)
