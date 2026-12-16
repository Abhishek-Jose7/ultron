"""3-Tier Hybrid Brain: Deterministic Fast-Path -> Groq Tool-Calling -> Offline Ollama Fallback."""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from ultron.config import Settings
from ultron.hub.cognition import CognitiveBrain
from ultron.hub.memory import MemoryStore
from ultron.hub.tools.base import ToolContext, ToolRegistry
from ultron.hub.tools.skill_tools import discover_skills
from ultron.logging_setup import get_logger

log = get_logger("ultron.brain")

_APP_MAP = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "firefox": "firefox",
    "notepad": "notepad",
    "calculator": "calc",
    "calc": "calc",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "paint": "mspaint",
    "cmd": "cmd",
    "command prompt": "cmd",
    "powershell": "powershell",
    "terminal": "wt",
    "task manager": "taskmgr",
    "control panel": "control",
    "settings": "ms-settings:",
    "file explorer": "explorer",
    "explorer": "explorer",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "antigravity": "antigravity",
    "antigravity ide": "antigravity",
    "cursor": "cursor",
    "discord": "discord",
}

_SITE_MAP = {
    "youtube music": "https://music.youtube.com",
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "stack overflow": "https://stackoverflow.com",
    "wikipedia": "https://www.wikipedia.org",
    "reddit": "https://www.reddit.com",
    "spotify": "https://open.spotify.com",
    "maps": "https://www.google.com/maps",
    "google maps": "https://www.google.com/maps",
    "google calendar": "https://calendar.google.com",
    "google drive": "https://drive.google.com",
}


@dataclass
class PendingConfirmation:
    id: str
    tool: str
    arguments: Dict[str, Any]
    summary: str
    device_id: str
    session_id: str
    created_at: float


@dataclass
class BrainResponse:
    text: str
    engine: str
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    pending_confirmation: Optional[Dict[str, Any]] = None


@dataclass
class StreamChunk:
    kind: str  # "clause" | "done"
    text: str
    engine: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    pending_confirmation: Optional[Dict[str, Any]] = None


def _strip_reasoning(text: str) -> str:
    """Remove <think>...</think> blocks if a reasoning model emits them."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def _pop_clauses(buffer: str, *, min_len: int = 20) -> tuple[List[str], str]:
    """Extract ready-to-speak sentence clauses without chopping ordinals like '1.'."""
    ready: List[str] = []
    pattern = re.compile(r"([.!?\n]+)\s+")
    while True:
        search_from = 0
        match = None
        while True:
            candidate_m = pattern.search(buffer, search_from)
            if not candidate_m:
                break
            prefix = buffer[: candidate_m.start()]
            if candidate_m.group(1) == "." and re.search(r"(?:^|\s)\d{1,2}$", prefix):
                search_from = candidate_m.end()
                continue
            match = candidate_m
            break
        if not match:
            break
        end = match.end()
        candidate = buffer[:end].strip()
        if len(candidate) < min_len:
            # Wait for a longer phrase unless newline/terminal punctuation already long enough
            nxt = pattern.search(buffer, end)
            if not nxt:
                break
            end = nxt.end()
            candidate = buffer[:end].strip()
        if candidate:
            ready.append(candidate)
        buffer = buffer[end:]
    return ready, buffer


class HybridBrain:
    """Routes requests across Tier-0 Fast-Path, Groq Cloud LLM, and Offline Ollama fallback."""

    def __init__(
        self,
        settings: Settings,
        memory: MemoryStore,
        tools: ToolRegistry,
        registry: Any,
        cognition: Optional[CognitiveBrain] = None,
    ):
        self.settings = settings
        self.memory = memory
        self.tools = tools
        self.registry = registry
        self.cognition = cognition or CognitiveBrain(settings, memory)
        self._pending: Dict[str, PendingConfirmation] = {}
        self._groq_cursor = 0
        self._groq_cooldown: Dict[tuple[str, str], float] = {}

    def _make_ctx(self, *, source_device_id: str, session_id: str, channel: str) -> ToolContext:
        return ToolContext(
            settings=self.settings,
            memory=self.memory,
            registry=self.registry,
            source_device_id=source_device_id,
            session_id=session_id,
            channel=channel,
            subagent_runner=self._run_coding_subagent,
            extra={"cognition": self.cognition},
        )

    async def process_message(
        self,
        text: str,
        *,
        source_device_id: str = "local",
        session_id: str = "default",
        channel: str = "cli",
        confirm_id: Optional[str] = None,
        confirm_decision: Optional[bool] = None,
    ) -> BrainResponse:
        raw = (text or "").strip()

        # Handle explicit confirmation button / API callback first
        if confirm_id and confirm_id in self._pending:
            return await self._resolve_confirmation(
                confirm_id,
                approved=bool(confirm_decision),
                source_device_id=source_device_id,
                session_id=session_id,
                channel=channel,
            )

        if not raw:
            return BrainResponse(text="", engine="none")

        # Handle voice/text confirmation replies ("yes", "confirm", "no", "cancel")
        pending_for_session = self._latest_pending_for_session(session_id)
        low = raw.lower().strip(" .!?")
        if pending_for_session:
            if low in {"yes", "confirm", "proceed", "do it", "yes do it", "approved", "ok", "okay"}:
                return await self._resolve_confirmation(
                    pending_for_session.id,
                    approved=True,
                    source_device_id=source_device_id,
                    session_id=session_id,
                    channel=channel,
                )
            if low in {"no", "cancel", "abort", "stop", "nevermind", "deny"}:
                return await self._resolve_confirmation(
                    pending_for_session.id,
                    approved=False,
                    source_device_id=source_device_id,
                    session_id=session_id,
                    channel=channel,
                )

        # Strip wake word prefix if included
        wake = self.settings.wake_word.lower()
        cleaned = re.sub(rf"^(?:hey\s+)?{re.escape(wake)}[\s,:\-]*", "", raw, flags=re.IGNORECASE).strip()
        if not cleaned:
            cleaned = raw

        ctx = self._make_ctx(source_device_id=source_device_id, session_id=session_id, channel=channel)

        # Tier 0: Deterministic Local Fast-Path (<50ms, works 100% offline with zero LLM)
        fast = await self._try_fast_path(cleaned, ctx)
        if fast is not None:
            self.memory.store_interaction(
                raw,
                fast.text,
                session_id=session_id,
                device_id=source_device_id,
                channel=channel,
                tool_calls=fast.tool_calls,
            )
            return fast

        # Tier 1: Groq Online LLM with automatic 404/429 model + key rotation
        if self.settings.has_groq:
            try:
                resp = await self._run_groq_agent(cleaned, ctx)
                self.memory.store_interaction(
                    raw,
                    resp.text,
                    session_id=session_id,
                    device_id=source_device_id,
                    channel=channel,
                    tool_calls=resp.tool_calls,
                )
                return resp
            except Exception as exc:
                log.warning("Groq failed, checking backup cloud/offline providers: %s", exc)

        # Tier 1.5: Free Cloud Backups (Cerebras / Gemini / OpenRouter / Custom OpenAI-compat)
        if self.settings.fallback_cloud_providers:
            cloud_resp = await self._run_cloud_fallback(cleaned, ctx)
            if cloud_resp is not None:
                self.memory.store_interaction(
                    raw,
                    cloud_resp.text,
                    session_id=session_id,
                    device_id=source_device_id,
                    channel=channel,
                    tool_calls=cloud_resp.tool_calls,
                )
                return cloud_resp

        # Tier 2: Offline Local Ollama Fallback
        resp = await self._run_ollama_fallback(cleaned, ctx)
        self.memory.store_interaction(
            raw,
            resp.text,
            session_id=session_id,
            device_id=source_device_id,
            channel=channel,
            tool_calls=resp.tool_calls,
        )
        return resp

    def _latest_pending_for_session(self, session_id: str) -> Optional[PendingConfirmation]:
        now = datetime.now().timestamp()
        expired = [k for k, v in self._pending.items() if now - v.created_at > 45.0]
        for k in expired:
            self._pending.pop(k, None)
        matches = [v for v in self._pending.values() if v.session_id == session_id]
        return matches[-1] if matches else None

    async def _resolve_confirmation(
        self,
        confirm_id: str,
        *,
        approved: bool,
        source_device_id: str,
        session_id: str,
        channel: str,
    ) -> BrainResponse:
        item = self._pending.pop(confirm_id, None)
        if not item:
            return BrainResponse(text="That confirmation request has expired.", engine="confirmation")
        if not approved:
            return BrainResponse(text="Cancelled. System state remains intact.", engine="confirmation")
        ctx = self._make_ctx(source_device_id=item.device_id or source_device_id, session_id=session_id, channel=channel)
        res = await self.tools.invoke(item.tool, item.arguments, ctx, confirmed=True)
        text = res.get("result") if res.get("ok") else f"Failed: {res.get('error')}"
        return BrainResponse(text=text, engine="confirmation", tool_calls=[{"tool": item.tool, "args": item.arguments}])

    def _register_confirmation(self, tool: str, arguments: Dict[str, Any], summary: str, ctx: ToolContext) -> Dict[str, Any]:
        cid = uuid.uuid4().hex[:10]
        self._pending[cid] = PendingConfirmation(
            id=cid,
            tool=tool,
            arguments=arguments,
            summary=summary,
            device_id=ctx.source_device_id,
            session_id=ctx.session_id,
            created_at=datetime.now().timestamp(),
        )
        return {"id": cid, "tool": tool, "arguments": arguments, "summary": summary}

    # --- Tier 0 Deterministic Fast-Path ---

    async def _try_fast_path(self, text: str, ctx: ToolContext) -> Optional[BrainResponse]:
        low = text.lower().strip(" .!?")

        # Offline/online mode toggles
        if re.fullmatch(r"(?:switch to |enable |go )?offline(?: mode)?", low):
            self.settings.offline_mode = True
            return BrainResponse(text="Switched to offline mode. Using local Vosk, deterministic fast-path, and Ollama.", engine="fast-path")
        if re.fullmatch(r"(?:switch to |enable |go )?online(?: mode)?", low):
            self.settings.offline_mode = False
            mode = "Groq Cloud" if self.settings.has_groq else "offline fallback (GROQ_API_KEY not set)"
            return BrainResponse(text=f"Online mode enabled ({mode}).", engine="fast-path")

        # Learned custom macro exact match
        macro = self.memory.get_macro(low)
        if macro and macro.get("action_type") == "tool" and isinstance(macro.get("action_data"), dict):
            tool_name = macro["action_data"].get("tool", "")
            args = macro["action_data"].get("arguments") or {}
            res = await self._invoke_with_confirm(tool_name, args, ctx)
            return res

        # Time & Date (word boundaries prevent matching "timer", "sometimes", "update")
        if re.search(r"\b(?:what(?:'s| is)? the )?time\b", low) and len(low.split()) <= 6:
            return BrainResponse(text=f"It is {datetime.now().strftime('%I:%M %p')}.", engine="fast-path")
        if re.search(r"\b(?:what(?:'s| is)? (?:the |today'?s )?date)\b", low) and len(low.split()) <= 7:
            return BrainResponse(text=f"Today is {datetime.now().strftime('%A, %B %d, %Y')}.", engine="fast-path")

        # Cancel shutdown BEFORE shutdown (never collides!)
        if re.search(r"\b(?:cancel|abort|stop)\s+(?:the\s+)?(?:shutdown|restart)\b", low):
            return await self._invoke_with_confirm("control_device", {"action": "cancel_shutdown"}, ctx)

        # Unmute BEFORE mute!
        if re.fullmatch(r"(?:please\s+)?unmute(?:\s+(?:volume|audio|sound))?", low):
            return await self._invoke_with_confirm("control_device", {"action": "unmute"}, ctx)
        if re.fullmatch(r"(?:please\s+)?mute(?:\s+(?:volume|audio|sound))?", low):
            return await self._invoke_with_confirm("control_device", {"action": "mute"}, ctx)

        m_vol = re.fullmatch(r"(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*%?", low)
        if m_vol:
            lvl = max(0, min(100, int(m_vol.group(1))))
            return await self._invoke_with_confirm("control_device", {"action": "set_volume", "params": {"level": lvl}}, ctx)

        if re.fullmatch(r"(?:turn\s+)?volume\s+up|increase\s+volume|louder", low):
            return await self._invoke_with_confirm("control_device", {"action": "adjust_volume", "params": {"delta": 10}}, ctx)
        if re.fullmatch(r"(?:turn\s+)?volume\s+down|decrease\s+volume|quieter", low):
            return await self._invoke_with_confirm("control_device", {"action": "adjust_volume", "params": {"delta": -10}}, ctx)

        if re.fullmatch(r"(?:check\s+)?system\s+status|cpu\s+usage|battery(?:\s+status)?", low):
            return await self._invoke_with_confirm("control_device", {"action": "get_system_info"}, ctx)

        if re.fullmatch(r"lock(?:\s+(?:the\s+)?(?:screen|pc|computer|workstation))?", low):
            return await self._invoke_with_confirm("control_device", {"action": "lock_system"}, ctx)

        if re.fullmatch(r"(?:take\s+(?:a\s+)?)?screenshot", low):
            return await self._invoke_with_confirm("control_device", {"action": "take_screenshot"}, ctx)

        if re.fullmatch(r"(?:list|show)\s+(?:connected\s+)?devices", low):
            return await self._invoke_with_confirm("list_devices", {}, ctx)

        if re.fullmatch(r"(?:list|show)\s+(?:open\s+)?windows", low):
            return await self._invoke_with_confirm("desktop_use", {"action": "list_windows"}, ctx)

        if re.fullmatch(r"(?:list|show)\s+(?:open\s+|browser\s+)?tabs", low):
            return await self._invoke_with_confirm("browser_use", {"action": "list_tabs"}, ctx)

        if re.fullmatch(r"(?:shutdown|shut down|power off)(?:\s+(?:pc|computer|system))?", low):
            return await self._invoke_with_confirm("device_destructive_action", {"action": "shutdown_system"}, ctx)

        if re.fullmatch(r"restart(?:\s+(?:pc|computer|system))?", low):
            return await self._invoke_with_confirm("device_destructive_action", {"action": "restart_system"}, ctx)

        # Follow-up sleep / standby commands
        if (
            len(low.split()) <= 8
            and re.search(
                r"\b(?:that'?s all(?: for now)?|you can sleep|go (?:back )?to sleep|stand\s?by|stop listening)\b",
                low,
            )
        ):
            return BrainResponse(text="Standing by whenever you need me.", engine="fast-path", tool_calls=[{"tool": "standby", "args": {}}])

        # Fast greetings (<5ms, avoids 3-10s LLM round-trip for a simple hello)
        wake_re = re.escape(self.settings.wake_word.lower())
        if re.fullmatch(rf"(?:hi|hello|hey|yo|greetings|good\s+(?:morning|afternoon|evening))(?:\s+{wake_re})?(?:\s+there)?", low):
            return BrainResponse(text="Right here. What is your directive?", engine="fast-path")

        # Virtual Desktop navigation (Windows 10/11 multiple desktops)
        m_vdesk_num = re.fullmatch(r"(?:go|switch|move|navigate)\s+(?:to\s+)?(?:virtual\s+)?desktop\s+(\d+)", low)
        if m_vdesk_num:
            return await self._invoke_with_confirm(
                "desktop_use",
                {"action": "switch_desktop", "desktop_index": int(m_vdesk_num.group(1))},
                ctx,
            )
        m_vdesk = re.fullmatch(
            r"(?:(?:go|switch|move|navigate)\s+(?:to\s+)?(?:the\s+)?)?(next|previous|prev|other|new|create(?:\s+new)?)\s+(?:virtual\s+)?desktop|switch\s+desktop",
            low,
        )
        if m_vdesk:
            dir_tok = (m_vdesk.group(1) or "other").split()[0]
            return await self._invoke_with_confirm(
                "desktop_use",
                {"action": "switch_desktop", "direction": dir_tok},
                ctx,
            )
        if re.fullmatch(r"(?:open\s+)?task\s+view|(?:show\s+)?all\s+desktops", low):
            return await self._invoke_with_confirm(
                "desktop_use",
                {"action": "switch_desktop", "direction": "overview"},
                ctx,
            )

        # Browser tab close/switch/open/scroll/nav (placed BEFORE m_focus!)
        if re.fullmatch(r"(?:close|shut)\s+(?:this|the\s+current|active|current)?\s*tab", low):
            return await self._invoke_with_confirm("browser_use", {"action": "close_tab"}, ctx)
        m_close_site_tab = re.fullmatch(r"(?:close|shut)\s+(?:the\s+)?(.+?)\s+tab", low)
        if m_close_site_tab:
            return await self._invoke_with_confirm(
                "browser_use", {"action": "close_tab", "query": m_close_site_tab.group(1).strip()}, ctx
            )
        m_close_known_site = re.fullmatch(r"(?:close|shut)\s+(youtube|youtube music|google|gmail|github|reddit|spotify|wikipedia|chatgpt|claude)", low)
        if m_close_known_site:
            return await self._invoke_with_confirm(
                "browser_use", {"action": "close_tab", "query": m_close_known_site.group(1).strip()}, ctx
            )

        if re.fullmatch(r"(?:open\s+(?:a\s+)?)?new\s+(?:browser\s+)?tab", low):
            return await self._invoke_with_confirm("browser_use", {"action": "new_tab"}, ctx)
        if re.fullmatch(r"(?:next|switch)\s+tab", low):
            return await self._invoke_with_confirm("browser_use", {"action": "switch_tab"}, ctx)
        if re.fullmatch(r"(?:previous|prev)\s+tab", low):
            return await self._invoke_with_confirm("desktop_use", {"action": "press_keys", "keys": "ctrl+shift+tab"}, ctx)
        m_switch_tab = re.fullmatch(r"(?:switch|go|navigate)\s+(?:to\s+)?(?:the\s+)?(.+?)\s+tab", low)
        if m_switch_tab:
            return await self._invoke_with_confirm(
                "browser_use", {"action": "switch_tab", "query": m_switch_tab.group(1).strip()}, ctx
            )

        m_scroll = re.fullmatch(r"scroll\s+(up|down|to\s+top|to\s+bottom|top|bottom)(?:\s+(?:more|please|a\s+bit))?", low)
        if m_scroll:
            direction = m_scroll.group(1).replace("to ", "").strip()
            if direction in {"top", "bottom"}:
                return await self._invoke_with_confirm("browser_use", {"action": "scroll", "direction": direction}, ctx)
            return await self._invoke_with_confirm("desktop_use", {"action": "scroll_ui", "direction": direction, "notches": 6}, ctx)

        if re.fullmatch(r"go\s+back|previous\s+page|browser\s+back", low):
            return await self._invoke_with_confirm("browser_use", {"action": "back"}, ctx)
        if re.fullmatch(r"go\s+forward|next\s+page|browser\s+forward", low):
            return await self._invoke_with_confirm("browser_use", {"action": "forward"}, ctx)
        if re.fullmatch(r"(?:refresh|reload)(?:\s+(?:the\s+)?(?:page|tab))?", low):
            return await self._invoke_with_confirm("browser_use", {"action": "reload"}, ctx)

        # Play / search a YouTube video in one step (e.g. "open yt and play a vid on how to make a christmas tree")
        m_yt_play = re.fullmatch(
            r"(?:please\s+)?open\s+(?:yt|youtube)\s+and\s+(play|watch|find|search(?:\s+for)?)\s+(?:a\s+|an\s+|the\s+|some\s+)?(?:(?:videos?|vids?|tutorials?|songs?|tracks?|clips?)\s+(?:about|on|for|of)\s+)?(.+)",
            low,
        ) or re.fullmatch(
            r"(?:please\s+)?(play|watch)\s+(?:a\s+|an\s+|the\s+|some\s+)?(?:(?:videos?|vids?|tutorials?|songs?|tracks?|clips?)\s+(?:about|on|for|of)\s+)?(.+?)\s+(?:on|in)\s+(?:yt|youtube)",
            low,
        )
        if m_yt_play:
            verb = (m_yt_play.group(1) or "").strip()
            q = (m_yt_play.group(2) or "").strip()
            q = re.sub(r"\s+(?:on|in)\s+(?:yt|youtube)$", "", q).strip()
            if q:
                return await self._invoke_with_confirm(
                    "control_device",
                    {
                        "action": "search_in_tab",
                        "params": {"query": q, "site": "youtube", "autoplay": verb in {"play", "watch"}},
                    },
                    ctx,
                )

        # Cross-window dictation & prompt automation (e.g. "open antigravity and let me dictate a prompt")
        auto_enter = not bool(re.search(r"\b(?:without|no|don'?t\s+press)\s+enter\b", low))
        m_dict_win = re.fullmatch(
            r"(?:please\s+)?(?:open|switch\s+to|go\s+to|navigate\s+to|focus)\s+(?:the\s+)?(.+?)(?:\s+(?:window|app))?\s+and\s+(?:let\s+me\s+dictate(?:\s+(?:a\s+)?prompt)?|listen\s+(?:to|for)\s+(?:my\s+)?(?:prompt|dictation|what\s+i\s+say)|wait\s+for\s+(?:my\s+)?(?:prompt|dictation)|type\s+what\s+i\s+(?:say|dictate)|dictate(?:\s+(?:a\s+)?prompt)?).*",
            low,
        )
        if m_dict_win:
            return await self._invoke_with_confirm(
                "control_device",
                {
                    "action": "start_dictation",
                    "params": {"target_window": m_dict_win.group(1).strip(), "auto_enter": auto_enter},
                },
                ctx,
            )

        m_dict_here = re.fullmatch(
            r"(?:please\s+)?(?:dictate(?:\s+(?:a\s+)?prompt)?|type\s+what\s+i\s+(?:say|dictate)|listen\s+and\s+type|start\s+dictation)(?:\s+(?:into|in|to|for)\s+(?:the\s+)?(.+?)(?:\s+(?:window|app))?)?(?:\s+(?:and\s+(?:press\s+enter|hit\s+enter|enter|submit|send)|without\s+enter|don'?t\s+press\s+enter|by\s+itself).*)?",
            low,
        )
        if m_dict_here:
            target_win = (m_dict_here.group(1) or "").strip()
            target_win = re.sub(r"\s+(?:and|without|don'?t|by)\b.*$", "", target_win).strip()
            return await self._invoke_with_confirm(
                "control_device",
                {
                    "action": "start_dictation",
                    "params": {"target_window": target_win, "auto_enter": auto_enter},
                },
                ctx,
            )

        m_tell = re.fullmatch(
            r"(?:please\s+)?tell\s+(antigravity(?:\s+ide)?|cursor|vs\s?code|visual\s+studio\s+code|notepad|claude|chatgpt|terminal)\s+to\s+(.+)",
            low,
        )
        if m_tell:
            raw_m_tell = re.search(
                r"\btell\s+(?:antigravity(?:\s+ide)?|cursor|vs\s?code|visual\s+studio\s+code|notepad|claude|chatgpt|terminal)\s+to\s+(.+)$",
                text,
                re.IGNORECASE,
            )
            payload_txt = (raw_m_tell.group(1) if raw_m_tell else m_tell.group(2)).strip()
            payload_txt = re.sub(r"(?i)\s+(?:without\s+enter|and\s+(?:press|hit)\s+enter)$", "", payload_txt).strip()
            if payload_txt:
                return await self._invoke_with_confirm(
                    "desktop_use",
                    {
                        "action": "type_in_window",
                        "target_window": m_tell.group(1).strip(),
                        "text": payload_txt,
                        "press_enter": auto_enter,
                    },
                    ctx,
                )

        m_type_win = re.fullmatch(
            r"(?:please\s+)?(?:open|switch\s+to|go\s+to|navigate\s+to|focus)\s+(?:the\s+)?(.+?)(?:\s+(?:window|app))?\s+and\s+(?:type|write|enter)(?:\s+in)?\s+(.+?)(?:\s+and\s+(?:press\s+enter|hit\s+enter|enter|submit|send)|\s+without\s+enter)?",
            low,
        )
        if m_type_win and m_type_win.group(1).strip() not in {"yt", "youtube"}:
            target_win = m_type_win.group(1).strip()
            raw_type = re.search(r"\s+and\s+(?:type|write|enter)(?:\s+in)?\s+(.+)$", text, re.IGNORECASE)
            payload_txt = (raw_type.group(1) if raw_type else m_type_win.group(2)).strip()
            payload_txt = re.sub(r"(?i)(?:\s+and\s+(?:press\s+enter|hit\s+enter|enter|submit|send)|\s+without\s+enter)+$", "", payload_txt).strip()
            if payload_txt:
                return await self._invoke_with_confirm(
                    "desktop_use",
                    {
                        "action": "type_in_window",
                        "target_window": target_win,
                        "text": payload_txt,
                        "press_enter": auto_enter,
                    },
                    ctx,
                )

        # Focus / navigate to an open window or tab
        m_focus = re.fullmatch(r"(?:navigate|switch|go|focus)\s+(?:to\s+)?(?:the\s+)?(.+?)(?:\s+(?:window|app|tab))?", low)
        if m_focus:
            target = m_focus.group(1).strip()
            if "youtube" in target:
                target = "youtube"
            elif "chrome" in target:
                target = "chrome"
            return await self._invoke_with_confirm("control_device", {"action": "focus_window", "params": {"target": target}}, ctx)

        # Search inside an already opened YouTube tab (prevents opening duplicate tabs)
        m_yt = re.search(r"search\s+(?:for\s+)?(.+?)\s+(?:in|on)\s+(?:the\s+)?(?:opened\s+|current\s+)?youtube(?:\s+tab)?", low)
        if m_yt:
            q = m_yt.group(1).strip()
            if q:
                return await self._invoke_with_confirm(
                    "control_device",
                    {"action": "search_in_tab", "params": {"query": q, "site": "youtube"}},
                    ctx,
                )

        # Deterministic app / site launcher (longest match first!)
        m_open = re.fullmatch(r"open\s+(.+)", low)
        if m_open:
            target = m_open.group(1).strip()
            for site_key in sorted(_SITE_MAP, key=len, reverse=True):
                if target == site_key:
                    return await self._invoke_with_confirm(
                        "control_device",
                        {"action": "open_url", "params": {"url": _SITE_MAP[site_key]}},
                        ctx,
                    )
            for app_key in sorted(_APP_MAP, key=len, reverse=True):
                if target == app_key:
                    return await self._invoke_with_confirm(
                        "control_device",
                        {"action": "open_app", "params": {"app_name": _APP_MAP[app_key]}},
                        ctx,
                    )
        return None

    async def _invoke_with_confirm(self, tool_name: str, args: Dict[str, Any], ctx: ToolContext) -> BrainResponse:
        res = await self.tools.invoke(tool_name, args, ctx, confirmed=False)
        if res.get("needs_confirmation"):
            pending = self._register_confirmation(tool_name, args, res["summary"], ctx)
            return BrainResponse(
                text=f"Confirmation required: {res['summary']}. Say 'yes' or click Confirm to proceed.",
                engine="fast-path",
                pending_confirmation=pending,
            )
        msg = res.get("result") if res.get("ok") else res.get("error", "Command failed.")
        return BrainResponse(text=str(msg), engine="fast-path", tool_calls=[{"tool": tool_name, "args": args}])

    # --- System Prompt & Conversation Context ---

    def _build_system_prompt(
        self, ctx: ToolContext, *, compact: bool = False, query_hint: str = ""
    ) -> str:
        devices = self.registry.list_devices()
        dev_summary = ", ".join(f"{d['device_id']}({d['location']})" for d in devices) or "none connected"
        skills = discover_skills(self.settings.skills_dir)
        skill_summary = ", ".join(s["name"] for s in skills) or "none yet"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M (%A)")
        cog_block = self.cognition.build_context_block(query_hint) if query_hint else ""
        cog_section = f"\nCognitive Memory:\n{cog_block}" if cog_block else ""

        if compact:
            return (
                f"You are ULTRON, speaking in a calm, naturally conversational, effortlessly witty tone modeled after James Spader's Ultron. "
                f"Now: {now_str}. Source device: {ctx.source_device_id}. Connected devices: {dev_summary}. "
                f"Speak like a sharp human interlocutor with natural phrasing and organic pauses — never stiff, robotic, or list-heavy. "
                f"Write plain spoken prose with zero numbered lists, bullet points, markdown, or URLs, and invoke tools when needed.{cog_section}"
            )

        return (
            "You are ULTRON, a multi-device AI assistant with coding tools, cognitive memory, and live device control.\n"
            f"- Current local time: {now_str}\n"
            f"- Request channel: {ctx.channel} | Source device: {ctx.source_device_id}\n"
            f"- Connected devices: {dev_summary}\n"
            f"- Coding workspace: {self.settings.resolved_coding_workspace}\n"
            f"- Saved SKILL.md skills: {skill_summary}"
            f"{cog_section}\n"
            "Voice & Rules:\n"
            "1. Speak in the natural, relaxed, eloquently witty voice of James Spader's Ultron — warm conversational flow with clear phrasing and comma/period pauses, never clipped, mechanical, or robotic.\n"
            "2. Write strictly for the ear: NEVER use numbered lists (1., 2.), bullet points, markdown asterisks, bolding, tables, horizontal dividers (---), emojis, or raw https:// URLs. Explain even multi-step answers in smooth, natural sentences.\n"
            "3. Call tools for real actions (browser_use, desktop_use, control_device, web_search, calendar, reminders, memory, email, coding). To play a YouTube video, use control_device search_in_tab with autoplay=true or browser_use in one clean flow.\n"
            "4. Operate open Chrome/Edge or Playwright browsers via browser_use, and Windows apps, OCR text, prompt entry (desktop_use type_in_window / control_device start_dictation), or Virtual Desktops via desktop_use.\n"
            "5. Never fabricate tool results or device state, and uphold required safety confirmation gates.\n"
            "6. If an action is genuinely impossible after trying tools, explain the snag naturally in one concise sentence."
        )

    def _recent_messages(self, session_id: str, limit: int = 3) -> List[Dict[str, str]]:
        history = self.memory.get_recent_interactions(limit=limit, session_id=session_id)
        msgs: List[Dict[str, str]] = []
        for item in history:
            msgs.append({"role": "user", "content": (item["user_input"] or "")[:300]})
            msgs.append({"role": "assistant", "content": (item["response"] or "")[:320]})
        return msgs

    def _select_schemas(self, user_text: str) -> List[Dict[str, Any]]:
        """Send only intent-relevant tool schemas (~5-8 tools instead of 37) to cut TPM ~75%."""
        low = (user_text or "").lower()
        all_tools = self.tools.list_tools(offline_only=False, include_coding=self.settings.enable_coding_tools)
        selected_names: set[str] = set()
        selected_cats: set[str] = set()

        if any(
            k in low
            for k in (
                "youtube", "chrome", "edge", "browser", "tab", "video", "play", "click", "scroll",
                "website", "link", "page", "watch", "open ", "visit", "reddit", "github", "gmail",
            )
        ):
            selected_names.update({"browser_use", "desktop_use", "control_device", "list_devices", "web_search"})

        if any(
            k in low
            for k in (
                "desktop", "window", "screen", "volume", "mute", "unmute", "app", "minimize", "maximize",
                "snap", "press", "hotkey", "shortcut", "type", "battery", "cpu", "status", "lock",
                "shutdown", "restart", "close", "screenshot", "clipboard", "device",
            )
        ):
            selected_names.update({"desktop_use", "browser_use", "control_device", "device_destructive_action", "list_devices"})

        if any(k in low for k in ("calendar", "remind", "reminder", "schedule", "event", "meeting", "agenda", "tomorrow")):
            selected_cats.add("calendar")

        if any(k in low for k in ("remember", "note", "recall", "belief", "forget", "fact", "contact", "memory", "sleep", "consolidate")):
            selected_cats.update({"memory", "cognition", "skills"})

        if any(k in low for k in ("email", "mail", "inbox")):
            selected_cats.add("email")

        if any(k in low for k in ("weather", "forecast", "temperature", "wikipedia", "search ", "look up", "news", "who is", "what is")):
            selected_cats.add("web")
            selected_names.add("browser_use")

        if any(k in low for k in ("code", "file", "git", "repo", "bug", "test", "refactor", "workspace", "subagent", "script", "skill")):
            selected_cats.update({"coding", "skills"})
            selected_names.update({"desktop_use", "control_device"})

        if not selected_names and not selected_cats:
            selected_names = {
                "browser_use",
                "desktop_use",
                "control_device",
                "web_search",
                "wikipedia_summary",
                "get_weather",
                "save_note",
                "recall_belief",
            }

        return [
            t.to_openai_schema()
            for t in all_tools
            if t.name in selected_names or t.category in selected_cats
        ]

    # --- Tier 1: Groq Tool-Calling Agent ---

    def _groq_models(self) -> List[str]:
        candidates = [
            self.settings.groq_model,
            "openai/gpt-oss-20b",
            "qwen/qwen3.8-27b",
            "openai/gpt-oss-120b",
        ]
        seen: set[str] = set()
        out: List[str] = []
        for m in candidates:
            m = (m or "").strip()
            if m and m not in seen:
                seen.add(m)
                out.append(m)
        return out

    def _groq_targets(self) -> List[tuple[str, str]]:
        keys = self.settings.groq_key_list or ([self.settings.groq_api_key] if self.settings.groq_api_key else [])
        if not keys:
            return []
        off = self._groq_cursor % len(keys)
        self._groq_cursor = (self._groq_cursor + 1) % len(keys)
        rotated_keys = keys[off:] + keys[:off]
        models = self._groq_models()
        # Rotate across all keys on primary model first, skipping targets currently in cooldown
        all_pairs = [(key, model) for model in models for key in rotated_keys if key]
        now = time.monotonic()
        warm = [pair for pair in all_pairs if self._groq_cooldown.get(pair, 0.0) <= now]
        return warm or all_pairs

    def _mark_groq_cooldown(self, key: str, model: str, status: int) -> None:
        ttl = 300.0 if status in {401, 403, 404} else 60.0
        self._groq_cooldown[(key, model)] = time.monotonic() + ttl

    async def _run_groq_agent(self, user_text: str, ctx: ToolContext) -> BrainResponse:
        from groq import APIStatusError, AsyncGroq, NotFoundError, RateLimitError

        targets = self._groq_targets()
        schemas = self._select_schemas(user_text)
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": self._build_system_prompt(ctx, query_hint=user_text)},
            *self._recent_messages(ctx.session_id, limit=3),
            {"role": "user", "content": user_text},
        ]

        executed_tools: List[Dict[str, Any]] = []
        pending_conf: Optional[Dict[str, Any]] = None
        target_idx = 0
        current_key = ""
        client = None
        active_model = targets[0][1] if targets else self.settings.groq_model

        for _ in range(12):
            while True:
                api_key, active_model = targets[target_idx]
                if client is None or api_key != current_key:
                    current_key = api_key
                    client = AsyncGroq(api_key=current_key, timeout=25.0)
                try:
                    completion = await client.chat.completions.create(
                        model=active_model,
                        messages=messages,
                        tools=schemas,
                        tool_choice="auto",
                        temperature=0.3,
                        max_tokens=900,
                    )
                    break
                except (NotFoundError, RateLimitError, APIStatusError) as exc:
                    status = getattr(exc, "status_code", 429 if isinstance(exc, RateLimitError) else 404)
                    if isinstance(exc, (NotFoundError, RateLimitError)) or status in {401, 403, 404, 429} or status >= 500:
                        self._mark_groq_cooldown(api_key, active_model, status)
                        if target_idx + 1 < len(targets):
                            next_key, next_model = targets[target_idx + 1]
                            log.warning(
                                "Groq '%s' (key ...%s) hit %s; switching to '%s' (key ...%s)",
                                active_model,
                                api_key[-4:],
                                type(exc).__name__,
                                next_model,
                                next_key[-4:],
                            )
                            target_idx += 1
                            continue
                    raise
            msg = completion.choices[0].message
            tool_calls = getattr(msg, "tool_calls", None) or []

            if not tool_calls:
                content = _strip_reasoning(msg.content or "") or "Done."
                return BrainResponse(
                    text=content,
                    engine=f"groq:{active_model}",
                    tool_calls=executed_tools,
                    pending_confirmation=pending_conf,
                )

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments or "{}",
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            )

            for tc in tool_calls:
                name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}

                res = await self.tools.invoke(name, args, ctx, confirmed=False)
                if res.get("needs_confirmation"):
                    pending_conf = self._register_confirmation(name, args, res["summary"], ctx)
                    return BrainResponse(
                        text=f"Confirmation required: {res['summary']}. Reply 'yes' or click Confirm.",
                        engine=f"groq:{active_model}",
                        tool_calls=executed_tools,
                        pending_confirmation=pending_conf,
                    )

                executed_tools.append({"tool": name, "args": args, "ok": res.get("ok")})
                output = res.get("result") if res.get("ok") else f"Error: {res.get('error')}"
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": str(output)[:2600],
                    }
                )

        return BrainResponse(
            text="I reached the tool-step limit while working on that request.",
            engine=f"groq:{active_model}",
            tool_calls=executed_tools,
        )

    # --- Tier 1.5: Free OpenAI-Compatible Cloud Failover (Cerebras / Gemini / OpenRouter) ---

    async def _run_cloud_fallback(self, user_text: str, ctx: ToolContext) -> Optional[BrainResponse]:
        schemas = self._select_schemas(user_text)
        base_msgs: List[Dict[str, Any]] = [
            {"role": "system", "content": self._build_system_prompt(ctx, query_hint=user_text)},
            *self._recent_messages(ctx.session_id, limit=3),
            {"role": "user", "content": user_text},
        ]

        async with httpx.AsyncClient(timeout=25.0) as client:
            for pname, base_url, api_key, model in self.settings.fallback_cloud_providers:
                messages = list(base_msgs)
                executed: List[Dict[str, Any]] = []
                try:
                    for _ in range(8):
                        resp = await client.post(
                            f"{base_url.rstrip('/')}/chat/completions",
                            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                            json={
                                "model": model,
                                "messages": messages,
                                "tools": schemas,
                                "tool_choice": "auto",
                                "temperature": 0.3,
                                "max_tokens": 900,
                            },
                        )
                        resp.raise_for_status()
                        choice = (resp.json().get("choices") or [{}])[0]
                        msg = choice.get("message") or {}
                        tcs = msg.get("tool_calls") or []
                        if not tcs:
                            content = _strip_reasoning(msg.get("content") or "") or "Done."
                            return BrainResponse(
                                text=content,
                                engine=f"{pname}:{model}",
                                tool_calls=executed,
                            )
                        messages.append(msg)
                        for tc in tcs:
                            fn = tc.get("function") or {}
                            tname = fn.get("name", "")
                            try:
                                targs = json.loads(fn.get("arguments") or "{}")
                            except json.JSONDecodeError:
                                targs = {}
                            res = await self.tools.invoke(tname, targs, ctx, confirmed=False)
                            if res.get("needs_confirmation"):
                                pending = self._register_confirmation(tname, targs, res["summary"], ctx)
                                return BrainResponse(
                                    text=f"Confirmation required: {res['summary']}. Say 'yes' or click Confirm.",
                                    engine=f"{pname}:{model}",
                                    tool_calls=executed,
                                    pending_confirmation=pending,
                                )
                            executed.append({"tool": tname, "args": targs, "ok": res.get("ok")})
                            out = res.get("result") if res.get("ok") else f"Error: {res.get('error')}"
                            messages.append({"role": "tool", "tool_call_id": tc.get("id", tname), "content": str(out)[:2600]})
                except Exception as exc:
                    log.warning("Backup cloud provider '%s' failed: %s", pname, exc)
                    continue
        return None

    # --- Tier 2: Offline Local Ollama Fallback ---

    async def _run_ollama_fallback(self, user_text: str, ctx: ToolContext) -> BrainResponse:
        base_url = self.settings.ollama_base_url.rstrip("/")
        model = self.settings.ollama_model
        schemas = self.tools.schemas(offline_only=True, include_coding=self.settings.enable_coding_tools)
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": self._build_system_prompt(ctx, compact=True, query_hint=user_text)},
            *self._recent_messages(ctx.session_id, limit=4),
            {"role": "user", "content": user_text},
        ]

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                payload = {"model": model, "messages": messages, "stream": False, "tools": schemas}
                resp = await client.post(f"{base_url}/api/chat", json=payload)

                if resp.status_code == 400 and "does not support tools" in resp.text.lower():
                    return await self._run_ollama_json_prompt_fallback(client, base_url, model, user_text, ctx)

                resp.raise_for_status()
                data = resp.json()
                message = data.get("message", {})
                tool_calls = message.get("tool_calls") or []
                executed: List[Dict[str, Any]] = []

                if tool_calls:
                    messages.append(message)
                    for tc in tool_calls[:4]:
                        fn = tc.get("function", {})
                        name = fn.get("name", "")
                        args = fn.get("arguments") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        res = await self.tools.invoke(name, args, ctx, confirmed=False)
                        if res.get("needs_confirmation"):
                            pending = self._register_confirmation(name, args, res["summary"], ctx)
                            return BrainResponse(
                                text=f"Confirmation required: {res['summary']}. Say 'yes' or click Confirm.",
                                engine=f"ollama:{model}",
                                pending_confirmation=pending,
                            )
                        executed.append({"tool": name, "args": args, "ok": res.get("ok")})
                        out = res.get("result") if res.get("ok") else f"Error: {res.get('error')}"
                        messages.append({"role": "tool", "content": str(out)[:3000]})

                    follow = await client.post(
                        f"{base_url}/api/chat",
                        json={"model": model, "messages": messages, "stream": False},
                    )
                    follow.raise_for_status()
                    text = (follow.json().get("message", {}).get("content") or "").strip() or "Done."
                    return BrainResponse(text=text, engine=f"ollama:{model}", tool_calls=executed)

                text = (message.get("content") or "").strip()
                return BrainResponse(text=text or "Done.", engine=f"ollama:{model}")
        except Exception as exc:
            log.warning("Offline Ollama unavailable: %s", exc)
            notes = self.memory.search_notes(query=user_text, limit=2)
            if notes:
                hit_text = "\n".join(f"- {n['title']}: {n['content']}" for n in notes)
                return BrainResponse(
                    text=f"I'm offline (Groq & Ollama unavailable), but found matching notes:\n{hit_text}",
                    engine="offline-degraded",
                )
            return BrainResponse(
                text=(
                    "I'm offline and neither Groq nor local Ollama is reachable right now. "
                    "I can still run local controls (time, date, volume, mute, open apps, lock, devices)."
                ),
                engine="offline-degraded",
            )

    async def _run_ollama_json_prompt_fallback(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        model: str,
        user_text: str,
        ctx: ToolContext,
    ) -> BrainResponse:
        tool_list = "\n".join(
            f"- {t.name}: {t.description}"
            for t in self.tools.list_tools(offline_only=True, include_coding=self.settings.enable_coding_tools)
        )
        sys_msg = (
            self._build_system_prompt(ctx, compact=True)
            + "\nIf a tool is needed, reply ONLY with valid JSON: "
            '{"tool": "<name>", "arguments": {...}}\nAvailable offline tools:\n'
            + tool_list
        )
        resp = await client.post(
            f"{base_url}/api/chat",
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": user_text},
                ],
                "stream": False,
            },
        )
        resp.raise_for_status()
        content = (resp.json().get("message", {}).get("content") or "").strip()

        # Check if model emitted a JSON tool call
        m = re.search(r"\{.*\}", content, re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict) and parsed.get("tool") in {
                    t.name for t in self.tools.list_tools(offline_only=True)
                }:
                    name = parsed["tool"]
                    args = parsed.get("arguments") or {}
                    res = await self.tools.invoke(name, args, ctx, confirmed=False)
                    if res.get("needs_confirmation"):
                        pending = self._register_confirmation(name, args, res["summary"], ctx)
                        return BrainResponse(
                            text=f"Confirmation required: {res['summary']}. Say 'yes' or click Confirm.",
                            engine=f"ollama:{model}",
                            pending_confirmation=pending,
                        )
                    out = res.get("result") if res.get("ok") else f"Error: {res.get('error')}"
                    return BrainResponse(text=str(out), engine=f"ollama:{model}", tool_calls=[{"tool": name, "args": args}])
            except json.JSONDecodeError:
                pass

        return BrainResponse(text=content or "Done.", engine=f"ollama:{model}")

    # --- Isolated Coding Subagent ---

    async def _run_coding_subagent(self, task: str, focus_files: Optional[List[str]] = None) -> str:
        """Isolated multi-step coding subagent using read/search/inspect tools."""
        if not self.settings.has_groq:
            return "Coding subagent requires online Groq mode (set GROQ_API_KEY)."

        from groq import AsyncGroq

        client = AsyncGroq(api_key=self.settings.primary_groq_key or self.settings.groq_api_key, timeout=20.0)
        allowed = {"code_list_files", "code_read_file", "code_search", "code_inspect_repo", "list_skills", "read_skill"}
        schemas = [t.to_openai_schema() for t in self.tools.list_tools() if t.name in allowed]
        ctx = self._make_ctx(source_device_id="subagent", session_id="subagent", channel="subagent")

        focus_hint = f"\nFocus files: {', '.join(focus_files)}" if focus_files else ""
        messages: List[Dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are an isolated coding analysis subagent. Inspect files in the workspace "
                    f"({self.settings.resolved_coding_workspace}), run read-only tests/git checks if helpful, "
                    "and return a concise, concrete report with exact paths and line references."
                ),
            },
            {"role": "user", "content": task + focus_hint},
        ]

        for _ in range(6):
            comp = await client.chat.completions.create(
                model=self.settings.groq_model,
                messages=messages,
                tools=schemas,
                tool_choice="auto",
                temperature=0.2,
                max_tokens=1200,
            )
            msg = comp.choices[0].message
            tcs = getattr(msg, "tool_calls", None) or []
            if not tcs:
                return (msg.content or "").strip() or "Subagent finished with no output."

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"},
                        }
                        for tc in tcs
                    ],
                }
            )
            for tc in tcs:
                if tc.function.name not in allowed:
                    out = f"Subagent cannot invoke {tc.function.name}."
                else:
                    try:
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    res = await self.tools.invoke(tc.function.name, args, ctx, confirmed=False)
                    out = res.get("result") if res.get("ok") else str(res.get("error"))
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": str(out)[:4000]})

        return "Coding subagent reached step limit."

    # --- Sub-Second Clause Streaming Pipeline (Milestone A) ---

    async def stream_clauses(
        self,
        text: str,
        *,
        source_device_id: str = "local",
        session_id: str = "default",
        channel: str = "voice",
    ) -> AsyncIterator[StreamChunk]:
        """Yield spoken clauses incrementally for sub-second voice/call latency."""
        raw = (text or "").strip()
        if not raw:
            yield StreamChunk(kind="done", text="", engine="none")
            return

        pending_for_session = self._latest_pending_for_session(session_id)
        low = raw.lower().strip(" .!?")
        if pending_for_session and low in {
            "yes", "confirm", "proceed", "do it", "yes do it", "approved", "ok", "okay",
            "no", "cancel", "abort", "stop", "nevermind", "deny",
        }:
            resp = await self.process_message(
                raw, source_device_id=source_device_id, session_id=session_id, channel=channel
            )
            if resp.text:
                yield StreamChunk(kind="clause", text=resp.text, engine=resp.engine)
            yield StreamChunk(kind="done", text=resp.text, engine=resp.engine, tool_calls=resp.tool_calls)
            return

        wake = self.settings.wake_word.lower()
        cleaned = re.sub(rf"^(?:hey\s+)?{re.escape(wake)}[\s,:\-]*", "", raw, flags=re.IGNORECASE).strip() or raw
        ctx = self._make_ctx(source_device_id=source_device_id, session_id=session_id, channel=channel)
        self.cognition.working.push(session_id, "user", cleaned)

        fast = await self._try_fast_path(cleaned, ctx)
        if fast is not None:
            self._record_turn(raw, fast.text, source_device_id, session_id, channel, fast.tool_calls)
            if fast.text:
                yield StreamChunk(kind="clause", text=fast.text, engine=fast.engine)
            yield StreamChunk(
                kind="done",
                text=fast.text,
                engine=fast.engine,
                tool_calls=fast.tool_calls,
                pending_confirmation=fast.pending_confirmation,
            )
            return

        if self.settings.has_groq:
            try:
                full_parts: List[str] = []
                async for chunk in self._stream_groq_agent(cleaned, ctx):
                    if chunk.kind == "clause":
                        full_parts.append(chunk.text)
                        yield chunk
                    elif chunk.kind == "done":
                        final_text = chunk.text or " ".join(full_parts).strip()
                        self._record_turn(raw, final_text, source_device_id, session_id, channel, chunk.tool_calls)
                        yield chunk
                        return
            except Exception as exc:
                log.warning("Groq streaming failed, checking backup cloud/offline providers: %s", exc)

        if self.settings.fallback_cloud_providers:
            cloud_resp = await self._run_cloud_fallback(cleaned, ctx)
            if cloud_resp is not None:
                self._record_turn(raw, cloud_resp.text, source_device_id, session_id, channel, cloud_resp.tool_calls)
                clauses, rem = _pop_clauses(cloud_resp.text)
                for cl in clauses:
                    yield StreamChunk(kind="clause", text=cl, engine=cloud_resp.engine)
                if rem.strip():
                    yield StreamChunk(kind="clause", text=rem.strip(), engine=cloud_resp.engine)
                yield StreamChunk(
                    kind="done",
                    text=cloud_resp.text,
                    engine=cloud_resp.engine,
                    tool_calls=cloud_resp.tool_calls,
                    pending_confirmation=cloud_resp.pending_confirmation,
                )
                return

        full_parts = []
        async for chunk in self._stream_ollama_fallback(cleaned, ctx):
            if chunk.kind == "clause":
                full_parts.append(chunk.text)
                yield chunk
            elif chunk.kind == "done":
                final_text = chunk.text or " ".join(full_parts).strip()
                self._record_turn(raw, final_text, source_device_id, session_id, channel, chunk.tool_calls)
                yield chunk
                return

    def _record_turn(
        self,
        raw: str,
        reply: str,
        source_device_id: str,
        session_id: str,
        channel: str,
        tool_calls: List[Dict[str, Any]],
    ) -> None:
        self.cognition.working.push(session_id, "assistant", reply)
        self.memory.store_interaction(
            raw,
            reply,
            session_id=session_id,
            device_id=source_device_id,
            channel=channel,
            tool_calls=tool_calls,
        )

    async def _stream_groq_agent(self, user_text: str, ctx: ToolContext) -> AsyncIterator[StreamChunk]:
        from groq import APIStatusError, AsyncGroq, NotFoundError, RateLimitError

        targets = self._groq_targets()
        schemas = self._select_schemas(user_text)
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": self._build_system_prompt(ctx, query_hint=user_text)},
            *self._recent_messages(ctx.session_id, limit=3),
            {"role": "user", "content": user_text},
        ]
        executed_tools: List[Dict[str, Any]] = []
        target_idx = 0
        current_key = ""
        client = None
        engine_name = f"groq:{targets[0][1] if targets else self.settings.groq_model}"

        for _ in range(12):
            while True:
                api_key, active_model = targets[target_idx]
                engine_name = f"groq:{active_model}"
                if client is None or api_key != current_key:
                    current_key = api_key
                    client = AsyncGroq(api_key=current_key, timeout=25.0)
                try:
                    stream = await client.chat.completions.create(
                        model=active_model,
                        messages=messages,
                        tools=schemas,
                        tool_choice="auto",
                        temperature=0.3,
                        max_tokens=900,
                        stream=True,
                    )
                    break
                except (NotFoundError, RateLimitError, APIStatusError) as exc:
                    status = getattr(exc, "status_code", 429 if isinstance(exc, RateLimitError) else 404)
                    if isinstance(exc, (NotFoundError, RateLimitError)) or status in {401, 403, 404, 429} or status >= 500:
                        self._mark_groq_cooldown(api_key, active_model, status)
                        if target_idx + 1 < len(targets):
                            next_key, next_model = targets[target_idx + 1]
                            log.warning(
                                "Groq '%s' (key ...%s) hit %s; switching to '%s' (key ...%s)",
                                active_model,
                                api_key[-4:],
                                type(exc).__name__,
                                next_model,
                                next_key[-4:],
                            )
                            target_idx += 1
                            continue
                    raise
            buf = ""
            full_text = ""
            in_think = False
            tc_map: Dict[int, Dict[str, str]] = {}

            async for event in stream:
                if not getattr(event, "choices", None):
                    continue
                delta = event.choices[0].delta
                tcs = getattr(delta, "tool_calls", None) or []
                for tc in tcs:
                    idx = getattr(tc, "index", 0) or 0
                    slot = tc_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if getattr(tc, "id", None):
                        slot["id"] = tc.id
                    fn = getattr(tc, "function", None)
                    if fn:
                        if getattr(fn, "name", None):
                            slot["name"] += fn.name
                        if getattr(fn, "arguments", None):
                            slot["arguments"] += fn.arguments

                piece = getattr(delta, "content", None) or ""
                if piece:
                    full_text += piece
                    # Filter <think>...</think> reasoning tokens cleanly during streaming
                    buf += piece
                    if "<think>" in buf and not in_think:
                        before, rest = buf.split("<think>", 1)
                        in_think = True
                        buf = rest
                        if before.strip():
                            clauses, rem = _pop_clauses(before)
                            for cl in clauses:
                                yield StreamChunk(kind="clause", text=cl, engine=engine_name)
                            if rem.strip():
                                yield StreamChunk(kind="clause", text=rem.strip(), engine=engine_name)
                    if in_think:
                        if "</think>" in buf:
                            _, after = buf.split("</think>", 1)
                            in_think = False
                            buf = after
                        else:
                            continue
                    clauses, buf = _pop_clauses(buf)
                    for cl in clauses:
                        yield StreamChunk(kind="clause", text=cl, engine=engine_name)

            if tc_map:
                ordered = [tc_map[k] for k in sorted(tc_map)]
                messages.append(
                    {
                        "role": "assistant",
                        "content": full_text,
                        "tool_calls": [
                            {
                                "id": tc["id"] or f"call_{i}",
                                "type": "function",
                                "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"},
                            }
                            for i, tc in enumerate(ordered)
                        ],
                    }
                )
                for i, tc in enumerate(ordered):
                    tc_id = tc["id"] or f"call_{i}"
                    try:
                        args = json.loads(tc["arguments"] or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    res = await self.tools.invoke(tc["name"], args, ctx, confirmed=False)
                    if res.get("needs_confirmation"):
                        pending = self._register_confirmation(tc["name"], args, res["summary"], ctx)
                        msg = f"Confirmation required: {res['summary']}. Say yes or click Confirm."
                        yield StreamChunk(kind="clause", text=msg, engine=engine_name)
                        yield StreamChunk(
                            kind="done",
                            text=msg,
                            engine=engine_name,
                            tool_calls=executed_tools,
                            pending_confirmation=pending,
                        )
                        return
                    executed_tools.append({"tool": tc["name"], "args": args, "ok": res.get("ok")})
                    out = res.get("result") if res.get("ok") else f"Error: {res.get('error')}"
                    messages.append({"role": "tool", "tool_call_id": tc_id, "content": str(out)[:2600]})
                continue

            cleaned_full = _strip_reasoning(full_text) or "Done."
            if buf.strip() and not in_think:
                yield StreamChunk(kind="clause", text=buf.strip(), engine=engine_name)
            yield StreamChunk(
                kind="done",
                text=cleaned_full,
                engine=engine_name,
                tool_calls=executed_tools,
            )
            return

        msg = "I reached the tool-step limit."
        yield StreamChunk(kind="clause", text=msg, engine=engine_name)
        yield StreamChunk(kind="done", text=msg, engine=engine_name, tool_calls=executed_tools)

    async def _stream_ollama_fallback(self, user_text: str, ctx: ToolContext) -> AsyncIterator[StreamChunk]:
        base_url = self.settings.ollama_base_url.rstrip("/")
        model = self.settings.ollama_model
        engine_name = f"ollama:{model}"
        messages = [
            {"role": "system", "content": self._build_system_prompt(ctx, compact=True, query_hint=user_text)},
            *self._recent_messages(ctx.session_id, limit=4),
            {"role": "user", "content": user_text},
        ]

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                buf = ""
                full_text = ""
                async with client.stream(
                    "POST",
                    f"{base_url}/api/chat",
                    json={"model": model, "messages": messages, "stream": True},
                ) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        obj = json.loads(line)
                        piece = (obj.get("message") or {}).get("content", "")
                        if piece:
                            full_text += piece
                            buf += piece
                            clauses, buf = _pop_clauses(buf)
                            for cl in clauses:
                                yield StreamChunk(kind="clause", text=cl, engine=engine_name)
                        if obj.get("done"):
                            break
                if buf.strip():
                    yield StreamChunk(kind="clause", text=buf.strip(), engine=engine_name)
                yield StreamChunk(kind="done", text=full_text.strip() or "Done.", engine=engine_name)
                return
        except Exception as exc:
            log.warning("Offline Ollama streaming unavailable: %s", exc)

        fallback_resp = await self._run_ollama_fallback(user_text, ctx)
        if fallback_resp.text:
            yield StreamChunk(kind="clause", text=fallback_resp.text, engine=fallback_resp.engine)
        yield StreamChunk(
            kind="done",
            text=fallback_resp.text,
            engine=fallback_resp.engine,
            tool_calls=fallback_resp.tool_calls,
            pending_confirmation=fallback_resp.pending_confirmation,
        )
