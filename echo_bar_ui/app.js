(() => {
  const form = document.getElementById("command");
  const promptInput = document.getElementById("prompt");
  const micBtn = document.getElementById("micBtn");
  const liveVoiceBtn = document.getElementById("liveVoiceBtn");
  const sendBtn = document.getElementById("sendBtn");
  const hub = document.getElementById("hub");
  const modeBadge = document.getElementById("modeBadge");
  const statusPill = document.getElementById("statusPill");
  const statusLabel = document.getElementById("statusLabel");
  const sheet = document.getElementById("sheet");
  const toolTag = document.getElementById("toolTag");
  const transcriptLine = document.getElementById("transcriptLine");
  const replyText = document.getElementById("replyText");
  const closeSheet = document.getElementById("closeSheet");
  const confirmCard = document.getElementById("confirmCard");
  const confirmPrompt = document.getElementById("confirmPrompt");
  const approveBtn = document.getElementById("approveBtn");
  const cancelBtn = document.getElementById("cancelBtn");
  const healthHint = document.getElementById("healthHint");
  const quitBtn = document.getElementById("quitBtn");

  let busy = false;
  let isRecording = false;
  let liveModeOn = false;
  let liveRafId = null;
  let audioCtx = null;
  let analyser = null;
  let speechDetected = false;
  let onsetFrames = 0;
  let silenceStart = 0;
  let mediaRecorder = null;
  let audioChunks = [];
  let currentStream = null;
  let autoApproveAll = true;

  // Higher onset threshold + sustained frames prevent fan hum/ambient noise triggers
  const LIVE_RMS_THRESHOLD = 0.055;
  const LIVE_ONSET_FRAMES = 4;
  const LIVE_SILENCE_MS = 5000;
  let defaultModeText = "Online";
  let defaultModeClass = "";

  function setModeBadge(text, cls = "") {
    if (!modeBadge) return;
    modeBadge.textContent = text;
    modeBadge.className = "mode-badge" + (cls ? ` ${cls}` : "");
  }

  function setStatus(label, state = "") {
    if (statusLabel) statusLabel.textContent = label;
    if (statusPill) {
      statusPill.title = label;
      statusPill.setAttribute("aria-label", label);
      statusPill.className = "status-dot" + (state ? ` ${state}` : "");
    }
    if (hub) {
      hub.classList.toggle("active-voice", Boolean(isRecording || liveModeOn || busy));
    }
  }

  function showSheet({
    transcript = "",
    reply = "",
    tool = "",
    label = "",
    needsConfirmation = false,
    pendingSummary = "",
    events = [],
  }) {
    sheet.hidden = false;
    if (label || tool) {
      toolTag.hidden = false;
      toolTag.textContent = label || tool;
      toolTag.title = tool ? `Tool: ${tool}` : "";
    } else {
      toolTag.hidden = true;
    }

    if (transcript) {
      transcriptLine.hidden = false;
      transcriptLine.textContent = `You: "${transcript}"`;
    } else {
      transcriptLine.hidden = true;
      transcriptLine.textContent = "";
    }

    replyText.textContent = reply || "";

    if (Array.isArray(events) && events.length > 0 && !reply) {
      replyText.textContent = events.join(" → ");
    } else if (Array.isArray(events) && events.length > 1) {
      replyText.textContent = `${events.join(" → ")}\n${reply || ""}`;
    }

    if (needsConfirmation && !autoApproveAll) {
      confirmCard.hidden = false;
      confirmPrompt.textContent =
        pendingSummary || reply || "Mapla, idha pannalama? (yes/no)";
      setStatus("Approval Needed", "approval");
      setModeBadge("Pending", "pending");
    } else {
      confirmCard.hidden = true;
      setModeBadge(
        tool === "echo-tanglish" ? "echo-tanglish" : defaultModeText,
        tool === "echo-tanglish" ? "local" : defaultModeClass
      );
    }
    sheet.scrollTop = sheet.scrollHeight;
  }

  function hideSheet() {
    sheet.hidden = true;
    confirmCard.hidden = true;
    toolTag.hidden = true;
    transcriptLine.hidden = true;
    transcriptLine.textContent = "";
    replyText.textContent = "";
    setStatus("Ready", "");
    setModeBadge(defaultModeText, defaultModeClass);
  }

  function setBusy(flag) {
    busy = flag;
    sendBtn.disabled = flag;
    micBtn.disabled = flag;
    approveBtn.disabled = flag;
    cancelBtn.disabled = flag;
  }

  let healthRetries = 0;

  async function checkHealth() {
    try {
      const res = await fetch("/api/health");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      healthRetries = 0;
      if (data.online) {
        defaultModeText = "Online";
        defaultModeClass = "";
      } else if (data.ollama) {
        defaultModeText = "echo-tanglish";
        defaultModeClass = "local";
      } else {
        defaultModeText = "Offline";
        defaultModeClass = "offline";
      }
      if (typeof data.auto_approve_all === "boolean") {
        autoApproveAll = data.auto_approve_all;
      }
      if (data.needs_confirmation && !autoApproveAll) {
        setModeBadge("Pending", "pending");
      } else {
        setModeBadge(defaultModeText, defaultModeClass);
        if (!busy && !isRecording) {
          setStatus("Ready", "");
        }
      }
      const ollamaState = data.ollama ? `echo-tanglish ✓` : "ollama off";
      if (healthHint) {
        healthHint.textContent = `${ollamaState} · ${data.guarded_tools_count} tools`;
      }
    } catch (_) {
      defaultModeText = "Offline";
      defaultModeClass = "offline";
      setModeBadge("Offline", "offline");
      if (healthRetries < 3) {
        healthRetries += 1;
        if (healthHint) healthHint.textContent = "Connecting…";
        setStatus("Connecting…", "thinking");
        setTimeout(checkHealth, 1200);
      } else {
        if (healthHint) healthHint.textContent = "Backend unreachable";
        setStatus("Offline", "error");
      }
    }
  }

  async function submitQuery(text) {
    const clean = (text || "").trim();
    if (!clean || busy) return;

    setBusy(true);
    setStatus("Thinking…", "thinking");
    showSheet({ reply: "Processing…", tool: "", label: "" });

    try {
      const res = await fetch("/api/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: clean }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`);
      }

      if (data.needs_confirmation && !autoApproveAll) {
        showSheet({
          reply: data.reply,
          tool: data.tool,
          label: data.label || "ActionGuard",
          needsConfirmation: true,
          pendingSummary: data.pending_summary || data.reply,
        });
      } else {
        const isErr = data.status === "failed" || data.status === "error";
        setStatus(isErr ? "Error" : "Done", isErr ? "error" : "done");
        showSheet({
          reply: data.reply,
          tool: data.tool,
          label: data.label,
          needsConfirmation: false,
          events: data.events || [],
        });
      }
    } catch (err) {
      setStatus("Error", "error");
      showSheet({
        reply: `Aiyo machi, error vandhuduchu: ${err.message}`,
        tool: "error",
        label: "Error",
        needsConfirmation: false,
      });
    } finally {
      setBusy(false);
      promptInput.focus();
    }
  }

  async function sendDecision(decision) {
    if (busy) return;
    setBusy(true);
    setStatus(decision === "yes" ? "Working…" : "Cancelling…", "thinking");

    try {
      const res = await fetch("/api/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`);
      }
      const isErr = data.status === "failed" || data.status === "error";
      setStatus(
        isErr ? "Error" : decision === "yes" ? "Done" : "Cancelled",
        isErr ? "error" : decision === "yes" ? "done" : ""
      );
      showSheet({
        reply: data.reply,
        tool: data.tool,
        label: data.label || (decision === "yes" ? "Approved" : "Cancelled"),
        needsConfirmation: false,
      });
    } catch (err) {
      setStatus("Error", "error");
      showSheet({
        reply: `Confirmation failed: ${err.message}`,
        label: "Error",
        needsConfirmation: false,
      });
    } finally {
      setBusy(false);
      promptInput.focus();
    }
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = promptInput.value;
    promptInput.value = "";
    submitQuery(val);
  });

  async function uploadVoice(blob, mime) {
    setBusy(true);
    setStatus("Thinking…", "thinking");
    showSheet({ reply: "Transcribing Tanglish voice…", tool: "", label: "Voice" });

    const ext = mime.includes("mp4") ? "m4a" : mime.includes("ogg") ? "ogg" : "webm";
    const fd = new FormData();
    fd.append("audio", blob, `bar_voice.${ext}`);

    try {
      const res = await fetch("/api/voice-ask", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

      if (data.needs_confirmation && !autoApproveAll) {
        showSheet({
          transcript: data.transcript,
          reply: data.reply,
          tool: data.tool,
          label: data.label || "ActionGuard",
          needsConfirmation: true,
          pendingSummary: data.pending_summary || data.reply,
        });
      } else {
        const isErr = data.status === "failed" || data.status === "error";
        setStatus(isErr ? "Error" : "Done", isErr ? "error" : "done");
        showSheet({
          transcript: data.transcript,
          reply: data.reply,
          tool: data.tool,
          label: data.label,
          needsConfirmation: false,
          events: data.events || [],
        });
      }
    } catch (err) {
      setStatus("Error", "error");
      showSheet({
        reply: `Voice error: ${err.message}`,
        label: "Error",
        needsConfirmation: false,
      });
    } finally {
      setBusy(false);
      promptInput.focus();
      if (liveModeOn && !isRecording) {
        setTimeout(() => {
          if (liveModeOn && !isRecording && !busy) {
            startLiveUtterance();
          }
        }, 180);
      }
    }
  }

  function stopLiveMode() {
    liveModeOn = false;
    speechDetected = false;
    silenceStart = 0;
    if (liveRafId) {
      cancelAnimationFrame(liveRafId);
      liveRafId = null;
    }
    if (liveVoiceBtn) liveVoiceBtn.classList.remove("active");
    if (isRecording && mediaRecorder) {
      isRecording = false;
      micBtn.classList.remove("listening");
      mediaRecorder.onstop = () => {
        if (currentStream) {
          currentStream.getTracks().forEach((t) => t.stop());
          currentStream = null;
        }
      };
      try { mediaRecorder.stop(); } catch (_) {}
    } else if (currentStream) {
      currentStream.getTracks().forEach((t) => t.stop());
      currentStream = null;
    }
    if (audioCtx) {
      try { audioCtx.close(); } catch (_) {}
      audioCtx = null;
      analyser = null;
    }
    setStatus("Ready", "");
  }

  async function startLiveUtterance() {
    if (!liveModeOn || busy || isRecording) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      stopLiveMode();
      setStatus("Mic Unavailable", "error");
      showSheet({ reply: "Live Voice unavailable here — use text input.", label: "Mic Error" });
      return;
    }
    try {
      currentStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const src = audioCtx.createMediaStreamSource(currentStream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 512;
      src.connect(analyser);
      const dataBuf = new Uint8Array(analyser.fftSize);

      const mime =
        ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"].find(
          (m) => window.MediaRecorder && MediaRecorder.isTypeSupported(m)
        ) || "";
      mediaRecorder = mime
        ? new MediaRecorder(currentStream, { mimeType: mime })
        : new MediaRecorder(currentStream);
      audioChunks = [];
      speechDetected = false;
      onsetFrames = 0;
      silenceStart = 0;

      mediaRecorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) audioChunks.push(e.data);
      };
      mediaRecorder.onstop = () => {
        const finalMime = mediaRecorder.mimeType || mime || "audio/webm";
        const hadSpeech = speechDetected;
        const blob = new Blob(audioChunks, { type: finalMime });
        if (liveRafId) {
          cancelAnimationFrame(liveRafId);
          liveRafId = null;
        }
        if (currentStream) {
          currentStream.getTracks().forEach((t) => t.stop());
          currentStream = null;
        }
        if (audioCtx) {
          try { audioCtx.close(); } catch (_) {}
          audioCtx = null;
          analyser = null;
        }
        if (liveModeOn && hadSpeech && blob.size > 0) {
          uploadVoice(blob, finalMime);
        } else if (liveModeOn) {
          setTimeout(() => startLiveUtterance(), 120);
        } else {
          setStatus("Ready", "");
        }
      };

      mediaRecorder.start();
      isRecording = true;
      micBtn.classList.add("listening");
      setStatus("Live Listening…", "thinking");

      const monitorVolume = () => {
        if (!liveModeOn || !isRecording || !analyser) return;
        analyser.getByteTimeDomainData(dataBuf);
        let sum = 0;
        for (let i = 0; i < dataBuf.length; i++) {
          const v = (dataBuf[i] - 128) / 128;
          sum += v * v;
        }
        const rms = Math.sqrt(sum / dataBuf.length);
        const now = performance.now();
        if (rms >= LIVE_RMS_THRESHOLD) {
          onsetFrames += 1;
          silenceStart = 0;
          if (!speechDetected && onsetFrames >= LIVE_ONSET_FRAMES) {
            speechDetected = true;
            setStatus("Speaking…", "thinking");
          }
        } else {
          if (!speechDetected) {
            onsetFrames = 0;
          } else {
            if (!silenceStart) silenceStart = now;
            else if (now - silenceStart >= LIVE_SILENCE_MS) {
              isRecording = false;
              micBtn.classList.remove("listening");
              setStatus("Thinking…", "thinking");
              try { mediaRecorder.stop(); } catch (_) {}
              return;
            }
          }
        }
        liveRafId = requestAnimationFrame(monitorVolume);
      };
      liveRafId = requestAnimationFrame(monitorVolume);
    } catch (err) {
      stopLiveMode();
      setStatus("Mic Denied", "error");
      showSheet({ reply: `Live Voice error: ${err.message}`, label: "Mic Error" });
    }
  }

  function toggleLiveMode() {
    if (liveModeOn) {
      stopLiveMode();
      return;
    }
    liveModeOn = true;
    if (liveVoiceBtn) liveVoiceBtn.classList.add("active");
    startLiveUtterance();
  }

  async function toggleMic() {
    if (liveModeOn) {
      stopLiveMode();
      return;
    }
    if (busy) return;
    if (isRecording && mediaRecorder) {
      isRecording = false;
      micBtn.classList.remove("listening");
      setStatus("Thinking…", "thinking");
      mediaRecorder.stop();
      return;
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus("Mic Unavailable", "error");
      showSheet({
        reply: "Mic recording unavailable here — use text input.",
        label: "Mic Error",
      });
      return;
    }

    try {
      currentStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime =
        ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"].find(
          (m) => window.MediaRecorder && MediaRecorder.isTypeSupported(m)
        ) || "";
      mediaRecorder = mime
        ? new MediaRecorder(currentStream, { mimeType: mime })
        : new MediaRecorder(currentStream);
      audioChunks = [];
      mediaRecorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) audioChunks.push(e.data);
      };
      mediaRecorder.onstop = () => {
        const finalMime = mediaRecorder.mimeType || mime || "audio/webm";
        const blob = new Blob(audioChunks, { type: finalMime });
        if (currentStream) {
          currentStream.getTracks().forEach((t) => t.stop());
          currentStream = null;
        }
        if (blob.size > 0) uploadVoice(blob, finalMime);
        else setStatus("Ready", "");
      };
      mediaRecorder.start();
      isRecording = true;
      micBtn.classList.add("listening");
      setStatus("Listening…", "thinking");
    } catch (err) {
      setStatus("Mic Denied", "error");
      showSheet({ reply: `Mic error: ${err.message}`, label: "Mic Error" });
    }
  }

  micBtn.addEventListener("click", toggleMic);
  if (liveVoiceBtn) liveVoiceBtn.addEventListener("click", toggleLiveMode);
  approveBtn.addEventListener("click", () => sendDecision("yes"));
  cancelBtn.addEventListener("click", () => sendDecision("no"));
  closeSheet.addEventListener("click", () => {
    hideSheet();
    promptInput.focus();
  });

  if (quitBtn) {
    quitBtn.addEventListener("click", () => {
      try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.quit) {
          window.pywebview.api.quit();
          return;
        }
      } catch (_) {}
      window.close();
    });
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (isRecording && mediaRecorder) {
        isRecording = false;
        micBtn.classList.remove("listening");
        mediaRecorder.onstop = () => {
          if (currentStream) {
            currentStream.getTracks().forEach((t) => t.stop());
            currentStream = null;
          }
        };
        mediaRecorder.stop();
      }
      promptInput.value = "";
      hideSheet();
      promptInput.focus();
    }
  });

  checkHealth();
  promptInput.focus();
})();
