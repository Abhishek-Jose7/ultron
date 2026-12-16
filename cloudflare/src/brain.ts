/** Edge HybridBrain: Tier-0 <5ms fast-paths, intent-pruned tools, free LLM failover, and WebSocket node RPC. */

import { runFreeCloudLLM } from "./llm";
import { EdgeMemoryStore } from "./memory";
import {
  ChatResponse,
  DeviceInfo,
  OpenAIToolSchema,
  PendingConfirmation,
  ToolCallRecord,
} from "./types";

const SITE_MAP: Record<string, string> = {
  youtube: "https://www.youtube.com",
  yt: "https://www.youtube.com",
  "youtube music": "https://music.youtube.com",
  google: "https://www.google.com",
  gmail: "https://mail.google.com",
  github: "https://github.com",
  reddit: "https://www.reddit.com",
  spotify: "https://open.spotify.com",
  wikipedia: "https://en.wikipedia.org",
  chatgpt: "https://chatgpt.com",
  claude: "https://claude.ai",
};

const APP_MAP: Record<string, string> = {
  chrome: "chrome",
  "google chrome": "chrome",
  edge: "edge",
  "vs code": "code",
  vscode: "code",
  "visual studio code": "code",
  antigravity: "antigravity",
  "antigravity ide": "antigravity",
  cursor: "cursor",
  discord: "discord",
  notepad: "notepad",
  calculator: "calc",
  calc: "calc",
  terminal: "wt",
  powershell: "powershell",
  cmd: "cmd",
  explorer: "explorer",
  "file explorer": "explorer",
  settings: "ms-settings:",
};

const ALL_TOOL_SCHEMAS: Array<{ category: string; requiresConfirmation?: boolean; schema: OpenAIToolSchema }> = [
  {
    category: "device",
    schema: {
      type: "function",
      function: {
        name: "browser_use",
        description:
          "Operate the user's open Chrome/Edge or Playwright browser: open, navigate, inspect, read_page, search_in_tab, click(element_id/text), type(element_id/target/text/submit), press_key, scroll, back, forward, reload, list_tabs, switch_tab, new_tab, close_tab.",
        parameters: {
          type: "object",
          properties: {
            action: {
              type: "string",
              enum: [
                "open", "navigate", "inspect", "read_page", "search_in_tab", "click", "type",
                "press_key", "scroll", "back", "forward", "reload", "list_tabs", "switch_tab", "new_tab", "close_tab",
              ],
            },
            url: { type: "string" },
            element_id: { type: "integer" },
            text: { type: "string" },
            target: { type: "string" },
            key: { type: "string" },
            direction: { type: "string", enum: ["down", "up", "top", "bottom"] },
            submit: { type: "boolean" },
            tab_index: { type: "integer" },
            query: { type: "string" },
            site: { type: "string" },
            target_device: { type: "string" },
          },
          required: ["action"],
        },
      },
    },
  },
  {
    category: "device",
    schema: {
      type: "function",
      function: {
        name: "desktop_use",
        description:
          "Control any Windows desktop app, UI element, OCR text, keyboard shortcut, scroll wheel, or Virtual Desktop: list_windows, inspect_screen, read_screen, click_ui, type_text, type_in_window, press_keys, scroll_ui, move_or_drag, window_action, switch_desktop.",
        parameters: {
          type: "object",
          properties: {
            action: {
              type: "string",
              enum: [
                "list_windows", "inspect_screen", "read_screen", "click_ui", "type_text", "type_in_window",
                "press_keys", "scroll_ui", "move_or_drag", "window_action", "switch_desktop",
              ],
            },
            target_window: { type: "string" },
            element_id: { type: "integer" },
            name: { type: "string" },
            text: { type: "string" },
            keys: { type: "string" },
            direction: { type: "string", enum: ["down", "up", "next", "prev", "other", "new", "overview"] },
            desktop_index: { type: "integer" },
            x: { type: "integer" },
            y: { type: "integer" },
            op: { type: "string", enum: ["focus", "minimize", "maximize", "restore", "snap_left", "snap_right"] },
            press_enter: { type: "boolean" },
            include_ocr: { type: "boolean" },
            target_device: { type: "string" },
          },
          required: ["action"],
        },
      },
    },
  },
  {
    category: "device",
    schema: {
      type: "function",
      function: {
        name: "control_device",
        description:
          "Run quick OS control on a connected node: get_system_info, get_volume, set_volume(level), adjust_volume(delta), mute, unmute, open_app(app_name), open_url(url), focus_window(target), search_in_tab(query, site, autoplay), start_dictation(target_window, auto_enter), take_screenshot, get_clipboard, set_clipboard(text), lock_system, cancel_shutdown.",
        parameters: {
          type: "object",
          properties: {
            action: {
              type: "string",
              enum: [
                "get_system_info", "get_volume", "set_volume", "adjust_volume", "mute", "unmute",
                "open_app", "open_url", "focus_window", "search_in_tab", "start_dictation", "take_screenshot",
                "get_clipboard", "set_clipboard", "lock_system", "cancel_shutdown",
              ],
            },
            target_device: { type: "string" },
            params: { type: "object" },
          },
          required: ["action"],
        },
      },
    },
  },
  {
    category: "device",
    requiresConfirmation: true,
    schema: {
      type: "function",
      function: {
        name: "device_destructive_action",
        description: "Shutdown, restart, sleep a device, or close an application (always requires confirmation).",
        parameters: {
          type: "object",
          properties: {
            action: { type: "string", enum: ["shutdown_system", "restart_system", "sleep_system", "close_app"] },
            target_device: { type: "string" },
            params: { type: "object" },
          },
          required: ["action"],
        },
      },
    },
  },
  {
    category: "device",
    schema: {
      type: "function",
      function: {
        name: "list_devices",
        description: "List connected device nodes, locations, platforms, and capabilities.",
        parameters: { type: "object", properties: {} },
      },
    },
  },
  {
    category: "memory",
    schema: {
      type: "function",
      function: {
        name: "save_note",
        description: "Save a durable note into ULTRON D1 memory.",
        parameters: {
          type: "object",
          properties: {
            title: { type: "string" },
            content: { type: "string" },
            tags: { type: "string" },
          },
          required: ["title", "content"],
        },
      },
    },
  },
  {
    category: "cognition",
    schema: {
      type: "function",
      function: {
        name: "learn_belief",
        description: "Store or update a structured user preference or fact (subject, key, value).",
        parameters: {
          type: "object",
          properties: {
            subject: { type: "string" },
            key: { type: "string" },
            value: { type: "string" },
          },
          required: ["subject", "key", "value"],
        },
      },
    },
  },
  {
    category: "cognition",
    schema: {
      type: "function",
      function: {
        name: "recall_memory",
        description: "Search semantic beliefs, vector episodic memories, and knowledge graph.",
        parameters: {
          type: "object",
          properties: { query: { type: "string" } },
          required: ["query"],
        },
      },
    },
  },
  {
    category: "calendar",
    schema: {
      type: "function",
      function: {
        name: "add_calendar_event",
        description: "Schedule a calendar event (date YYYY-MM-DD, optional time HH:MM).",
        parameters: {
          type: "object",
          properties: {
            title: { type: "string" },
            date: { type: "string" },
            time: { type: "string" },
            description: { type: "string" },
          },
          required: ["title", "date"],
        },
      },
    },
  },
  {
    category: "calendar",
    schema: {
      type: "function",
      function: {
        name: "add_reminder",
        description: "Create a timed reminder (e.g. due 'in 15m', 'in 2h', or ISO timestamp) triggered by Durable Object Alarm.",
        parameters: {
          type: "object",
          properties: {
            title: { type: "string" },
            due: { type: "string" },
            description: { type: "string" },
          },
          required: ["title", "due"],
        },
      },
    },
  },
  {
    category: "web",
    schema: {
      type: "function",
      function: {
        name: "web_search",
        description: "Look up live facts or Wikipedia summaries over the web.",
        parameters: {
          type: "object",
          properties: { query: { type: "string" } },
          required: ["query"],
        },
      },
    },
  },
];

export interface NodeBridgeCallbacks {
  listDevices: () => DeviceInfo[];
  callRpc: (targetDevice: string, action: string, params: Record<string, unknown>) => Promise<unknown>;
  scheduleNextAlarm: () => Promise<void>;
}

export function parseRelativeDueIso(raw: string): string {
  const s = (raw || "").trim().toLowerCase();
  const now = Date.now();
  const rel = /^in\s+(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\b/.exec(s);
  if (rel) {
    const n = Number(rel[1]);
    const unit = rel[2][0];
    const mult = unit === "s" ? 1000 : unit === "m" ? 60_000 : unit === "h" ? 3_600_000 : 86_400_000;
    return new Date(now + n * mult).toISOString();
  }
  const parsed = Date.parse(raw);
  if (Number.isFinite(parsed)) return new Date(parsed).toISOString();
  return new Date(now + 15 * 60_000).toISOString();
}

export function selectToolSchemas(userText: string): OpenAIToolSchema[] {
  const low = (userText || "").toLowerCase();
  const wantNames = new Set<string>();
  const wantCats = new Set<string>();

  if (
    /youtube|chrome|edge|browser|tab|video|play|click|scroll|website|link|page|watch|open |visit|reddit|github|gmail/.test(
      low
    )
  ) {
    for (const n of ["browser_use", "desktop_use", "control_device", "list_devices", "web_search"]) wantNames.add(n);
  }
  if (
    /desktop|window|screen|volume|mute|app|minimize|maximize|snap|press|hotkey|shortcut|type|battery|cpu|status|lock|shutdown|restart|close|screenshot|clipboard|device/.test(
      low
    )
  ) {
    for (const n of ["desktop_use", "browser_use", "control_device", "device_destructive_action", "list_devices"]) {
      wantNames.add(n);
    }
  }
  if (/calendar|remind|reminder|schedule|event|meeting|agenda|tomorrow|appointment/.test(low)) {
    wantCats.add("calendar");
  }
  if (/remember|note|recall|belief|forget|fact|memory/.test(low)) {
    wantCats.add("memory");
    wantCats.add("cognition");
  }
  if (/weather|search |wikipedia|who is|what is|latest|news/.test(low)) {
    wantCats.add("web");
    wantNames.add("browser_use");
  }

  if (!wantNames.size && !wantCats.size) {
    for (const n of ["browser_use", "desktop_use", "control_device", "save_note", "recall_memory", "web_search"]) {
      wantNames.add(n);
    }
  }

  return ALL_TOOL_SCHEMAS.filter((t) => wantNames.has(t.schema.function.name) || wantCats.has(t.category)).map(
    (t) => t.schema
  );
}

export class EdgeBrain {
  private pending = new Map<string, PendingConfirmation>();

  constructor(
    private readonly env: Env,
    private readonly memory: EdgeMemoryStore,
    private readonly bridge: NodeBridgeCallbacks
  ) {}

  private latestPending(sessionId: string): PendingConfirmation | undefined {
    const now = Date.now();
    for (const [k, v] of this.pending.entries()) {
      if (now - v.created_at > 45_000) this.pending.delete(k);
    }
    let found: PendingConfirmation | undefined;
    for (const v of this.pending.values()) {
      if (v.session_id === sessionId) found = v;
    }
    return found;
  }

  private registerConfirmation(
    tool: string,
    args: Record<string, unknown>,
    summary: string,
    deviceId: string,
    sessionId: string
  ): PendingConfirmation {
    const item: PendingConfirmation = {
      id: crypto.randomUUID().slice(0, 10),
      tool,
      arguments: args,
      summary,
      device_id: deviceId,
      session_id: sessionId,
      created_at: Date.now(),
    };
    this.pending.set(item.id, item);
    return item;
  }

  async processMessage(
    text: string,
    opts: {
      sourceDeviceId?: string;
      sessionId?: string;
      channel?: string;
      confirmId?: string;
      confirmDecision?: boolean;
    } = {}
  ): Promise<ChatResponse> {
    const raw = (text || "").trim();
    const deviceId = opts.sourceDeviceId || "web";
    const sessionId = opts.sessionId || "default";
    const channel = opts.channel || "ws";

    if (opts.confirmId && this.pending.has(opts.confirmId)) {
      const item = this.pending.get(opts.confirmId)!;
      this.pending.delete(opts.confirmId);
      if (!opts.confirmDecision) {
        return { text: "Cancelled. System state remains intact.", engine: "confirmation", tool_calls: [] };
      }
      const out = await this.invokeTool(item.tool, item.arguments, item.device_id || deviceId, sessionId, true);
      return {
        text: out.text,
        engine: "confirmation",
        tool_calls: [{ tool: item.tool, args: item.arguments, ok: out.ok }],
      };
    }

    if (!raw) return { text: "", engine: "none", tool_calls: [] };

    const lowRaw = raw.toLowerCase().replace(/^[.!?]+|[.!?]+$/g, "").trim();
    const pendingItem = this.latestPending(sessionId);
    if (pendingItem) {
      if (["yes", "confirm", "proceed", "do it", "yes do it", "approved", "ok", "okay"].includes(lowRaw)) {
        this.pending.delete(pendingItem.id);
        const out = await this.invokeTool(
          pendingItem.tool,
          pendingItem.arguments,
          pendingItem.device_id || deviceId,
          sessionId,
          true
        );
        return {
          text: out.text,
          engine: "confirmation",
          tool_calls: [{ tool: pendingItem.tool, args: pendingItem.arguments, ok: out.ok }],
        };
      }
      if (["no", "cancel", "abort", "stop", "nevermind", "deny"].includes(lowRaw)) {
        this.pending.delete(pendingItem.id);
        return { text: "Cancelled. System state remains intact.", engine: "confirmation", tool_calls: [] };
      }
    }

    const wake = (this.env.WAKE_WORD || "ultron").toLowerCase();
    const wakeStripped = raw.replace(new RegExp(`^(?:hey\\s+)?${wake}[\\s,:\\-]*`, "i"), "").trim() || raw;

    const fast = await this.tryFastPath(wakeStripped, deviceId, sessionId);
    if (fast) {
      await this.memory.storeInteraction(raw, fast.text, {
        sessionId,
        deviceId,
        channel,
        toolCalls: fast.tool_calls,
      });
      return fast;
    }

    const cogBlock = await this.memory.buildContextBlock(wakeStripped);
    const history = await this.memory.getRecentInteractions(sessionId, 3);
    const devices = this.bridge.listDevices();
    const devSummary = devices.map((d) => `${d.device_id}(${d.location})`).join(", ") || "none connected";
    const sysPrompt =
      "You are ULTRON Edge Hub running 24/7 on Cloudflare with persistent D1/Vectorize memory and live laptop OS/browser control.\n" +
      `- Current UTC: ${new Date().toISOString().slice(0, 16)}\n` +
      `- Connected devices: ${devSummary}\n` +
      (cogBlock ? `Memory:\n${cogBlock}\n` : "") +
      "Voice & Rules:\n" +
      "1. Speak in the calm, relaxed, eloquently witty conversational style of James Spader's Ultron — genuine human phrasing with natural comma/period pauses, never stiff, mechanical, or robotic.\n" +
      "2. Write strictly for spoken voice: NEVER emit numbered lists (1., 2.), bullet points, markdown formatting, tables, dividers (---), emojis, or raw https:// URLs. Explain multi-part answers in smooth conversational sentences.\n" +
      "3. Use control_device (including search_in_tab with autoplay:true for YouTube, start_dictation for cross-window dictation), browser_use, and desktop_use (including type_in_window) cleanly without wasting steps.\n" +
      "4. Never fabricate device results and respect confirmation gates.";

    const messages: Array<Record<string, unknown>> = [{ role: "system", content: sysPrompt }];
    for (const h of history) {
      messages.push({ role: "user", content: String(h.user_input || "").slice(0, 280) });
      messages.push({ role: "assistant", content: String(h.response || "").slice(0, 300) });
    }
    messages.push({ role: "user", content: wakeStripped });

    const schemas = selectToolSchemas(wakeStripped);
    const executed: ToolCallRecord[] = [];
    let lastEngine = "edge";

    for (let step = 0; step < 8; step++) {
      const comp = await runFreeCloudLLM(this.env, messages, schemas);
      lastEngine = comp.engine;
      if (!comp.toolCalls.length) {
        const reply = comp.content || "Done.";
        await this.memory.storeInteraction(raw, reply, { sessionId, deviceId, channel, toolCalls: executed });
        return { text: reply, engine: lastEngine, tool_calls: executed };
      }

      messages.push({
        role: "assistant",
        content: comp.content || "",
        tool_calls: comp.toolCalls.map((tc) => ({
          id: tc.id,
          type: "function",
          function: { name: tc.name, arguments: tc.arguments },
        })),
      });

      for (const tc of comp.toolCalls) {
        let args: Record<string, unknown> = {};
        try {
          args = JSON.parse(tc.arguments || "{}");
        } catch {
          args = {};
        }
        const res = await this.invokeTool(tc.name, args, deviceId, sessionId, false);
        if (res.pendingConfirmation) {
          return {
            text: `Confirmation required: ${res.pendingConfirmation.summary}. Say 'yes' or click Confirm.`,
            engine: lastEngine,
            tool_calls: executed,
            pending_confirmation: res.pendingConfirmation,
          };
        }
        executed.push({ tool: tc.name, args, ok: res.ok });
        messages.push({
          role: "tool",
          tool_call_id: tc.id,
          content: res.text.slice(0, 2600),
        });
      }
    }

    const timeoutMsg = "I reached the step limit while completing that task.";
    await this.memory.storeInteraction(raw, timeoutMsg, { sessionId, deviceId, channel, toolCalls: executed });
    return { text: timeoutMsg, engine: lastEngine, tool_calls: executed };
  }

  private async tryFastPath(cleaned: string, deviceId: string, sessionId: string): Promise<ChatResponse | null> {
    const low = cleaned.toLowerCase().replace(/^[.!?]+|[.!?]+$/g, "").trim();
    const wake = (this.env.WAKE_WORD || "ultron").toLowerCase();

    if (
      new RegExp(`^(?:hi|hello|hey|yo|greetings|good\\s+(?:morning|afternoon|evening))(?:\\s+${wake})?(?:\\s+there)?$`).test(
        low
      ) ||
      low === wake
    ) {
      return { text: "Right here. What is your directive?", engine: "fast-path", tool_calls: [] };
    }

    if (/^(?:that'?s all|you can sleep|go (?:back )?to sleep|stand\s?by|stop listening)$/.test(low)) {
      return { text: "Standing by whenever you need me.", engine: "fast-path", tool_calls: [{ tool: "standby", args: {} }] };
    }

    if (/\b(?:what(?:'s| is)? the )?time\b/.test(low) && low.split(/\s+/).length <= 6) {
      return {
        text: `It is ${new Date().toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })}.`,
        engine: "fast-path",
        tool_calls: [],
      };
    }

    if (/^(?:list|show)\s+(?:connected\s+)?devices$/.test(low)) {
      const res = await this.invokeTool("list_devices", {}, deviceId, sessionId, false);
      return { text: res.text, engine: "fast-path", tool_calls: [{ tool: "list_devices", args: {} }] };
    }
    if (/^(?:list|show)\s+(?:open\s+)?windows$/.test(low)) {
      return this.fastRpc("desktop_use", { action: "list_windows" }, deviceId, sessionId);
    }
    if (/^(?:list|show)\s+(?:open\s+|browser\s+)?tabs$/.test(low)) {
      return this.fastRpc("browser_use", { action: "list_tabs" }, deviceId, sessionId);
    }

    const vdeskNum = /^(?:go|switch|move|navigate)\s+(?:to\s+)?(?:virtual\s+)?desktop\s+(\d+)$/.exec(low);
    if (vdeskNum) {
      return this.fastRpc(
        "desktop_use",
        { action: "switch_desktop", desktop_index: Number(vdeskNum[1]) },
        deviceId,
        sessionId
      );
    }
    const vdeskDir =
      /^(?:(?:go|switch|move|navigate)\s+(?:to\s+)?(?:the\s+)?)?(next|previous|prev|other|new)\s+(?:virtual\s+)?desktop$|^switch\s+desktop$/.exec(
        low
      );
    if (vdeskDir) {
      return this.fastRpc(
        "desktop_use",
        { action: "switch_desktop", direction: vdeskDir[1] || "other" },
        deviceId,
        sessionId
      );
    }

    if (/^(?:close|shut)\s+(?:this|the\s+current|active|current)?\s*tab$/.test(low)) {
      return this.fastRpc("browser_use", { action: "close_tab" }, deviceId, sessionId);
    }
    const closeSiteTab = /^(?:close|shut)\s+(?:the\s+)?(.+?)\s+tab$/.exec(low);
    if (closeSiteTab) {
      return this.fastRpc("browser_use", { action: "close_tab", query: closeSiteTab[1].trim() }, deviceId, sessionId);
    }
    const closeKnown = /^(?:close|shut)\s+(youtube|youtube music|google|gmail|github|reddit|spotify|wikipedia)$/.exec(
      low
    );
    if (closeKnown) {
      return this.fastRpc("browser_use", { action: "close_tab", query: closeKnown[1] }, deviceId, sessionId);
    }

    if (/^(?:open\s+(?:a\s+)?)?new\s+(?:browser\s+)?tab$/.test(low)) {
      return this.fastRpc("browser_use", { action: "new_tab" }, deviceId, sessionId);
    }
    if (/^(?:next|switch)\s+tab$/.test(low)) {
      return this.fastRpc("browser_use", { action: "switch_tab" }, deviceId, sessionId);
    }
    const switchTab = /^(?:switch|go|navigate)\s+(?:to\s+)?(?:the\s+)?(.+?)\s+tab$/.exec(low);
    if (switchTab) {
      return this.fastRpc("browser_use", { action: "switch_tab", query: switchTab[1].trim() }, deviceId, sessionId);
    }

    const scrollM = /^scroll\s+(up|down|to\s+top|to\s+bottom|top|bottom)(?:\s+(?:more|please))?$/.exec(low);
    if (scrollM) {
      const dir = scrollM[1].replace("to ", "").trim();
      if (dir === "top" || dir === "bottom") {
        return this.fastRpc("browser_use", { action: "scroll", direction: dir }, deviceId, sessionId);
      }
      return this.fastRpc("desktop_use", { action: "scroll_ui", direction: dir, notches: 6 }, deviceId, sessionId);
    }

    if (/^go\s+back$|^browser\s+back$/.test(low)) {
      return this.fastRpc("browser_use", { action: "back" }, deviceId, sessionId);
    }
    if (/^(?:please\s+)?unmute(?:\s+(?:volume|audio|sound))?$/.test(low)) {
      return this.fastRpc("control_device", { action: "unmute" }, deviceId, sessionId);
    }
    if (/^(?:please\s+)?mute(?:\s+(?:volume|audio|sound))?$/.test(low)) {
      return this.fastRpc("control_device", { action: "mute" }, deviceId, sessionId);
    }
    if (/^(?:shutdown|shut down|power off)(?:\s+(?:pc|computer|system))?$/.test(low)) {
      return this.fastRpc("device_destructive_action", { action: "shutdown_system" }, deviceId, sessionId);
    }

    const ytPlay =
      /^(?:please\s+)?open\s+(?:yt|youtube)\s+and\s+(play|watch|find|search(?:\s+for)?)\s+(?:a\s+|an\s+|the\s+|some\s+)?(?:(?:videos?|vids?|tutorials?|songs?|tracks?|clips?)\s+(?:about|on|for|of)\s+)?(.+)$/.exec(
        low
      ) ||
      /^(?:please\s+)?(play|watch)\s+(?:a\s+|an\s+|the\s+|some\s+)?(?:(?:videos?|vids?|tutorials?|songs?|tracks?|clips?)\s+(?:about|on|for|of)\s+)?(.+?)\s+(?:on|in)\s+(?:yt|youtube)$/.exec(
        low
      );
    if (ytPlay) {
      const verb = (ytPlay[1] || "").trim();
      const q = (ytPlay[2] || "").replace(/\s+(?:on|in)\s+(?:yt|youtube)$/, "").trim();
      if (q) {
        return this.fastRpc(
          "control_device",
          { action: "search_in_tab", params: { query: q, site: "youtube", autoplay: verb === "play" || verb === "watch" } },
          deviceId,
          sessionId
        );
      }
    }

    const ytSearch =
      /search\s+(?:for\s+)?(.+?)\s+(?:in|on)\s+(?:the\s+)?(?:opened\s+|current\s+)?youtube(?:\s+tab)?/.exec(low);
    if (ytSearch) {
      return this.fastRpc(
        "control_device",
        { action: "search_in_tab", params: { query: ytSearch[1].trim(), site: "youtube" } },
        deviceId,
        sessionId
      );
    }

    const autoEnter = !/\b(?:without|no|don'?t\s+press)\s+enter\b/.test(low);
    const dictWin =
      /^(?:please\s+)?(?:open|switch\s+to|go\s+to|navigate\s+to|focus)\s+(?:the\s+)?(.+?)(?:\s+(?:window|app))?\s+and\s+(?:let\s+me\s+dictate(?:\s+(?:a\s+)?prompt)?|listen\s+(?:to|for)\s+(?:my\s+)?(?:prompt|dictation|what\s+i\s+say)|wait\s+for\s+(?:my\s+)?(?:prompt|dictation)|type\s+what\s+i\s+(?:say|dictate)|dictate(?:\s+(?:a\s+)?prompt)?).*$/.exec(
        low
      );
    if (dictWin) {
      return this.fastRpc(
        "control_device",
        { action: "start_dictation", params: { target_window: dictWin[1].trim(), auto_enter: autoEnter } },
        deviceId,
        sessionId
      );
    }

    const dictHere =
      /^(?:please\s+)?(?:dictate(?:\s+(?:a\s+)?prompt)?|type\s+what\s+i\s+(?:say|dictate)|listen\s+and\s+type|start\s+dictation)(?:\s+(?:into|in|to|for)\s+(?:the\s+)?(.+?)(?:\s+(?:window|app))?)?(?:\s+(?:and\s+(?:press\s+enter|hit\s+enter|enter|submit|send)|without\s+enter|don'?t\s+press\s+enter|by\s+itself).*)?$/.exec(
        low
      );
    if (dictHere) {
      const targetWin = (dictHere[1] || "").replace(/\s+(?:and|without|don'?t|by)\b.*$/, "").trim();
      return this.fastRpc(
        "control_device",
        { action: "start_dictation", params: { target_window: targetWin, auto_enter: autoEnter } },
        deviceId,
        sessionId
      );
    }

    const tellApp =
      /^(?:please\s+)?tell\s+(antigravity(?:\s+ide)?|cursor|vs\s?code|visual\s+studio\s+code|notepad|claude|chatgpt|terminal)\s+to\s+(.+)$/.exec(
        low
      );
    if (tellApp) {
      const rawTell =
        /\btell\s+(?:antigravity(?:\s+ide)?|cursor|vs\s?code|visual\s+studio\s+code|notepad|claude|chatgpt|terminal)\s+to\s+(.+)$/i.exec(
          cleaned
        );
      const txt = ((rawTell ? rawTell[1] : tellApp[2]) || "")
        .replace(/\s+(?:without\s+enter|and\s+(?:press|hit)\s+enter)$/i, "")
        .trim();
      if (txt) {
        return this.fastRpc(
          "desktop_use",
          { action: "type_in_window", target_window: tellApp[1].trim(), text: txt, press_enter: autoEnter },
          deviceId,
          sessionId
        );
      }
    }

    const typeWin =
      /^(?:please\s+)?(?:open|switch\s+to|go\s+to|navigate\s+to|focus)\s+(?:the\s+)?(.+?)(?:\s+(?:window|app))?\s+and\s+(?:type|write|enter)(?:\s+in)?\s+(.+?)(?:\s+(?:and\s+(?:press\s+enter|hit\s+enter|enter|submit|send)|without\s+enter))?$/.exec(
        low
      );
    if (typeWin && !["yt", "youtube"].includes(typeWin[1].trim())) {
      const targetWin = typeWin[1].trim();
      const rawType = /\s+and\s+(?:type|write|enter)(?:\s+in)?\s+(.+)$/i.exec(cleaned);
      const txt = ((rawType ? rawType[1] : typeWin[2]) || "")
        .replace(/(?:\s+and\s+(?:press\s+enter|hit\s+enter|enter|submit|send)|\s+without\s+enter)+$/i, "")
        .trim();
      if (txt) {
        return this.fastRpc(
          "desktop_use",
          { action: "type_in_window", target_window: targetWin, text: txt, press_enter: autoEnter },
          deviceId,
          sessionId
        );
      }
    }

    const mFocus = /^(?:navigate|switch|go|focus)\s+(?:to\s+)?(?:the\s+)?(.+?)(?:\s+(?:window|app))?$/.exec(low);
    if (mFocus) {
      return this.fastRpc(
        "control_device",
        { action: "focus_window", params: { target: mFocus[1].trim() } },
        deviceId,
        sessionId
      );
    }

    const mOpen = /^open\s+(.+)$/.exec(low);
    if (mOpen) {
      const target = mOpen[1].trim();
      if (SITE_MAP[target]) {
        return this.fastRpc("control_device", { action: "open_url", params: { url: SITE_MAP[target] } }, deviceId, sessionId);
      }
      if (APP_MAP[target]) {
        return this.fastRpc(
          "control_device",
          { action: "open_app", params: { app_name: APP_MAP[target] } },
          deviceId,
          sessionId
        );
      }
    }

    return null;
  }

  private async fastRpc(
    toolName: string,
    args: Record<string, unknown>,
    deviceId: string,
    sessionId: string
  ): Promise<ChatResponse> {
    const res = await this.invokeTool(toolName, args, deviceId, sessionId, false);
    if (res.pendingConfirmation) {
      return {
        text: `Confirmation required: ${res.pendingConfirmation.summary}. Say 'yes' or click Confirm.`,
        engine: "fast-path",
        tool_calls: [],
        pending_confirmation: res.pendingConfirmation,
      };
    }
    return {
      text: res.text,
      engine: "fast-path",
      tool_calls: [{ tool: toolName, args, ok: res.ok }],
    };
  }

  private async invokeTool(
    name: string,
    args: Record<string, unknown>,
    deviceId: string,
    sessionId: string,
    confirmed: boolean
  ): Promise<{ ok: boolean; text: string; pendingConfirmation?: PendingConfirmation }> {
    const spec = ALL_TOOL_SCHEMAS.find((t) => t.schema.function.name === name);
    if (spec?.requiresConfirmation && !confirmed) {
      const summary = `${name}: ${JSON.stringify(args)}`;
      const pending = this.registerConfirmation(name, args, summary, deviceId, sessionId);
      return { ok: false, text: summary, pendingConfirmation: pending };
    }

    try {
      if (name === "list_devices") {
        const devs = this.bridge.listDevices();
        if (!devs.length) return { ok: true, text: "No device nodes connected." };
        return {
          ok: true,
          text: devs.map((d) => `- ${d.device_id} (${d.name} | ${d.platform} | ${d.location})`).join("\n"),
        };
      }
      if (name === "browser_use") {
        const { action, target_device, ...rest } = args;
        const result = await this.bridge.callRpc(String(target_device || deviceId), "browser_action", {
          action: String(action || "inspect"),
          params: rest,
        });
        return { ok: true, text: formatRpcResult(result) };
      }
      if (name === "desktop_use") {
        const { action, target_device, ...rest } = args;
        const result = await this.bridge.callRpc(String(target_device || deviceId), "desktop_action", {
          action: String(action || "inspect_screen"),
          params: rest,
        });
        return { ok: true, text: formatRpcResult(result) };
      }
      if (name === "control_device" || name === "device_destructive_action") {
        const result = await this.bridge.callRpc(
          String(args.target_device || deviceId),
          String(args.action || ""),
          (args.params as Record<string, unknown>) || {}
        );
        return { ok: true, text: formatRpcResult(result) };
      }
      if (name === "save_note") {
        const id = await this.memory.saveNote(String(args.title || ""), String(args.content || ""), String(args.tags || ""));
        return { ok: true, text: `Saved note #${id}: ${String(args.title || "")}.` };
      }
      if (name === "learn_belief") {
        await this.memory.learnBelief(String(args.subject || "user"), String(args.key || ""), String(args.value || ""));
        return { ok: true, text: `Remembered ${args.subject}.${args.key} = ${args.value}.` };
      }
      if (name === "recall_memory") {
        const rec = await this.memory.recall(String(args.query || ""), 4);
        const bits: string[] = [];
        for (const b of rec.beliefs) bits.push(`${b.subject}.${b.key}: ${b.value}`);
        for (const e of rec.episodes) bits.push(String(e.summary));
        return { ok: true, text: bits.join("\n") || "No matching memories yet." };
      }
      if (name === "add_calendar_event") {
        const ev = await this.memory.addCalendarEvent(
          String(args.title || ""),
          String(args.date || new Date().toISOString().slice(0, 10)),
          String(args.time || ""),
          String(args.description || "")
        );
        return { ok: true, text: `Scheduled '${ev.title}' on ${ev.event_date}.` };
      }
      if (name === "add_reminder") {
        const dueIso = parseRelativeDueIso(String(args.due || "in 15m"));
        const id = await this.memory.addReminder(
          String(args.title || ""),
          dueIso,
          String(args.description || ""),
          deviceId
        );
        await this.bridge.scheduleNextAlarm();
        return { ok: true, text: `Reminder #${id} set for ${dueIso.slice(0, 16)}.` };
      }
      if (name === "web_search") {
        const q = encodeURIComponent(String(args.query || ""));
        const resp = await fetch(`https://api.duckduckgo.com/?q=${q}&format=json&no_html=1&skip_disambig=1`);
        if (!resp.ok) return { ok: false, text: `Web search HTTP ${resp.status}` };
        const json = (await resp.json()) as {
          AbstractText?: string;
          Heading?: string;
          RelatedTopics?: Array<{ Text?: string }>;
        };
        const lines: string[] = [];
        if (json.Heading && json.AbstractText) lines.push(`${json.Heading}: ${json.AbstractText}`);
        for (const rt of (json.RelatedTopics || []).slice(0, 3)) {
          if (rt.Text) lines.push(`- ${rt.Text}`);
        }
        return { ok: true, text: lines.join("\n") || "No instant summary available for that query." };
      }
      return { ok: false, text: `Unknown tool: ${name}` };
    } catch (err) {
      return { ok: false, text: err instanceof Error ? err.message : String(err) };
    }
  }
}

function formatRpcResult(res: unknown): string {
  if (typeof res === "string") return res;
  if (res && typeof res === "object") {
    const rec = res as Record<string, unknown>;
    if ("cpu_percent" in rec) return JSON.stringify(rec, null, 2);
    if (typeof rec.message === "string") return rec.message;
  }
  return JSON.stringify(res);
}
