import { env, evictDurableObject, runDurableObjectAlarm, SELF } from "cloudflare:test";
import { describe, expect, it } from "vitest";

import { selectToolSchemas } from "../src/brain";
import {
  buildProviderChain,
  isLikelyPhantomTranscript,
  markGroqCooldown,
  parseGroqKeys,
  pcm16ToWav,
  resetGroqRotationState,
  wavStats,
} from "../src/llm";
import { EdgeMemoryStore } from "../src/memory";
import { popSpeakableClauses, sanitizeForSpeech, verifySecretToken } from "../src/types";

const AUTH = { Authorization: "Bearer test-edge-secret" };

describe("ULTRON Edge Hub (Cloudflare Workers + SQLite DO + D1)", () => {
  it("enforces constant-time bearer auth and serves public health + static PWA", async () => {
    expect(await verifySecretToken("abc", "abc")).toBe(true);
    expect(await verifySecretToken("abc", "abd")).toBe(false);
    expect(await verifySecretToken("", "abc")).toBe(false);

    const h = await SELF.fetch("http://example.com/health");
    expect(h.status).toBe(200);
    const hj = (await h.json()) as { status: string; runtime: string };
    expect(hj.runtime).toBe("cloudflare-workers");

    const denied = await SELF.fetch("http://example.com/api/status");
    expect(denied.status).toBe(401);

    const ok = await SELF.fetch("http://example.com/api/status", { headers: AUTH });
    expect(ok.status).toBe(200);
    const st = (await ok.json()) as { runtime: string; tools_count: number };
    expect(st.runtime).toBe("cloudflare-edge");
    expect(st.tools_count).toBeGreaterThanOrEqual(10);

    const pwa = await SELF.fetch("http://example.com/");
    expect(pwa.status).toBe(200);
    expect(await pwa.text()).toContain("U.L.T.R.O.N.");
  });

  it("handles <5ms greetings, intent tool pruning, and Whisper phantom silence guard", async () => {
    const hiResp = await SELF.fetch("http://example.com/api/chat", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({ message: "Hello Ultron", device_id: "test-pc", session_id: "s1" }),
    });
    expect(hiResp.status).toBe(200);
    const hiJson = (await hiResp.json()) as { engine: string; text: string };
    expect(hiJson.engine).toBe("fast-path");
    expect(hiJson.text.toLowerCase()).toContain("directive");

    const ytTools = selectToolSchemas("play the first video on youtube");
    expect(ytTools.length).toBeLessThanOrEqual(5);
    expect(ytTools.some((t) => t.function.name === "browser_use")).toBe(true);

    const silentPcm = new Uint8Array(32000);
    const silentWav = pcm16ToWav(silentPcm, 16000);
    const stats = wavStats(silentWav);
    expect(stats.rms).toBe(0);
    expect(stats.peak).toBe(0);
    expect(isLikelyPhantomTranscript("Thank you.", 80, 350, 29.9, 1.0, -0.3)).toBe(true);
    expect(isLikelyPhantomTranscript("Thank you.", 350, 2500, 1.1, 1.4, -0.2)).toBe(false);

    resetGroqRotationState();
    const keys = parseGroqKeys("gsk_a, gsk_b\ngsk_c; gsk_a");
    expect(keys).toEqual(["gsk_a", "gsk_b", "gsk_c"]);
    const fakeEnv = { ...env, GROQ_API_KEY: "gsk_a,gsk_b,gsk_c" } as Env;
    const c1 = buildProviderChain(fakeEnv).filter((p) => p.label.startsWith("groq:"));
    expect(c1.slice(0, 3).map((p) => p.apiKey)).toEqual(["gsk_a", "gsk_b", "gsk_c"]);
    expect(c1[0].model).toBe("openai/gpt-oss-20b");
    const c2 = buildProviderChain(fakeEnv).filter((p) => p.label.startsWith("groq:"));
    expect(c2.slice(0, 3).map((p) => p.apiKey)).toEqual(["gsk_b", "gsk_c", "gsk_a"]);
    markGroqCooldown("llm:gsk_c:openai/gpt-oss-20b", 429);
    const c3 = buildProviderChain(fakeEnv).filter((p) => p.label.startsWith("groq:"));
    expect(c3.some((p) => p.apiKey === "gsk_c" && p.model === "openai/gpt-oss-20b")).toBe(false);
  });

  it("persists cognitive beliefs, vector episodes, KG hops, and consolidates memory in D1", async () => {
    const mem = new EdgeMemoryStore(env.DB, undefined, undefined);
    await mem.learnBelief("desktop", "ram", "2GB");
    await mem.learnBelief("desktop", "ram", "4GB");
    const deskBeliefs = await mem.listSemanticBeliefs("desktop");
    expect(deskBeliefs).toHaveLength(1);
    expect(deskBeliefs[0].value).toBe("4GB");
    await mem.linkEntities("user", "builds", "ultron");
    await mem.linkEntities("ultron", "runs_on", "cloudflare");

    const lowId = await mem.recordEpisode("Brief audio ping", 2.0);
    const highId = await mem.recordEpisode("Cloudflare edge vector brain setup", 9.0);
    expect(highId).toBeGreaterThan(lowId);

    const recalled = await mem.recall("cloudflare vector brain", 3);
    expect(recalled.episodes[0].id).toBe(highId);
    expect(recalled.beliefs.some((b) => b.subject === "desktop" && b.value === "4GB")).toBe(true);
    expect(recalled.graph.some((g) => g.dst_entity === "cloudflare")).toBe(true);

    await mem.storeInteraction("Remember I prefer British voices on Ultron.", "Noted preferences.");
    const consResp = await SELF.fetch("http://example.com/api/cognition/consolidate", {
      method: "POST",
      headers: AUTH,
    });
    expect(consResp.status).toBe(200);
    const cons = (await consResp.json()) as { status: string; stats: { processed: number } };
    expect(cons.status).toBe("ok");
    expect(cons.stats.processed).toBeGreaterThanOrEqual(1);
  });

  it("bridges live node RPC over hibernatable WebSocket and executes DO Alarms for reminders", async () => {
    const wsResp = await SELF.fetch("http://example.com/ws?token=test-edge-secret", {
      headers: { Upgrade: "websocket" },
    });
    expect(wsResp.status).toBe(101);
    const clientWs = wsResp.webSocket!;
    clientWs.accept();

    const received: Array<Record<string, unknown>> = [];
    clientWs.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data)) as Record<string, unknown>;
      received.push(msg);
      if (msg.type === "rpc_request") {
        clientWs.send(
          JSON.stringify({
            type: "rpc_response",
            req_id: msg.req_id,
            ok: true,
            result: { message: `Edge RPC ran ${String(msg.action)} (${JSON.stringify(msg.params)})` },
          })
        );
      }
    });

    clientWs.send(
      JSON.stringify({
        type: "register",
        device_id: "laptop-win32",
        name: "Laptop",
        platform: "win32",
        location: "desk",
        capabilities: ["browser", "desktop_ui", "volume"],
        kind: "node",
      })
    );
    await new Promise((r) => setTimeout(r, 30));

    // Close YouTube fast-path dispatches browser_action over live WebSocket to laptop node!
    const rpcChat = await SELF.fetch("http://example.com/api/chat", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({ message: "close youtube", device_id: "laptop-win32", session_id: "s-rpc" }),
    });
    expect(rpcChat.status).toBe(200);
    const chatData = (await rpcChat.json()) as { text: string; engine: string };
    expect(chatData.engine).toBe("fast-path");
    expect(chatData.text).toContain("browser_action");
    expect(chatData.text).toContain("youtube");

    // "open yt and play a vid on ..." resolves in <5ms fast-path to search_in_tab(autoplay: true)
    const ytPlay = await SELF.fetch("http://example.com/api/chat", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({
        message: "open yt and play a vid on how to make a christmas tree",
        device_id: "laptop-win32",
        session_id: "s-yt",
      }),
    });
    expect(ytPlay.status).toBe(200);
    const ytData = (await ytPlay.json()) as { text: string; engine: string };
    expect(ytData.engine).toBe("fast-path");
    expect(ytData.text).toContain("search_in_tab");
    expect(ytData.text).toContain("how to make a christmas tree");
    expect(ytData.text).toContain('"autoplay":true');

    // Cross-window dictation & type_in_window dispatch live RPC over WebSocket
    const dictChat = await SELF.fetch("http://example.com/api/chat", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({
        message: "open antigravity and let me dictate a prompt",
        device_id: "laptop-win32",
        session_id: "s-dict",
      }),
    });
    expect(dictChat.status).toBe(200);
    const dictData = (await dictChat.json()) as { text: string; engine: string };
    expect(dictData.engine).toBe("fast-path");
    expect(dictData.text).toContain("start_dictation");
    expect(dictData.text).toContain("antigravity");

    const tellChat = await SELF.fetch("http://example.com/api/chat", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({
        message: "tell antigravity to summarize this repo",
        device_id: "laptop-win32",
        session_id: "s-dict",
      }),
    });
    expect(tellChat.status).toBe(200);
    const tellData = (await tellChat.json()) as { text: string; engine: string };
    expect(tellData.engine).toBe("fast-path");
    expect(tellData.text).toContain("desktop_action");
    expect(tellData.text).toContain("type_in_window");
    expect(tellData.text).toContain("summarize this repo");

    // Ordinal numbers must not fracture TTS into choppy fragments
    const splitCheck = popSpeakableClauses("1. Gather branches. 2. Decorate carefully. Enjoy the glow.");
    expect(splitCheck.clauses).toEqual(["1. Gather branches.", "2. Decorate carefully.", "Enjoy the glow."]);
    expect(splitCheck.remainder).toBe("");

    // sanitizeForSpeech removes markdown dividers, URLs, and leading list numbers
    expect(sanitizeForSpeech("1. Open Antigravity\n2. Type prompt --- https://example.com/docs")).toBe(
      "Open Antigravity Type prompt example.com"
    );

    // /api/tts endpoint responds cleanly
    const ttsResp = await SELF.fetch("http://example.com/api/tts", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({ text: "Systems nominal." }),
    });
    expect(ttsResp.status).toBe(200);
    const ttsJson = (await ttsResp.json()) as { audio_b64: string; audio_mime: string };
    expect(typeof ttsJson.audio_b64).toBe("string");

    // Confirmation gate blocks shutdown until approved
    const shutResp = await SELF.fetch("http://example.com/api/chat", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({ message: "shutdown", device_id: "laptop-win32", session_id: "s-conf" }),
    });
    const shutData = (await shutResp.json()) as { pending_confirmation?: { id: string } };
    expect(shutData.pending_confirmation?.id).toBeTruthy();

    // Schedule reminder in 10ms past due & run DO alarm -> broadcasts reminder_due over WebSocket
    const pastIso = new Date(Date.now() - 5000).toISOString();
    const remAdd = await SELF.fetch("http://example.com/api/reminders", {
      method: "POST",
      headers: { ...AUTH, "Content-Type": "application/json" },
      body: JSON.stringify({ title: "Stretch break", due: pastIso, target_device: "laptop-win32" }),
    });
    expect(remAdd.status).toBe(200);

    const stub = env.ULTRON_HUB.getByName("primary");
    const ranAlarm = await runDurableObjectAlarm(stub);
    expect(ranAlarm).toBe(true);
    await new Promise((r) => setTimeout(r, 30));
    expect(received.some((m) => m.type === "reminder_due" && String(m.message).includes("Stretch break"))).toBe(true);

    // Hibernated WebSocket survives DO eviction
    await evictDurableObject(stub);
    const devResp = await SELF.fetch("http://example.com/api/devices", { headers: AUTH });
    const devData = (await devResp.json()) as { devices: Array<{ device_id: string }> };
    expect(devData.devices.some((d) => d.device_id === "laptop-win32")).toBe(true);

    // UI socket originating chat_stream receives turn_done once and never receives duplicate hud_reply
    const uiResp = await SELF.fetch("http://example.com/ws?token=test-edge-secret", {
      headers: { Upgrade: "websocket" },
    });
    const uiWs = uiResp.webSocket!;
    uiWs.accept();
    const uiMsgs: Array<Record<string, unknown>> = [];
    uiWs.addEventListener("message", (ev) => uiMsgs.push(JSON.parse(String(ev.data)) as Record<string, unknown>));
    uiWs.send(JSON.stringify({ type: "register", device_id: "phone-ui", name: "Phone", platform: "mobile-web", location: "browser", kind: "ui" }));
    await new Promise((r) => setTimeout(r, 20));
    uiWs.send(JSON.stringify({ type: "chat_stream", turn_id: "t-dedup", message: "Hello Ultron", session_id: "s-ui" }));
    await new Promise((r) => setTimeout(r, 50));
    expect(uiMsgs.some((m) => m.type === "turn_done" && m.turn_id === "t-dedup")).toBe(true);
    expect(uiMsgs.some((m) => m.type === "hud_reply")).toBe(false);

    uiWs.close();
    clientWs.close();
  });
});
