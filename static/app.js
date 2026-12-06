const chatMessages = document.getElementById("chat-messages");
const welcomeScreen = document.getElementById("welcome-screen");
const chatForm = document.getElementById("chat-form");
const userInput = document.getElementById("user-input");
const sendBtn = document.getElementById("send-btn");
const newChatBtn = document.getElementById("new-chat-btn");
const appLayout = document.getElementById("app-layout");
const sidebar = document.getElementById("sidebar");
const sidebarBackdrop = document.getElementById("sidebar-backdrop");
const sidebarToggleBtn = document.getElementById("sidebar-toggle-btn");
const sidebarNewChatBtn = document.getElementById("sidebar-new-chat-btn");
const chatListEl = document.getElementById("chat-list");
const micBtn = document.getElementById("mic-btn");
const voiceModeSelect = document.getElementById("voice-mode-select");
const webSearchBtn = document.getElementById("web-search-btn");
const voiceStatus = document.getElementById("voice-status");
const toastEl = document.getElementById("toast");
const attachWrap = document.getElementById("attach-wrap");
const attachBtn = document.getElementById("attach-btn");
const attachMenu = document.getElementById("attach-menu");
const attachmentPreview = document.getElementById("attachment-preview");
const photoInput = document.getElementById("photo-input");
const videoInput = document.getElementById("video-input");
const fileInput = document.getElementById("file-input");
const avatarInput = document.getElementById("avatar-input");

const AVATAR_STORAGE_KEY = "spark_user_avatar";

let conversationHistory = [];
let currentChatId = null;
let savedChats = [];
let activeController = null;
let isStreaming = false;

let mediaRecorder = null;
let mediaStream = null;
let audioChunks = [];
let isRecording = false;
let isTranscribing = false;
let discardRecording = false;
let recordingTimerInterval = null;
let recordingSeconds = 0;
let transcribeController = null;
let statusClearTimer = null;
let toastTimer = null;

let activeSpeakBtn = null;
let activeAudio = null;
let activeAudioUrl = null;
let activeAudioController = null;

let pendingAttachment = null;
let sentMediaUrls = [];
let webSearchMode = "auto";

function autoResizeInput() {
  userInput.style.height = "auto";
  userInput.style.height = `${Math.min(userInput.scrollHeight, 200)}px`;
}

function scrollToBottom() {
  chatMessages.scrollTop = chatMessages.scrollHeight;
}

function escapeHtml(text) {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatMessageText(text) {
  const escaped = escapeHtml(text);

  // Render fenced code blocks first, then inline formatting outside them.
  const parts = escaped.split(/```([\s\S]*?)```/g);
  return parts
    .map((part, index) => {
      if (index % 2 === 1) {
        const cleaned = part.replace(/^[a-zA-Z0-9_-]+\n/, "");
        return `<pre><code>${cleaned}</code></pre>`;
      }
      return part
        .replace(/`([^`\n]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
        .replace(/\n/g, "<br>");
    })
    .join("");
}

function getSavedAvatar() {
  try {
    return localStorage.getItem(AVATAR_STORAGE_KEY) || "";
  } catch (_) {
    return "";
  }
}

function renderAvatarContent(avatarEl) {
  const saved = getSavedAvatar();
  avatarEl.innerHTML = "";
  if (saved) {
    const img = document.createElement("img");
    img.src = saved;
    img.alt = "User avatar";
    avatarEl.appendChild(img);
  } else {
    avatarEl.textContent = "U";
  }
}

function refreshAllUserAvatars() {
  document.querySelectorAll(".user-avatar").forEach((el) => {
    renderAvatarContent(el);
  });
}

function createMessageBubble(role, text = "", extraClass = "", attachmentInfo = null) {
  if (welcomeScreen && welcomeScreen.parentElement) {
    welcomeScreen.remove();
  }

  const row = document.createElement("div");
  row.className = `message-row ${role}${extraClass ? ` ${extraClass}` : ""}`;

  const bubble = document.createElement("div");
  bubble.className = "bubble";

  if (role === "user") {
    if (attachmentInfo) {
      const mediaWrap = document.createElement("div");
      mediaWrap.className = "bubble-media";

      if (attachmentInfo.kind === "photo" && attachmentInfo.mediaUrl) {
        const img = document.createElement("img");
        img.src = attachmentInfo.mediaUrl;
        img.alt = attachmentInfo.name;
        mediaWrap.appendChild(img);
      } else if (attachmentInfo.kind === "video" && attachmentInfo.mediaUrl) {
        const video = document.createElement("video");
        video.src = attachmentInfo.mediaUrl;
        video.controls = true;
        video.playsInline = true;
        mediaWrap.appendChild(video);
      } else {
        const badge = document.createElement("div");
        badge.className = "bubble-file-badge";
        badge.textContent = attachmentInfo.label || `📄 ${attachmentInfo.name}`;
        mediaWrap.appendChild(badge);
      }
      bubble.appendChild(mediaWrap);
    }

    if (text) {
      const textEl = document.createElement("div");
      textEl.className = "bubble-text";
      textEl.textContent = text;
      bubble.appendChild(textEl);
    }

    const avatarEl = document.createElement("span");
    avatarEl.className = "user-avatar";
    renderAvatarContent(avatarEl);

    row.appendChild(bubble);
    row.appendChild(avatarEl);
  } else {
    bubble.innerHTML = formatMessageText(text);
    row.appendChild(bubble);
  }

  chatMessages.appendChild(row);
  scrollToBottom();
  return bubble;
}

function setSendingState(busy) {
  isStreaming = busy;
  sendBtn.disabled = busy;
  userInput.disabled = busy;
  micBtn.disabled = busy || isTranscribing;
  voiceModeSelect.disabled = busy || isRecording || isTranscribing;
  webSearchBtn.disabled = busy;
  attachBtn.disabled = busy;
  sendBtn.textContent = busy ? "..." : "Send";
  document.querySelectorAll(".retry-btn").forEach((btn) => {
    btn.disabled = busy;
  });
}

const ACTION_ICONS = {
  like: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/></svg>`,
  dislike: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/></svg>`,
  retry: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 0 1 15-6.7L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-15 6.7L3 16"/><path d="M3 21v-5h5"/></svg>`,
  share: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"/><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"/></svg>`,
  copy: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
  check: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`,
  speak: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>`,
  loadingSpeak: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>`,
  stopSpeak: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>`,
  edit: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>`,
  trash: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>`,
};

function showToast(message) {
  if (!toastEl) return;
  if (toastTimer) {
    clearTimeout(toastTimer);
    toastTimer = null;
  }
  toastEl.textContent = message;
  toastEl.hidden = false;
  toastTimer = setTimeout(() => {
    toastEl.hidden = true;
    toastEl.textContent = "";
    toastTimer = null;
  }, 2400);
}

async function copyTextToClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const temp = document.createElement("textarea");
  temp.value = text;
  temp.setAttribute("readonly", "");
  temp.style.position = "fixed";
  temp.style.opacity = "0";
  document.body.appendChild(temp);
  temp.select();
  document.execCommand("copy");
  temp.remove();
}

function resetSpeakButton(btn) {
  if (!btn) return;
  btn.classList.remove("speaking", "loading");
  btn.innerHTML = ACTION_ICONS.speak;
  btn.title = "Listen";
  btn.setAttribute("aria-label", "Listen");
  btn.setAttribute("aria-pressed", "false");
}

function stopSpeaking() {
  if (activeAudioController) {
    activeAudioController.abort();
    activeAudioController = null;
  }
  if (activeAudio) {
    activeAudio.onended = null;
    activeAudio.onerror = null;
    activeAudio.pause();
    activeAudio.src = "";
    activeAudio = null;
  }
  if (activeAudioUrl) {
    URL.revokeObjectURL(activeAudioUrl);
    activeAudioUrl = null;
  }
  if (activeSpeakBtn) {
    resetSpeakButton(activeSpeakBtn);
    activeSpeakBtn = null;
  }
}

async function toggleSpeakMessage(btn, rawText) {
  if (activeSpeakBtn === btn) {
    stopSpeaking();
    return;
  }

  stopSpeaking();

  const text = (rawText || "").trim();
  if (!text) return;

  activeSpeakBtn = btn;
  const controller = new AbortController();
  activeAudioController = controller;

  btn.classList.add("loading");
  btn.innerHTML = ACTION_ICONS.loadingSpeak;
  btn.title = "Loading audio... Click to cancel";
  btn.setAttribute("aria-label", "Loading audio");
  btn.setAttribute("aria-pressed", "true");

  try {
    const response = await fetch("/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
      signal: controller.signal,
    });

    if (!response.ok) {
      let errMsg = `Audio generation failed (${response.status})`;
      try {
        const errData = await response.json();
        if (errData.error) errMsg = errData.error;
      } catch (_) {
        // Ignore JSON parse error.
      }
      throw new Error(errMsg);
    }

    const audioBlob = await response.blob();
    if (activeSpeakBtn !== btn || activeAudioController !== controller) {
      return;
    }

    activeAudioController = null;
    const objectUrl = URL.createObjectURL(audioBlob);
    const audio = new Audio(objectUrl);
    activeAudioUrl = objectUrl;
    activeAudio = audio;

    btn.classList.remove("loading");
    btn.classList.add("speaking");
    btn.innerHTML = ACTION_ICONS.stopSpeak;
    btn.title = "Stop listening";
    btn.setAttribute("aria-label", "Stop listening");

    audio.onended = () => {
      if (activeAudio === audio) {
        stopSpeaking();
      }
    };

    audio.onerror = () => {
      if (activeAudio === audio) {
        stopSpeaking();
        showToast("Could not play generated audio.");
      }
    };

    await audio.play();
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    if (activeSpeakBtn === btn) {
      stopSpeaking();
    }
    showToast(err?.message || "Could not play audio.");
  }
}

function cycleWebSearchMode() {
  if (webSearchMode === "auto") webSearchMode = "on";
  else if (webSearchMode === "on") webSearchMode = "off";
  else webSearchMode = "auto";

  webSearchBtn.className = `web-search-btn ${webSearchMode}`;
  const labelMap = {
    auto: "Web: Auto",
    on: "Web: On",
    off: "Web: Off",
  };
  const titleMap = {
    auto: "Live Web Search: Auto (uses search for current events). Click to toggle.",
    on: "Live Web Search: Always On for next message. Click to toggle.",
    off: "Live Web Search: Off. Click to toggle.",
  };
  const span = webSearchBtn.querySelector("span");
  if (span) span.textContent = labelMap[webSearchMode];
  webSearchBtn.title = titleMap[webSearchMode];
  webSearchBtn.setAttribute("aria-label", titleMap[webSearchMode]);
}

function attachSearchSources(row, sources = [], searchedWeb = false) {
  const existing = row.querySelector(".search-meta");
  if (existing) {
    existing.remove();
  }
  const cleanSources = Array.isArray(sources)
    ? sources.filter((s) => s && typeof s.url === "string" && /^https?:\/\//i.test(s.url))
    : [];

  if (!searchedWeb && cleanSources.length === 0) {
    return;
  }

  const wrap = document.createElement("div");
  wrap.className = "search-meta";

  const badge = document.createElement("span");
  badge.className = "searched-badge";
  badge.innerHTML = `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"></circle><line x1="2" y1="12" x2="22" y2="12"></line><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path></svg> Searched the web`;
  wrap.appendChild(badge);

  cleanSources.forEach((src) => {
    const link = document.createElement("a");
    link.className = "source-chip";
    link.href = src.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = src.title || src.url;
    link.title = src.url;
    wrap.appendChild(link);
  });

  const actionsBar = row.querySelector(".message-actions");
  if (actionsBar) {
    row.insertBefore(wrap, actionsBar);
  } else {
    row.appendChild(wrap);
  }
}

function createActionButton(iconSvg, tooltip, extraClass = "") {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `action-btn${extraClass ? ` ${extraClass}` : ""}`;
  btn.innerHTML = iconSvg;
  btn.title = tooltip;
  btn.setAttribute("aria-label", tooltip);
  return btn;
}

function attachMessageActions(row, bubble, historyIndex) {
  const existingBar = row.querySelector(".message-actions");
  if (existingBar) {
    existingBar.remove();
  }

  const bar = document.createElement("div");
  bar.className = "message-actions";

  const getText = () => conversationHistory[historyIndex]?.content || bubble.textContent || "";

  const likeBtn = createActionButton(ACTION_ICONS.like, "Like");
  likeBtn.setAttribute("aria-pressed", "false");

  const dislikeBtn = createActionButton(ACTION_ICONS.dislike, "Dislike");
  dislikeBtn.setAttribute("aria-pressed", "false");

  likeBtn.addEventListener("click", () => {
    const next = !likeBtn.classList.contains("active");
    likeBtn.classList.toggle("active", next);
    likeBtn.setAttribute("aria-pressed", String(next));
    if (next) {
      dislikeBtn.classList.remove("active");
      dislikeBtn.setAttribute("aria-pressed", "false");
    }
  });

  dislikeBtn.addEventListener("click", () => {
    const next = !dislikeBtn.classList.contains("active");
    dislikeBtn.classList.toggle("active", next);
    dislikeBtn.setAttribute("aria-pressed", String(next));
    if (next) {
      likeBtn.classList.remove("active");
      likeBtn.setAttribute("aria-pressed", "false");
    }
  });

  const retryBtn = createActionButton(ACTION_ICONS.retry, "Retry", "retry-btn");
  retryBtn.disabled = isStreaming;
  retryBtn.addEventListener("click", () => {
    retryResponse(row, bubble, historyIndex);
  });

  const shareBtn = createActionButton(ACTION_ICONS.share, "Share");
  shareBtn.addEventListener("click", async () => {
    const text = getText();
    if (!text) return;
    if (navigator.share) {
      try {
        await navigator.share({ title: "Spark AI", text });
        return;
      } catch (err) {
        if (err && err.name === "AbortError") {
          return;
        }
      }
    }
    try {
      await copyTextToClipboard(text);
      showToast("Link/Text copied to share!");
    } catch (_) {
      showToast("Could not copy text to share.");
    }
  });

  let copyResetTimer = null;
  const copyBtn = createActionButton(ACTION_ICONS.copy, "Copy");
  copyBtn.addEventListener("click", async () => {
    const text = getText();
    if (!text) return;
    try {
      await copyTextToClipboard(text);
      if (copyResetTimer) clearTimeout(copyResetTimer);
      copyBtn.classList.add("copied");
      copyBtn.innerHTML = ACTION_ICONS.check;
      copyBtn.title = "Copied!";
      copyResetTimer = setTimeout(() => {
        copyBtn.classList.remove("copied");
        copyBtn.innerHTML = ACTION_ICONS.copy;
        copyBtn.title = "Copy";
        copyResetTimer = null;
      }, 2000);
    } catch (_) {
      showToast("Could not copy text.");
    }
  });

  const listenBtn = createActionButton(ACTION_ICONS.speak, "Listen");
  listenBtn.setAttribute("aria-pressed", "false");
  listenBtn.addEventListener("click", () => {
    toggleSpeakMessage(listenBtn, getText());
  });

  bar.append(likeBtn, dislikeBtn, retryBtn, shareBtn, copyBtn, listenBtn);
  row.appendChild(bar);
}

function showVoiceStatus(message, type = "") {
  if (statusClearTimer) {
    clearTimeout(statusClearTimer);
    statusClearTimer = null;
  }
  voiceStatus.textContent = message;
  voiceStatus.className = `voice-status${type ? ` ${type}` : ""}`;
  voiceStatus.hidden = !message;

  if (type === "error" && message) {
    statusClearTimer = setTimeout(() => {
      clearVoiceStatus();
    }, 5000);
  }
}

function clearVoiceStatus() {
  if (statusClearTimer) {
    clearTimeout(statusClearTimer);
    statusClearTimer = null;
  }
  voiceStatus.textContent = "";
  voiceStatus.className = "voice-status";
  voiceStatus.hidden = true;
}

function formatDuration(totalSeconds) {
  const mins = Math.floor(totalSeconds / 60);
  const secs = totalSeconds % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function getSelectedVoiceModeLabel() {
  const option = voiceModeSelect.options[voiceModeSelect.selectedIndex];
  return option ? option.textContent : "Auto";
}

function stopRecordingTimer() {
  if (recordingTimerInterval) {
    clearInterval(recordingTimerInterval);
    recordingTimerInterval = null;
  }
}

function releaseMediaStream() {
  if (mediaStream) {
    mediaStream.getTracks().forEach((track) => track.stop());
    mediaStream = null;
  }
}

function setRecordingUI(active) {
  micBtn.classList.toggle("recording", active);
  micBtn.setAttribute("aria-pressed", String(active));
  micBtn.setAttribute("aria-label", active ? "Stop recording" : "Start voice recording");
  micBtn.title = active ? "Click to stop and transcribe" : "Voice input";
  voiceModeSelect.disabled = active || isTranscribing || isStreaming;

  if (active) {
    const modeLabel = getSelectedVoiceModeLabel();
    showVoiceStatus(
      `Recording ${formatDuration(recordingSeconds)} (${modeLabel}) — Click mic to stop`,
      "listening"
    );
  } else if (voiceStatus.classList.contains("listening")) {
    clearVoiceStatus();
  }
}

function appendTranscribedText(text) {
  const cleaned = (text || "").trim();
  if (!cleaned) return;
  const existing = userInput.value;
  if (!existing.trim()) {
    userInput.value = cleaned;
  } else {
    const separator = /\s$/.test(existing) ? "" : " ";
    userInput.value = `${existing}${separator}${cleaned}`;
  }
  autoResizeInput();
  userInput.scrollTop = userInput.scrollHeight;
  userInput.focus();
}

async function transcribeRecordedAudio(audioBlob, mode) {
  isTranscribing = true;
  micBtn.disabled = true;
  voiceModeSelect.disabled = true;
  showVoiceStatus("Transcribing...", "transcribing");

  const controller = new AbortController();
  transcribeController = controller;

  const ext = (audioBlob.type || "").includes("mp4")
    ? "m4a"
    : (audioBlob.type || "").includes("ogg")
      ? "ogg"
      : "webm";

  const formData = new FormData();
  formData.append("audio", audioBlob, `recording.${ext}`);
  formData.append("mode", mode);

  try {
    const response = await fetch("/transcribe", {
      method: "POST",
      body: formData,
      signal: controller.signal,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || `Transcription failed (${response.status})`);
    }
    if (data.text) {
      clearVoiceStatus();
      appendTranscribedText(data.text);
    } else {
      showVoiceStatus("Could not detect clear speech. Please try again.", "error");
    }
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    showVoiceStatus(err?.message || "Transcription failed. Please try again.", "error");
  } finally {
    if (transcribeController === controller) {
      transcribeController = null;
    }
    isTranscribing = false;
    micBtn.disabled = isStreaming;
    voiceModeSelect.disabled = isStreaming || isRecording;
  }
}

function stopVoiceInput(discard = false) {
  discardRecording = discard;
  stopRecordingTimer();

  if (discard && transcribeController) {
    transcribeController.abort();
    transcribeController = null;
  }

  if (mediaRecorder && isRecording) {
    isRecording = false;
    setRecordingUI(false);
    try {
      mediaRecorder.stop();
    } catch (_) {
      releaseMediaStream();
      mediaRecorder = null;
    }
    return;
  }

  isRecording = false;
  setRecordingUI(false);
  releaseMediaStream();
  mediaRecorder = null;
}

function getFriendlyMicError(err) {
  const name = err?.name || "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return "Microphone permission was denied. Please allow mic access in your browser settings and try again.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No microphone was found. Please check that your mic is connected.";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "Microphone is busy or used by another app. Close other mic apps and try again.";
  }
  return err?.message || "Could not access microphone. Please try again.";
}

function pickSupportedAudioMimeType() {
  if (typeof MediaRecorder === "undefined" || !MediaRecorder.isTypeSupported) {
    return "";
  }
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/mp4",
    "audio/ogg;codecs=opus",
    "audio/ogg",
  ];
  return candidates.find((type) => MediaRecorder.isTypeSupported(type)) || "";
}

async function startVoiceInput() {
  if (isStreaming || isTranscribing) return;

  if (isRecording) {
    stopVoiceInput(false);
    return;
  }

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
    showVoiceStatus(
      "Voice recording is not supported in this browser. Please try Chrome or Edge.",
      "error"
    );
    return;
  }

  clearVoiceStatus();
  discardRecording = false;

  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (err) {
    releaseMediaStream();
    showVoiceStatus(getFriendlyMicError(err), "error");
    return;
  }

  const mimeType = pickSupportedAudioMimeType();
  const options = mimeType ? { mimeType } : undefined;
  let recorder;
  try {
    recorder = new MediaRecorder(mediaStream, options);
  } catch (err) {
    releaseMediaStream();
    showVoiceStatus(err?.message || "Could not start audio recorder.", "error");
    return;
  }

  mediaRecorder = recorder;
  audioChunks = [];
  recordingSeconds = 0;
  isRecording = true;
  const selectedMode = voiceModeSelect.value || "auto";

  recorder.ondataavailable = (event) => {
    if (event.data && event.data.size > 0) {
      audioChunks.push(event.data);
    }
  };

  recorder.onstop = () => {
    stopRecordingTimer();
    const shouldDiscard = discardRecording;
    const blobType = recorder.mimeType || mimeType || "audio/webm";
    const blob = new Blob(audioChunks, { type: blobType });
    audioChunks = [];
    mediaRecorder = null;
    releaseMediaStream();

    if (shouldDiscard || blob.size === 0) {
      if (!shouldDiscard) {
        showVoiceStatus("No audio was captured. Please try speaking again.", "error");
      }
      return;
    }

    transcribeRecordedAudio(blob, selectedMode);
  };

  recorder.onerror = () => {
    stopVoiceInput(true);
    showVoiceStatus("Audio recording error occurred. Please try again.", "error");
  };

  recorder.start(250);
  setRecordingUI(true);
  recordingTimerInterval = setInterval(() => {
    recordingSeconds += 1;
    if (isRecording) {
      setRecordingUI(true);
    }
  }, 1000);
}

function setAttachMenuOpen(open) {
  attachMenu.hidden = !open;
  attachBtn.setAttribute("aria-expanded", String(open));
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function clearPendingAttachment(revokeUrl = true) {
  if (pendingAttachment && revokeUrl && pendingAttachment.previewUrl) {
    URL.revokeObjectURL(pendingAttachment.previewUrl);
  }
  pendingAttachment = null;
  attachmentPreview.innerHTML = "";
  attachmentPreview.hidden = true;
}

function renderAttachmentPreview(item) {
  attachmentPreview.innerHTML = "";

  if (item.kind === "photo") {
    const img = document.createElement("img");
    img.className = "preview-thumb";
    img.src = item.previewUrl;
    img.alt = item.name;
    attachmentPreview.appendChild(img);
  } else if (item.kind === "video") {
    const video = document.createElement("video");
    video.className = "preview-thumb";
    video.src = item.previewUrl;
    video.muted = true;
    video.playsInline = true;
    attachmentPreview.appendChild(video);
  } else {
    const icon = document.createElement("div");
    icon.className = "preview-file-icon";
    icon.textContent = "📄";
    attachmentPreview.appendChild(icon);
  }

  const meta = document.createElement("div");
  meta.className = "preview-meta";

  const nameEl = document.createElement("div");
  nameEl.className = "preview-name";
  nameEl.textContent = item.name;

  const subEl = document.createElement("div");
  subEl.className = "preview-sub";
  subEl.textContent = formatBytes(item.file.size);

  meta.append(nameEl, subEl);

  const removeBtn = document.createElement("button");
  removeBtn.type = "button";
  removeBtn.className = "preview-remove";
  removeBtn.title = "Remove attachment";
  removeBtn.setAttribute("aria-label", "Remove attachment");
  removeBtn.textContent = "×";
  removeBtn.addEventListener("click", () => clearPendingAttachment(true));

  attachmentPreview.append(meta, removeBtn);
  attachmentPreview.hidden = false;
}

function selectAttachment(file, kind) {
  if (!file) return;
  clearPendingAttachment(true);
  const previewUrl = kind === "photo" || kind === "video" ? URL.createObjectURL(file) : "";
  pendingAttachment = {
    file,
    kind,
    previewUrl,
    name: file.name,
  };
  renderAttachmentPreview(pendingAttachment);
  userInput.focus();
}

function saveCustomAvatar(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      const maxSize = 128;
      const scale = Math.min(maxSize / img.width, maxSize / img.height, 1);
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(img.width * scale));
      canvas.height = Math.max(1, Math.round(img.height * scale));
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      const dataUrl = canvas.toDataURL("image/jpeg", 0.85);
      try {
        localStorage.setItem(AVATAR_STORAGE_KEY, dataUrl);
        refreshAllUserAvatars();
        showToast("Avatar updated!");
      } catch (_) {
        showToast("Could not save avatar image.");
      }
    };
    img.src = reader.result;
  };
  reader.readAsDataURL(file);
}

function isMobileViewport() {
  return window.innerWidth <= 768;
}

function setMobileSidebarOpen(open) {
  appLayout.classList.toggle("sidebar-open-mobile", open);
  sidebarBackdrop.hidden = !open;
  sidebarToggleBtn.setAttribute("aria-expanded", String(open));
}

function toggleSidebar() {
  if (isMobileViewport()) {
    setMobileSidebarOpen(!appLayout.classList.contains("sidebar-open-mobile"));
    return;
  }
  const collapsed = appLayout.classList.toggle("sidebar-collapsed");
  sidebarToggleBtn.setAttribute("aria-expanded", String(!collapsed));
}

function renderChatList() {
  chatListEl.innerHTML = "";
  if (!savedChats.length) {
    const empty = document.createElement("div");
    empty.className = "chat-list-empty";
    empty.textContent = "No saved chats yet.";
    chatListEl.appendChild(empty);
    return;
  }

  savedChats.forEach((chat) => {
    const item = document.createElement("div");
    item.className = `chat-item${chat.id === currentChatId ? " active" : ""}`;
    item.setAttribute("role", "listitem");

    const titleEl = document.createElement("span");
    titleEl.className = "chat-item-title";
    titleEl.textContent = chat.title || "New Chat";
    titleEl.title = chat.title || "New Chat";

    const actions = document.createElement("div");
    actions.className = "chat-item-actions";

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "chat-item-btn";
    renameBtn.title = "Rename chat";
    renameBtn.setAttribute("aria-label", "Rename chat");
    renameBtn.innerHTML = ACTION_ICONS.edit;
    renameBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      renameSavedChat(chat);
    });

    const deleteBtn = document.createElement("button");
    deleteBtn.type = "button";
    deleteBtn.className = "chat-item-btn delete";
    deleteBtn.title = "Delete chat";
    deleteBtn.setAttribute("aria-label", "Delete chat");
    deleteBtn.innerHTML = ACTION_ICONS.trash;
    deleteBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      deleteSavedChat(chat);
    });

    actions.append(renameBtn, deleteBtn);
    item.append(titleEl, actions);
    item.addEventListener("click", () => {
      openSavedChat(chat.id);
    });
    chatListEl.appendChild(item);
  });
}

async function loadChats() {
  try {
    const resp = await fetch("/chats");
    if (!resp.ok) return;
    const data = await resp.json();
    savedChats = Array.isArray(data.chats) ? data.chats : [];
    renderChatList();
  } catch (_) {
    // Keep existing sidebar state on transient network error.
  }
}

async function openSavedChat(chatId) {
  if (!chatId || isStreaming) return;
  stopVoiceInput(true);
  stopSpeaking();
  clearPendingAttachment(true);
  setAttachMenuOpen(false);

  try {
    const resp = await fetch(`/chats/${encodeURIComponent(chatId)}`);
    if (!resp.ok) {
      showToast("Could not load chat.");
      return;
    }
    const data = await resp.json();
    const loadedMessages = Array.isArray(data.messages) ? data.messages : [];

    currentChatId = chatId;
    conversationHistory = [];
    chatMessages.innerHTML = "";

    if (!loadedMessages.length) {
      chatMessages.appendChild(welcomeScreen);
    } else {
      loadedMessages.forEach((msg) => {
        conversationHistory.push({
          id: msg.id,
          role: msg.role,
          content: msg.content,
        });
        const idx = conversationHistory.length - 1;
        if (msg.role === "user") {
          const attInfo = msg.attachment_info
            ? { kind: "file", name: msg.attachment_info, label: `📎 ${msg.attachment_info}` }
            : null;
          createMessageBubble("user", msg.content, "", attInfo);
        } else {
          const bubble = createMessageBubble("assistant", msg.content, "");
          attachSearchSources(
            bubble.parentElement,
            msg.sources || [],
            Boolean(msg.searched_web)
          );
          attachMessageActions(bubble.parentElement, bubble, idx);
        }
      });
    }

    renderChatList();
    if (isMobileViewport()) {
      setMobileSidebarOpen(false);
    }
    userInput.focus();
  } catch (_) {
    showToast("Failed to load chat.");
  }
}

async function renameSavedChat(chat) {
  const nextTitle = window.prompt("Rename chat:", chat.title || "New Chat");
  if (nextTitle === null) return;
  const trimmed = nextTitle.trim();
  if (!trimmed) return;

  try {
    const resp = await fetch(`/chats/${encodeURIComponent(chat.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: trimmed }),
    });
    if (!resp.ok) {
      throw new Error("Could not rename chat.");
    }
    await loadChats();
  } catch (err) {
    showToast(err?.message || "Could not rename chat.");
  }
}

async function deleteSavedChat(chat) {
  if (!window.confirm(`Delete "${chat.title || "New Chat"}"?`)) {
    return;
  }
  try {
    const resp = await fetch(`/chats/${encodeURIComponent(chat.id)}`, {
      method: "DELETE",
    });
    if (!resp.ok) {
      throw new Error("Could not delete chat.");
    }
    if (currentChatId === chat.id) {
      resetChat();
    }
    await loadChats();
  } catch (err) {
    showToast(err?.message || "Could not delete chat.");
  }
}

async function streamChatToBubble(
  messagesPayload,
  assistantBubble,
  attachmentFile = null,
  options = {}
) {
  let assistantText = "";
  let savedAssistantId = null;
  let sources = [];
  let searchedWeb = false;
  activeController = new AbortController();

  let fetchOptions;
  if (attachmentFile) {
    const formData = new FormData();
    formData.append("messages", JSON.stringify(messagesPayload));
    if (currentChatId) {
      formData.append("chat_id", currentChatId);
    }
    formData.append("web_search", webSearchMode);
    formData.append("file", attachmentFile);
    fetchOptions = {
      method: "POST",
      body: formData,
      signal: activeController.signal,
    };
  } else {
    const bodyPayload = {
      messages: messagesPayload,
      web_search: webSearchMode,
    };
    if (currentChatId) {
      bodyPayload.chat_id = currentChatId;
    }
    if (options.retry) {
      bodyPayload.retry = true;
    }
    if (options.messageId) {
      bodyPayload.message_id = options.messageId;
    }
    fetchOptions = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyPayload),
      signal: activeController.signal,
    };
  }

  console.log("[Spark AI] Sending message | currentChatId =", currentChatId);

  const response = await fetch("/api/chat", fetchOptions);

  if (!response.ok || !response.body) {
    let errMsg = `Request failed (${response.status})`;
    try {
      const errData = await response.json();
      if (errData.error) errMsg = errData.error;
    } catch (_) {
      // Ignore JSON parse failure on non-JSON error responses.
    }
    throw new Error(errMsg);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";

    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line.startsWith("data:")) continue;

      const dataStr = line.slice(5).trim();
      if (!dataStr) continue;

      let eventData;
      try {
        eventData = JSON.parse(dataStr);
      } catch (_) {
        continue;
      }

      if (eventData.error) {
        throw new Error(eventData.error);
      }

      if (eventData.meta && eventData.meta.chat_id) {
        currentChatId = eventData.meta.chat_id;
        if (eventData.meta.user_message_id && conversationHistory.length > 0) {
          const lastUser = conversationHistory[conversationHistory.length - 1];
          if (lastUser.role === "user") {
            lastUser.id = eventData.meta.user_message_id;
          }
        }
      }

      if (eventData.done) {
        if (eventData.chat_id) {
          currentChatId = eventData.chat_id;
        }
        if (eventData.assistant_message_id) {
          savedAssistantId = eventData.assistant_message_id;
        }
        if (Array.isArray(eventData.sources)) {
          sources = eventData.sources;
        }
        searchedWeb = Boolean(eventData.searched_web);
      }

      if (eventData.token) {
        assistantText += eventData.token;
        assistantBubble.innerHTML = formatMessageText(assistantText);
        scrollToBottom();
      }
    }
  }

  console.log("[Spark AI] Response complete | currentChatId =", currentChatId);
  return {
    text: assistantText,
    assistantMessageId: savedAssistantId,
    sources,
    searchedWeb,
  };
}

async function retryResponse(row, assistantBubble, historyIndex) {
  if (isStreaming) return;
  if (isRecording) {
    stopVoiceInput(true);
  }
  stopSpeaking();

  const historyToSend = conversationHistory.slice(0, historyIndex);
  if (
    historyToSend.length === 0 ||
    historyToSend[historyToSend.length - 1].role !== "user"
  ) {
    showToast("Cannot find previous prompt to retry.");
    return;
  }

  const previousText = conversationHistory[historyIndex]?.content || "";
  const targetMessageId = conversationHistory[historyIndex]?.id || null;
  const existingBar = row.querySelector(".message-actions");
  if (existingBar) {
    existingBar.remove();
  }
  const existingSearch = row.querySelector(".search-meta");
  if (existingSearch) {
    existingSearch.remove();
  }

  setSendingState(true);
  assistantBubble.parentElement.classList.remove("error");
  assistantBubble.classList.add("streaming");
  assistantBubble.innerHTML = `<span class="regen-label">Regenerating...</span>`;

  let lastResult = null;
  try {
    lastResult = await streamChatToBubble(historyToSend, assistantBubble, null, {
      retry: true,
      messageId: targetMessageId,
    });
    if (lastResult.text) {
      conversationHistory[historyIndex].content = lastResult.text;
      if (lastResult.assistantMessageId) {
        conversationHistory[historyIndex].id = lastResult.assistantMessageId;
      }
      loadChats();
    } else {
      conversationHistory[historyIndex].content = previousText;
      assistantBubble.innerHTML = formatMessageText(previousText);
      showToast("No response received. Restored previous reply.");
    }
  } catch (err) {
    if (err.name === "AbortError") {
      return;
    }
    conversationHistory[historyIndex].content = previousText;
    assistantBubble.innerHTML = formatMessageText(previousText);
    showToast(err.message || "Could not regenerate response.");
  } finally {
    assistantBubble.classList.remove("streaming");
    activeController = null;
    setSendingState(false);
    if (conversationHistory[historyIndex]?.content) {
      if (lastResult && lastResult.text) {
        attachSearchSources(row, lastResult.sources, lastResult.searchedWeb);
      }
      attachMessageActions(row, assistantBubble, historyIndex);
    }
    userInput.focus();
  }
}

async function sendMessage(text) {
  if (isRecording) {
    stopVoiceInput(true);
  }
  stopSpeaking();
  setAttachMenuOpen(false);

  const rawTrimmed = text.trim();
  const attachment = pendingAttachment;
  if ((!rawTrimmed && !attachment) || isStreaming) {
    return;
  }

  const defaultPrompt =
    attachment && !rawTrimmed
      ? "Please analyze and describe this attachment."
      : rawTrimmed;

  const bubbleInfo = attachment
    ? {
        kind: attachment.kind,
        name: attachment.name,
        mediaUrl: attachment.previewUrl,
      }
    : null;
  if (bubbleInfo && bubbleInfo.mediaUrl) {
    sentMediaUrls.push(bubbleInfo.mediaUrl);
  }

  conversationHistory.push({ role: "user", content: defaultPrompt });
  createMessageBubble("user", rawTrimmed, "", bubbleInfo);

  clearPendingAttachment(false);
  userInput.value = "";
  autoResizeInput();
  setSendingState(true);

  const assistantBubble = createMessageBubble("assistant", "", "");
  const assistantRow = assistantBubble.parentElement;
  assistantBubble.classList.add("streaming");

  try {
    const result = await streamChatToBubble(
      conversationHistory,
      assistantBubble,
      attachment ? attachment.file : null
    );

    if (result.text) {
      conversationHistory.push({
        id: result.assistantMessageId,
        role: "assistant",
        content: result.text,
      });
      const assistantIndex = conversationHistory.length - 1;
      attachSearchSources(assistantRow, result.sources, result.searchedWeb);
      attachMessageActions(assistantRow, assistantBubble, assistantIndex);
      loadChats();
    } else {
      assistantBubble.textContent = "(No response received.)";
    }
  } catch (err) {
    if (err.name === "AbortError") {
      return;
    }
    assistantRow.classList.add("error");
    assistantBubble.textContent = err.message || "Something went wrong.";
    // Remove the unanswered user message so the next turn stays valid.
    if (
      conversationHistory.length > 0 &&
      conversationHistory[conversationHistory.length - 1].role === "user"
    ) {
      conversationHistory.pop();
    }
  } finally {
    assistantBubble.classList.remove("streaming");
    activeController = null;
    setSendingState(false);
    userInput.focus();
  }
}

function resetChat() {
  stopVoiceInput(true);
  stopSpeaking();
  clearVoiceStatus();
  clearPendingAttachment(true);
  setAttachMenuOpen(false);
  sentMediaUrls.forEach((url) => URL.revokeObjectURL(url));
  sentMediaUrls = [];
  if (activeController) {
    activeController.abort();
    activeController = null;
  }
  currentChatId = null;
  conversationHistory = [];
  chatMessages.innerHTML = "";
  chatMessages.appendChild(welcomeScreen);
  renderChatList();
  if (isMobileViewport()) {
    setMobileSidebarOpen(false);
  }
  setSendingState(false);
  userInput.value = "";
  autoResizeInput();
  userInput.focus();
}

chatForm.addEventListener("submit", (event) => {
  event.preventDefault();
  sendMessage(userInput.value);
});

userInput.addEventListener("input", autoResizeInput);

userInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendMessage(userInput.value);
  }
});

micBtn.addEventListener("click", startVoiceInput);
webSearchBtn.addEventListener("click", cycleWebSearchMode);
newChatBtn.addEventListener("click", resetChat);
sidebarNewChatBtn.addEventListener("click", resetChat);
sidebarToggleBtn.addEventListener("click", toggleSidebar);
sidebarBackdrop.addEventListener("click", () => setMobileSidebarOpen(false));

loadChats();
userInput.focus();

window.addEventListener("focus", () => {
  if (!userInput.disabled && document.activeElement === document.body) {
    userInput.focus();
  }
});

attachBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  if (isStreaming) return;
  setAttachMenuOpen(attachMenu.hidden);
});

attachMenu.addEventListener("click", (event) => {
  const item = event.target.closest(".attach-menu-item");
  if (!item) return;
  const action = item.getAttribute("data-action");
  setAttachMenuOpen(false);
  if (action === "photo") photoInput.click();
  else if (action === "video") videoInput.click();
  else if (action === "file") fileInput.click();
  else if (action === "avatar") avatarInput.click();
});

photoInput.addEventListener("change", () => {
  selectAttachment(photoInput.files[0], "photo");
  photoInput.value = "";
});

videoInput.addEventListener("change", () => {
  selectAttachment(videoInput.files[0], "video");
  videoInput.value = "";
});

fileInput.addEventListener("change", () => {
  selectAttachment(fileInput.files[0], "file");
  fileInput.value = "";
});

avatarInput.addEventListener("change", () => {
  saveCustomAvatar(avatarInput.files[0]);
  avatarInput.value = "";
});

document.addEventListener("click", (event) => {
  if (!attachMenu.hidden && !attachWrap.contains(event.target)) {
    setAttachMenuOpen(false);
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !attachMenu.hidden) {
    setAttachMenuOpen(false);
  }
});

document.querySelectorAll(".chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    const promptText = chip.getAttribute("data-prompt") || "";
    sendMessage(promptText);
  });
});
