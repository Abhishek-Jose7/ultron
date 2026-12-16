/** Stateful ULTRON Hub Durable Object: WebSocket Hibernation, live Node RPC, and 24/7 Alarms. */

import { DurableObject } from "cloudflare:workers";

import { EdgeBrain, parseRelativeDueIso } from "./brain";
import { decodeBase64Bytes, synthesizeEdgeSpeech, transcribeEdgeAudio } from "./llm";
import { EdgeMemoryStore } from "./memory";
import { ChatResponse, DeviceInfo, logJson, popSpeakableClauses } from "./types";

interface PendingRpc {
  resolve: (value: unknown) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

const CONSOLIDATION_INTERVAL_MS = 30 * 60_000;

export class UltronHubDO extends DurableObject<Env> {
  private memory: EdgeMemoryStore;
  private brain: EdgeBrain;
  private pendingRpcs = new Map<string, PendingRpc>();
  private wsTurnAborts = new WeakMap<WebSocket, AbortController>();

  private beginWsTurn(ws: WebSocket): AbortController {
    this.cancelWsTurn(ws);
    const ctrl = new AbortController();
    this.wsTurnAborts.set(ws, ctrl);
    return ctrl;
  }

  private cancelWsTurn(ws: WebSocket): void {
    const prev = this.wsTurnAborts.get(ws);
    if (prev) {
      prev.abort();
      this.wsTurnAborts.delete(ws);
    }
  }

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.memory = new EdgeMemoryStore(env.DB, env.VEC_BRAIN, env.AI, env.CF_EMBED_MODEL || "@cf/baai/bge-small-en-v1.5");
    this.brain = new EdgeBrain(env, this.memory, {
      listDevices: () => this.listDevices(false),
      callRpc: (target, action, params) => this.callRpc(target, action, params),
      scheduleNextAlarm: () => this.ensureNextAlarm(),
    });

    this.ctx.blockConcurrencyWhile(async () => {
      this.ctx.storage.sql.exec(
        `CREATE TABLE IF NOT EXISTS do_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)`
      );
    });
  }

  // --- WebSocket Hibernation Handler ---

  override async fetch(request: Request): Promise<Response> {
    if (request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
      return new Response("Expected WebSocket upgrade", { status: 426 });
    }
    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);
    const provisional: DeviceInfo = {
      device_id: `pending-${crypto.randomUUID().slice(0, 6)}`,
      name: "Connecting Client",
      platform: "unknown",
      location: "remote",
      capabilities: [],
      kind: "ui",
      last_seen: new Date().toISOString(),
    };
    this.ctx.acceptWebSocket(server);
    server.serializeAttachment(provisional);
    await this.ensureNextAlarm();
    return new Response(null, { status: 101, webSocket: client });
  }

  override async webSocketMessage(ws: WebSocket, rawMessage: string | ArrayBuffer): Promise<void> {
    if (typeof rawMessage !== "string") return;
    let msg: Record<string, unknown>;
    try {
      msg = JSON.parse(rawMessage) as Record<string, unknown>;
    } catch {
      return;
    }

    const mtype = String(msg.type || "");
    const attached = (ws.deserializeAttachment() as DeviceInfo | null) || {
      device_id: `dev-${crypto.randomUUID().slice(0, 6)}`,
      name: "Device",
      platform: "unknown",
      location: "default",
      capabilities: [],
      kind: "ui" as const,
    };

    if (mtype === "register") {
      const info: DeviceInfo = {
        device_id: String(msg.device_id || attached.device_id),
        name: String(msg.name || msg.device_id || "Device"),
        platform: String(msg.platform || "unknown"),
        location: String(msg.location || "default"),
        capabilities: Array.isArray(msg.capabilities) ? msg.capabilities.map(String) : [],
        kind: msg.kind === "node" ? "node" : "ui",
        last_seen: new Date().toISOString(),
        stats: (msg.stats as Record<string, unknown>) || {},
      };
      ws.serializeAttachment(info);
      logJson("info", "Registered WebSocket device", { device_id: info.device_id, kind: info.kind });
      ws.send(JSON.stringify({ type: "registered", device_id: info.device_id }));
      return;
    }

    if (mtype === "heartbeat") {
      ws.serializeAttachment({
        ...attached,
        last_seen: new Date().toISOString(),
        stats: (msg.stats as Record<string, unknown>) || attached.stats || {},
      });
      return;
    }

    if (mtype === "rpc_response") {
      const reqId = String(msg.req_id || "");
      const pending = this.pendingRpcs.get(reqId);
      if (pending) {
        clearTimeout(pending.timer);
        this.pendingRpcs.delete(reqId);
        if (msg.ok) {
          pending.resolve(msg.result);
        } else {
          pending.reject(new Error(String(msg.error || "Remote RPC failed")));
        }
      }
      return;
    }

    if (mtype === "hud_state" || mtype === "hud_rms" || mtype === "hud_warning") {
      this.broadcast(msg, (d) => d.kind === "ui");
      return;
    }

    if (mtype === "interrupt") {
      this.cancelWsTurn(ws);
      ws.send(JSON.stringify({ type: "interrupted" }));
      return;
    }

    if (mtype === "transcribe_only") {
      const reqId = String(msg.req_id || "");
      const audioBytes = decodeBase64Bytes(String(msg.audio_b64 || ""));
      const stt = await transcribeEdgeAudio(audioBytes, this.env, {
        isRawPcm: msg.is_raw_pcm !== false,
        sampleRate: Number(msg.sample_rate || 16000),
        filename: String(msg.filename || "dictation.wav"),
      });
      ws.send(
        JSON.stringify({
          type: "transcribe_result",
          req_id: reqId,
          text: stt.text,
          stt_engine: stt.engine,
        })
      );
      return;
    }

    if (mtype === "chat_stream") {
      const turnId = String(msg.turn_id || `t-${crypto.randomUUID().slice(0, 6)}`);
      const ctrl = this.beginWsTurn(ws);
      const resp = await this.brain.processMessage(String(msg.message || ""), {
        sourceDeviceId: attached.device_id,
        sessionId: String(msg.session_id || "default"),
        channel: "ws",
      });
      if (ctrl.signal.aborted) return;
      const wantAudio = msg.want_audio !== false && attached.kind === "ui" && attached.location !== "hud";
      await this.emitStreamReply(ws, turnId, resp, { wantAudio, signal: ctrl.signal });
      return;
    }

    if (mtype === "voice_stream") {
      const turnId = String(msg.turn_id || `t-${crypto.randomUUID().slice(0, 6)}`);
      const ctrl = this.beginWsTurn(ws);
      const audioBytes = decodeBase64Bytes(String(msg.audio_b64 || ""));
      const stt = await transcribeEdgeAudio(audioBytes, this.env, {
        isRawPcm: msg.is_raw_pcm !== false,
        sampleRate: Number(msg.sample_rate || 16000),
        filename: String(msg.filename || "stream.wav"),
      });
      if (ctrl.signal.aborted) return;
      ws.send(
        JSON.stringify({
          type: "transcript",
          turn_id: turnId,
          text: stt.text,
          stt_engine: stt.engine,
        })
      );
      this.broadcast(
        {
          type: "hud_transcript",
          device_id: attached.device_id,
          text: stt.text,
          stt_engine: stt.engine,
        },
        (d) => d.kind === "ui",
        ws
      );
      if (!stt.text) {
        ws.send(JSON.stringify({ type: "turn_done", turn_id: turnId, text: "", engine: stt.engine }));
        return;
      }
      const resp = await this.brain.processMessage(stt.text, {
        sourceDeviceId: attached.device_id,
        sessionId: String(msg.session_id || "voice"),
        channel: "call",
      });
      if (ctrl.signal.aborted) return;
      const wantAudio = msg.want_audio !== false && attached.kind === "ui" && attached.location !== "hud";
      await this.emitStreamReply(ws, turnId, resp, { wantAudio, signal: ctrl.signal });
    }
  }

  override async webSocketClose(ws: WebSocket, code: number, reason: string): Promise<void> {
    this.cancelWsTurn(ws);
    try {
      ws.close(code, reason);
    } catch {
      // Already closed
    }
  }

  override async webSocketError(ws: WebSocket, error: unknown): Promise<void> {
    this.cancelWsTurn(ws);
    logJson("warn", "WebSocket error", { error: error instanceof Error ? error.message : String(error) });
    try {
      ws.close(1011, "WebSocket error");
    } catch {
      // Already closed
    }
  }

  private async emitStreamReply(
    ws: WebSocket,
    turnId: string,
    resp: ChatResponse,
    opts: { wantAudio?: boolean; signal?: AbortSignal } = {}
  ): Promise<void> {
    const { clauses, remainder } = popSpeakableClauses(resp.text || "");
    const rawSentences = [...clauses];
    if (remainder.trim()) rawSentences.push(remainder.trim());

    // Merge consecutive sentences into cohesive speech blocks (~380 chars) so TTS keeps natural pacing
    const parts: string[] = [];
    let current = "";
    for (const sentence of rawSentences) {
      if (!current) {
        current = sentence;
      } else if (current.length + 1 + sentence.length <= 380) {
        current = `${current} ${sentence}`;
      } else {
        parts.push(current);
        current = sentence;
      }
    }
    if (current) parts.push(current);
    if (!parts.length && resp.text) parts.push(resp.text);

    for (let seq = 0; seq < parts.length; seq++) {
      if (opts.signal?.aborted) return;
      const clause = parts[seq];
      let audio_b64 = "";
      let audio_mime = "";
      if (opts.wantAudio && clause.trim()) {
        const tts = await synthesizeEdgeSpeech(clause, this.env);
        if (opts.signal?.aborted) return;
        audio_b64 = tts.audio_b64;
        audio_mime = tts.audio_mime;
      }
      ws.send(
        JSON.stringify({
          type: "tts_chunk",
          turn_id: turnId,
          seq,
          text: clause,
          engine: resp.engine,
          audio_b64,
          audio_mime,
        })
      );
    }
    if (opts.signal?.aborted) return;
    ws.send(
      JSON.stringify({
        type: "turn_done",
        turn_id: turnId,
        text: resp.text,
        engine: resp.engine,
        tool_calls: resp.tool_calls,
        pending_confirmation: resp.pending_confirmation || null,
      })
    );
    this.broadcast(
      { type: "hud_reply", device_id: "edge-hub", text: resp.text, engine: resp.engine },
      (d) => d.kind === "ui",
      ws
    );
  }

  // --- Durable Object Alarms (Reminders & Sleep Consolidation 24/7) ---

  async ensureNextAlarm(): Promise<void> {
    const nextReminder = await this.memory.nextAlarmTimestampMs();
    const row = this.ctx.storage.sql
      .exec<{ v: string }>(`SELECT v FROM do_meta WHERE k = 'next_consolidation_ms'`)
      .toArray()[0];
    let nextConsolidation = row ? Number(row.v) : Date.now() + CONSOLIDATION_INTERVAL_MS;
    if (!Number.isFinite(nextConsolidation) || nextConsolidation <= Date.now()) {
      nextConsolidation = Date.now() + CONSOLIDATION_INTERVAL_MS;
    }
    this.ctx.storage.sql.exec(
      `INSERT INTO do_meta (k, v) VALUES ('next_consolidation_ms', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v`,
      String(nextConsolidation)
    );
    const target = nextReminder ? Math.min(nextReminder, nextConsolidation) : nextConsolidation;
    await this.ctx.storage.setAlarm(Math.max(Date.now() + 1000, target));
  }

  override async alarm(): Promise<void> {
    const due = await this.memory.getDuePendingReminders(new Date().toISOString());
    for (const rem of due) {
      const id = Number(rem.id);
      const title = String(rem.title || "Reminder");
      const desc = String(rem.description || "");
      const msgText = `Reminder: ${title}${desc ? ` — ${desc}` : ""}`;
      await this.memory.markReminderNotified(id);

      this.broadcast({ type: "reminder_due", id, title, message: msgText });
      const targetDev = String(rem.target_device_id || "");
      const nodes = this.listDevices(false);
      const targetNode = nodes.find((n) => n.device_id === targetDev) || nodes[0];
      if (targetNode) {
        try {
          await this.callRpc(targetNode.device_id, "speak", { text: msgText });
        } catch {
          // Node may be offline; Web PWA / Telegram still gets alerted
        }
      }
      await this.notifyTelegramOwners(msgText);
    }

    const row = this.ctx.storage.sql
      .exec<{ v: string }>(`SELECT v FROM do_meta WHERE k = 'next_consolidation_ms'`)
      .toArray()[0];
    const nextConsolidation = row ? Number(row.v) : 0;
    if (Date.now() >= nextConsolidation) {
      const stats = await this.memory.consolidateSleepCycle();
      logJson("info", "Edge sleep consolidation completed", stats);
      this.ctx.storage.sql.exec(
        `INSERT INTO do_meta (k, v) VALUES ('next_consolidation_ms', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v`,
        String(Date.now() + CONSOLIDATION_INTERVAL_MS)
      );
    }

    await this.ensureNextAlarm();
  }

  private async notifyTelegramOwners(text: string): Promise<void> {
    const token = (this.env.TELEGRAM_BOT_TOKEN || "").trim();
    const rawIds = (this.env.TELEGRAM_ALLOWED_USER_IDS || "").trim();
    if (!token || !rawIds) return;
    for (const part of rawIds.split(",")) {
      const chatId = part.trim();
      if (!/^\d+$/.test(chatId)) continue;
      try {
        await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ chat_id: chatId, text }),
        });
      } catch {
        // Non-blocking notification
      }
    }
  }

  // --- Device Discovery & RPC Dispatch ---

  listDevices(includeUi = true): DeviceInfo[] {
    const out: DeviceInfo[] = [];
    for (const ws of this.ctx.getWebSockets()) {
      const att = ws.deserializeAttachment() as DeviceInfo | null;
      if (!att) continue;
      if (!includeUi && att.kind !== "node") continue;
      out.push(att);
    }
    return out;
  }

  private resolveNodeSocket(targetDevice?: string): { ws: WebSocket; info: DeviceInfo } | null {
    const nodes: Array<{ ws: WebSocket; info: DeviceInfo }> = [];
    for (const ws of this.ctx.getWebSockets()) {
      const att = ws.deserializeAttachment() as DeviceInfo | null;
      if (att && att.kind === "node") nodes.push({ ws, info: att });
    }
    if (!nodes.length) return null;
    const q = (targetDevice || "").trim().toLowerCase();
    if (!q) return nodes[0];
    return (
      nodes.find((n) => n.info.device_id.toLowerCase() === q) ||
      nodes.find(
        (n) => n.info.name.toLowerCase().includes(q) || n.info.location.toLowerCase().includes(q)
      ) ||
      nodes[0]
    );
  }

  async callRpc(targetDevice: string, action: string, params: Record<string, unknown> = {}): Promise<unknown> {
    const found = this.resolveNodeSocket(targetDevice);
    if (!found) {
      throw new Error("No online laptop/PC node is connected to Cloudflare Edge Hub right now. Run `ultron-node` on your device.");
    }
    const reqId = crypto.randomUUID().slice(0, 12);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingRpcs.delete(reqId);
        reject(new Error(`RPC timeout executing '${action}' on ${found.info.device_id}`));
      }, 20_000);
      this.pendingRpcs.set(reqId, { resolve, reject, timer });
      found.ws.send(JSON.stringify({ type: "rpc_request", req_id: reqId, action, params }));
    });
  }

  private broadcast(
    payload: Record<string, unknown>,
    filter?: (d: DeviceInfo) => boolean,
    excludeWs?: WebSocket
  ): void {
    const encoded = JSON.stringify(payload);
    for (const ws of this.ctx.getWebSockets()) {
      if (excludeWs && ws === excludeWs) continue;
      const att = ws.deserializeAttachment() as DeviceInfo | null;
      if (!att) continue;
      if (filter && !filter(att)) continue;
      try {
        ws.send(encoded);
      } catch {
        // Ignore stale socket
      }
    }
  }

  // --- Worker RPC Methods Called by src/index.ts ---

  async rpcStatus(): Promise<Record<string, unknown>> {
    const nodes = this.listDevices(true);
    return {
      offline_mode: false,
      has_groq: Boolean((this.env.GROQ_API_KEY || "").trim()),
      groq_model: this.env.GROQ_MODEL || "openai/gpt-oss-20b",
      ollama_model: this.env.CF_AI_MODEL || "@cf/meta/llama-3.1-8b-instruct",
      vosk_available: false,
      devices: nodes,
      skills: [],
      tools_count: 11,
      telegram_enabled: Boolean((this.env.TELEGRAM_BOT_TOKEN || "").trim()),
      runtime: "cloudflare-edge",
    };
  }

  async rpcListDevices(): Promise<{ devices: DeviceInfo[] }> {
    return { devices: this.listDevices(true) };
  }

  async rpcDeviceAction(
    targetDevice: string,
    action: string,
    params: Record<string, unknown>,
    confirm: boolean
  ): Promise<Record<string, unknown>> {
    const destructive = new Set(["shutdown_system", "restart_system", "sleep_system", "close_app"]);
    if (destructive.has(action) && !confirm) {
      throw new Error(`Action '${action}' requires confirm=true`);
    }
    const found = this.resolveNodeSocket(targetDevice);
    if (!found) {
      throw new Error("No matching online device node found");
    }
    const result = await this.callRpc(found.info.device_id, action, params);
    return { device_id: found.info.device_id, result };
  }

  async rpcChat(req: {
    message: string;
    device_id?: string;
    session_id?: string;
    channel?: string;
    want_audio?: boolean;
  }): Promise<ChatResponse & { audio_b64: string; audio_mime: string }> {
    const resp = await this.brain.processMessage(req.message, {
      sourceDeviceId: req.device_id || "web-ui",
      sessionId: req.session_id || "default",
      channel: req.channel || "web",
    });
    const tts = req.want_audio ? await synthesizeEdgeSpeech(resp.text, this.env) : { audio_b64: "", audio_mime: "" };
    return { ...resp, audio_b64: tts.audio_b64, audio_mime: tts.audio_mime };
  }

  async rpcTts(text: string): Promise<{ audio_b64: string; audio_mime: string }> {
    return synthesizeEdgeSpeech(text, this.env);
  }

  async rpcConfirm(req: {
    confirm_id: string;
    approved: boolean;
    device_id?: string;
    session_id?: string;
  }): Promise<ChatResponse> {
    return this.brain.processMessage("", {
      sourceDeviceId: req.device_id || "web-ui",
      sessionId: req.session_id || "default",
      channel: "web",
      confirmId: req.confirm_id,
      confirmDecision: req.approved,
    });
  }

  async rpcVoiceUpload(
    audioBytes: Uint8Array,
    opts: { deviceId?: string; sessionId?: string; filename?: string; wantAudio?: boolean }
  ): Promise<Record<string, unknown>> {
    const stt = await transcribeEdgeAudio(audioBytes, this.env, { filename: opts.filename || "recording.wav" });
    if (!stt.text) {
      return {
        transcript: "",
        stt_engine: stt.engine,
        text: "I couldn't hear any speech in that recording.",
        engine: "stt",
        audio_b64: "",
        audio_mime: "",
      };
    }
    const resp = await this.brain.processMessage(stt.text, {
      sourceDeviceId: opts.deviceId || "web-ui",
      sessionId: opts.sessionId || "default",
      channel: "voice",
    });
    const tts = opts.wantAudio ? await synthesizeEdgeSpeech(resp.text, this.env) : { audio_b64: "", audio_mime: "" };
    return {
      transcript: stt.text,
      stt_engine: stt.engine,
      ...resp,
      audio_b64: tts.audio_b64,
      audio_mime: tts.audio_mime,
    };
  }

  async rpcGetCalendar(): Promise<{ events: Array<Record<string, unknown>> }> {
    return { events: await this.memory.getCalendarEvents(false, 30) };
  }

  async rpcAddCalendar(req: {
    title: string;
    date: string;
    time?: string;
    description?: string;
  }): Promise<{ event: Record<string, unknown> }> {
    const event = await this.memory.addCalendarEvent(req.title, req.date, req.time || "", req.description || "");
    return { event };
  }

  async rpcDeleteCalendar(eventId: number): Promise<{ removed: boolean }> {
    return { removed: await this.memory.removeCalendarEvent(eventId) };
  }

  async rpcGetReminders(): Promise<{ reminders: Array<Record<string, unknown>> }> {
    return { reminders: await this.memory.listReminders(false) };
  }

  async rpcAddReminder(req: {
    title: string;
    due: string;
    description?: string;
    target_device?: string;
  }): Promise<{ id: number }> {
    const dueIso = parseRelativeDueIso(req.due);
    const id = await this.memory.addReminder(req.title, dueIso, req.description || "", req.target_device || "");
    await this.ensureNextAlarm();
    return { id };
  }

  async rpcCompleteReminder(id: number): Promise<{ completed: boolean }> {
    const completed = await this.memory.completeReminder(id);
    await this.ensureNextAlarm();
    return { completed };
  }

  async rpcGetMemory(q = ""): Promise<Record<string, unknown>> {
    const [notes, interactions] = await Promise.all([
      this.memory.searchNotes(q, 15),
      q.trim() ? this.memory.searchInteractions(q, 10) : this.memory.getRecentInteractions(undefined, 15),
    ]);
    return { notes, interactions, skills: [] };
  }

  async rpcGetCognition(q = ""): Promise<Record<string, unknown>> {
    if (q.trim()) return this.memory.recall(q, 8);
    const [beliefs, episodes, graph] = await Promise.all([
      this.memory.listSemanticBeliefs("", 25),
      this.memory.listEpisodicMemories(25, false),
      this.memory.getKgNeighbors(["user", "ultron"], 2, 20),
    ]);
    return { beliefs, episodes, graph, ambient: {} };
  }

  async rpcConsolidate(): Promise<Record<string, unknown>> {
    const stats = await this.memory.consolidateSleepCycle();
    return { status: "ok", stats };
  }

  async rpcTelegramWebhook(update: Record<string, unknown>): Promise<{ ok: boolean }> {
    const message = (update.message as Record<string, unknown>) || (update.edited_message as Record<string, unknown>);
    if (!message) return { ok: true };
    const chat = message.chat as Record<string, unknown> | undefined;
    const from = message.from as Record<string, unknown> | undefined;
    const chatId = String(chat?.id || "");
    const userId = String(from?.id || chatId);
    const text = String(message.text || "").trim();
    if (!chatId || !text) return { ok: true };

    const allowRaw = (this.env.TELEGRAM_ALLOWED_USER_IDS || "").trim();
    if (allowRaw) {
      const allowed = new Set(allowRaw.split(",").map((s) => s.trim()).filter(Boolean));
      if (!allowed.has(userId)) return { ok: true };
    }

    const resp = await this.brain.processMessage(text, {
      sourceDeviceId: "telegram",
      sessionId: `tg-${chatId}`,
      channel: "telegram",
    });

    const botToken = (this.env.TELEGRAM_BOT_TOKEN || "").trim();
    if (botToken) {
      await fetch(`https://api.telegram.org/bot${botToken}/sendMessage`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: chatId, text: resp.text || "Done." }),
      });
    }
    return { ok: true };
  }

  async rpcWhatsAppWebhook(payload: Record<string, unknown>): Promise<{ ok: boolean; replies: number }> {
    const entries = (payload.entry as Array<Record<string, unknown>>) || [];
    let replies = 0;
    const accessToken = (this.env.WHATSAPP_ACCESS_TOKEN || "").trim();
    const phoneId = (this.env.WHATSAPP_PHONE_NUMBER_ID || "").trim();

    for (const entry of entries) {
      const changes = (entry.changes as Array<Record<string, unknown>>) || [];
      for (const ch of changes) {
        const val = (ch.value as Record<string, unknown>) || {};
        const msgs = (val.messages as Array<Record<string, unknown>>) || [];
        for (const m of msgs) {
          const from = String(m.from || "");
          const txtObj = m.text as Record<string, unknown> | undefined;
          const body = String(txtObj?.body || "").trim();
          if (!from || !body) continue;
          const resp = await this.brain.processMessage(body, {
            sourceDeviceId: "whatsapp",
            sessionId: `wa-${from}`,
            channel: "whatsapp",
          });
          replies += 1;
          if (accessToken && phoneId) {
            await fetch(`https://graph.facebook.com/v20.0/${phoneId}/messages`, {
              method: "POST",
              headers: {
                Authorization: `Bearer ${accessToken}`,
                "Content-Type": "application/json",
              },
              body: JSON.stringify({
                messaging_product: "whatsapp",
                to: from,
                text: { body: resp.text || "Done." },
              }),
            });
          }
        }
      }
    }
    return { ok: true, replies };
  }
}
