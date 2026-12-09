from typing import List, Optional
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from graph_workflow import generation_app, execution_app
from cache import get_from_cache, save_to_cache
import traceback

app = FastAPI(
    title="Multi-DB Multi-Agent Analytics API",
    description="LangGraph + MCP Server + MySQL / PostgreSQL / SQLite (with Human Approval & Cache)",
    version="2.0.0"
)

SUPPORTED_DBS = ["mysql", "postgresql", "sqlite"]


def clean_db_type(db_type: Optional[str]) -> str:
    """If no database is chosen (or the name is unknown), MySQL is used by default."""
    if not db_type:
        return "mysql"
    db_type = db_type.strip().lower()
    if db_type == "postgres":
        db_type = "postgresql"
    return db_type if db_type in SUPPORTED_DBS else "mysql"


class GenerateRequest(BaseModel):
    question: str
    db_type: Optional[str] = None     # None -> MySQL
    use_cache: bool = True


class ExecuteRequest(BaseModel):
    question: str
    db_type: Optional[str] = None     # None -> MySQL
    approved_sql: str
    intent_summary: str = ""
    agent_logs: List[str] = []


@app.get("/health")
def health_check():
    return {"status": "healthy", "service": "LangGraph + Multi-DB MCP Backend"}


# ---------------------------------------------------------------
# STEP 1: Generate SQL only (or return everything if found in cache)
# ---------------------------------------------------------------
@app.post("/generate_sql")
def generate_sql(req: GenerateRequest):
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="Question cannot be empty.")

    db_type = clean_db_type(req.db_type)

    # 1. Check the cache first
    if req.use_cache:
        cached = get_from_cache(req.question, db_type)
        if cached:
            logs = [f"Cache: HIT! Same question already answered for {db_type}. Skipped LLM & MCP."]
            logs += cached.get("agent_logs", [])
            return {
                **cached,
                "from_cache": True,
                "question": req.question,
                "db_type": db_type,
                "is_sql_valid": True,
                "agent_logs": logs,
            }

    # 2. Not in cache -> run LLM + MCP to generate SQL
    try:
        initial_state = {"user_question": req.question, "db_type": db_type}
        state = generation_app.invoke(initial_state)
        return {
            "from_cache": False,
            "question": state["user_question"],
            "db_type": db_type,
            "intent_summary": state["intent_summary"],
            "generated_sql": state["generated_sql"],
            "is_sql_valid": state["is_sql_valid"],
            "validation_error": state.get("validation_error", ""),
            "agent_logs": state["agent_logs"],
        }
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------
# STEP 2: User approved the SQL -> execute, analyse, save to cache
# ---------------------------------------------------------------
@app.post("/execute")
def execute_approved_sql(req: ExecuteRequest):
    if not req.approved_sql.strip():
        raise HTTPException(status_code=400, detail="SQL cannot be empty.")

    db_type = clean_db_type(req.db_type)

    try:
        state_in = {
            "user_question": req.question,
            "db_type": db_type,
            "intent_summary": req.intent_summary,
            "generated_sql": req.approved_sql,
            "retry_count": 0,
            "validation_error": "",
            "is_sql_valid": False,
            "agent_logs": req.agent_logs + ["Human-in-the-Loop: User approved the SQL for execution."],
        }
        state = execution_app.invoke(state_in)

        # The SQL was edited by the user and failed the safety check
        if not state["is_sql_valid"]:
            raise HTTPException(status_code=400, detail=f"SQL rejected: {state['validation_error']}")

        result = {
            "generated_sql": state["generated_sql"],
            "intent_summary": state["intent_summary"],
            "sql_results": state["sql_results"],
            "chart_config": state["chart_config"],
            "business_insights": state["business_insights"],
            "final_report_md": state["final_report_md"],
            "agent_logs": state["agent_logs"],
        }

        # Save to cache so the same question is instant next time
        save_to_cache(req.question, db_type, result)

        return {
            **result,
            "from_cache": False,
            "question": req.question,
            "db_type": db_type,
            "is_sql_valid": True,
        }
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))

# if __name__ == "__main__":
#     import uvicorn
#     uvicorn.run("backend_api:app", host="0.0.0.0", port=8000, reload=True)
