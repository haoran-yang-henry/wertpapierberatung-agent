"""Beratungsgraph (LangGraph StateGraph).

    START → ingest_message → route_intent ─┬─► out_of_scope ──────────────────────────────► respond → END
                                           └─► load_context ─┬─► extract_profile → confirm_profile⏸ → apply_profile_changes
                                                             ├─► profile_blocked
                                                             ├─► qa_agent
                                                             ├─► confirm_selection⏸ (Empfehlung frisch)
                                                             └─► plan_assessments ═Send═► assess_product ×N
                                                                     → collect_assessments → recommend → explain ⇄ check_explanation
                                                                                                 → confirm_selection⏸ → recheck_and_confirm
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from advisory_agent.graph import nodes as n
from advisory_agent.graph import assessment
from advisory_agent.graph.qa import qa_agent
from advisory_agent.graph.state import AdvisoryState, AgentContext


def build_graph(checkpointer: Any = None) -> Any:
    g = StateGraph(AdvisoryState, context_schema=AgentContext)

    g.add_node("ingest_message", n.ingest_message)
    g.add_node("route_intent", n.route_intent)
    g.add_node("load_context", n.load_context)
    g.add_node("profile_blocked", n.profile_blocked)
    g.add_node("plan_assessments", n.plan_assessments)
    g.add_node("assess_product", n.assess_product)
    g.add_node("collect_assessments", n.collect_assessments)
    g.add_node("recommend", n.recommend)
    g.add_node("explain", n.explain)
    g.add_node("check_explanation", n.check_explanation, destinations=("explain", "confirm_selection", "respond"))
    g.add_node("confirm_selection", n.confirm_selection, destinations=("recheck_and_confirm", "respond"))
    g.add_node("recheck_and_confirm", n.recheck_and_confirm)
    g.add_node("extract_profile", n.extract_profile)
    g.add_node("confirm_profile", n.confirm_profile, destinations=("apply_profile_changes", "respond"))
    g.add_node("apply_profile_changes", n.apply_profile_changes)
    g.add_node("research_assessment", assessment.research_assessment)
    g.add_node("run_assessment", assessment.run_assessment)
    g.add_node("explain_assessment", assessment.explain_assessment)
    g.add_node("confirm_assessment", assessment.confirm_assessment)
    g.add_node("qa_agent", qa_agent)
    g.add_node("out_of_scope", n.out_of_scope)
    g.add_node("respond", n.respond)

    g.add_edge(START, "ingest_message")
    g.add_edge("ingest_message", "route_intent")
    g.add_conditional_edges("route_intent", n.after_route, ["load_context", "out_of_scope"])
    g.add_conditional_edges("load_context", n.after_context,
                            ["extract_profile", "profile_blocked", "qa_agent", "confirm_selection", "plan_assessments", "research_assessment"])
    g.add_conditional_edges("plan_assessments", n.fan_out, ["assess_product", "collect_assessments"])
    g.add_edge("assess_product", "collect_assessments")
    g.add_edge("collect_assessments", "recommend")
    g.add_conditional_edges("recommend", n.after_recommend, ["explain", "confirm_selection", "respond"])
    g.add_edge("explain", "check_explanation")
    g.add_conditional_edges("extract_profile", n.after_extract, ["confirm_profile", "respond"])
    g.add_edge("apply_profile_changes", "respond")
    g.add_edge("research_assessment", "run_assessment")
    g.add_edge("run_assessment", "explain_assessment")
    g.add_edge("explain_assessment", "confirm_assessment")
    g.add_edge("confirm_assessment", "respond")
    for node in ("profile_blocked", "recheck_and_confirm", "qa_agent", "out_of_scope"):
        g.add_edge(node, "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer, name="advisory_graph")


def routing_functions(graph: Any) -> set[str]:
    """Namen der Verzweigungsfunktionen der bedingten Kanten (z. B. ``after_route``) – im Trace Framework-Interna."""
    return {name for branches in graph.builder.branches.values() for name in branches}


def mermaid() -> str:
    return build_graph().get_graph().draw_mermaid()
