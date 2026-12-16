/** Cloudflare Worker HTTP/WebSocket entry router for ULTRON Edge Hub (Zero-Card Option B). */

import { UltronHubDO } from "./hub_do";
import { logJson, verifySecretToken } from "./types";

export { UltronHubDO };

function extractToken(request: Request, url: URL): string {
  const auth = request.headers.get("Authorization") || "";
  if (auth.toLowerCase().startsWith("bearer ")) return auth.slice(7).trim();
  return (url.searchParams.get("token") || "").trim();
}

function getHubStub(env: Env): DurableObjectStub<UltronHubDO> {
  return env.ULTRON_HUB.getByName(env.HUB_ROOM || "primary");
}

function unauthorized(): Response {
  return Response.json({ detail: "Unauthorized" }, { status: 401 });
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    const path = url.pathname;
    const method = request.method.toUpperCase();

    if (path === "/health") {
      return Response.json({ status: "ok", version: "3.0.0-edge", runtime: "cloudflare-workers" });
    }

    // Telegram & WhatsApp public webhooks (verified with provider secrets, not bearer auth)
    if (path === "/webhooks/telegram" && method === "POST") {
      const secret = (env.TELEGRAM_WEBHOOK_SECRET || "").trim();
      if (secret) {
        const hdr = request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "";
        if (!(await verifySecretToken(hdr, secret))) return unauthorized();
      }
      const update = await request.json<Record<string, unknown>>();
      const stub = getHubStub(env);
      ctx.waitUntil(
        stub.rpcTelegramWebhook(update).catch((err) => {
          logJson("error", "Telegram webhook failed", {
            error: err instanceof Error ? err.message : String(err),
          });
        })
      );
      return Response.json({ ok: true });
    }

    if (path === "/webhooks/whatsapp") {
      if (method === "GET") {
        const mode = url.searchParams.get("hub.mode") || "";
        const challenge = url.searchParams.get("hub.challenge") || "";
        const vtok = url.searchParams.get("hub.verify_token") || "";
        const expected = (env.WHATSAPP_VERIFY_TOKEN || "ultron-whatsapp-verify").trim();
        if (mode === "subscribe" && (await verifySecretToken(vtok, expected))) {
          return new Response(challenge, { status: 200 });
        }
        return Response.json({ detail: "WhatsApp verification failed" }, { status: 403 });
      }
      if (method === "POST") {
        const payload = await request.json<Record<string, unknown>>();
        return Response.json(await getHubStub(env).rpcWhatsAppWebhook(payload));
      }
    }

    // Protected WebSocket & API surface
    if (path === "/ws" || path.startsWith("/api/")) {
      const expectedToken = (env.ULTRON_AUTH_TOKEN || env.JARVIS_AUTH_TOKEN || "").trim();
      if (!expectedToken || !(await verifySecretToken(extractToken(request, url), expectedToken))) {
        return unauthorized();
      }

      const stub = getHubStub(env);

      if (path === "/ws") {
        return stub.fetch(request);
      }
      if (path === "/api/status" && method === "GET") {
        return Response.json(await stub.rpcStatus());
      }
      if (path === "/api/devices" && method === "GET") {
        return Response.json(await stub.rpcListDevices());
      }
      if (path === "/api/devices/rpc" && method === "POST") {
        try {
          const body = await request.json<{
            target_device?: string;
            action: string;
            params?: Record<string, unknown>;
            confirm?: boolean;
          }>();
          return Response.json(
            await stub.rpcDeviceAction(body.target_device || "", body.action, body.params || {}, Boolean(body.confirm))
          );
        } catch (err) {
          return Response.json(
            { detail: err instanceof Error ? err.message : String(err) },
            { status: 400 }
          );
        }
      }
      if (path === "/api/chat" && method === "POST") {
        const body = await request.json<{
          message: string;
          device_id?: string;
          session_id?: string;
          channel?: string;
          want_audio?: boolean;
        }>();
        return Response.json(await stub.rpcChat(body));
      }
      if (path === "/api/tts" && method === "POST") {
        const body = await request.json<{ text: string }>();
        return Response.json(await stub.rpcTts(String(body.text || "")));
      }
      if (path === "/api/hermes/inbound" && method === "POST") {
        const body = await request.json<{
          message: string;
          sender?: string;
          session_id?: string;
          channel?: string;
        }>();
        return Response.json(
          await stub.rpcChat({
            message: body.message,
            device_id: body.sender || "hermes",
            session_id: body.session_id || "hermes-default",
            channel: body.channel || "hermes-gateway",
          })
        );
      }
      if (path === "/api/confirm" && method === "POST") {
        const body = await request.json<{
          confirm_id: string;
          approved: boolean;
          device_id?: string;
          session_id?: string;
        }>();
        return Response.json(await stub.rpcConfirm(body));
      }
      if (path === "/api/voice" && method === "POST") {
        const form = await request.formData();
        const file = form.get("audio");
        if (!file || typeof file === "string") {
          return Response.json({ detail: "Missing audio file" }, { status: 400 });
        }
        const bytes = new Uint8Array(await file.arrayBuffer());
        return Response.json(
          await stub.rpcVoiceUpload(bytes, {
            deviceId: String(form.get("device_id") || "web-ui"),
            sessionId: String(form.get("session_id") || "default"),
            filename: file.name || "recording.wav",
            wantAudio: String(form.get("want_audio") || "false") === "true",
          })
        );
      }
      if (path === "/api/calendar") {
        if (method === "GET") return Response.json(await stub.rpcGetCalendar());
        if (method === "POST") {
          const body = await request.json<{ title: string; date: string; time?: string; description?: string }>();
          return Response.json(await stub.rpcAddCalendar(body));
        }
      }
      const calDel = /^\/api\/calendar\/(\d+)$/.exec(path);
      if (calDel && method === "DELETE") {
        const res = await stub.rpcDeleteCalendar(Number(calDel[1]));
        if (!res.removed) return Response.json({ detail: "Event not found" }, { status: 404 });
        return Response.json(res);
      }
      if (path === "/api/reminders") {
        if (method === "GET") return Response.json(await stub.rpcGetReminders());
        if (method === "POST") {
          const body = await request.json<{
            title: string;
            due: string;
            description?: string;
            target_device?: string;
          }>();
          return Response.json(await stub.rpcAddReminder(body));
        }
      }
      const remComplete = /^\/api\/reminders\/(\d+)\/complete$/.exec(path);
      if (remComplete && method === "POST") {
        const res = await stub.rpcCompleteReminder(Number(remComplete[1]));
        if (!res.completed) return Response.json({ detail: "Reminder not found" }, { status: 404 });
        return Response.json(res);
      }
      if (path === "/api/memory" && method === "GET") {
        return Response.json(await stub.rpcGetMemory(url.searchParams.get("q") || ""));
      }
      if (path === "/api/cognition" && method === "GET") {
        return Response.json(await stub.rpcGetCognition(url.searchParams.get("q") || ""));
      }
      if (path === "/api/cognition/consolidate" && method === "POST") {
        return Response.json(await stub.rpcConsolidate());
      }
      return Response.json({ detail: "Not found" }, { status: 404 });
    }

    // Serve ULTRON HUD / PWA frontend static files (`index.html`, `/static/*`, `/manifest.webmanifest`, `/sw.js`)
    if (env.ASSETS) {
      if (path.startsWith("/static/")) {
        const rewritten = new URL(request.url);
        rewritten.pathname = path.replace(/^\/static/, "");
        return env.ASSETS.fetch(new Request(rewritten.toString(), request));
      }
      return env.ASSETS.fetch(request);
    }

    return new Response("ULTRON Edge Hub", { status: 200 });
  },
} satisfies ExportedHandler<Env>;
