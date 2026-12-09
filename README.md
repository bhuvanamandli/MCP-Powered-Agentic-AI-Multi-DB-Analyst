# 📊 MCP-Powered Agentic AI Multi-DB Analyst

Ask business questions in plain English and get **safe, read-only SQL, charts, business insights and a downloadable report** from **MySQL, PostgreSQL or SQLite**, with a human approving the SQL before it runs.

## ✨ Features
- **Natural-language interface** built with Streamlit; choose MySQL (default), PostgreSQL or SQLite
- **Multi-agent pipeline** with LangGraph (Supervisor, Query Understanding, Schema, SQL Generation, SQL Validation, Data Analysis, Report Generation)
- **MCP server** exposing two tools, so agents use one standard interface for every database
- **Dialect-aware SQL**: prompts include per-database hints (for example, how to write "this month")
- **Self-correcting validation**: safety checks plus `EXPLAIN`; retries up to 3 times
- **Human-in-the-loop**: review, edit, approve or reject the SQL; edited SQL is re-validated
- **Layered read-only guardrails** (see [Safety](#-safety))
- **Smart cache**: repeated questions answered instantly (1-hour expiry)
- **Dashboard**: auto chart (bar/line/pie), insights, results table, approved SQL, agent trace, `.md` report download

## 🧰 Tech Stack
| Layer | Tools |
|---|---|
| Agents | LangGraph, LangChain, OpenAI `gpt-4o-mini` |
| Database access | MCP (Model Context Protocol), stdio transport |
| Backend | FastAPI, Uvicorn, Pydantic |
| Frontend | Streamlit, Pandas, Plotly |
| Databases | MySQL, PostgreSQL, SQLite |

## 🏗️ Architecture
```
Streamlit UI -> FastAPI -> LangGraph Agents -> MCP Client -> MCP Server -> MySQL / PostgreSQL / SQLite
                  |               |
              JSON cache     OpenAI LLM
```

### Workflow
**Step 1: `POST /generate_sql`**
1. Check cache (if `use_cache` is true); a hit returns the full result immediately
2. Supervisor starts the pipeline
3. Query Understanding agent summarises the intent
4. Schema agent reads live tables, columns and keys via MCP (`get_database_schema`)
5. SQL Generation agent writes a SELECT in the chosen dialect
6. SQL Validation agent checks safety and runs `EXPLAIN` via MCP; on failure, retry (max 3)
7. SQL is returned to the UI for approval

**Step 2: `POST /execute`** (after the user approves)
1. SQL is re-validated (it may have been edited)
2. MCP executes it read-only (`execute_readonly_sql`)
3. Data Analysis agent chooses the chart and writes 3 insights
4. Report agent builds a Markdown report
5. Result is saved to the cache

## 📁 Project Structure
| File | Purpose |
|---|---|
| `frontend_app.py` | Streamlit UI: question box, approval step, dashboard |
| `backend_api.py` | FastAPI app with `/health`, `/generate_sql`, `/execute` |
| `graph_workflow.py` | LangGraph state, agents and the two graphs |
| `mcp_server.py` | MCP server: DB connections, schema readers, 2 tools |
| `mcp_client.py` | Sync wrapper that calls MCP tools over stdio |
| `cache.py` | JSON-file cache (`query_cache.json`, 1-hour TTL) |
| `__env.example` | Template for environment variables |
| `requirements.txt` | Python dependencies |

## ⚙️ Setup

### 1. Prerequisites
- Python 3.10+
- An OpenAI API key
- At least one database with a sales schema (customers, products, orders)

### 2. Install
```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure environment
Copy `__env.example` to `.env` and fill in your values:
```env
OPENAI_API_KEY=your_openai_key_here

# MySQL (default)
DB_HOST=localhost
DB_PORT=3306
DB_USER=root
DB_PASSWORD=your_mysql_password
DB_NAME=sales_analytics_db

# PostgreSQL
PG_HOST=localhost
PG_PORT=5432
PG_USER=postgres
PG_PASSWORD=your_postgres_password
PG_NAME=sales_analytics_db

# SQLite (file path)
SQLITE_PATH=sales_analytics.db
```
You only need to configure the databases you plan to use.

## ▶️ Run
Start the backend (terminal 1):
```bash
uvicorn backend_api:app --reload --port 8000
```
Start the frontend (terminal 2):
```bash
streamlit run frontend_app.py
```
Open the Streamlit URL (usually http://localhost:8501). The MCP server is started automatically by the backend, so you do not run it yourself.

## 🧪 Usage
1. Pick a database in the sidebar
2. Type a question, for example: *"Show the top 5 products by revenue this month."*
3. Click **Generate SQL**
4. Review or edit the SQL, then click **Approve & Execute** (or **Reject**)
5. Explore the chart, insights, table and agent trace; download the report

## 🔌 API
| Endpoint | Method | Body | Returns |
|---|---|---|---|
| `/health` | GET | none | Service status |
| `/generate_sql` | POST | `question`, `db_type`, `use_cache` | SQL, intent, validation status, logs (or full cached result) |
| `/execute` | POST | `question`, `db_type`, `approved_sql`, `intent_summary`, `agent_logs` | Rows, chart config, insights, report, logs |

`db_type` accepts `mysql` (default), `postgresql` (or `postgres`) and `sqlite`.

## 🔒 Safety
1. **Prompt rules**: the model is told to write a read-only SELECT
2. **Validation agent**: must start with `SELECT`/`WITH`, single statement, no `INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE/CREATE`, and `EXPLAIN` must pass
3. **Human approval**: nothing runs until the user approves
4. **MCP server and database**: the server re-checks every query; MySQL and PostgreSQL sessions are set read-only and SQLite opens with `mode=ro`

## ⚠️ Limitations
- Each MCP call starts a new server process (adds latency)
- Cache is a local JSON file, not suited to multiple servers
- No automatic row limit on queries
- Keyword-based safety checks; a real SQL parser would be stronger

## 🚀 Future Work
- Keep one persistent MCP session
- SQL parser and automatic `LIMIT`
- More databases (SQL Server, Snowflake) via new MCP adapters
- User login and roles, Redis cache
- Chat memory for follow-up questions
