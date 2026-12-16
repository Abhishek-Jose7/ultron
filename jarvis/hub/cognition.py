"""Human-style Cognitive Memory: ONNX embeddings, recency/salience decay, associative graph, and sleep consolidation."""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Deque, Dict, List, Optional, Tuple

import httpx
import numpy as np

from jarvis.config import Settings
from jarvis.hub.memory import MemoryStore
from jarvis.logging_setup import get_logger

log = get_logger("jarvis.cognition")

EMBED_DIM = 384
_EMBEDDER_CACHE: Dict[str, Any] = {}
_EMBEDDER_LOCK = threading.Lock()


def _hash_embed(text: str, dim: int = EMBED_DIM) -> np.ndarray:
    """Deterministic lightweight 384-d unit vector fallback using word + char-trigram hashing."""
    vec = np.zeros(dim, dtype=np.float32)
    norm_text = " ".join(re.findall(r"[a-z0-9_]+", text.lower()))
    if not norm_text:
        return vec
    tokens = norm_text.split()
    features: List[str] = list(tokens)
    for tok in tokens:
        if len(tok) >= 3:
            for i in range(len(tok) - 2):
                features.append(tok[i : i + 3])
    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        idx = val % dim
        sign = 1.0 if (val >> 63) == 0 else -1.0
        vec[idx] += sign
    norm = float(np.linalg.norm(vec))
    return (vec / norm) if norm > 1e-8 else vec


def _vec_to_blob(vec: np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm > 1e-8:
        arr = arr / norm
    return arr.tobytes()


def _blob_to_vec(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


class CognitiveEmbedder:
    """Singleton ONNX fastembed embedder (prevents native heap leaks) with deterministic offline fallback."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.cache_dir = settings.models_dir / "fastembed"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _get_onnx_model(self):
        if not self.settings.enable_onnx_embedder:
            return None
        key = f"{self.settings.embedding_model}:{self.cache_dir}"
        if key in _EMBEDDER_CACHE:
            return _EMBEDDER_CACHE[key]

        # Avoid network download attempt when strictly offline unless already cached locally
        has_cached = any(self.cache_dir.iterdir())
        if self.settings.offline_mode and not has_cached:
            return None

        with _EMBEDDER_LOCK:
            if key in _EMBEDDER_CACHE:
                return _EMBEDDER_CACHE[key]
            try:
                from fastembed import TextEmbedding

                model = TextEmbedding(
                    model_name=self.settings.embedding_model,
                    cache_dir=str(self.cache_dir),
                )
                _EMBEDDER_CACHE[key] = model
                log.info("Loaded ONNX embedding model '%s'", self.settings.embedding_model)
                return model
            except Exception as exc:
                log.warning("ONNX embedder unavailable (%s); using deterministic hash embeddings.", exc)
                _EMBEDDER_CACHE[key] = None
                return None

    def embed(self, text: str) -> np.ndarray:
        model = self._get_onnx_model()
        if model is not None:
            try:
                vec = next(model.embed([text]))
                arr = np.asarray(vec, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                return (arr / norm) if norm > 1e-8 else arr
            except Exception as exc:
                log.warning("fastembed inference failed (%s); falling back to hash embed.", exc)
        return _hash_embed(text, EMBED_DIM)


class WorkingMemory:
    """Ephemeral active context per session + ambient state (active window, recent events, open goals)."""

    def __init__(self, max_items: int = 12):
        self._sessions: Dict[str, Deque[Dict[str, str]]] = {}
        self._max_items = max_items
        self.ambient: Dict[str, Any] = {
            "active_app": "",
            "active_window": "",
            "recent_events": [],
        }

    def push(self, session_id: str, role: str, text: str) -> None:
        buf = self._sessions.setdefault(session_id, deque(maxlen=self._max_items))
        buf.append({"role": role, "text": text[:400], "at": datetime.now().strftime("%H:%M")})

    def update_ambient(self, key: str, value: Any) -> None:
        if key == "event":
            ev = self.ambient.setdefault("recent_events", [])
            ev.append(value)
            if len(ev) > 8:
                del ev[:-8]
        else:
            self.ambient[key] = value


class CognitiveBrain:
    """Episodic + Semantic Belief + Associative Graph memory with human decay & sleep consolidation."""

    def __init__(self, settings: Settings, memory: MemoryStore):
        self.settings = settings
        self.memory = memory
        self.embedder = CognitiveEmbedder(settings)
        self.working = WorkingMemory()

    def record_episode(
        self,
        summary: str,
        *,
        source_type: str = "interaction",
        importance: float = 5.0,
    ) -> int:
        vec = self.embedder.embed(summary)
        return self.memory.add_episodic_memory(
            summary=summary,
            embedding_blob=_vec_to_blob(vec),
            source_type=source_type,
            importance=importance,
        )

    def learn_belief(
        self,
        subject: str,
        key: str,
        value: str,
        *,
        confidence: float = 0.9,
    ) -> int:
        text = f"{subject} {key} is {value}"
        vec = self.embedder.embed(text)
        eid = self.memory.upsert_semantic_belief(
            subject=subject,
            key=key,
            value=value,
            embedding_blob=_vec_to_blob(vec),
            confidence=confidence,
        )
        self.memory.upsert_kg_edge(subject, key, value, weight=confidence, evidence=text)
        return eid

    def link_entities(self, src: str, relation: str, dst: str, evidence: str = "") -> None:
        self.memory.upsert_kg_edge(src, relation, dst, evidence=evidence)

    def recall(self, query: str, *, top_k: int = 5) -> Dict[str, Any]:
        """Retrieve relevant episodes (similarity x recency x salience x frequency), beliefs, and 2-hop graph."""
        q_vec = self.embedder.embed(query)
        now = datetime.now().astimezone()

        episodes_raw = self.memory.list_episodic_memories(limit=500)
        scored_episodes: List[Tuple[float, Dict[str, Any]]] = []
        for ep in episodes_raw:
            m_vec = _blob_to_vec(ep["embedding"])
            if m_vec.shape != q_vec.shape:
                continue
            sim = max(0.0, float(np.dot(q_vec, m_vec)))
            try:
                last_dt = datetime.fromisoformat(ep["last_accessed_at"])
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=now.tzinfo)
                hours = max(0.0, (now - last_dt).total_seconds() / 3600.0)
            except Exception:
                hours = 24.0
            recency = math.exp(-0.015 * hours)
            salience = min(1.0, max(0.0, float(ep["importance"]) / 10.0))
            freq = min(1.0, math.log1p(int(ep["access_count"])) / 3.0)
            score = 0.50 * sim + 0.25 * recency + 0.15 * salience + 0.10 * freq
            scored_episodes.append(
                (
                    score,
                    {
                        "id": ep["id"],
                        "summary": ep["summary"],
                        "importance": ep["importance"],
                        "score": round(score, 3),
                        "similarity": round(sim, 3),
                        "created_at": ep["created_at"],
                    },
                )
            )
        scored_episodes.sort(key=lambda x: x[0], reverse=True)
        top_episodes = [ep for _, ep in scored_episodes[:top_k] if _ > 0.12]
        self.memory.reinforce_episodes([ep["id"] for ep in top_episodes])

        # Semantic beliefs (always prefer up-to-date distilled facts)
        beliefs_raw = self.memory.list_semantic_beliefs(limit=300)
        scored_beliefs: List[Tuple[float, Dict[str, Any]]] = []
        for b in beliefs_raw:
            b_vec = _blob_to_vec(b["embedding"])
            if b_vec.shape != q_vec.shape:
                continue
            sim = max(0.0, float(np.dot(q_vec, b_vec)))
            score = sim * float(b.get("confidence", 0.9))
            scored_beliefs.append(
                (
                    score,
                    {
                        "subject": b["subject"],
                        "key": b["key"],
                        "value": b["value"],
                        "confidence": b["confidence"],
                        "score": round(score, 3),
                    },
                )
            )
        scored_beliefs.sort(key=lambda x: x[0], reverse=True)
        top_beliefs = [b for _, b in scored_beliefs[:top_k] if _ > 0.12]

        # Associative 2-hop graph seeds from query words + top belief subjects
        seed_tokens = [t for t in re.findall(r"[a-zA-Z0-9_-]{3,}", query.lower())]
        seed_tokens.extend(b["subject"] for b in top_beliefs)
        seed_tokens.append("user")
        graph_edges = self.memory.get_kg_neighbors(seed_tokens, hops=2, limit=10)

        return {
            "episodes": top_episodes,
            "beliefs": top_beliefs,
            "graph": graph_edges,
            "ambient": self.working.ambient,
        }

    def build_context_block(self, query: str) -> str:
        """Compact cognitive memory injection block for system prompts."""
        recalled = self.recall(query, top_k=4)
        parts: List[str] = []
        if recalled["beliefs"]:
            parts.append(
                "Known facts/beliefs: "
                + "; ".join(f"{b['subject']}.{b['key']}={b['value']}" for b in recalled["beliefs"])
            )
        if recalled["episodes"]:
            parts.append(
                "Relevant episodes: " + " | ".join(ep["summary"] for ep in recalled["episodes"])
            )
        if recalled["graph"]:
            parts.append(
                "Associative graph: "
                + "; ".join(f"{e['src_entity']}-[{e['relation']}]->{e['dst_entity']}" for e in recalled["graph"][:6])
            )
        if recalled["ambient"].get("active_window"):
            parts.append(f"Active window: {recalled['ambient']['active_window']}")
        return "\n".join(parts)

    # --- Background Sleep Consolidation ---

    async def consolidate_sleep_cycle(self) -> Dict[str, int]:
        """Distill unconsolidated interactions into episodes, updated beliefs, and graph edges; prune stale noise."""
        cursor = int(self.memory.get_preference("system", "last_consolidated_interaction_id", 0) or 0)
        rows = self.memory.get_unconsolidated_interactions(after_id=cursor, limit=40)
        if not rows:
            cutoff = (datetime.now().astimezone() - timedelta(days=30)).isoformat()
            archived = self.memory.archive_stale_episodes(cutoff)
            return {"processed": 0, "episodes": 0, "beliefs": 0, "edges": 0, "archived": archived}

        extracted: Optional[Dict[str, Any]] = None
        if self.settings.has_groq:
            extracted = await self._consolidate_via_groq(rows)
        if extracted is None and not self.settings.offline_mode:
            extracted = await self._consolidate_via_ollama(rows)
        elif extracted is None:
            extracted = await self._consolidate_via_ollama(rows)

        if extracted is None:
            extracted = self._consolidate_deterministic(rows)

        ep_count = 0
        for ep in extracted.get("episodes", []):
            summary = str(ep.get("summary") or "").strip()
            if summary:
                self.record_episode(summary, source_type="sleep_cycle", importance=float(ep.get("importance", 5.0)))
                ep_count += 1

        bel_count = 0
        for bel in extracted.get("beliefs", []):
            subj = str(bel.get("subject") or "user").strip()
            key = str(bel.get("key") or "").strip()
            val = str(bel.get("value") or "").strip()
            if subj and key and val:
                self.learn_belief(subj, key, val, confidence=float(bel.get("confidence", 0.9)))
                bel_count += 1

        edge_count = 0
        for rel in extracted.get("relations", []):
            src = str(rel.get("src") or "").strip()
            r = str(rel.get("relation") or "").strip()
            dst = str(rel.get("dst") or "").strip()
            if src and r and dst:
                self.link_entities(src, r, dst)
                edge_count += 1

        max_id = max(int(r["id"]) for r in rows)
        self.memory.set_preference("system", "last_consolidated_interaction_id", max_id)

        cutoff = (datetime.now().astimezone() - timedelta(days=30)).isoformat()
        archived = self.memory.archive_stale_episodes(cutoff)
        log.info(
            "Sleep consolidation processed=%d episodes=%d beliefs=%d edges=%d archived=%d",
            len(rows),
            ep_count,
            bel_count,
            edge_count,
            archived,
        )
        return {
            "processed": len(rows),
            "episodes": ep_count,
            "beliefs": bel_count,
            "edges": edge_count,
            "archived": archived,
        }

    def _consolidation_prompt(self, rows: List[Dict[str, Any]]) -> str:
        transcript = "\n".join(
            f"[{r['timestamp'][:16]}] User: {r['user_input']}\nAssistant: {r['response']}" for r in rows
        )
        return (
            "Distill these interactions into long-term human-like memory. Return ONLY valid JSON with keys:\n"
            '- "episodes": [{"summary": str, "importance": 1-10}]\n'
            '- "beliefs": [{"subject": str, "key": str, "value": str, "confidence": 0.1-1.0}] (durable facts/preferences)\n'
            '- "relations": [{"src": str, "relation": str, "dst": str}] (associative graph edges)\n\n'
            f"Interactions:\n{transcript[:6000]}"
        )

    async def _consolidate_via_groq(self, rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        try:
            from groq import AsyncGroq

            client = AsyncGroq(api_key=self.settings.groq_api_key, timeout=15.0)
            resp = await client.chat.completions.create(
                model=self.settings.groq_model,
                messages=[{"role": "user", "content": self._consolidation_prompt(rows)}],
                temperature=0.1,
                max_tokens=900,
                response_format={"type": "json_object"},
            )
            return json.loads(resp.choices[0].message.content or "{}")
        except Exception as exc:
            log.debug("Groq consolidation skipped: %s", exc)
            return None

    async def _consolidate_via_ollama(self, rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{self.settings.ollama_base_url.rstrip('/')}/api/chat",
                    json={
                        "model": self.settings.ollama_model,
                        "messages": [{"role": "user", "content": self._consolidation_prompt(rows)}],
                        "stream": False,
                        "format": "json",
                    },
                )
                resp.raise_for_status()
                content = resp.json().get("message", {}).get("content", "{}")
                return json.loads(content)
        except Exception:
            return None

    def _consolidate_deterministic(self, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Zero-LLM offline rule extractor so consolidation never fails offline."""
        episodes: List[Dict[str, Any]] = []
        beliefs: List[Dict[str, Any]] = []
        relations: List[Dict[str, Any]] = []

        for r in rows:
            u = r["user_input"].strip()
            a = r["response"].strip()
            low = u.lower()
            if len(u.split()) >= 4:
                imp = 7.0 if any(k in low for k in ("remember", "important", "always", "prefer", "project", "server")) else 4.0
                episodes.append({"summary": f"User said: {u[:180]} | Reply: {a[:140]}", "importance": imp})

            m_my = re.search(r"\bmy\s+([a-z0-9_ ]{2,25}?)\s+is\s+([^.!?\n]{2,60})", u, re.IGNORECASE)
            if m_my:
                key = m_my.group(1).strip().replace(" ", "_")
                val = m_my.group(2).strip()
                beliefs.append({"subject": "user", "key": key, "value": val, "confidence": 0.85})
                relations.append({"src": "user", "relation": key, "dst": val})

            m_pref = re.search(r"\bi\s+(?:live in|use|prefer|work on|am building)\s+([^.!?\n]{2,60})", u, re.IGNORECASE)
            if m_pref:
                val = m_pref.group(1).strip()
                relations.append({"src": "user", "relation": "associated_with", "dst": val})

        return {"episodes": episodes, "beliefs": beliefs, "relations": relations}
