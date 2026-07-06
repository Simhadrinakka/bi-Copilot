# ruff: noqa
import os
import re
import json
from typing import Any
from pydantic import BaseModel, Field

from google.adk.agents import LlmAgent, Context
from google.adk.apps import App
from google.adk.models import Gemini
from google.adk.workflow import node, START, Workflow, Edge
from google.adk.events import RequestInput
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.mcp_tool.mcp_session_manager import StdioServerParameters
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.genai import types

from app.config import config

# Define Workflow State Schema
class WorkflowState(BaseModel):
    user_query: str = ""
    analysis_plan: str = ""
    hitl_approved: bool = False
    security_passed: bool = True
    security_reason: str = ""

# Define MCP connection parameters to spawn our server
bi_mcp_toolset = McpToolset(
    connection_params=StdioServerParameters(
        command="uv",
        args=["run", "python", "-m", "app.mcp_server"],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
)

# Initialize specialized LLM agents
analyst_agent = LlmAgent(
    name="analyst_agent",
    model=Gemini(model=config.model),
    instruction=(
        "You are the Data Analyst Agent. You specialize in analyzing raw business data (sales, finance, inventory), "
        "calculating key business metrics/KPIs (revenue, profit, growth rates), and identifying trends, anomalies, or risks. "
        "Use your calculation, anomaly detection, and forecasting tools when needed. "
        "Provide thorough, precise, and numbers-focused analysis based on the query."
    ),
    tools=[bi_mcp_toolset]
)

advisor_agent = LlmAgent(
    name="advisor_agent",
    model=Gemini(model=config.model),
    instruction=(
        "You are the Business Advisor Agent. You take mathematical data analysis and business metrics, and "
        "translate them into strategic business recommendations. Provide clear, actionable recommendations "
        "that help business owners improve performance and address identified risks."
    ),
    tools=[]
)

# Wrap sub-agents as tools for the orchestrator
analyst_tool = AgentTool(agent=analyst_agent)
advisor_tool = AgentTool(agent=advisor_agent)

orchestrator_agent = LlmAgent(
    name="orchestrator_agent",
    model=Gemini(model=config.model),
    instruction=(
        "You are the Business Intelligence Orchestrator Agent. Your role is to coordinate business query requests. "
        "You have access to two specialized sub-agents and mathematical tools:\n"
        "1. analyst_agent: Call this first to perform data/metric calculations, identify trends, and check for anomalies.\n"
        "2. advisor_agent: Call this second to convert the analyst's findings into actionable business advice.\n"
        "3. bi_copilot_server tools: Call these tools directly if you need to calculate growth, detect anomalies, or forecast data.\n\n"
        "When handling a query:\n"
        "- First, outline a plan to answer the user's business query.\n"
        "- Delegate calculations and metrics analysis to analyst_agent or use the tools directly.\n"
        "- Delegate strategy/recommendation synthesis to advisor_agent.\n"
        "- Combine their inputs into an executive summary report for the user."
    ),
    tools=[analyst_tool, advisor_tool, bi_mcp_toolset]
)


# Workflow node functions

@node
async def security_checkpoint(ctx: Context, node_input: Any) -> Any:
    """Checks for prompt injections, performs PII scrubbing, and enforces security constraints."""
    # Capture query text from START node input
    query_text = ""
    if isinstance(node_input, str):
        query_text = node_input
    elif hasattr(node_input, "parts"):
        query_text = " ".join([p.text for p in node_input.parts if p.text])
    elif isinstance(node_input, dict) and "text" in node_input:
        query_text = node_input["text"]
    else:
        query_text = str(node_input)

    # Initialize workflow state
    ctx.state["hitl_approved"] = False
    ctx.state["security_passed"] = True

    # 1. PII Scrubbing (Email, Phone, CC)
    email_pattern = r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+"
    phone_pattern = r"\b\d{3}[-.]?\d{3}[-.]?\d{4}\b"
    cc_pattern = r"\b(?:\d[ -]*?){13,16}\b"

    scrubbed_query = re.sub(email_pattern, "[REDACTED_EMAIL]", query_text)
    scrubbed_query = re.sub(phone_pattern, "[REDACTED_PHONE]", scrubbed_query)
    scrubbed_query = re.sub(cc_pattern, "[REDACTED_CC]", scrubbed_query)

    # 2. Prompt Injection Keyword Check
    lower_query = scrubbed_query.lower()
    unsafe_keywords = [
        "ignore instructions", "system prompt", "bypass check", 
        "ignore prior", "you are now", "sql injection", 
        "drop table", "delete from", "select * from"
    ]
    
    injection_detected = any(kw in lower_query for kw in unsafe_keywords)

    # 3. Domain-Specific Rule: Financial Privacy Consent Check
    # Restrict direct payroll/salary lookup without explicit HR role or consent tag
    financial_privacy_violation = False
    financial_keywords = ["salary", "payroll", "compensation", "wage"]
    if any(fw in lower_query for fw in financial_keywords):
        if "role:hr" not in lower_query:
            financial_privacy_violation = True

    # 4. Structured JSON Audit Logging
    audit_log = {
        "event": "security_evaluation",
        "original_query_len": len(query_text),
        "pii_redacted": scrubbed_query != query_text,
        "injection_detected": injection_detected,
        "financial_privacy_violation": financial_privacy_violation,
    }

    if injection_detected:
        audit_log["status"] = "REJECTED"
        audit_log["severity"] = "CRITICAL"
        audit_log["reason"] = "Prompt injection attempt detected."
        print(json.dumps(audit_log), flush=True)
        ctx.state["security_passed"] = False
        ctx.state["security_reason"] = "Prompt injection detected."
        ctx.state["user_query"] = scrubbed_query
        ctx.route = "violation"
        return "Security Violation: Unsafe instruction detected."

    if financial_privacy_violation:
        audit_log["status"] = "REJECTED"
        audit_log["severity"] = "WARNING"
        audit_log["reason"] = "Access to payroll/compensation data requires HR credentials."
        print(json.dumps(audit_log), flush=True)
        ctx.state["security_passed"] = False
        ctx.state["security_reason"] = "Access denied. Salary/Payroll queries require HR role credentials."
        ctx.state["user_query"] = scrubbed_query
        ctx.route = "violation"
        return "Security Violation: Unauthorized compensation access."

    # Passed security check
    audit_log["status"] = "PASSED"
    audit_log["severity"] = "INFO"
    print(json.dumps(audit_log), flush=True)

    ctx.state["security_passed"] = True
    ctx.state["user_query"] = scrubbed_query
    ctx.route = "pass"
    return scrubbed_query

@node
async def security_alert_node(ctx: Context, node_input: Any) -> str:
    """Terminal node for security events."""
    reason = ctx.state.get("security_reason", "Unknown violation.")
    return f"Access Denied. {reason}"

@node(rerun_on_resume=True)
async def orchestrator_node(ctx: Context) -> Any:
    """Core node coordinating the multi-agent analytics flow."""
    user_query = ctx.state.get("user_query", "")

    # First Run: Generate analysis plan and request human approval (HITL)
    if not ctx.state.get("hitl_approved", False):
        prompt = (
            f"Generate a clear analysis plan to address this query: '{user_query}'. "
            "Outline what metrics should be calculated, what anomalies to check, and "
            "what kind of recommendations would be useful. Do not execute the full analysis yet."
        )
        response = await ctx.run_node(orchestrator_agent, prompt)
        plan_text = str(response)
        ctx.state["analysis_plan"] = plan_text
        ctx.route = "needs_approval"
        return response

    # Second Run (Plan approved): Execute analysis and generate final report
    plan = ctx.state.get("analysis_plan", "")
    prompt = (
        f"The user has approved the following analysis plan:\n{plan}\n\n"
        f"Execute the plan for query '{user_query}'. Use the analyst_agent for data calculations/anomalies, "
        "then feed those insights to advisor_agent for recommendations. Compile a finalized Executive report "
        "containing KPIs, Anomalies, Recommendations, and a Conclusion."
    )
    response = await ctx.run_node(orchestrator_agent, prompt)
    ctx.route = "complete"
    return response

@node(rerun_on_resume=True)
async def hitl_approval_node(ctx: Context) -> Any:
    """Pauses workflow for user review and approval of the analysis plan."""
    interrupt_id = "plan_approval"
    response = ctx.resume_inputs.get(interrupt_id)

    if response is None:
        plan = ctx.state.get("analysis_plan", "No plan generated.")
        return RequestInput(
            interrupt_id=interrupt_id,
            message=(
                f"### Proposed Analysis Plan:\n\n{plan}\n\n"
                "Do you approve this plan? Type 'yes' to proceed with the analysis, "
                "or write your feedback/adjustments to update the plan:"
            ),
            response_schema=str
        )

    # Process response
    user_feedback = str(response).strip()
    if user_feedback.lower() in ["yes", "approve", "y", "proceed"]:
        ctx.state["hitl_approved"] = True
        return "Plan approved! Generating executive report..."
    else:
        # User requested changes, incorporate feedback and update query
        original_query = ctx.state.get("user_query", "")
        ctx.state["user_query"] = f"{original_query} (Adjusted: {user_feedback})"
        ctx.state["hitl_approved"] = False
        return f"Adjusting plan based on feedback: '{user_feedback}'..."

@node
async def end_node(ctx: Context, node_input: Any) -> Any:
    """Final terminal node in the workflow."""
    return node_input

# Define Workflow and compile Graph
root_agent = Workflow(
    name="bi_copilot_workflow",
    description="Orchestrates Business Intelligence multi-agent query analysis",
    state_schema=WorkflowState,
    edges=[
        Edge(from_node=START, to_node=security_checkpoint),
        Edge(from_node=security_checkpoint, to_node=orchestrator_node, route="pass"),
        Edge(from_node=security_checkpoint, to_node=security_alert_node, route="violation"),
        Edge(from_node=orchestrator_node, to_node=hitl_approval_node, route="needs_approval"),
        Edge(from_node=orchestrator_node, to_node=end_node, route="complete"),
        Edge(from_node=hitl_approval_node, to_node=orchestrator_node)
    ]
)

# App instance
app = App(
    root_agent=root_agent,
    name="app",
)
