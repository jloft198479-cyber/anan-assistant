(() => {
  "use strict";

  const $ = (selector) => document.querySelector(selector);
  const FRAME_MS = 40;

  const state = {
    ready: false,
    page: 1,
    pageCount: 1,
    busy: false,
    listening: false,
    starting: false,
    stopRequested: false,
    captionTimer: 0,
    pageSeq: 0,
    character: "hamster",
  };

  const el = {
    title: $("#lesson-title"),
    pageIndicator: $("#page-indicator"),
    modeBadge: $("#mode-badge"),
    stage: $("#stage"),
    paper: $("#slide-paper"),
    image: $("#slide-image"),
    text: $("#slide-text"),
    loading: $("#loading"),
    loadingText: $("#loading-text"),
    captions: $("#captions"),
    question: $("#question-line"),
    caption: $("#caption-text"),
    refs: $("#refs"),
    avatar: $("#avatar"),
    avatarWrap: $("#avatar-wrap"),
    avatarImage: $("#avatar-image"),
    avatarEyes: $("#avatar-eyes"),
    avatarMouth: $("#avatar-mouth"),
    avatarStatus: $("#avatar-status"),
    mic: $("#mic"),
    micZone: $("#mic-zone"),
    micHint: $("#mic-hint"),
    textBtn: $("#btn-text"),
    characterBtn: $("#btn-character"),
    fullscreenBtn: $("#btn-fullscreen"),
    composer: $("#composer"),
    composerInput: $("#composer-input"),
    composerSend: $("#composer-send"),
    toast: $("#toast"),
    hint: $("#hint"),
    mouth: $("#mouth"),
  };

  const mouth = {
    active: false,
    start: 0,
    levels: [],
    raf: 0,
    idleTimer: 0,
  };

  const STATUS_TEXT = {
    idle: "",
    listening: "在听…",
    transcribing: "识别中…",
    thinking: "想一想…",
    speaking: "讲解中",
  };

  const CHARACTERS = [
    { id: "hamster", name: "土拨鼠助教" },
    { id: "default", name: "默认同学" },
  ];

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function applyCharacter(id, notify) {
    const next = CHARACTERS.find((item) => item.id === id) || CHARACTERS[0];
    state.character = next.id;
    document.body.dataset.character = next.id;
    try {
      localStorage.setItem("dh-character", next.id);
    } catch (error) {
      void error;
    }
    if (el.characterBtn) {
      el.characterBtn.title = "当前：" + next.name + "，点一下切换";
    }
    setMouth(0);
    if (notify) toast("已换成" + next.name);
  }

  function init() {
    if (state.ready) return;
    if (!api()) return;
    state.ready = true;
    bindUi();
    bindKeys();
    startBlinkLoop();
    let saved = "hamster";
    try {
      saved = localStorage.getItem("dh-character") || "hamster";
    } catch (error) {
      void error;
    }
    applyCharacter(saved, false);
    window.setTimeout(() => el.hint.classList.add("fade"), 9000);

    api()
      .get_bootstrap()
      .then((info) => {
        state.page = info.page || 1;
        state.pageCount = info.page_count || 1;
        el.title.textContent = info.title || "未命名课件";
        el.modeBadge.textContent = "在线";
        el.modeBadge.className = "badge badge-live";
        el.modeBadge.title = "正在调用阿里云服务";
        if (Array.isArray(info.warnings) && info.warnings.length) {
          toast("导入提示：" + info.warnings.slice(0, 2).join("；"));
        }
        return gotoPage(state.page, true);
      })
      .catch((error) => {
        fatal("课件加载失败：" + String(error));
      });
  }

  function fatal(message) {
    el.loading.classList.remove("hidden");
    el.loadingText.textContent = message;
    el.loadingText.style.color = "#ffb4b4";
  }

  function applyPage(data) {
    if (!data) return;
    state.page = data.page;
    state.pageCount = data.page_count;
    el.pageIndicator.textContent = data.page + " / " + data.page_count;

    if (data.image) {
      el.image.src = data.image;
      el.image.classList.remove("hidden");
      el.text.classList.add("hidden");
    } else {
      el.text.textContent = data.text || "（这一页没有可显示的内容）";
      el.text.classList.remove("hidden");
      el.image.classList.add("hidden");
    }
    el.loading.classList.add("hidden");
    el.paper.classList.remove("switching");
  }

  async function gotoPage(index, force) {
    if (!api()) return;
    if (!force && (index < 1 || index > state.pageCount)) return;
    const seq = ++state.pageSeq;
    el.paper.classList.add("switching");
    try {
      const data = await api().goto_page(index);
      if (seq !== state.pageSeq) return;
      applyPage(data);
    } catch (error) {
      if (seq === state.pageSeq) {
        el.paper.classList.remove("switching");
        toast("翻页失败：" + String(error), true);
      }
    }
  }

  function bindUi() {
    el.mic.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      startTalk();
    });
    el.mic.addEventListener("contextmenu", (event) => event.preventDefault());
    window.addEventListener("pointerup", stopTalk);
    window.addEventListener("pointercancel", stopTalk);
    window.addEventListener("blur", stopTalk);

    el.textBtn.addEventListener("click", openComposer);
    el.characterBtn.addEventListener("click", () => {
      const index = CHARACTERS.findIndex((item) => item.id === state.character);
      const next = CHARACTERS[(index + 1) % CHARACTERS.length];
      applyCharacter(next.id, true);
    });
    el.fullscreenBtn.addEventListener("click", () => api().toggle_fullscreen());
    el.composerSend.addEventListener("click", submitComposer);
    el.composerInput.addEventListener("keydown", (event) => {
      event.stopPropagation();
      if (event.key === "Enter") submitComposer();
      if (event.key === "Escape") closeComposer();
    });

    let lastTap = 0;
    el.avatarWrap.addEventListener("click", () => {
      const now = Date.now();
      if (now - lastTap < 350) {
        el.avatarWrap.classList.toggle("mini");
        lastTap = 0;
      } else {
        lastTap = now;
      }
    });
  }

  function bindKeys() {
    document.addEventListener("keydown", (event) => {
      const tag = (event.target && event.target.tagName ? event.target.tagName : "").toLowerCase();
      const typing = tag === "input" || tag === "textarea";
      if (typing) {
        if (event.key === "Escape") closeComposer();
        return;
      }

      switch (event.key) {
        case "PageDown":
        case "ArrowRight":
        case "]":
          event.preventDefault();
          if (!event.repeat) gotoPage(state.page + 1);
          break;
        case "PageUp":
        case "ArrowLeft":
        case "[":
          event.preventDefault();
          if (!event.repeat) gotoPage(state.page - 1);
          break;
        case " ":
          event.preventDefault();
          if (!event.repeat) gotoPage(state.page + 1);
          break;
        case "f":
        case "F":
          event.preventDefault();
          api().toggle_fullscreen();
          break;
        case "t":
        case "T":
          event.preventDefault();
          openComposer();
          break;
        case "v":
        case "V":
          event.preventDefault();
          if (!event.repeat) startTalk();
          break;
        case "Escape":
          if (state.listening || state.starting) stopTalk();
          closeComposer();
          break;
        default:
          break;
      }
    });

    document.addEventListener("keyup", (event) => {
      if (event.key === "v" || event.key === "V") stopTalk();
    });
  }

  function startBlinkLoop() {
    const schedule = () => {
      window.setTimeout(() => {
        const targets = [el.avatar, el.avatarImage].filter(Boolean);
        if (!targets.some((target) => target.classList.contains("listening"))) {
          targets.forEach((target) => target.classList.add("blink"));
          window.setTimeout(
            () => targets.forEach((target) => target.classList.remove("blink")),
            140
          );
        }
        schedule();
      }, 2400 + Math.random() * 3200);
    };
    schedule();
  }

  function setMicHint(text, recording) {
    el.micHint.textContent = text;
    el.micHint.classList.toggle("recording", Boolean(recording));
  }

  async function startTalk() {
    if (!api() || state.listening || state.starting) return;
    closeComposer();
    state.starting = true;
    state.stopRequested = false;
    setMicHint("正在打开麦克风…", true);
    try {
      const result = await api().start_listening();
      state.starting = false;
      if (!result || !result.ok) {
        setMicHint("按住说话", false);
        if (result && result.message) toast(result.message, true);
        return;
      }
      state.listening = true;
      el.mic.classList.add("recording");
      setAvatar("listening");
      setStatus("listening", "松开结束");
      setMicHint("松开结束", true);
      if (state.stopRequested) stopTalk();
    } catch (error) {
      state.starting = false;
      setMicHint("按住说话", false);
      toast("麦克风启动失败：" + String(error), true);
    }
  }

  async function stopTalk() {
    if (!api()) return;
    if (state.starting) {
      state.stopRequested = true;
      return;
    }
    if (!state.listening) return;
    state.listening = false;
    el.mic.classList.remove("recording");
    el.mic.style.setProperty("--level", "0");
    setAvatar("idle");
    setStatus("transcribing", "识别中…");
    setMicHint("识别中…", false);
    try {
      await api().stop_listening();
    } catch (error) {
      toast("识别失败：" + String(error), true);
      setMicHint("按住说话", false);
      setStatus("idle", "");
    }
  }

  function openComposer() {
    el.composer.classList.remove("hidden");
    el.composerInput.focus();
    el.composerInput.select();
  }

  function closeComposer() {
    el.composer.classList.add("hidden");
    el.composerInput.blur();
  }

  function submitComposer() {
    const text = el.composerInput.value.trim();
    if (!text || !api()) return;
    el.composerInput.value = "";
    closeComposer();
    api()
      .ask_text(text)
      .then((result) => {
        if (result && result.ok === false && result.message) toast(result.message, true);
      })
      .catch((error) => toast("提问失败：" + String(error), true));
  }

  function setStatus(kind, text) {
    if (text) {
      el.avatarStatus.textContent = text;
      el.avatarStatus.classList.add("show");
    } else {
      el.avatarStatus.classList.remove("show");
    }
    if (kind === "idle") setAvatar("idle");
  }

  function setAvatar(mode) {
    for (const target of [el.avatar, el.avatarImage]) {
      target.classList.remove("idle", "thinking", "speaking", "listening");
      if (mode) target.classList.add(mode);
    }
    if (mode !== "idle" && STATUS_TEXT[mode]) {
      el.avatarStatus.textContent = STATUS_TEXT[mode];
      el.avatarStatus.classList.add("show");
    }
  }

  function setCaption(text) {
    window.clearTimeout(state.captionTimer);
    el.captions.classList.remove("hidden");
    el.caption.textContent = text;
  }

  function clearCaptionSoon(delay = 9000) {
    window.clearTimeout(state.captionTimer);
    state.captionTimer = window.setTimeout(() => {
      el.captions.classList.add("hidden");
      el.refs.textContent = "";
    }, delay);
  }

  function setRefs(items) {
    if (!Array.isArray(items) || !items.length) {
      el.refs.textContent = "";
      return;
    }
    const labels = items.slice(0, 3).map((item) => {
      const page = item.page ? "P" + item.page : item.source || "";
      return page;
    });
    el.refs.textContent = "参考 " + labels.filter(Boolean).join(" · ");
  }

  function setQuestion(text) {
    el.question.textContent = text ? "问：" + text : "";
  }

  function toast(message, isError) {
    el.toast.textContent = message;
    el.toast.classList.remove("hidden");
    el.toast.classList.toggle("error", Boolean(isError));
    window.clearTimeout(toast.timer);
    toast.timer = window.setTimeout(() => el.toast.classList.add("hidden"), isError ? 6000 : 3800);
  }

  function setMouth(level) {
    const value = Math.max(0, Math.min(1, level || 0));
    if (el.avatarImage) {
      el.avatarImage.classList.toggle("mouth-open", value > 0.18);
    }
    el.mouth.setAttribute("ry", (2.8 + value * 6.4).toFixed(2));
    el.mouth.setAttribute("rx", (10.5 + value * 1.6).toFixed(2));
  }

  function startMouth(levels, durationMs) {
    if (!Array.isArray(levels) || !levels.length) return;
    const now = performance.now();
    const previousEnd = mouth.start + mouth.levels.length * FRAME_MS;
    if (!mouth.active || now > previousEnd + 80) {
      mouth.start = now;
      mouth.levels = levels.slice();
    } else {
      const gap = Math.max(0, Math.floor((now - previousEnd) / FRAME_MS));
      mouth.levels = mouth.levels.concat(new Array(gap).fill(0), levels);
    }
    mouth.active = true;
    window.clearTimeout(mouth.idleTimer);
    setAvatar("speaking");
    setStatus("speaking", "讲解中");
    if (!mouth.raf) mouth.raf = requestAnimationFrame(tickMouth);
    void durationMs;
  }

  function tickMouth() {
    mouth.raf = 0;
    if (!mouth.active) return;
    const elapsed = performance.now() - mouth.start;
    const index = Math.floor(elapsed / FRAME_MS);
    if (index < mouth.levels.length) {
      setMouth(mouth.levels[index]);
      mouth.raf = requestAnimationFrame(tickMouth);
      return;
    }
    setMouth(0);
    if (elapsed > mouth.levels.length * FRAME_MS + 220) {
      stopMouth();
      return;
    }
    mouth.raf = requestAnimationFrame(tickMouth);
  }

  function stopMouth(immediate) {
    mouth.active = false;
    if (mouth.raf) {
      cancelAnimationFrame(mouth.raf);
      mouth.raf = 0;
    }
    setMouth(0);
    window.clearTimeout(mouth.idleTimer);
    mouth.idleTimer = window.setTimeout(
      () => {
        if (!mouth.active && !state.listening) {
          setAvatar("idle");
          setStatus("idle", "");
          if (!state.busy) clearCaptionSoon(1200);
        }
      },
      immediate ? 0 : 240
    );
  }

  function onEvent(event) {
    if (!event || !event.type) return;
    switch (event.type) {
      case "turn_start":
        state.busy = true;
        setQuestion(event.question);
        setCaption("");
        setRefs([]);
        setAvatar("thinking");
        setStatus("thinking", "想一想…");
        setMicHint("按住说话", false);
        break;
      case "answer_delta":
        if (!mouth.active) setCaption(event.text);
        break;
      case "sentence":
        setCaption(event.text);
        break;
      case "citations":
        setRefs(event.items);
        break;
      case "audio_start":
        startMouth(event.levels, event.duration_ms);
        break;
      case "audio_stop":
        stopMouth(true);
        break;
      case "audio_error":
        toast(event.message, true);
        break;
      case "turn_end":
        state.busy = false;
        if (!mouth.active) {
          setAvatar("idle");
          setStatus("idle", "");
        }
        if (event.spoken) setCaption(event.spoken);
        clearCaptionSoon();
        break;
      case "interrupted":
        state.busy = false;
        stopMouth(true);
        setStatus("idle", "");
        setMicHint("按住说话", false);
        break;
      case "status":
        applyStatus(event.state);
        break;
      case "mic_level":
        el.mic.style.setProperty("--level", String(event.value || 0));
        break;
      case "error":
        toast(event.message, true);
        state.busy = false;
        stopMouth(true);
        setStatus("idle", "");
        setMicHint("按住说话", false);
        break;
      case "notice":
        toast(event.message);
        if (!state.listening && !state.starting) setMicHint("按住说话", false);
        break;
      default:
        break;
    }
  }

  function applyStatus(kind) {
    switch (kind) {
      case "listening":
        setAvatar("listening");
        setStatus("listening", "在听…");
        setMicHint("松开结束", true);
        break;
      case "transcribing":
        setAvatar("thinking");
        setStatus("transcribing", "识别中…");
        setMicHint("识别中…", false);
        break;
      case "thinking":
        setAvatar("thinking");
        setStatus("thinking", "想一想…");
        setMicHint("按住说话", false);
        break;
      default:
        if (!mouth.active) {
          setAvatar("idle");
          setStatus("idle", "");
        }
        setMicHint("按住说话", false);
        break;
    }
  }

  window.dh = { onEvent };

  if (api()) {
    init();
  } else {
    window.addEventListener("pywebviewready", init);
    window.setTimeout(() => {
      if (!state.ready) fatal("界面没有连上程序内核，请重新启动。");
    }, 8000);
  }
})();
