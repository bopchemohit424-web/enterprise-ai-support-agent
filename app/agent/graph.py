"""A small LangGraph workflow. Authenticated runtime data stays outside graph state."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context
from pydantic import ValidationError

from app.agent.chat_schemas import CALL, Answer, Call, CancellationPreviewCall, Clarify, Memory, PolicyCall, Unsupported
from app.agent.fake_provider import Provider
from app.agent.guardrails import contains_instruction_markers, requested_preview
from app.agent.rag_client import InvalidRagQuery, RagWorkerClient
from app.rag.protocol import SearchResult
from app.services.unit_of_work import BusinessError


class ChatState(TypedDict):
    text: str
    memory: Memory
    call: NotRequired[Call]
    evidence: NotRequired[SearchResult]
    answer: NotRequired[Answer]


@dataclass(frozen=True)
class TurnRuntime:
    provider: Provider
    rag: RagWorkerClient | None
    complete: Callable[[Call, SearchResult | None], Answer]


def classify(state: ChatState, runtime: Runtime[TurnRuntime]):
    text = state["text"]
    if contains_instruction_markers(text):
        return {"call": Unsupported(intent="unsupported")}
    proposal = runtime.context.provider.propose(text, state["memory"].model_copy())
    try:
        call = CALL.validate_python(proposal)
    except ValidationError:
        call = Clarify(intent="clarify", reason="invalid_arguments")
    if isinstance(call, CancellationPreviewCall) and requested_preview(text) != call.order_ref:
        call = Unsupported(intent="unsupported")
    return {"call": call}


def next_node(state: ChatState):
    return "retrieve_policy" if isinstance(state["call"], PolicyCall) else "finish"


def retrieve_policy(state: ChatState, runtime: Runtime[TurnRuntime]):
    if runtime.context.rag is None:
        raise BusinessError(503, "policy_worker_unavailable")
    call = state["call"]
    try:
        return {"evidence": runtime.context.rag.search(call.query)}
    except InvalidRagQuery:
        return {"call": Clarify(intent="clarify", reason="invalid_arguments")}


def finish(state: ChatState, runtime: Runtime[TurnRuntime]):
    return {"answer": runtime.context.complete(state["call"], state.get("evidence"))}


def ground_policy(state: ChatState, runtime: Runtime[TurnRuntime]):
    evidence = state.get("evidence")
    select = getattr(runtime.context.provider, "select_policy", None)
    if select is None or evidence is None or not evidence.evidence:
        return {}
    return {"evidence": select(state["text"], evidence)}


builder = StateGraph(ChatState, context_schema=TurnRuntime)
builder.add_node("classify", classify)
builder.add_node("retrieve_policy", retrieve_policy)
builder.add_node("ground_policy", ground_policy)
builder.add_node("finish", finish)
builder.add_edge(START, "classify")
builder.add_conditional_edges("classify", next_node, {"retrieve_policy": "retrieve_policy", "finish": "finish"})
builder.add_edge("retrieve_policy", "ground_policy")
builder.add_edge("ground_policy", "finish")
builder.add_edge("finish", END)
GRAPH = builder.compile()


def run_turn(text: str, memory: Memory, runtime: TurnRuntime) -> Answer:
    # Keep transcripts and tool data out of hosted tracing.
    with tracing_context(enabled=False):
        return GRAPH.invoke({"text": text, "memory": memory}, context=runtime)["answer"]
