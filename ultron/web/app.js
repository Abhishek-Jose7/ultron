(() => {
  const qs = new URLSearchParams(location.search);
  const isWidget = qs.get("widget") === "1";
  const startMode = qs.get("mode") || "hud";

  if (qs.get("token")) {
    localStorage.setItem("ultron_token", qs.get("token"));
    if (!isWidget) {
      history.replaceState({}, "", location.pathname);
    }
  }

  if (isWidget) {
    document.documentElement.classList.add("widget-mode");
    document.body.classList.add("widget-mode");
    if (startMode === "orb") {
      document.body.classList.add("orb-mode");
    }
  }

  let token = qs.get("token") || localStorage.getItem("ultron_token") || localStorage.getItem("jarvis_token") || "";
  let voiceReply = true;
  let offlineMode = false;
  let ws = null;
  let reconnectTimer = null;
  let recordingState = null;
  let callState = null;
  let currentRms = 0;

  const audioQueue = [];
  const browserSpeechQueue = [];
  const canceledTurnIds = new Set();
  const ttsAudio = new Audio();
  ttsAudio.preload = "auto";
  const SILENT_UNLOCK_WAV = "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";

  let currentAudio = null;
  let audioUnlocked = false;
  let streamMsgEls = {};
  let activeTurnId = "";
  let expectedTurnId = "";
  let clientTurnSeq = 0;
  let playbackEpoch = 0;
  let browserSpeaking = false;
  let lastSpeechEndMs = 0;
  let selectedVoice = null;

  function unlockMobileAudio() {
    if (audioUnlocked || isWidget) return;
    audioUnlocked = true;
    try {
      if (!currentAudio) {
        ttsAudio.muted = true;
        ttsAudio.src = SILENT_UNLOCK_WAV;
        const p = ttsAudio.play();
        if (p && p.then) {
          p.then(() => {
            if (!currentAudio) {
              ttsAudio.pause();
              ttsAudio.muted = false;
            }
          }).catch(() => {
            ttsAudio.muted = false;
          });
        } else {
          ttsAudio.muted = false;
        }
      }
    } catch (_) {
      ttsAudio.muted = false;
    }
  }

  function nextClientTurnId(prefix) {
    return `${prefix}-${++clientTurnSeq}-${Date.now()}`;
  }

  function rememberCanceledTurn(tid) {
    if (!tid) return;
    canceledTurnIds.add(tid);
    if (canceledTurnIds.size > 60) {
      const oldest = canceledTurnIds.values().next().value;
      canceledTurnIds.delete(oldest);
    }
  }

  function beginClientTurn(newTurnId) {
    rememberCanceledTurn(activeTurnId);
    rememberCanceledTurn(expectedTurnId);
    expectedTurnId = newTurnId;
    interruptAudioPlayback(true, false);
    activeTurnId = newTurnId;
  }

  function isTurnIgnored(tid) {
    if (!tid) return false;
    if (canceledTurnIds.has(tid)) return true;
    if (expectedTurnId && tid !== expectedTurnId) return true;
    return false;
  }

  function sanitizeForSpeech(text) {
    let out = String(text || "");
    out = out.replace(/\[([^\]]+)\]\(https?:\/\/[^\)]+\)/g, "$1");
    out = out.replace(/https?:\/\/\S+/g, (u) => {
      try {
        return new URL(u).hostname.replace(/^www\./, "") || "the link";
      } catch (_) {
        return "the link";
      }
    });
    out = out.replace(/(?:^|\n|(?<=[.!?]\s))\s*\d{1,2}[.)]\s+(?=[A-Za-z])/g, " ");
    out = out.replace(/[-=~_*`#>|•]{2,}/g, " ");
    out = out.replace(/(^|\s)[-*•#>]+(\s|$)/g, " ");
    out = out.replace(/[*_`#>~|]/g, " ");
    return out.replace(/\s+/g, " ").trim();
  }

  function pickUltronVoice() {
    if (!("speechSynthesis" in window)) return null;
    const voices = window.speechSynthesis.getVoices() || [];
    const en = voices.filter((v) => /^en/i.test(v.lang || ""));
    if (!en.length) return voices[0] || null;
    const femaleRe = /\b(female|samantha|victoria|karen|zira|hazel|serena|aria|jenny|emma|moira|tessa|veena|allison|ava|susan|kate)\b|-iob-|-tpf-|-sfg-|-sfc-/i;
    const malePref = [
      /andrew/i,
      /christopher/i,
      /brian/i,
      /guy/i,
      /steffan/i,
      /daniel/i,
      /google uk english male/i,
      /-iom-|-iol-|-tpd-|-gbd-|-rjs-/i,
      /\bryan\b/i,
      /\barthur\b/i,
      /\baaron\b/i,
      /\bmark\b/i,
      /\bdavid\b/i,
      /\bgeorge\b/i,
      /\bjames\b/i,
      /\bthomas\b/i,
      /\bmale\b/i,
    ];
    for (const pat of malePref) {
      const hit = en.find((v) => pat.test(`${v.name || ""} ${v.voiceURI || ""}`) && !femaleRe.test(`${v.name || ""} ${v.voiceURI || ""}`));
      if (hit) {
        selectedVoice = hit;
        return hit;
      }
    }
    const nonFemale = en.find((v) => !femaleRe.test(`${v.name || ""} ${v.voiceURI || ""}`));
    selectedVoice = nonFemale || en[0];
    return selectedVoice;
  }

  if ("speechSynthesis" in window) {
    pickUltronVoice();
    window.speechSynthesis.onvoiceschanged = pickUltronVoice;
  }

  function isPlayingVoice() {
    return Boolean(
      currentAudio ||
      audioQueue.length ||
      browserSpeaking ||
      browserSpeechQueue.length ||
      ("speechSynthesis" in window && window.speechSynthesis.speaking)
    );
  }

  function pumpBrowserSpeechQueue(epochSnapshot) {
    if (browserSpeaking || !browserSpeechQueue.length || !voiceReply || isWidget) {
      if (!isPlayingVoice()) setHudState(callState ? "listening" : "idle");
      return;
    }
    const nextItem = browserSpeechQueue.shift();
    if (!nextItem || epochSnapshot !== playbackEpoch || isTurnIgnored(nextItem.turnId)) {
      pumpBrowserSpeechQueue(epochSnapshot);
      return;
    }
    try {
      const utt = new SpeechSynthesisUtterance(nextItem.text);
      const voice = selectedVoice || pickUltronVoice();
      if (voice) {
        utt.voice = voice;
        utt.lang = voice.lang || "en-US";
      }
      utt.rate = 0.98;
      utt.pitch = 0.85;
      utt.onstart = () => {
        if (epochSnapshot !== playbackEpoch || isTurnIgnored(nextItem.turnId)) {
          try {
            window.speechSynthesis.pause();
            window.speechSynthesis.cancel();
          } catch (_) {}
          return;
        }
        browserSpeaking = true;
        setHudState("speaking");
      };
      utt.onend = () => {
        browserSpeaking = false;
        lastSpeechEndMs = Date.now();
        if (epochSnapshot !== playbackEpoch) return;
        pumpBrowserSpeechQueue(epochSnapshot);
      };
      utt.onerror = () => {
        browserSpeaking = false;
        lastSpeechEndMs = Date.now();
        if (epochSnapshot !== playbackEpoch) return;
        pumpBrowserSpeechQueue(epochSnapshot);
      };
      browserSpeaking = true;
      setHudState("speaking");
      window.speechSynthesis.speak(utt);
    } catch (_) {
      browserSpeaking = false;
    }
  }

  function speakBrowserClause(text, turnId) {
    if (!voiceReply || isWidget || !("speechSynthesis" in window)) return;
    if (isTurnIgnored(turnId)) return;
    const clean = sanitizeForSpeech(text);
    if (!clean) return;
    browserSpeechQueue.push({ text: clean, turnId });
    if (!browserSpeaking && !currentAudio) {
      pumpBrowserSpeechQueue(playbackEpoch);
    }
  }

  const $ = (id) => document.getElementById(id);
  const feed = $("chat-feed");

  function setHudState(st) {
    document.body.classList.remove("state-idle", "state-listening", "state-hearing", "state-thinking", "state-speaking");
    document.body.classList.add(`state-${st}`);
    const labelMap = {
      idle: "STANDBY",
      listening: "LISTENING",
      hearing: "RECEIVING",
      thinking: "PROCESSING",
      speaking: "TRANSMITTING",
    };
    const orbMap = {
      idle: "ULTRON",
      listening: "LISTEN",
      hearing: "HEAR",
      thinking: "THINK",
      speaking: "SPEAK",
    };
    $("state-pill").textContent = labelMap[st] || st.toUpperCase();
    $("orb-state-label").textContent = orbMap[st] || "ULTRON";
  }

  function headers(extra = {}) {
    return { Authorization: `Bearer ${token}`, ...extra };
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, { ...opts, headers: headers(opts.headers || {}) });
    if (res.status === 401) {
      $("token-dialog").showModal();
      throw new Error("Unauthorized");
    }
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || res.statusText);
    }
    return res.json();
  }

  function formatRichText(text) {
    const escaped = String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
    return escaped
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  function appendMsg(role, text, meta = "", confirmation = null) {
    const box = document.createElement("div");
    box.className = `msg msg-${role}`;
    if (meta) {
      const m = document.createElement("div");
      m.className = "msg-meta";
      m.textContent = meta;
      box.appendChild(m);
    }
    const body = document.createElement("div");
    body.className = "msg-body";
    body.innerHTML = formatRichText(text);
    box.appendChild(body);

    if (confirmation && confirmation.id) {
      const cbox = document.createElement("div");
      cbox.className = "confirm-box";
      const yes = document.createElement("button");
      yes.className = "hud-btn hud-btn-danger";
      yes.textContent = "CONFIRM";
      const no = document.createElement("button");
      no.className = "hud-btn";
      no.textContent = "ABORT";
      yes.onclick = () => resolveConfirmation(confirmation.id, true, cbox);
      no.onclick = () => resolveConfirmation(confirmation.id, false, cbox);
      cbox.append(yes, no);
      box.appendChild(cbox);
    }

    feed.appendChild(box);
    feed.scrollTop = feed.scrollHeight;
    return { box, body, metaEl: box.querySelector(".msg-meta") };
  }

  async function resolveConfirmation(confirmId, approved, container) {
    container.remove();
    const res = await api("/api/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm_id: confirmId, approved, device_id: "web-pwa", session_id: "web" }),
    });
    appendMsg("assistant", res.text, res.engine);
  }

  function inferAudioMime(b64, explicitMime = "") {
    if (explicitMime) return explicitMime;
    return String(b64 || "").startsWith("UklGR") ? "audio/wav" : "audio/mp3";
  }

  function enqueueBase64Wav(b64, mime = "", turnId = "", fallbackText = "") {
    if (!b64 || !voiceReply) return;
    if (isTurnIgnored(turnId)) return;
    audioQueue.push({ b64, mime: inferAudioMime(b64, mime), turnId, fallbackText });
    if (!currentAudio) pumpAudioQueue();
  }

  function pumpAudioQueue() {
    if (currentAudio || !audioQueue.length) {
      if (!currentAudio && !audioQueue.length && !browserSpeaking && !browserSpeechQueue.length) {
        setHudState(callState ? "listening" : recordingState ? "hearing" : "idle");
      }
      return;
    }
    const item = audioQueue.shift();
    if (!item || isTurnIgnored(item.turnId)) {
      pumpAudioQueue();
      return;
    }
    const myEpoch = playbackEpoch;
    setHudState("speaking");
    ttsAudio.muted = false;
    ttsAudio.src = `data:${item.mime};base64,${item.b64}`;
    currentAudio = ttsAudio;
    ttsAudio.onended = () => {
      if (myEpoch !== playbackEpoch) return;
      currentAudio = null;
      lastSpeechEndMs = Date.now();
      pumpAudioQueue();
    };
    ttsAudio.onerror = () => {
      if (myEpoch !== playbackEpoch) return;
      currentAudio = null;
      lastSpeechEndMs = Date.now();
      if (item.fallbackText) speakBrowserClause(item.fallbackText, item.turnId);
      pumpAudioQueue();
    };
    ttsAudio.play().catch(() => {
      if (myEpoch !== playbackEpoch) return;
      currentAudio = null;
      if (item.fallbackText) speakBrowserClause(item.fallbackText, item.turnId);
      pumpAudioQueue();
    });
  }

  function interruptAudioPlayback(sendSignal = true, clearExpected = true) {
    playbackEpoch++;
    audioQueue.length = 0;
    browserSpeechQueue.length = 0;
    if (activeTurnId) rememberCanceledTurn(activeTurnId);
    ttsAudio.onended = null;
    ttsAudio.onerror = null;
    try {
      ttsAudio.pause();
      ttsAudio.removeAttribute("src");
      ttsAudio.load();
    } catch (_) {}
    if (currentAudio) lastSpeechEndMs = Date.now();
    currentAudio = null;
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.pause();
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
    if (browserSpeaking) lastSpeechEndMs = Date.now();
    browserSpeaking = false;
    activeTurnId = "";
    if (clearExpected) expectedTurnId = "";
    if (sendSignal && ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "interrupt" }));
    }
    setHudState(callState ? "listening" : "idle");
  }

  async function refreshStatus() {
    try {
      const data = await api("/api/status");
      offlineMode = !!data.offline_mode;
      $("offline-toggle").textContent = offlineMode ? "OFFLINE" : "ONLINE";
      $("mode-badge").textContent = offlineMode
        ? `OFFLINE:${data.ollama_model}`
        : data.has_groq
          ? `GROQ:${data.groq_model}`
          : `LOCAL:${data.ollama_model}`;
      const nodes = (data.devices || []).filter((d) => d.kind === "node");
      if (nodes[0] && nodes[0].stats && nodes[0].stats.cpu_percent !== undefined) {
        $("sys-telem").textContent = `// CPU ${nodes[0].stats.cpu_percent}% · MEM ${nodes[0].stats.memory_percent}%`;
      }
      renderDevices(data.devices || []);
    } catch (_) {}
  }

  function renderDevices(devices) {
    const nodes = devices.filter((d) => d.kind === "node");
    $("dev-count").textContent = String(nodes.length);
    const grid = $("devices-grid");
    grid.innerHTML = "";
    if (!devices.length) {
      grid.innerHTML = '<div class="card"><p class="muted">No telemetry nodes online.</p></div>';
      return;
    }
    for (const d of devices) {
      const card = document.createElement("div");
      card.className = "card";
      const stats = d.stats && d.stats.cpu_percent !== undefined
        ? `CPU ${d.stats.cpu_percent}% | RAM ${d.stats.memory_percent}%`
        : d.kind;
      card.innerHTML = `
        <div class="section-head">
          <strong>${d.name}</strong>
          <span class="badge">${d.location}</span>
        </div>
        <div class="muted">${d.device_id} · ${d.platform}</div>
        <div class="muted">${stats}</div>
      `;
      if (d.kind === "node") {
        const actions = document.createElement("div");
        actions.className = "dev-actions";
        for (const [label, act] of [["MUTE", "mute"], ["UNMUTE", "unmute"], ["LOCK", "lock_system"], ["SCAN", "get_system_info"]]) {
          const btn = document.createElement("button");
          btn.className = "hud-btn";
          btn.textContent = label;
          btn.onclick = async () => {
            const r = await api("/api/devices/rpc", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ target_device: d.device_id, action: act }),
            });
            appendMsg("assistant", JSON.stringify(r.result), `RPC // ${d.device_id}`);
          };
          actions.appendChild(btn);
        }
        card.appendChild(actions);
      }
      grid.appendChild(card);
    }
  }

  async function refreshAgenda() {
    try {
      const [cal, rem] = await Promise.all([api("/api/calendar"), api("/api/reminders")]);
      const evList = $("events-list");
      evList.innerHTML = "";
      for (const ev of cal.events || []) {
        const li = document.createElement("li");
        li.innerHTML = `<span>${ev.event_date} ${ev.event_time || ""} — <strong>${ev.title}</strong></span>`;
        const del = document.createElement("button");
        del.className = "hud-btn";
        del.textContent = "DEL";
        del.onclick = async () => { await api(`/api/calendar/${ev.id}`, { method: "DELETE" }); refreshAgenda(); };
        li.appendChild(del);
        evList.appendChild(li);
      }
      const remList = $("reminders-list");
      remList.innerHTML = "";
      for (const r of rem.reminders || []) {
        const li = document.createElement("li");
        li.innerHTML = `<span>${r.title} <span class="muted">(${r.due_date.replace("T", " ").slice(0, 16)})</span></span>`;
        const done = document.createElement("button");
        done.className = "hud-btn";
        done.textContent = "DONE";
        done.onclick = async () => { await api(`/api/reminders/${r.id}/complete`, { method: "POST" }); refreshAgenda(); };
        li.appendChild(done);
        remList.appendChild(li);
      }
    } catch (_) {}
  }

  async function refreshMemory(q = "") {
    try {
      const [memData, cogData] = await Promise.all([
        api(`/api/memory?q=${encodeURIComponent(q)}`),
        api(`/api/cognition?q=${encodeURIComponent(q)}`),
      ]);
      const beliefsList = $("beliefs-list");
      beliefsList.innerHTML = "";
      for (const b of cogData.beliefs || []) {
        const li = document.createElement("li");
        li.innerHTML = `<span><strong>${b.subject}.${b.key}</strong> = ${b.value}</span><span class="badge">${Math.round((b.confidence || 0.9) * 100)}%</span>`;
        beliefsList.appendChild(li);
      }
      const episodesList = $("episodes-list");
      episodesList.innerHTML = "";
      for (const ep of cogData.episodes || []) {
        const li = document.createElement("li");
        const meta = ep.score !== undefined ? `${ep.score}` : `imp:${ep.importance}`;
        li.innerHTML = `<span>${ep.summary}</span><span class="badge">${meta}</span>`;
        episodesList.appendChild(li);
      }
      const graphList = $("graph-list");
      graphList.innerHTML = "";
      for (const e of cogData.graph || []) {
        const li = document.createElement("li");
        li.innerHTML = `<span>${e.src_entity} <strong>[${e.relation}]→</strong> ${e.dst_entity}</span>`;
        graphList.appendChild(li);
      }
      const notesList = $("notes-list");
      notesList.innerHTML = "";
      for (const n of memData.notes || []) {
        const li = document.createElement("li");
        li.innerHTML = `<span><strong>${n.title}</strong>: ${n.content}</span>`;
        notesList.appendChild(li);
      }
      const skillsList = $("skills-list");
      skillsList.innerHTML = "";
      for (const s of memData.skills || []) {
        const li = document.createElement("li");
        li.innerHTML = `<span><strong>${s.name}</strong> — ${s.description}</span>`;
        skillsList.appendChild(li);
      }
    } catch (_) {}
  }

  function connectWS() {
    if (!token) {
      $("token-dialog").showModal();
      return;
    }
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (ws) {
      ws.onclose = null;
      ws.onerror = null;
      ws.close();
      ws = null;
    }

    const proto = location.protocol === "https:" ? "wss" : "ws";
    const clientId = `${isWidget ? "widget" : "web"}-${Math.random().toString(36).slice(2, 7)}`;
    const sock = new WebSocket(`${proto}://${location.host}/ws?token=${encodeURIComponent(token)}`);
    ws = sock;

    sock.onopen = () => {
      $("ws-dot").classList.add("online");
      sock.send(JSON.stringify({
        type: "register",
        device_id: clientId,
        name: isWidget ? "Desktop Stark HUD" : "Web PWA",
        platform: navigator.userAgent.includes("Mobile") ? "mobile-web" : "desktop-web",
        location: isWidget ? "hud" : "browser",
        capabilities: ["audio_out", "chat", "streaming_voice"],
        kind: "ui",
      }));
      refreshStatus();
      refreshAgenda();
      refreshMemory();
    };
    sock.onclose = () => {
      if (ws !== sock) return;
      $("ws-dot").classList.remove("online");
      reconnectTimer = setTimeout(connectWS, 4000);
    };
    sock.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "reminder_due") {
        appendMsg("assistant", msg.message, "ALERT // REMINDER");
      } else if (msg.type === "hud_state") {
        if (msg.state) setHudState(msg.state);
      } else if (msg.type === "hud_rms") {
        currentRms = Math.min(1, (msg.rms || 0) / 1800);
      } else if (msg.type === "hud_warning") {
        appendMsg("assistant", msg.message, "AUDIO // DIAGNOSTIC");
      } else if (msg.type === "hud_transcript") {
        if (msg.text) appendMsg("user", msg.text, `${msg.device_id} // ${msg.stt_engine}`);
      } else if (msg.type === "hud_reply") {
        if (msg.text) appendMsg("assistant", msg.text, msg.engine || "ULTRON");
      } else if (msg.type === "transcript") {
        if (msg.text) {
          appendMsg("user", msg.text, `VOICE // ${msg.stt_engine || "stt"}`);
          setHudState("thinking");
        } else {
          appendMsg("assistant", "No speech recognized. Check your microphone input or speak closer.", "AUDIO // EMPTY");
          setHudState(callState ? "listening" : "idle");
        }
      } else if (msg.type === "interrupted") {
        interruptAudioPlayback(false);
      } else if (msg.type === "tts_chunk") {
        const tid = msg.turn_id || "stream";
        if (isTurnIgnored(tid)) return;
        if (activeTurnId && activeTurnId !== tid) {
          interruptAudioPlayback(false, false);
        }
        activeTurnId = tid;
        if (!streamMsgEls[tid]) {
          streamMsgEls[tid] = appendMsg("assistant", msg.text || "", msg.engine || "STREAM");
          streamMsgEls[tid].rawText = msg.text || "";
        } else {
          const cur = streamMsgEls[tid].rawText ? `${streamMsgEls[tid].rawText} ${msg.text || ""}`.trim() : (msg.text || "");
          streamMsgEls[tid].rawText = cur;
          streamMsgEls[tid].body.innerHTML = formatRichText(cur);
          feed.scrollTop = feed.scrollHeight;
        }
        if (msg.audio_b64) {
          enqueueBase64Wav(msg.audio_b64, msg.audio_mime || "", tid, msg.text || "");
        } else {
          speakBrowserClause(msg.text, tid);
        }
      } else if (msg.type === "turn_done") {
        const tid = msg.turn_id || "stream";
        if (isTurnIgnored(tid)) return;
        if (expectedTurnId === tid) expectedTurnId = "";
        if (streamMsgEls[tid]) {
          if (msg.text) streamMsgEls[tid].body.innerHTML = formatRichText(msg.text);
          delete streamMsgEls[tid];
        } else if (msg.text) {
          if (activeTurnId && activeTurnId !== tid) {
            interruptAudioPlayback(false, false);
          }
          activeTurnId = tid;
          appendMsg("assistant", msg.text, msg.engine, msg.pending_confirmation);
          if (msg.audio_b64) {
            enqueueBase64Wav(msg.audio_b64, msg.audio_mime || "", tid, msg.text || "");
          } else {
            speakBrowserClause(msg.text, tid);
          }
        }
        if (!isPlayingVoice()) {
          setHudState(callState ? "listening" : "idle");
        }
        refreshStatus();
      }
    };
  }

  // Live Audio VU Waveform Canvas
  function drawVU() {
    const canvas = $("vu-canvas");
    if (canvas) {
      const ctx2d = canvas.getContext("2d");
      const w = canvas.width;
      const h = canvas.height;
      ctx2d.clearRect(0, 0, w, h);
      const bars = 42;
      const step = w / bars;
      const t = Date.now() / 180;
      const level = currentAudio ? 0.55 : Math.max(0.05, currentRms);
      for (let i = 0; i < bars; i++) {
        const wave = 0.5 + 0.5 * Math.sin(t + i * 0.45);
        const bh = Math.max(2, level * wave * (h - 4));
        ctx2d.fillStyle = document.body.classList.contains("state-thinking")
          ? "#ffaa00"
          : document.body.classList.contains("state-hearing")
            ? "#00f5a0"
            : "#ff2e4c";
        ctx2d.fillRect(i * step + 1, (h - bh) / 2, step - 3, bh);
      }
    }
    requestAnimationFrame(drawVU);
  }

  // Full-Duplex Live Call Mode (Silent GainNode + Adaptive VAD + Barge-In)
  async function toggleLiveCall() {
    const btn = $("call-btn");
    const orbBtn = $("orb-call-btn");
    if (callState) {
      callState.active = false;
      callState.processor.disconnect();
      callState.muteGain.disconnect();
      callState.stream.getTracks().forEach((t) => t.stop());
      await callState.ctx.close();
      callState = null;
      currentRms = 0;
      interruptAudioPlayback();
      btn.classList.remove("active");
      btn.textContent = "CALL";
      orbBtn.textContent = "CALL";
      setHudState("idle");
      appendMsg("assistant", "Voice link closed.", "CALL");
      return;
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const src = ctx.createMediaStreamSource(stream);
    const processor = ctx.createScriptProcessor(2048, 1, 1);
    const muteGain = ctx.createGain();
    muteGain.gain.value = 0;

    let speaking = false;
    let silenceFrames = 0;
    let voicedFrames = 0;
    let bargeFrames = 0;
    let noiseFloor = 0.004;
    let chunks = [];
    const preRoll = [];
    const bargePreRoll = [];
    const preRollMax = Math.max(3, Math.ceil((0.28 * ctx.sampleRate) / 2048));
    const silenceMax = Math.ceil((1.15 * ctx.sampleRate) / 2048);
    const minVoicedFrames = Math.max(4, Math.ceil((0.32 * ctx.sampleRate) / 2048));

    const state = { active: true, stream, ctx, processor, muteGain };
    callState = state;

    processor.onaudioprocess = (e) => {
      if (!state.active) return;
      const frame = new Float32Array(e.inputBuffer.getChannelData(0));
      let sum = 0;
      for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
      const rms = Math.sqrt(sum / frame.length);
      currentRms = Math.min(1, rms * 14);

      // Guard against capturing Ultron's own speaker playback on mobile
      const speakingOut = isPlayingVoice() || Date.now() - lastSpeechEndMs < 420;
      if (!speaking) {
        if (speakingOut) {
          bargePreRoll.push(frame);
          if (bargePreRoll.length > 3) bargePreRoll.shift();
        } else {
          preRoll.push(frame);
          if (preRoll.length > preRollMax) preRoll.shift();
          noiseFloor = 0.94 * noiseFloor + 0.06 * Math.min(rms, 0.02);
        }
      }

      const thresh = speakingOut
        ? Math.max(0.026, noiseFloor * 3.8)
        : Math.max(0.011, noiseFloor * 2.8);

      if (rms > thresh) {
        let seedChunks = preRoll;
        if (speakingOut) {
          bargeFrames++;
          if (bargeFrames < 2) return;
          interruptAudioPlayback();
          seedChunks = bargePreRoll;
        }
        bargeFrames = 0;
        if (!speaking) {
          speaking = true;
          voicedFrames = seedChunks.length;
          chunks = [...seedChunks];
          setHudState("hearing");
        }
        voicedFrames++;
        silenceFrames = 0;
        chunks.push(frame);
      } else if (speaking) {
        bargeFrames = 0;
        chunks.push(frame);
        silenceFrames++;
        if (silenceFrames >= silenceMax) {
          speaking = false;
          silenceFrames = 0;
          if (voicedFrames >= minVoicedFrames) {
            const wavBlob = encodeMono16kWav(chunks, ctx.sampleRate);
            chunks = [];
            setHudState("thinking");
            sendStreamBlob(wavBlob);
          } else {
            chunks = [];
            setHudState("listening");
          }
        }
      } else {
        bargeFrames = 0;
      }
    };

    src.connect(processor);
    processor.connect(muteGain);
    muteGain.connect(ctx.destination);
    btn.classList.add("active");
    btn.textContent = "END";
    orbBtn.textContent = "END";
    setHudState("listening");
    appendMsg("assistant", "Duplex voice channel open. Speak naturally.", "CALL");
  }

  async function sendStreamBlob(blob) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const turnId = nextClientTurnId("call");
    beginClientTurn(turnId);
    const buf = await blob.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let binary = "";
    for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
    ws.send(JSON.stringify({
      type: "voice_stream",
      turn_id: turnId,
      audio_b64: btoa(binary),
      filename: "call.wav",
      is_raw_pcm: false,
      session_id: "web-call",
      want_audio: voiceReply,
    }));
  }

  async function toggleMic() {
    const btn = $("mic-btn");
    unlockMobileAudio();
    if (recordingState) {
      const { stream, ctx, processor, muteGain, chunks, sampleRate } = recordingState;
      recordingState = null;
      currentRms = 0;
      btn.classList.remove("recording");
      btn.textContent = "MIC";
      processor.disconnect();
      muteGain.disconnect();
      stream.getTracks().forEach((t) => t.stop());
      await ctx.close();
      setHudState("thinking");
      const wavBlob = encodeMono16kWav(chunks, sampleRate);
      if (ws && ws.readyState === WebSocket.OPEN) {
        await sendStreamBlob(wavBlob);
      } else {
        const restTurnId = nextClientTurnId("mic");
        beginClientTurn(restTurnId);
        const fd = new FormData();
        fd.append("audio", wavBlob, "voice.wav");
        fd.append("device_id", "web-pwa");
        fd.append("session_id", "web");
        fd.append("want_audio", String(voiceReply));
        const res = await api("/api/voice", { method: "POST", body: fd });
        if (isTurnIgnored(restTurnId)) return;
        if (res.transcript) appendMsg("user", res.transcript, res.stt_engine);
        appendMsg("assistant", res.text, res.engine, res.pending_confirmation);
        if (res.audio_b64) {
          enqueueBase64Wav(res.audio_b64, res.audio_mime || "", restTurnId, res.text || "");
        } else {
          speakBrowserClause(res.text, restTurnId);
        }
      }
      return;
    }

    interruptAudioPlayback();
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const src = ctx.createMediaStreamSource(stream);
    const processor = ctx.createScriptProcessor(4096, 1, 1);
    const muteGain = ctx.createGain();
    muteGain.gain.value = 0;
    const chunks = [];
    processor.onaudioprocess = (e) => {
      const data = e.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
      currentRms = Math.min(1, Math.sqrt(sum / data.length) * 14);
      chunks.push(new Float32Array(data));
    };
    src.connect(processor);
    processor.connect(muteGain);
    muteGain.connect(ctx.destination);
    recordingState = { stream, ctx, processor, muteGain, chunks, sampleRate: ctx.sampleRate };
    btn.classList.add("recording");
    btn.textContent = "STOP";
    setHudState("hearing");
  }

  function encodeMono16kWav(chunks, inRate) {
    let total = 0;
    for (const c of chunks) total += c.length;
    const merged = new Float32Array(total);
    let off = 0;
    for (const c of chunks) { merged.set(c, off); off += c.length; }

    const targetRate = 16000;
    const ratio = inRate / targetRate;
    const outLen = Math.floor(merged.length / ratio);
    const buf = new ArrayBuffer(44 + outLen * 2);
    const view = new DataView(buf);
    const writeStr = (o, s) => { for (let i = 0; i < s.length; i++) view.setUint8(o + i, s.charCodeAt(i)); };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + outLen * 2, true);
    writeStr(8, "WAVEfmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, outLen * 2, true);
    for (let i = 0; i < outLen; i++) {
      const s = Math.max(-1, Math.min(1, merged[Math.floor(i * ratio)]));
      view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([view], { type: "audio/wav" });
  }

  function setWidgetMode(mode) {
    if (mode === "orb") {
      document.body.classList.add("orb-mode");
    } else {
      document.body.classList.remove("orb-mode");
    }
    if (window.pywebview && window.pywebview.api) {
      window.pywebview.api.set_mode(mode);
    }
  }

  document.querySelectorAll(".tab").forEach((t) => {
    t.onclick = () => {
      document.querySelectorAll(".tab, .panel").forEach((el) => el.classList.remove("active"));
      t.classList.add("active");
      $(`panel-${t.dataset.tab}`).classList.add("active");
    };
  });

  $("chat-form").onsubmit = async (e) => {
    e.preventDefault();
    unlockMobileAudio();
    const input = $("chat-input");
    const msg = input.value.trim();
    if (!msg) return;
    input.value = "";
    const turnId = nextClientTurnId("chat");
    beginClientTurn(turnId);
    appendMsg("user", msg);
    setHudState("thinking");
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({
        type: "chat_stream",
        turn_id: turnId,
        message: msg,
        session_id: "web",
        want_audio: voiceReply,
      }));
      return;
    }
    const res = await api("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg, device_id: "web-pwa", session_id: "web", want_audio: voiceReply }),
    });
    if (isTurnIgnored(turnId)) return;
    appendMsg("assistant", res.text, res.engine, res.pending_confirmation);
    if (res.audio_b64) {
      enqueueBase64Wav(res.audio_b64, res.audio_mime || "", turnId, res.text || "");
    } else {
      speakBrowserClause(res.text, turnId);
    }
    refreshStatus();
  };

  $("call-btn").onclick = () => {
    unlockMobileAudio();
    toggleLiveCall().catch((err) => appendMsg("assistant", `Call error: ${err.message}`, "ERROR"));
  };
  $("mic-btn").onclick = () => toggleMic().catch((err) => appendMsg("assistant", `Mic error: ${err.message}`, "ERROR"));
  $("hud-reactor").onclick = () => {
    unlockMobileAudio();
    if (window.pywebview && window.pywebview.api) {
      window.pywebview.api.trigger_node_listen();
    } else {
      toggleMic().catch(() => {});
    }
  };
  $("orb-reactor").onclick = () => {
    unlockMobileAudio();
    if (window.pywebview && window.pywebview.api) {
      window.pywebview.api.trigger_node_listen();
    } else {
      toggleMic().catch(() => {});
    }
  };
  $("collapse-orb-btn").onclick = () => setWidgetMode("orb");
  $("orb-expand-btn").onclick = (e) => { e.stopPropagation(); setWidgetMode("hud"); };
  $("orb-call-btn").onclick = (e) => {
    e.stopPropagation();
    unlockMobileAudio();
    toggleLiveCall().catch(() => {});
  };
  $("close-widget-btn").onclick = () => {
    if (window.pywebview && window.pywebview.api) window.pywebview.api.close_widget();
  };

  $("offline-toggle").onclick = async () => {
    await api("/api/mode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ offline_mode: !offlineMode }),
    });
    refreshStatus();
  };
  $("audio-toggle").onclick = () => {
    voiceReply = !voiceReply;
    if (!voiceReply) interruptAudioPlayback();
    $("audio-toggle").textContent = voiceReply ? "VOX" : "MUTE";
  };
  $("token-btn").onclick = () => { $("token-input").value = token; $("token-dialog").showModal(); };
  $("token-form").onsubmit = () => {
    token = $("token-input").value.trim();
    localStorage.setItem("ultron_token", token);
    connectWS();
  };
  $("refresh-devices").onclick = refreshStatus;
  $("consolidate-btn").onclick = async () => {
    const res = await api("/api/cognition/consolidate", { method: "POST" });
    appendMsg("assistant", `Sleep consolidation: ${JSON.stringify(res.stats)}`, "COGNITION");
    refreshMemory($("mem-query").value);
  };
  $("event-form").onsubmit = async (e) => {
    e.preventDefault();
    await api("/api/calendar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: $("ev-title").value, date: $("ev-date").value, time: $("ev-time").value }),
    });
    e.target.reset();
    refreshAgenda();
  };
  $("rem-form").onsubmit = async (e) => {
    e.preventDefault();
    await api("/api/reminders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: $("rem-title").value, due: $("rem-due").value }),
    });
    e.target.reset();
    refreshAgenda();
  };
  $("mem-search-form").onsubmit = (e) => { e.preventDefault(); refreshMemory($("mem-query").value); };

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js", { updateViaCache: "none" }).catch(() => {});
  }
  drawVU();
  connectWS();
})();
