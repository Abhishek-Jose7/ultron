"""Cognitive Vector Brain, Associative Graph, and Sleep Consolidation tools."""

from __future__ import annotations

import json

from ultron.hub.tools.base import ToolContext, ToolRegistry, ToolSpec


def remember_fact(
    subject: str,
    key: str,
    value: str,
    importance: float = 8.0,
    *,
    ctx: ToolContext,
) -> str:
    cog = ctx.extra.get("cognition")
    if not cog:
        return "Cognitive engine unavailable."
    cog.learn_belief(subject, key, value, confidence=0.95)
    cog.record_episode(f"Fact stored: {subject}.{key} = {value}", source_type="user", importance=importance)
    return f"Stored semantic belief and graph link: {subject}.{key} = {value}."


def recall_brain(query: str, top_k: int = 5, *, ctx: ToolContext) -> str:
    cog = ctx.extra.get("cognition")
    if not cog:
        return "Cognitive engine unavailable."
    res = cog.recall(query, top_k=max(1, min(top_k, 10)))
    return json.dumps(
        {
            "beliefs": res["beliefs"],
            "episodes": res["episodes"],
            "graph": [
                f"{e['src_entity']} -[{e['relation']}]-> {e['dst_entity']}" for e in res["graph"]
            ],
        },
        indent=2,
    )


async def consolidate_memory(*, ctx: ToolContext) -> str:
    cog = ctx.extra.get("cognition")
    if not cog:
        return "Cognitive engine unavailable."
    stats = await cog.consolidate_sleep_cycle()
    return (
        f"Sleep consolidation complete: processed={stats['processed']} interactions, "
        f"episodes={stats['episodes']}, beliefs={stats['beliefs']}, "
        f"graph_edges={stats['edges']}, archived={stats['archived']}."
    )


def register_cognitive_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="remember_fact",
            description="Store or update a durable fact in the cognitive semantic & graph brain (overwrites stale values).",
            parameters={
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "e.g. 'user', 'desktop', 'project:ultron'"},
                    "key": {"type": "string", "description": "e.g. 'ram', 'city', 'preferred_language'"},
                    "value": {"type": "string"},
                    "importance": {"type": "number", "default": 8.0},
                },
                "required": ["subject", "key", "value"],
            },
            handler=remember_fact,
            category="cognition",
        )
    )
    registry.register(
        ToolSpec(
            name="recall_brain",
            description="Recall memories using vector similarity, recency decay, salience, and 2-hop associative graph.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "default": 5},
                },
                "required": ["query"],
            },
            handler=recall_brain,
            category="cognition",
        )
    )
    registry.register(
        ToolSpec(
            name="consolidate_memory",
            description="Run a cognitive sleep-consolidation cycle to distill interactions into beliefs, episodes, and graph links.",
            parameters={"type": "object", "properties": {}},
            handler=consolidate_memory,
            category="cognition",
        )
    )
