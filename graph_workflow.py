import re
import json
from typing import TypedDict, List, Dict, Any
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, END
from mcp_client import call_mcp_tool_sync

load_dotenv()

# Initialize LLM (Beginner-friendly, reliable, fast)
llm = ChatOpenAI(model="gpt-4o-mini", temperature=0)

# Friendly names + SQL tips for each database (date functions are different in each one!)
DB_NAMES = {"mysql": "MySQL", "postgresql": "PostgreSQL", "sqlite": "SQLite"}
DIALECT_HINTS = {
    "mysql": "Use MySQL syntax. For 'this month' use: MONTH(order_date) = MONTH(CURRENT_DATE()) AND YEAR(order_date) = YEAR(CURRENT_DATE()).",
    "postgresql": "Use PostgreSQL syntax. For 'this month' use: DATE_TRUNC('month', order_date) = DATE_TRUNC('month', CURRENT_DATE).",
    "sqlite": "Use SQLite syntax. For 'this month' use: strftime('%Y-%m', order_date) = strftime('%Y-%m', 'now'). Do not use RIGHT JOIN or FULL JOIN.",
}


# 1. Define the Shared State passed between all Agents
class AnalyticsState(TypedDict):
    user_question: str
    db_type: str                      # NEW: mysql / postgresql / sqlite
    intent_summary: str
    db_schema: str
    generated_sql: str
    is_sql_valid: bool
    validation_error: str
    retry_count: int
    sql_results: List[Dict[str, Any]]
    chart_config: Dict[str, Any]
    business_insights: str
    final_report_md: str
    agent_logs: List[str]


# =====================================================================
# PART 1 GRAPH: Generate SQL (stops before execution -> human approval)
# =====================================================================

# Agent 1: Supervisor
def supervisor_node(state: AnalyticsState) -> AnalyticsState:
    logs = state.get("agent_logs", [])
    db_name = DB_NAMES[state["db_type"]]
    logs.append(f"Supervisor: Received user question for {db_name} and initialized multi-agent pipeline.")
    return {
        **state,
        "retry_count": 0,
        "is_sql_valid": False,
        "validation_error": "",
        "agent_logs": logs
    }


# Agent 2: Query Understanding Agent
def query_understanding_node(state: AnalyticsState) -> AnalyticsState:
    prompt = f"""You are a Query Understanding Agent for business analytics.
Analyze the user's question and extract:
1. Main metric (e.g., revenue, count, average)
2. Grouping dimension (e.g., product, category, month)
3. Time filter or limit (e.g., this month, top 5)

User Question: "{state['user_question']}"
Provide a clear 2-sentence structured summary."""

    response = llm.invoke(prompt).content
    logs = state["agent_logs"] + [f"Query Understanding Agent: Interpreted intent -> {response}"]
    return {**state, "intent_summary": response, "agent_logs": logs}


# Agent 3: Database Schema Agent (Uses MCP to inspect the selected database)
def database_schema_node(state: AnalyticsState) -> AnalyticsState:
    db_type = state["db_type"]
    schema_json = call_mcp_tool_sync("get_database_schema", {"db_type": db_type})

    # If the database could not be reached, stop and show the error
    schema_data = json.loads(schema_json)
    if isinstance(schema_data, dict) and "error" in schema_data:
        raise Exception(f"Could not read {DB_NAMES[db_type]} schema: {schema_data['error']}")

    logs = state["agent_logs"] + [f"Database Schema Agent (via MCP): Fetched live {DB_NAMES[db_type]} tables & columns."]
    return {**state, "db_schema": schema_json, "agent_logs": logs}


# Agent 4: SQL Generation Agent
def sql_generation_node(state: AnalyticsState) -> AnalyticsState:
    db_type = state["db_type"]
    error_context = ""
    if state.get("validation_error"):
        error_context = f"""
PREVIOUS SQL FAILED VALIDATION:
Previous SQL: {state['generated_sql']}
Error/Feedback: {state['validation_error']}
Fix the SQL query based on this feedback!
"""

    prompt = f"""You are a {DB_NAMES[db_type]} SQL Generation Agent.
Write a clean, accurate, read-only {DB_NAMES[db_type]} SELECT query to answer the user's question.

Database Schema:
{state['db_schema']}

User Question: "{state['user_question']}"
Intent Summary: {state['intent_summary']}
{error_context}

Rules:
- {DIALECT_HINTS[db_type]}
- Join tables properly using foreign keys.
- Only include 'Completed' orders if a status column exists.
- Return ONLY the raw SQL query with no markdown fences (```sql) or explanations."""

    sql = llm.invoke(prompt).content.strip()
    sql = sql.replace("```sql", "").replace("```", "").strip()

    attempt = state["retry_count"] + 1
    logs = state["agent_logs"] + [f"SQL Generation Agent (Attempt {attempt}): Generated SQL -> {sql}"]
    return {
        **state,
        "generated_sql": sql,
        "retry_count": attempt,
        "agent_logs": logs
    }


# Agent 5: SQL Validation Agent (used in BOTH graphs)
def sql_validation_node(state: AnalyticsState) -> AnalyticsState:
    sql = state["generated_sql"].strip().rstrip(";").strip()
    upper_sql = sql.upper()

    # Rule 1: Read-only security check
    if not (upper_sql.startswith("SELECT") or upper_sql.startswith("WITH")):
        err = "Query must start with SELECT or WITH."
        logs = state["agent_logs"] + [f"SQL Validation Agent: INVALID ({err})"]
        return {**state, "is_sql_valid": False, "validation_error": err, "agent_logs": logs}

    if ";" in sql:
        err = "Only one SQL statement is allowed."
        logs = state["agent_logs"] + [f"SQL Validation Agent: INVALID ({err})"]
        return {**state, "is_sql_valid": False, "validation_error": err, "agent_logs": logs}

    forbidden = ["INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE"]
    words_in_query = set(re.findall(r"[A-Z_]+", upper_sql))
    for word in forbidden:
        if word in words_in_query:
            err = f"Forbidden write/DDL keyword detected: {word}"
            logs = state["agent_logs"] + [f"SQL Validation Agent: INVALID ({err})"]
            return {**state, "is_sql_valid": False, "validation_error": err, "agent_logs": logs}

    # Rule 2: Verify syntax against the selected database using EXPLAIN
    explain_raw = call_mcp_tool_sync(
        "execute_readonly_sql",
        {"query": f"EXPLAIN {sql}", "db_type": state["db_type"]}
    )
    explain_data = json.loads(explain_raw)

    if "error" in explain_data:
        err = explain_data["error"]
        logs = state["agent_logs"] + [f"SQL Validation Agent: {DB_NAMES[state['db_type']]} Syntax Error ({err})"]
        return {**state, "is_sql_valid": False, "validation_error": err, "agent_logs": logs}

    logs = state["agent_logs"] + [f"SQL Validation Agent: APPROVED (Read-only & {DB_NAMES[state['db_type']]} syntax verified)."]
    return {**state, "is_sql_valid": True, "validation_error": "", "agent_logs": logs}


# Routing for the generation graph (retry up to 3 times, then stop)
def route_after_validation(state: AnalyticsState) -> str:
    if state["is_sql_valid"]:
        return "end"
    if state["retry_count"] >= 3:
        return "end"
    return "sql_generation"


def build_generation_graph():
    workflow = StateGraph(AnalyticsState)

    workflow.add_node("supervisor", supervisor_node)
    workflow.add_node("query_understanding", query_understanding_node)
    workflow.add_node("database_schema", database_schema_node)
    workflow.add_node("sql_generation", sql_generation_node)
    workflow.add_node("sql_validation", sql_validation_node)

    workflow.set_entry_point("supervisor")
    workflow.add_edge("supervisor", "query_understanding")
    workflow.add_edge("query_understanding", "database_schema")
    workflow.add_edge("database_schema", "sql_generation")
    workflow.add_edge("sql_generation", "sql_validation")

    workflow.add_conditional_edges(
        "sql_validation",
        route_after_validation,
        {"sql_generation": "sql_generation", "end": END}
    )
    return workflow.compile()


# =====================================================================
# PART 2 GRAPH: Execute the APPROVED SQL, analyse, and build the report
# =====================================================================

# Node 6: MCP Execution
def mcp_execution_node(state: AnalyticsState) -> AnalyticsState:
    raw_result = call_mcp_tool_sync(
        "execute_readonly_sql",
        {"query": state["generated_sql"], "db_type": state["db_type"]}
    )
    parsed = json.loads(raw_result)
    if "error" in parsed:
        raise Exception(parsed["error"])

    rows = parsed.get("rows", [])
    logs = state["agent_logs"] + [f"{DB_NAMES[state['db_type']]} MCP Server: Executed approved SQL and returned {len(rows)} rows."]
    return {**state, "sql_results": rows, "agent_logs": logs}


# Agent 7: Data Analysis Agent
def data_analysis_node(state: AnalyticsState) -> AnalyticsState:
    rows = state["sql_results"]
    if not rows:
        return {
            **state,
            "chart_config": {"chart_type": "none"},
            "business_insights": "No data was returned for this query.",
            "agent_logs": state["agent_logs"] + ["Data Analysis Agent: No rows to analyze."]
        }

    columns = list(rows[0].keys())
    prompt = f"""You are a Senior Data Analyst.
Analyze the SQL query results below and return a JSON object with:
1. "chart_type": Choose best from ["bar", "line", "pie"]
2. "x_col": Column name from {columns} for X-axis / labels
3. "y_col": Numeric column name from {columns} for Y-axis / values
4. "chart_title": A concise title for the chart
5. "insights": 3 clear, actionable business insights in bullet points based on the numbers.

User Question: "{state['user_question']}"
Data Rows: {json.dumps(rows[:50])}

Return ONLY valid JSON."""

    raw_json = llm.invoke(prompt).content.strip()
    raw_json = raw_json.replace("```json", "").replace("```", "").strip()

    try:
        analysis = json.loads(raw_json)
    except Exception:
        analysis = {
            "chart_type": "bar",
            "x_col": columns[0],
            "y_col": columns[-1],
            "chart_title": state["user_question"],
            "insights": "Data retrieved successfully. Review the table above for exact metrics."
        }

    chart_cfg = {
        "chart_type": analysis.get("chart_type", "bar"),
        "x_col": analysis.get("x_col", columns[0]),
        "y_col": analysis.get("y_col", columns[-1]),
        "chart_title": analysis.get("chart_title", "Analytics Chart")
    }
    insights = analysis.get("insights", "")
    if isinstance(insights, list):
        insights = "\n".join([f"- {item}" for item in insights])

    logs = state["agent_logs"] + ["Data Analysis Agent: Generated chart configuration and business insights."]
    return {**state, "chart_config": chart_cfg, "business_insights": insights, "agent_logs": logs}


# Agent 8: Report Generation Agent
def report_generation_node(state: AnalyticsState) -> AnalyticsState:
    rows = state["sql_results"]
    table_md = "No records found."
    if rows:
        headers = list(rows[0].keys())
        header_line = "| " + " | ".join(headers) + " |"
        sep_line = "| " + " | ".join(["---"] * len(headers)) + " |"
        body_lines = ["| " + " | ".join(str(r.get(h, "")) for h in headers) + " |" for r in rows]
        table_md = "\n".join([header_line, sep_line] + body_lines)

    report = f"""# Executive Business Analytics Report

## 1. Business Question
**{state['user_question']}**

## 2. Database
{DB_NAMES[state['db_type']]}

## 3. Query Intent
{state['intent_summary']}

## 4. Executed Read-Only SQL (Approved by User)
```sql
{state['generated_sql']}
```

## 5. Query Results
{table_md}

## 6. Key Business Insights
{state['business_insights']}
"""

    logs = state["agent_logs"] + ["Report Generation Agent: Compiled downloadable executive report."]
    return {**state, "final_report_md": report, "agent_logs": logs}


# Routing for the execution graph: only run if the (possibly edited) SQL is still valid
def route_after_recheck(state: AnalyticsState) -> str:
    if state["is_sql_valid"]:
        return "execute_sql"
    return "end"


def build_execution_graph():
    workflow = StateGraph(AnalyticsState)

    workflow.add_node("sql_validation", sql_validation_node)   # re-check, in case user edited the SQL
    workflow.add_node("execute_sql", mcp_execution_node)
    workflow.add_node("data_analysis", data_analysis_node)
    workflow.add_node("report_generation", report_generation_node)

    workflow.set_entry_point("sql_validation")
    workflow.add_conditional_edges(
        "sql_validation",
        route_after_recheck,
        {"execute_sql": "execute_sql", "end": END}
    )
    workflow.add_edge("execute_sql", "data_analysis")
    workflow.add_edge("data_analysis", "report_generation")
    workflow.add_edge("report_generation", END)

    return workflow.compile()


generation_app = build_generation_graph()
execution_app = build_execution_graph()
