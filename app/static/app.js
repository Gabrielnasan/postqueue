(() => {
  const MONTHS_PT = [
    "Janeiro",
    "Fevereiro",
    "Março",
    "Abril",
    "Maio",
    "Junho",
    "Julho",
    "Agosto",
    "Setembro",
    "Outubro",
    "Novembro",
    "Dezembro",
  ];
  const MONTHS_SHORT_PT = [
    "jan",
    "fev",
    "mar",
    "abr",
    "mai",
    "jun",
    "jul",
    "ago",
    "set",
    "out",
    "nov",
    "dez",
  ];
  const WEEKDAYS_FULL_PT = [
    "Domingo",
    "Segunda-feira",
    "Terça-feira",
    "Quarta-feira",
    "Quinta-feira",
    "Sexta-feira",
    "Sábado",
  ];
  const WEEKDAYS_MONO_PT = ["DOM", "SEG", "TER", "QUA", "QUI", "SEX", "SÁB"];

  const ART_THEMES = [
    {
      bg: "linear-gradient(135deg, #4b0704 0%, #8f1a0a 52%, #f34620 100%)",
      headline: "Pequenos hábitos.",
      sub: "GRANDES RESULTADOS",
    },
    {
      bg: "linear-gradient(135deg, #d2b48c 0%, #9b7e58 55%, #30281f 100%)",
      headline: "Bastidores.",
      sub: "ESTÚDIO",
    },
    {
      bg: "linear-gradient(135deg, #07388a 0%, #245ca8 50%, #cfc1a7 100%)",
      headline: "Perspectiva.",
      sub: "ARQUITETURA",
    },
    {
      bg: "linear-gradient(135deg, #07190d 0%, #14634c 60%, #4b9445 100%)",
      headline: "Criação.",
      sub: "REELS",
    },
  ];

  const DRAFTS_KEY = "postqueue_drafts_v1";

  const state = {
    view: "dashboard",
    demoMode: new URLSearchParams(window.location.search).get("demo") === "1",
    accounts: [],
    posts: [],
    localMedia: [],
    systemStatus: null,
    drafts: [],
    selectedAccountId: "",
    calendarMonth: new Date(new Date().getFullYear(), new Date().getMonth(), 1),
    calendarMode: "month",
    calendarAccountFilter: "all",
    queueStatusFilter: "all",
    queueAccountFilter: "all",
    queuePage: 1,
    composer: {
      accountId: "",
      mode: "single",
      mediaUrl: "",
      caption: "",
      date: toLocalDateInput(new Date(Date.now() + 86400000)),
      time: "18:00",
      publishNow: false,
      batchUrlsText: "",
      intervalMinutes: 1440,
      skipAlreadyScheduled: true,
      folderSubfolder: "",
      folderSort: "name",
      useSidecarCaptions: true,
      batchLimit: 20,
      previewObjectUrl: "",
      uploading: false,
    },
  };

  function toLocalDateInput(date) {
    const y = date.getFullYear();
    const m = String(date.getMonth() + 1).padStart(2, "0");
    const d = String(date.getDate()).padStart(2, "0");
    return `${y}-${m}-${d}`;
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function pad2(n) {
    return String(Math.max(0, Number(n) || 0)).padStart(2, "0");
  }

  function firstLineTitle(caption, fallback = "Reel sem legenda") {
    const raw = (caption || "").trim();
    if (!raw) return fallback;
    const line = raw.split(/\r?\n/)[0].trim();
    return line.length > 42 ? `${line.slice(0, 40)}…` : line;
  }

  function artForId(id) {
    let hash = 0;
    const str = String(id || "0");
    for (let i = 0; i < str.length; i += 1) {
      hash = (hash * 31 + str.charCodeAt(i)) >>> 0;
    }
    return ART_THEMES[hash % ART_THEMES.length];
  }

  const IG_ICON_SVG = `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2.2" y="2.2" width="11.6" height="11.6" rx="3.2" stroke="currentColor" stroke-width="1.35"/><circle cx="8" cy="8" r="2.6" stroke="currentColor" stroke-width="1.35"/><circle cx="11.3" cy="4.7" r="0.75" fill="currentColor"/></svg>`;

  function splitCoverLines(text) {
    const words = firstLineTitle(text, "Reel").replace(/[—–-].*$/, "").trim().split(/\s+/);
    const lines = [];
    let current = "";
    for (const word of words) {
      const candidate = current ? `${current} ${word}` : word;
      if (candidate.length <= 13) {
        current = candidate;
      } else {
        if (current) lines.push(current);
        current = word.slice(0, 14);
        if (lines.length === 1) break;
      }
    }
    if (current && lines.length < 2) lines.push(current);
    return lines.length ? lines : ["Reel"];
  }

  function renderThumbSvgDataUrl(id, caption) {
    const theme = artForId(id);
    const lines = splitCoverLines(caption);
    const line1 = lines[0] || "";
    const line2 = lines[1] || "";
    const subY = line2 ? 124 : 94;
    const svg = `
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 320">
        <defs>
          <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="${theme.bg.match(/#[0-9a-f]{6}/gi)?.[0] || "#20211d"}"/>
            <stop offset="55%" stop-color="${theme.bg.match(/#[0-9a-f]{6}/gi)?.[1] || "#7a2c18"}"/>
            <stop offset="100%" stop-color="${theme.bg.match(/#[0-9a-f]{6}/gi)?.[2] || "#f34620"}"/>
          </linearGradient>
        </defs>
        <rect width="320" height="320" fill="url(#g)"/>
        <circle cx="250" cy="245" r="88" fill="rgba(255,255,255,0.1)"/>
        <circle cx="230" cy="235" r="56" fill="rgba(243,70,32,0.28)"/>
        <text x="24" y="64" fill="#ffffff" font-family="Inter,sans-serif" font-weight="800" font-size="30" letter-spacing="-0.8">${escapeHtml(line1)}</text>
        ${line2 ? `<text x="24" y="96" fill="#ffffff" font-family="Inter,sans-serif" font-weight="800" font-size="30" letter-spacing="-0.8">${escapeHtml(line2)}</text>` : ""}
        <text x="24" y="${subY}" fill="rgba(255,255,255,0.78)" font-family="monospace" font-size="11" letter-spacing="2">${escapeHtml(theme.sub)}</text>
      </svg>
    `.trim();
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  }

  function formatKickerDate(date) {
    const dayName = WEEKDAYS_FULL_PT[date.getDay()].toUpperCase();
    const day = date.getDate();
    const month = MONTHS_PT[date.getMonth()].toUpperCase();
    return `${dayName}, ${day} DE ${month} DE ${date.getFullYear()}`;
  }

  function formatShortDateTime(isoString) {
    const dt = new Date(isoString);
    if (Number.isNaN(dt.getTime())) return "—";
    const day = pad2(dt.getDate());
    const mon = MONTHS_SHORT_PT[dt.getMonth()];
    const hh = pad2(dt.getHours());
    const mm = pad2(dt.getMinutes());
    return `${day} ${mon}  ${hh}:${mm}`;
  }

  function formatTimeOnly(isoString) {
    const dt = new Date(isoString);
    if (Number.isNaN(dt.getTime())) return "00:00";
    return `${pad2(dt.getHours())}:${pad2(dt.getMinutes())}`;
  }

  function isSameDay(a, b) {
    return (
      a.getFullYear() === b.getFullYear() &&
      a.getMonth() === b.getMonth() &&
      a.getDate() === b.getDate()
    );
  }

  function isTomorrow(target, now) {
    const tmr = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
    return isSameDay(target, tmr);
  }

  function formatUpcomingChip(isoString) {
    const dt = new Date(isoString);
    const now = new Date();
    const hhmm = formatTimeOnly(isoString);
    if (isSameDay(dt, now)) {
      return { text: `HOJE  ${hhmm}`, today: true };
    }
    if (isTomorrow(dt, now)) {
      return { text: `AMANHÃ  ${hhmm}`, today: false };
    }
    const day = pad2(dt.getDate());
    const mon = MONTHS_SHORT_PT[dt.getMonth()].toUpperCase();
    return { text: `${day} ${mon}  ${hhmm}`, today: false };
  }

  function statusPillHtml(postStatus) {
    const map = {
      scheduled: { cls: "pill-scheduled", label: "Agendado" },
      processing: { cls: "pill-processing", label: "Processando" },
      published: { cls: "pill-published", label: "Publicado" },
      failed: { cls: "pill-failed", label: "Falhou" },
      cancelled: { cls: "pill-cancelled", label: "Cancelado" },
    };
    const info = map[postStatus] || { cls: "pill-cancelled", label: postStatus };
    return `<span class="pill ${info.cls}"><span class="pill-dot"></span>${escapeHtml(info.label)}</span>`;
  }

  function buildDemoData() {
    const now = new Date();
    const atOffset = (days, hour, minute) => {
      const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + days, hour, minute, 0);
      return d.toISOString();
    };
    const acc1 = {
      id: "11111111-1111-4111-8111-111111111111",
      ig_user_id: "178414000001",
      username: "meuestudio",
      account_type: "creator",
      token_expires_at: atOffset(48, 12, 0),
      created_at: atOffset(-12, 10, 0),
      updated_at: atOffset(0, 11, 42),
    };
    const acc2 = {
      id: "22222222-2222-4222-8222-222222222222",
      ig_user_id: "178414000002",
      username: "cortes.ia",
      account_type: "business",
      token_expires_at: atOffset(54, 15, 0),
      created_at: atOffset(-8, 9, 30),
      updated_at: atOffset(0, 11, 42),
    };

    const posts = [
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
        account_id: acc1.id,
        media_url: "https://cdn.postqueue.local/reels/inspiracao-domingo.mp4",
        caption: "Inspiração de domingo — Como organizar roteiros curtos para IA #reels #producao",
        scheduled_at: atOffset(-2, 10, 0),
        status: "failed",
        published_media_id: null,
        permalink: null,
        created_at: atOffset(-5, 9, 0),
        updated_at: atOffset(-2, 10, 2),
        latest_attempt_status_code: "ERROR",
        latest_attempt_error: "Media download timeout while fetching video_url (code=2207006)",
        latest_attempt_at: atOffset(-2, 10, 2),
      },
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2",
        account_id: acc1.id,
        media_url: "https://cdn.postqueue.local/reels/pequenos-habitos.mp4",
        caption: "Pequenos hábitos, grandes resultados.\n\nQue tal começar a semana com uma ideia nova? #criatividade #produtividade #conteúdo",
        scheduled_at: atOffset(0, 18, 0),
        status: "scheduled",
        published_media_id: null,
        permalink: null,
        created_at: atOffset(-3, 14, 0),
        updated_at: atOffset(-3, 14, 0),
        latest_attempt_status_code: null,
        latest_attempt_error: null,
        latest_attempt_at: null,
      },
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3",
        account_id: acc1.id,
        media_url: "https://cdn.postqueue.local/reels/bastidores-estudio.mp4",
        caption: "Bastidores do estúdio — Setup de gravação e iluminação minimalista",
        scheduled_at: atOffset(1, 12, 30),
        status: "scheduled",
        published_media_id: null,
        permalink: null,
        created_at: atOffset(-2, 16, 0),
        updated_at: atOffset(-2, 16, 0),
        latest_attempt_status_code: null,
        latest_attempt_error: null,
        latest_attempt_at: null,
      },
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4",
        account_id: acc2.id,
        media_url: "https://cdn.postqueue.local/reels/nova-perspectiva.mp4",
        caption: "Uma nova perspectiva sobre cortes automáticos",
        scheduled_at: atOffset(2, 9, 0),
        status: "scheduled",
        published_media_id: null,
        permalink: null,
        created_at: atOffset(-2, 17, 0),
        updated_at: atOffset(-2, 17, 0),
        latest_attempt_status_code: null,
        latest_attempt_error: null,
        latest_attempt_at: null,
      },
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa5",
        account_id: acc1.id,
        media_url: "https://cdn.postqueue.local/reels/dicas-criacao.mp4",
        caption: "Dicas de criação para manter consistência sem pagar assinatura",
        scheduled_at: atOffset(3, 19, 0),
        status: "scheduled",
        published_media_id: null,
        permalink: null,
        created_at: atOffset(-1, 11, 0),
        updated_at: atOffset(-1, 11, 0),
        latest_attempt_status_code: null,
        latest_attempt_error: null,
        latest_attempt_at: null,
      },
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa6",
        account_id: acc1.id,
        media_url: "https://cdn.postqueue.local/reels/planejamento.mp4",
        caption: "Planejamento criativo da semana",
        scheduled_at: atOffset(-1, 14, 0),
        status: "published",
        published_media_id: "179900001234",
        permalink: "https://www.instagram.com/reel/DEMO123/",
        created_at: atOffset(-4, 10, 0),
        updated_at: atOffset(-1, 14, 1),
        latest_attempt_status_code: "PUBLISHED",
        latest_attempt_error: null,
        latest_attempt_at: atOffset(-1, 14, 1),
      },
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa7",
        account_id: acc2.id,
        media_url: "https://cdn.postqueue.local/reels/processo.mp4",
        caption: "Processo criativo no estúdio",
        scheduled_at: atOffset(-4, 15, 0),
        status: "published",
        published_media_id: "179900001230",
        permalink: "https://www.instagram.com/reel/DEMO120/",
        created_at: atOffset(-6, 10, 0),
        updated_at: atOffset(-4, 15, 1),
        latest_attempt_status_code: "PUBLISHED",
        latest_attempt_error: null,
        latest_attempt_at: atOffset(-4, 15, 1),
      },
      {
        id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa8",
        account_id: acc1.id,
        media_url: "https://cdn.postqueue.local/reels/no-estudio.mp4",
        caption: "No estúdio: fluxo completo com FastAPI",
        scheduled_at: atOffset(-3, 11, 20),
        status: "published",
        published_media_id: "179900001228",
        permalink: "https://www.instagram.com/reel/DEMO118/",
        created_at: atOffset(-5, 10, 0),
        updated_at: atOffset(-3, 11, 21),
        latest_attempt_status_code: "PUBLISHED",
        latest_attempt_error: null,
        latest_attempt_at: atOffset(-3, 11, 21),
      },
    ];

    const demoSystemStatus = {
      version: "0.1.0",
      app_env: "development",
      storage_backend: "local",
      media_cleanup_policy: "none",
      max_upload_mb: 300,
      meta_api_version: "v22.0",
      checked_at: now.toISOString(),
      overall_status: "operational",
      services: [
        { id: "api", name: "API do Postqueue", technology: "FastAPI", status: "operational", detail: "Respondendo" },
        { id: "worker", name: "Worker de publicação", technology: "Celery", status: "operational", detail: "Respondendo" },
        { id: "database", name: "Banco de dados", technology: "PostgreSQL", status: "operational", detail: "Respondendo" },
        { id: "meta", name: "Integração com a Meta", technology: "Graph API", status: "operational", detail: "Respondendo" },
      ],
      queue_counts: { scheduled: 4, processing: 0, published: 3, failed: 1, cancelled: 0, total: 8 },
      accounts_count: 2,
    };

    return { accounts: [acc1, acc2], posts, systemStatus: demoSystemStatus };
  }

  function loadDrafts() {
    try {
      const parsed = JSON.parse(localStorage.getItem(DRAFTS_KEY) || "[]");
      state.drafts = Array.isArray(parsed) ? parsed : [];
    } catch {
      state.drafts = [];
    }
  }

  function persistDrafts() {
    try {
      localStorage.setItem(DRAFTS_KEY, JSON.stringify(state.drafts));
    } catch {
      // Ignore storage quota errors
    }
  }

  function showToast(message, isError = false) {
    const root = document.getElementById("toast-root");
    const el = document.createElement("div");
    el.className = `toast${isError ? " error" : ""}`;
    el.textContent = message;
    root.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function apiJson(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await resp.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { detail: text };
    }
    if (!resp.ok) {
      const detail = (data && (data.detail || data.message)) || `HTTP ${resp.status}`;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  async function loadAllData() {
    loadDrafts();
    if (state.demoMode) {
      const demo = buildDemoData();
      state.accounts = demo.accounts;
      state.posts = demo.posts;
      state.systemStatus = demo.systemStatus;
      if (!state.selectedAccountId && state.accounts[0]) {
        state.selectedAccountId = state.accounts[0].id;
      }
      if (!state.composer.accountId && state.accounts[0]) {
        state.composer.accountId = state.accounts[0].id;
      }
      render();
      return;
    }

    const statusResp = await apiJson("/system/status").catch(() => null);
    state.systemStatus = statusResp;

    const dbSvc = statusResp?.services?.find((s) => s.id === "database");
    const dbUp = dbSvc ? dbSvc.status === "operational" : true;

    if (dbUp) {
      const [accounts, posts] = await Promise.all([
        apiJson("/auth/accounts").catch(() => []),
        apiJson("/posts?limit=200").catch(() => []),
      ]);
      state.accounts = Array.isArray(accounts) ? accounts : [];
      state.posts = Array.isArray(posts) ? posts : [];
    } else {
      state.accounts = [];
      state.posts = [];
    }

    if (statusResp?.storage_backend === "local") {
      state.localMedia = await apiJson("/media/local").catch(() => []);
    } else {
      state.localMedia = [];
    }

    if (!state.selectedAccountId && state.accounts[0]) {
      state.selectedAccountId = state.accounts[0].id;
    }
    if (!state.composer.accountId && state.accounts[0]) {
      state.composer.accountId = state.accounts[0].id;
    }
    render();
  }

  function getAccountMap() {
    const map = new Map();
    for (const acc of state.accounts) {
      map.set(acc.id, acc);
    }
    return map;
  }

  function renderSidebarState() {
    const activeAccount =
      state.accounts.find((a) => a.id === state.selectedAccountId) || state.accounts[0] || null;
    const avatarEl = document.getElementById("workspace-avatar");
    const titleEl = document.getElementById("workspace-title");
    const subEl = document.getElementById("workspace-subtitle");

    if (activeAccount) {
      avatarEl.textContent = activeAccount.username.slice(0, 2).toUpperCase();
      titleEl.textContent = `@${activeAccount.username}`;
      subEl.textContent = activeAccount.account_type === "business" ? "Business" : "Creator";
    } else {
      avatarEl.textContent = "PQ";
      titleEl.textContent = "Postqueue";
      subEl.textContent = "Instagram Reels";
    }

    document.querySelectorAll("[data-nav]").forEach((el) => {
      el.classList.toggle("active", el.getAttribute("data-nav") === state.view);
    });

    const overall = state.systemStatus?.overall_status || "degraded";
    const version = state.systemStatus?.version || "0.1.0";
    const dot = document.getElementById("sidebar-status-dot");
    dot.className = `status-dot ${overall === "operational" ? "operational" : "degraded"}`;
    document.getElementById("sidebar-status-title").textContent =
      overall === "operational" ? "Sistema online" : "Sistema degradado";
    document.getElementById("sidebar-status-sub").textContent = `Docker / v${version}`;
  }

  function renderModeBanner() {
    const banner = document.getElementById("mode-banner");
    const dbDown =
      !state.demoMode &&
      state.systemStatus?.services?.some((s) => s.id === "database" && s.status !== "operational");

    if (state.demoMode) {
      banner.className = "mode-banner demo";
      banner.innerHTML = `
        <span><strong>Modo demonstração ativo</strong> — exibindo Reels e contas ilustrativas do layout Figma.</span>
        <span class="mode-banner-actions">
          <button type="button" class="btn btn-secondary btn-sm" id="exit-demo-btn">Voltar ao modo real</button>
        </span>
      `;
      document.getElementById("exit-demo-btn").onclick = () => {
        state.demoMode = false;
        const url = new URL(window.location.href);
        url.searchParams.delete("demo");
        window.history.replaceState({}, "", url.toString());
        loadAllData();
      };
      return;
    }

    if (dbDown) {
      banner.className = "mode-banner";
      banner.innerHTML = `
        <span>PostgreSQL indisponível neste ambiente local — API web ativa, dados do banco indisponíveis.</span>
        <span class="mode-banner-actions">
          <button type="button" class="btn btn-primary btn-sm" id="enter-demo-btn">Carregar dados de exemplo</button>
        </span>
      `;
      document.getElementById("enter-demo-btn").onclick = () => {
        state.demoMode = true;
        loadAllData();
      };
      return;
    }

    banner.className = "mode-banner hidden";
    banner.innerHTML = "";
  }

  function renderHeader() {
    const kickerEl = document.getElementById("header-kicker");
    const titleEl = document.getElementById("page-title");
    const actionsEl = document.getElementById("header-actions");

    const headers = {
      dashboard: { kicker: formatKickerDate(new Date()), title: "Visão geral" },
      calendar: { kicker: "PLANEJAMENTO EDITORIAL  /  GMT-03", title: "Calendário" },
      composer: { kicker: "ESTÚDIO  /  NOVO POST", title: "Criar publicação" },
      queue: { kicker: "PUBLICAÇÕES  /  HORÁRIO DE BRASÍLIA", title: "Fila de posts" },
      drafts: { kicker: "RASCUNHOS  /  NAVEGADOR LOCAL", title: "Rascunhos" },
      library: { kicker: "ARMAZENAMENTO  /  MP4 E MOV", title: "Biblioteca" },
      accounts: { kicker: "ESTÚDIO  /  INTEGRAÇÕES", title: "Contas conectadas" },
      settings: { kicker: "INSTÂNCIA  /  AMBIENTE", title: "Configurações" },
      health: { kicker: "INSTÂNCIA  /  MONITORAMENTO", title: "Saúde do sistema" },
    };

    const cfg = headers[state.view] || headers.dashboard;
    kickerEl.textContent = cfg.kicker;
    titleEl.innerHTML = `${escapeHtml(cfg.title)}<span class="accent-dot">.</span>`;

    if (state.view === "composer") {
      const submitLabel =
        state.composer.mode === "single"
          ? state.composer.publishNow
            ? "Publicar agora"
            : "Agendar post"
          : "Agendar lote";
      actionsEl.innerHTML = `
        <button type="button" class="btn btn-secondary" id="header-save-draft-btn">Salvar rascunho</button>
        <button type="button" class="btn btn-primary" id="header-submit-post-btn">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <rect x="2" y="3" width="12" height="11" rx="1.8" stroke="currentColor" stroke-width="1.5"/>
            <path d="M2 6.5H14M5.5 1.8V4.2M10.5 1.8V4.2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
          </svg>
          <span>${escapeHtml(submitLabel)}</span>
        </button>
      `;
      document.getElementById("header-save-draft-btn").onclick = saveCurrentDraft;
      document.getElementById("header-submit-post-btn").onclick = submitComposer;
    } else {
      actionsEl.innerHTML = `
        <button type="button" class="search-trigger" id="global-search-btn">
          <span class="search-trigger-left">
            <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <circle cx="7.2" cy="7.2" r="4.6" stroke="currentColor" stroke-width="1.4"/>
              <path d="M10.8 10.8L14 14" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>
            </svg>
            <span>Buscar</span>
          </span>
          <span class="kbd-chip">Ctrl K</span>
        </button>
        <button type="button" class="btn btn-primary" id="header-new-post-btn">+ Novo post</button>
      `;
      document.getElementById("global-search-btn").onclick = openSearchModal;
      document.getElementById("header-new-post-btn").onclick = () => navigate("composer");
    }
  }

  function renderDashboard(root) {
    const accountMap = getAccountMap();
    const now = new Date();
    const sevenDaysLater = new Date(now.getTime() + 7 * 86400000);
    const upcoming7 = state.posts.filter(
      (p) =>
        p.status === "scheduled" &&
        new Date(p.scheduled_at) >= now &&
        new Date(p.scheduled_at) <= sevenDaysLater,
    );
    const totalScheduled = state.posts.filter((p) => p.status === "scheduled").length;
    const publishedThisMonth = state.posts.filter((p) => {
      if (p.status !== "published") return false;
      const dt = new Date(p.scheduled_at);
      return dt.getMonth() === now.getMonth() && dt.getFullYear() === now.getFullYear();
    }).length;
    const totalPublished = state.posts.filter((p) => p.status === "published").length;

    const nextPosts = [...state.posts]
      .filter((p) => p.status === "scheduled" || p.status === "processing")
      .sort((a, b) => new Date(a.scheduled_at) - new Date(b.scheduled_at))
      .slice(0, 4);

    // Build 7-day cadence buckets (last 6 days + today)
    const dayBuckets = [];
    for (let offset = -6; offset <= 0; offset += 1) {
      const target = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset);
      const count = state.posts.filter((p) => isSameDay(new Date(p.scheduled_at), target)).length;
      dayBuckets.push({
        label: WEEKDAYS_MONO_PT[target.getDay()],
        count,
        isToday: offset === 0,
      });
    }

    root.innerHTML = `
      <div class="kpi-strip">
        <div class="kpi-item">
          <div class="kpi-value">${pad2(totalScheduled || upcoming7.length)}</div>
          <div class="kpi-meta">
            <span class="kpi-title">Agendados</span>
            <span class="kpi-sub">${upcoming7.length} nos próximos 7 dias</span>
          </div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">${pad2(publishedThisMonth || totalPublished)}</div>
          <div class="kpi-meta">
            <span class="kpi-title">Publicados</span>
            <span class="kpi-sub">Em ${MONTHS_PT[now.getMonth()].toLowerCase()}</span>
          </div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">${pad2(state.drafts.length)}</div>
          <div class="kpi-meta">
            <span class="kpi-title">Rascunhos</span>
            <span class="kpi-sub">Em edição local</span>
          </div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">${pad2(state.accounts.length)}</div>
          <div class="kpi-meta">
            <span class="kpi-title">Contas ativas</span>
            <span class="kpi-sub">Instagram Business / Creator</span>
          </div>
        </div>
      </div>

      <div class="section-head">
        <h2 class="section-title">Na sequência</h2>
        <button type="button" class="section-link" id="dash-view-cal">
          Ver calendário <span aria-hidden="true">↗</span>
        </button>
      </div>

      ${
        nextPosts.length
          ? `<div class="upcoming-grid">
              ${nextPosts
                .map((post) => {
                  const chip = formatUpcomingChip(post.scheduled_at);
                  const acc = accountMap.get(post.account_id);
                  const thumb = renderThumbSvgDataUrl(post.id, post.caption);
                  return `
                    <article class="post-card">
                      <div class="post-thumb-wrap" data-open-post="${escapeHtml(post.id)}">
                        <img class="post-thumb-art" src="${thumb}" alt="" />
                        <span class="post-chip-time${chip.today ? " today" : ""}">${escapeHtml(chip.text)}</span>
                        <span class="post-chip-reel" title="Instagram Reel">
                          <svg width="11" height="11" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                            <path d="M5 3.2L13 8L5 12.8V3.2Z"/>
                          </svg>
                        </span>
                      </div>
                      <div class="post-card-head">
                        <span class="post-card-title" data-open-post="${escapeHtml(post.id)}">${escapeHtml(firstLineTitle(post.caption))}</span>
                        <button type="button" class="btn btn-icon btn-secondary" data-open-post="${escapeHtml(post.id)}" title="Detalhes">···</button>
                      </div>
                      <div class="post-card-sub">
                        <span>Instagram</span>
                        <span>/</span>
                        <span>${acc ? `@${escapeHtml(acc.username)}` : "Reel"}</span>
                      </div>
                    </article>
                  `;
                })
                .join("")}
            </div>`
          : `<div class="empty-state" style="margin-bottom: 32px;">
              <h3>Nenhum Reel na sequência</h3>
              <p>Suba um MP4/MOV ou informe uma URL pública para agendar seu próximo Reel.</p>
              <button type="button" class="btn btn-primary" id="dash-empty-compose">+ Agendar primeiro Reel</button>
            </div>`
      }

      <div class="dashboard-split">
        <div>
          <div class="section-head">
            <h2 class="section-title">Ritmo de publicação</h2>
            <span class="mono-caption">ÚLTIMOS 7 DIAS</span>
          </div>
          <div class="rhythm-chart">
            ${dayBuckets
              .map((b) => {
                const slabs =
                  b.count > 0
                    ? Array.from({ length: Math.min(b.count, 7) })
                        .map(() => `<span class="rhythm-slab${b.isToday ? " today" : ""}"></span>`)
                        .join("")
                    : `<span class="rhythm-slab zero"></span>`;
                return `
                  <div class="rhythm-col">
                    <span class="rhythm-count${b.isToday ? " today" : ""}">${b.count}</span>
                    <div class="rhythm-bars">${slabs}</div>
                    <span class="rhythm-day${b.isToday ? " today" : ""}">${b.label}</span>
                  </div>
                `;
              })
              .join("")}
          </div>
        </div>

        <div>
          <div class="section-head">
            <h2 class="section-title">Contas conectadas</h2>
            <button type="button" class="section-link" id="dash-manage-acc">
              Gerenciar <span aria-hidden="true">↗</span>
            </button>
          </div>
          ${
            state.accounts.length
              ? `<div class="account-summary-list">
                  ${state.accounts
                    .map(
                      (acc) => `
                        <div class="account-summary-row">
                          <div class="account-summary-left">
                            <span class="account-avatar">${escapeHtml(acc.username.slice(0, 2).toUpperCase())}</span>
                            <div>
                              <div class="account-handle">@${escapeHtml(acc.username)}</div>
                              <div class="account-platform">Instagram · ${escapeHtml(acc.account_type === "business" ? "Business" : "Creator")}</div>
                            </div>
                          </div>
                          <span class="pill pill-active"><span class="pill-dot"></span>Ativa</span>
                        </div>
                      `,
                    )
                    .join("")}
                </div>`
              : `<div class="empty-state">
                  <h3>Nenhuma conta conectada</h3>
                  <p>Conecte sua conta Business ou Creator pelo Instagram Login oficial.</p>
                  <a class="btn btn-primary btn-sm" href="/auth/instagram/login">+ Conectar com a Meta</a>
                </div>`
          }
        </div>
      </div>
    `;

    const calBtn = document.getElementById("dash-view-cal");
    if (calBtn) calBtn.onclick = () => navigate("calendar");
    const accBtn = document.getElementById("dash-manage-acc");
    if (accBtn) accBtn.onclick = () => navigate("accounts");
    const emptyCompose = document.getElementById("dash-empty-compose");
    if (emptyCompose) emptyCompose.onclick = () => navigate("composer");

    root.querySelectorAll("[data-open-post]").forEach((el) => {
      el.onclick = () => openPostDetailModal(el.getAttribute("data-open-post"));
    });
  }

  function renderCalendar(root) {
    const monthStart = new Date(state.calendarMonth.getFullYear(), state.calendarMonth.getMonth(), 1);
    const monthTitle = `${MONTHS_PT[monthStart.getMonth()]} ${monthStart.getFullYear()}`;
    const today = new Date();

    const filteredPosts = state.posts.filter(
      (p) => state.calendarAccountFilter === "all" || p.account_id === state.calendarAccountFilter,
    );

    const gridStart = new Date(monthStart);
    gridStart.setDate(monthStart.getDate() - monthStart.getDay());

    let cells = [];
    if (state.calendarMode === "week") {
      const ref =
        today.getMonth() === monthStart.getMonth() && today.getFullYear() === monthStart.getFullYear()
          ? today
          : monthStart;
      const weekStart = new Date(ref.getFullYear(), ref.getMonth(), ref.getDate() - ref.getDay());
      for (let i = 0; i < 7; i += 1) {
        cells.push(new Date(weekStart.getFullYear(), weekStart.getMonth(), weekStart.getDate() + i));
      }
    } else {
      for (let i = 0; i < 35; i += 1) {
        cells.push(new Date(gridStart.getFullYear(), gridStart.getMonth(), gridStart.getDate() + i));
      }
    }

    root.innerHTML = `
      <div class="toolbar-row">
        <div class="toolbar-group">
          <h2 class="section-title" style="font-size: 22px; min-width: 170px;">${escapeHtml(monthTitle)}</h2>
          <button type="button" class="btn btn-secondary btn-icon" id="cal-prev-btn" aria-label="Mês anterior">‹</button>
          <button type="button" class="btn btn-secondary btn-sm" id="cal-today-btn">Hoje</button>
          <button type="button" class="btn btn-secondary btn-icon" id="cal-next-btn" aria-label="Próximo mês">›</button>
        </div>
        <div class="toolbar-group">
          <select id="cal-account-filter" class="select-input">
            <option value="all">Todas as contas</option>
            ${state.accounts
              .map(
                (a) =>
                  `<option value="${escapeHtml(a.id)}"${state.calendarAccountFilter === a.id ? " selected" : ""}>@${escapeHtml(a.username)}</option>`,
              )
              .join("")}
          </select>
          <div class="segmented">
            <button type="button" class="segmented-btn${state.calendarMode === "month" ? " active" : ""}" data-cal-mode="month">Mês</button>
            <button type="button" class="segmented-btn${state.calendarMode === "week" ? " active" : ""}" data-cal-mode="week">Semana</button>
          </div>
        </div>
      </div>

      <div class="calendar-weekdays">
        ${WEEKDAYS_MONO_PT.map((w) => `<div class="calendar-weekday">${w}</div>`).join("")}
      </div>

      <div class="calendar-grid">
        ${cells
          .map((cellDate) => {
            const outside =
              state.calendarMode === "month" && cellDate.getMonth() !== monthStart.getMonth();
            const isTodayCell = isSameDay(cellDate, today);
            const dayPosts = filteredPosts
              .filter((p) => isSameDay(new Date(p.scheduled_at), cellDate))
              .sort((a, b) => new Date(a.scheduled_at) - new Date(b.scheduled_at));
            const visiblePost = dayPosts[0];
            const extraCount = dayPosts.length > 1 ? dayPosts.length - 1 : 0;

            return `
              <div class="calendar-cell${outside ? " outside" : ""}${isTodayCell ? " today" : ""}" data-cal-date="${toLocalDateInput(cellDate)}">
                <div class="calendar-cell-top">
                  <span class="calendar-day-num">${cellDate.getDate()}</span>
                  ${
                    isTodayCell
                      ? `<span class="calendar-today-tag">HOJE</span>`
                      : extraCount > 0
                        ? `<span class="calendar-more-tag">+${extraCount}</span>`
                        : ""
                  }
                </div>
                ${
                  visiblePost
                    ? (() => {
                        const icon =
                          visiblePost.status === "published"
                            ? "✓"
                            : visiblePost.status === "failed"
                              ? "!"
                              : "⏱";
                        return `
                          <button type="button" class="calendar-post-chip" data-cal-post="${escapeHtml(visiblePost.id)}">
                            <div class="calendar-post-thumb">
                              <img class="post-thumb-art" src="${renderThumbSvgDataUrl(visiblePost.id, visiblePost.caption)}" alt="" />
                              <span class="calendar-post-time">${formatTimeOnly(visiblePost.scheduled_at)}</span>
                            </div>
                            <span class="calendar-post-label${visiblePost.status === "failed" ? " failed" : ""}">
                              <span>${icon}</span>
                              <span>${escapeHtml(firstLineTitle(visiblePost.caption, "Reel"))}</span>
                            </span>
                          </button>
                        `;
                      })()
                    : ""
                }
              </div>
            `;
          })
          .join("")}
      </div>

      <div class="calendar-legend">
        <div class="calendar-legend-items">
          <span>✓ Publicado</span>
          <span>⏱ Agendado</span>
          <span style="color: var(--error);">! Com falha</span>
        </div>
        <span class="mono-caption">HORÁRIO DE BRASÍLIA  /  UTC-3</span>
      </div>
    `;

    document.getElementById("cal-prev-btn").onclick = () => {
      state.calendarMonth = new Date(
        state.calendarMonth.getFullYear(),
        state.calendarMonth.getMonth() - 1,
        1,
      );
      render();
    };
    document.getElementById("cal-next-btn").onclick = () => {
      state.calendarMonth = new Date(
        state.calendarMonth.getFullYear(),
        state.calendarMonth.getMonth() + 1,
        1,
      );
      render();
    };
    document.getElementById("cal-today-btn").onclick = () => {
      state.calendarMonth = new Date(today.getFullYear(), today.getMonth(), 1);
      render();
    };
    document.getElementById("cal-account-filter").onchange = (e) => {
      state.calendarAccountFilter = e.target.value;
      render();
    };
    root.querySelectorAll("[data-cal-mode]").forEach((btn) => {
      btn.onclick = () => {
        state.calendarMode = btn.getAttribute("data-cal-mode");
        render();
      };
    });
    root.querySelectorAll("[data-cal-post]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        openPostDetailModal(btn.getAttribute("data-cal-post"));
      };
    });
    root.querySelectorAll("[data-cal-date]").forEach((cell) => {
      cell.onclick = () => {
        state.composer.date = cell.getAttribute("data-cal-date");
        state.composer.publishNow = false;
        navigate("composer");
      };
    });
  }

  function validateComposerLive() {
    const c = state.composer;
    const len = c.caption.length;
    if (!state.accounts.length) {
      return { ok: false, message: "Conecte uma conta Business ou Creator para agendar." };
    }
    if (!c.accountId) {
      return { ok: false, message: "Selecione uma conta de destino." };
    }
    if (len > 2200) {
      return { ok: false, message: "Legenda excede o limite oficial de 2.200 caracteres." };
    }
    if (c.mode === "single") {
      if (!c.mediaUrl.trim()) {
        return { ok: false, message: "Faça upload de um MP4/MOV ou informe a URL pública." };
      }
      if (/drive\.google\.com|dropbox\.com|wetransfer\.com|we\.tl/i.test(c.mediaUrl)) {
        return { ok: false, message: "Links do Drive, Dropbox ou WeTransfer não funcionam na API da Meta." };
      }
    }
    return { ok: true, message: "Formato compatível com o Instagram Reels" };
  }

  function formatCaptionPreviewHtml(text) {
    const safe = escapeHtml(text || "Sua legenda aparecerá aqui em tempo real.");
    return safe
      .replace(/(#[a-zA-Z0-9_À-ÿ]+)/g, '<span class="preview-hashtag">$1</span>')
      .replace(/\n/g, "<br>");
  }

  function renderComposer(root) {
    const c = state.composer;
    const activeAcc =
      state.accounts.find((a) => a.id === c.accountId) || state.accounts[0] || { username: "meuestudio" };
    const validation = validateComposerLive();

    root.innerHTML = `
      <div class="composer-layout">
        <div>
          <div class="step-block">
            <h2 class="step-heading"><span class="step-num">01</span><span>Onde publicar</span></h2>
            ${
              state.accounts.length
                ? `<div class="account-picker-grid">
                    ${state.accounts
                      .map((acc) => {
                        const selected = acc.id === c.accountId;
                        return `
                          <button type="button" class="account-pick-card${selected ? " selected" : ""}" data-pick-acc="${escapeHtml(acc.id)}">
                            <span class="account-pick-left">
                              <span class="account-pick-icon">${IG_ICON_SVG}</span>
                              <span>
                                <strong style="display:block;font-size:13.5px;">@${escapeHtml(acc.username)}</strong>
                                <span style="font-size:11.5px;color:var(--muted);">Instagram · ${escapeHtml(acc.account_type === "business" ? "Business" : "Creator")}</span>
                              </span>
                            </span>
                            <span class="account-pick-check">${selected ? "✓" : ""}</span>
                          </button>
                        `;
                      })
                      .join("")}
                  </div>`
                : `<div class="empty-state">
                    <h3>Conecte uma conta primeiro</h3>
                    <p>Só contas Business ou Creator do Instagram publicam pela API oficial.</p>
                    <a class="btn btn-primary btn-sm" href="/auth/instagram/login">+ Conectar com a Meta</a>
                  </div>`
            }
          </div>

          <div class="step-block">
            <h2 class="step-heading"><span class="step-num">02</span><span>Formato e mídia</span></h2>
            <div class="format-tabs">
              <button type="button" class="format-tab${c.mode === "single" ? " active" : ""}" data-comp-mode="single">Reel</button>
              <button type="button" class="format-tab${c.mode === "batch" ? " active" : ""}" data-comp-mode="batch">Lote (URLs)</button>
              <button type="button" class="format-tab${c.mode === "folder" ? " active" : ""}" data-comp-mode="folder">Pasta local</button>
            </div>

            ${
              c.mode === "single"
                ? `
                  <div class="media-dropzone-row">
                    <div class="media-slot-preview">
                      <img class="post-thumb-art" src="${renderThumbSvgDataUrl("composer", c.caption || "Reel")}" alt="" />
                      <span class="media-slot-index">1</span>
                    </div>
                    <label class="upload-dropzone" id="media-dropzone">
                      <input type="file" id="media-file-input" class="hidden" accept=".mp4,.mov,video/mp4,video/quicktime" />
                      <strong>${c.uploading ? "Enviando vídeo..." : "+ Adicionar mídia (MP4 / MOV)"}</strong>
                      <span style="font-size:12px;">Upload direto para o armazenamento configurado (até ${state.systemStatus?.max_upload_mb || 300} MB)</span>
                    </label>
                  </div>
                  <input
                    id="media-url-input"
                    class="text-input"
                    style="width:100%;"
                    type="url"
                    placeholder="https://cdn.exemplo.com/cortes/reel-01.mp4"
                    value="${escapeHtml(c.mediaUrl)}"
                  />
                `
                : c.mode === "batch"
                  ? `
                    <textarea id="batch-urls-input" class="textarea-input" style="width:100%;min-height:110px;" placeholder="Cole uma URL pública de vídeo por linha&#10;https://cdn.exemplo.com/corte-01.mp4&#10;https://cdn.exemplo.com/corte-02.mp4">${escapeHtml(c.batchUrlsText)}</textarea>
                    <div class="schedule-row" style="margin-top:10px;grid-template-columns:1fr 1fr;">
                      <label style="font-size:12px;color:var(--muted);">
                        Intervalo (min)
                        <input id="batch-interval-input" class="text-input" style="width:100%;margin-top:4px;" type="number" min="5" max="43200" value="${c.intervalMinutes}" />
                      </label>
                      <label style="display:flex;align-items:center;gap:8px;font-size:12.5px;padding-top:18px;">
                        <input id="batch-skip-input" type="checkbox"${c.skipAlreadyScheduled ? " checked" : ""} />
                        Pular URLs já agendadas
                      </label>
                    </div>
                  `
                  : `
                    <div class="schedule-row" style="grid-template-columns:1fr 1fr;">
                      <label style="font-size:12px;color:var(--muted);">
                        Subpasta (opcional)
                        <input id="folder-subfolder-input" class="text-input" style="width:100%;margin-top:4px;" type="text" placeholder="cortes" value="${escapeHtml(c.folderSubfolder)}" />
                      </label>
                      <label style="font-size:12px;color:var(--muted);">
                        Ordenação
                        <select id="folder-sort-input" class="select-input" style="width:100%;margin-top:4px;">
                          <option value="name"${c.folderSort === "name" ? " selected" : ""}>Nome (A–Z)</option>
                          <option value="modified_asc"${c.folderSort === "modified_asc" ? " selected" : ""}>Mais antigos primeiro</option>
                          <option value="modified_desc"${c.folderSort === "modified_desc" ? " selected" : ""}>Mais recentes primeiro</option>
                        </select>
                      </label>
                    </div>
                    <div class="schedule-row" style="margin-top:10px;grid-template-columns:1fr 1fr;">
                      <label style="font-size:12px;color:var(--muted);">
                        Intervalo (min)
                        <input id="folder-interval-input" class="text-input" style="width:100%;margin-top:4px;" type="number" min="5" max="43200" value="${c.intervalMinutes}" />
                      </label>
                      <label style="font-size:12px;color:var(--muted);">
                        Limite de vídeos
                        <input id="folder-limit-input" class="text-input" style="width:100%;margin-top:4px;" type="number" min="1" max="100" value="${c.batchLimit}" />
                      </label>
                    </div>
                    <label style="display:flex;align-items:center;gap:8px;font-size:12.5px;margin-top:10px;">
                      <input id="folder-sidecar-input" type="checkbox"${c.useSidecarCaptions ? " checked" : ""} />
                      Ler legendas de arquivos .txt com mesmo nome do vídeo
                    </label>
                  `
            }
          </div>

          <div class="step-block">
            <h2 class="step-heading"><span class="step-num">03</span><span>${c.mode === "single" ? "Legenda" : "Legenda padrão"}</span></h2>
            <div class="caption-box">
              <textarea
                id="caption-input"
                class="caption-textarea"
                placeholder="Escreva a legenda do Reel, mencione perfis e adicione hashtags..."
              >${escapeHtml(c.caption)}</textarea>
              <div class="caption-bar">
                <button type="button" class="caption-tool-btn" id="insert-hashtag-btn"># MENÇÕES E HASHTAGS</button>
                <span id="caption-counter" class="caption-counter${c.caption.length > 2200 ? " over" : ""}">${c.caption.length} / 2.200</span>
              </div>
            </div>
          </div>

          <div class="step-block">
            <h2 class="step-heading"><span class="step-num">04</span><span>Agendamento</span></h2>
            <div class="schedule-row">
              <input id="schedule-date-input" class="text-input" type="date" value="${escapeHtml(c.date)}"${c.publishNow ? " disabled" : ""} />
              <input id="schedule-time-input" class="text-input" type="time" value="${escapeHtml(c.time)}"${c.publishNow ? " disabled" : ""} />
              ${
                c.mode === "single"
                  ? `<button type="button" id="publish-now-toggle" class="btn ${c.publishNow ? "btn-primary" : "btn-secondary"}">Agora</button>`
                  : `<span class="mono-caption">GMT-03</span>`
              }
            </div>
          </div>
        </div>

        <div>
          <div class="section-head">
            <h2 class="section-title">Prévia</h2>
            <span class="mono-caption">‹ 01 / 01 ›</span>
          </div>
          <div class="preview-card">
            <div class="preview-card-head">
              <div class="account-summary-left">
                <span class="account-avatar" style="width:28px;height:28px;font-size:10px;">${escapeHtml(activeAcc.username.slice(0, 2).toUpperCase())}</span>
                <strong style="font-size:13px;">${escapeHtml(activeAcc.username)}</strong>
              </div>
              <span style="color:var(--muted);">•••</span>
            </div>
            <div class="preview-stage">
              ${
                c.previewObjectUrl || c.mediaUrl
                  ? `<video src="${escapeHtml(c.previewObjectUrl || c.mediaUrl)}" controls muted playsinline poster="${renderThumbSvgDataUrl("preview", c.caption)}"></video>`
                  : `<img src="${renderThumbSvgDataUrl("preview", c.caption || "Seu Reel")}" alt="Prévia do Reel" />`
              }
            </div>
            <div class="preview-actions">
              <div class="preview-icons-left">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 20.5s-7.5-4.7-9.2-9.2C1.5 7.9 3.8 4.5 7.3 4.5c2 0 3.5 1 4.7 2.5 1.2-1.5 2.7-2.5 4.7-2.5 3.5 0 5.8 3.4 4.5 6.8-1.7 4.5-9.2 9.2-9.2 9.2Z"/></svg>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5Z"/></svg>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M22 2 11 13M22 2l-7 20-4-9-9-4 20-7Z"/></svg>
              </div>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16Z"/></svg>
            </div>
            <div id="preview-caption" class="preview-caption-body">
              <strong>${escapeHtml(activeAcc.username)}</strong>
              <span>${formatCaptionPreviewHtml(c.caption)}</span>
            </div>
          </div>
          <div class="validation-note${validation.ok ? "" : " invalid"}">
            <span>${validation.ok ? "✓" : "!"}</span>
            <span>${escapeHtml(validation.message)}</span>
          </div>
        </div>
      </div>
    `;

    root.querySelectorAll("[data-pick-acc]").forEach((btn) => {
      btn.onclick = () => {
        state.composer.accountId = btn.getAttribute("data-pick-acc");
        render();
      };
    });
    root.querySelectorAll("[data-comp-mode]").forEach((btn) => {
      btn.onclick = () => {
        state.composer.mode = btn.getAttribute("data-comp-mode");
        render();
      };
    });

    const fileInput = document.getElementById("media-file-input");
    if (fileInput) {
      fileInput.onchange = async (e) => {
        const file = e.target.files && e.target.files[0];
        if (file) await uploadMediaFile(file);
      };
    }

    const dropzone = document.getElementById("media-dropzone");
    if (dropzone) {
      dropzone.ondragover = (e) => {
        e.preventDefault();
        dropzone.classList.add("dragging");
      };
      dropzone.ondragleave = () => dropzone.classList.remove("dragging");
      dropzone.ondrop = async (e) => {
        e.preventDefault();
        dropzone.classList.remove("dragging");
        const file = e.dataTransfer?.files?.[0];
        if (file) await uploadMediaFile(file);
      };
    }

    const mediaUrlInput = document.getElementById("media-url-input");
    if (mediaUrlInput) {
      mediaUrlInput.oninput = (e) => {
        state.composer.mediaUrl = e.target.value;
        state.composer.previewObjectUrl = "";
      };
    }

    const batchUrlsInput = document.getElementById("batch-urls-input");
    if (batchUrlsInput) {
      batchUrlsInput.oninput = (e) => {
        state.composer.batchUrlsText = e.target.value;
      };
    }

    const batchIntervalInput = document.getElementById("batch-interval-input");
    if (batchIntervalInput) {
      batchIntervalInput.onchange = (e) => {
        state.composer.intervalMinutes = Number(e.target.value) || 1440;
      };
    }

    const batchSkipInput = document.getElementById("batch-skip-input");
    if (batchSkipInput) {
      batchSkipInput.onchange = (e) => {
        state.composer.skipAlreadyScheduled = e.target.checked;
      };
    }

    const folderSub = document.getElementById("folder-subfolder-input");
    if (folderSub) folderSub.oninput = (e) => (state.composer.folderSubfolder = e.target.value);
    const folderSort = document.getElementById("folder-sort-input");
    if (folderSort) folderSort.onchange = (e) => (state.composer.folderSort = e.target.value);
    const folderInt = document.getElementById("folder-interval-input");
    if (folderInt) folderInt.onchange = (e) => (state.composer.intervalMinutes = Number(e.target.value) || 1440);
    const folderLim = document.getElementById("folder-limit-input");
    if (folderLim) folderLim.onchange = (e) => (state.composer.batchLimit = Number(e.target.value) || 20);
    const folderSide = document.getElementById("folder-sidecar-input");
    if (folderSide) folderSide.onchange = (e) => (state.composer.useSidecarCaptions = e.target.checked);

    const captionInput = document.getElementById("caption-input");
    captionInput.oninput = (e) => {
      state.composer.caption = e.target.value;
      const counter = document.getElementById("caption-counter");
      counter.textContent = `${state.composer.caption.length} / 2.200`;
      counter.classList.toggle("over", state.composer.caption.length > 2200);
      const prev = document.getElementById("preview-caption");
      if (prev) {
        prev.innerHTML = `<strong>${escapeHtml(activeAcc.username)}</strong> <span>${formatCaptionPreviewHtml(state.composer.caption)}</span>`;
      }
    };

    document.getElementById("insert-hashtag-btn").onclick = () => {
      const prefix = state.composer.caption && !state.composer.caption.endsWith(" ") ? " " : "";
      state.composer.caption += `${prefix}#reels `;
      render();
    };

    document.getElementById("schedule-date-input").onchange = (e) => {
      state.composer.date = e.target.value;
    };
    document.getElementById("schedule-time-input").onchange = (e) => {
      state.composer.time = e.target.value;
    };
    const nowToggle = document.getElementById("publish-now-toggle");
    if (nowToggle) {
      nowToggle.onclick = () => {
        state.composer.publishNow = !state.composer.publishNow;
        render();
      };
    }
  }

  async function uploadMediaFile(file) {
    state.composer.uploading = true;
    if (state.composer.previewObjectUrl) {
      URL.revokeObjectURL(state.composer.previewObjectUrl);
    }
    state.composer.previewObjectUrl = URL.createObjectURL(file);
    render();

    const form = new FormData();
    form.append("file", file);
    try {
      const resp = await fetch("/media/upload", { method: "POST", body: form });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || `Erro HTTP ${resp.status}`);
      }
      state.composer.mediaUrl = data.media_url;
      showToast("Vídeo enviado com sucesso.");
    } catch (err) {
      showToast(`Falha no upload: ${err.message}`, true);
    } finally {
      state.composer.uploading = false;
      render();
    }
  }

  function saveCurrentDraft() {
    const draft = {
      id: `draft-${Date.now()}`,
      accountId: state.composer.accountId,
      mediaUrl: state.composer.mediaUrl,
      caption: state.composer.caption,
      date: state.composer.date,
      time: state.composer.time,
      updatedAt: new Date().toISOString(),
    };
    state.drafts.unshift(draft);
    persistDrafts();
    showToast("Rascunho salvo localmente.");
    if (state.view === "drafts") render();
  }

  async function submitComposer() {
    const c = state.composer;
    if (!c.accountId) {
      showToast("Selecione uma conta conectada.", true);
      return;
    }

    const scheduledIso = c.publishNow
      ? new Date(Date.now() + 15000).toISOString()
      : new Date(`${c.date}T${c.time}:00`).toISOString();

    try {
      if (c.mode === "single") {
        const created = await apiJson("/posts", {
          method: "POST",
          body: JSON.stringify({
            account_id: c.accountId,
            media_url: c.mediaUrl.trim(),
            caption: c.caption,
            scheduled_at: scheduledIso,
          }),
        });
        if (c.publishNow) {
          await apiJson(`/posts/${created.id}/publish-now`, { method: "POST" });
          showToast("Reel enfileirado para publicação imediata.");
        } else {
          showToast("Reel agendado com sucesso.");
        }
      } else if (c.mode === "batch") {
        const urls = c.batchUrlsText
          .split(/\r?\n/)
          .map((u) => u.trim())
          .filter(Boolean);
        if (!urls.length) {
          showToast("Informe ao menos uma URL pública no lote.", true);
          return;
        }
        const res = await apiJson("/posts/batch", {
          method: "POST",
          body: JSON.stringify({
            account_id: c.accountId,
            items: urls.map((media_url) => ({ media_url })),
            start_at: scheduledIso,
            interval_minutes: c.intervalMinutes,
            default_caption: c.caption,
            skip_already_scheduled: c.skipAlreadyScheduled,
          }),
        });
        showToast(`Lote processado: ${res.total_scheduled} agendados, ${res.total_skipped} pulados.`);
      } else {
        const res = await apiJson("/posts/batch/from-folder", {
          method: "POST",
          body: JSON.stringify({
            account_id: c.accountId,
            subfolder: c.folderSubfolder.trim(),
            start_at: scheduledIso,
            interval_minutes: c.intervalMinutes,
            sort_by: c.folderSort,
            default_caption: c.caption,
            use_sidecar_captions: c.useSidecarCaptions,
            skip_already_scheduled: c.skipAlreadyScheduled,
            limit: c.batchLimit,
          }),
        });
        showToast(`Pasta agendada: ${res.total_scheduled} Reels agendados, ${res.total_skipped} pulados.`);
      }

      await loadAllData();
      navigate("queue");
    } catch (err) {
      showToast(`Erro ao agendar: ${err.message}`, true);
    }
  }

  function renderQueue(root) {
    const accountMap = getAccountMap();
    const counts = {
      scheduled: state.posts.filter((p) => p.status === "scheduled").length,
      processing: state.posts.filter((p) => p.status === "processing").length,
      failed: state.posts.filter((p) => p.status === "failed").length,
      published: state.posts.filter((p) => p.status === "published").length,
    };

    const filtered = state.posts.filter((p) => {
      if (state.queueStatusFilter !== "all" && p.status !== state.queueStatusFilter) return false;
      if (state.queueAccountFilter !== "all" && p.account_id !== state.queueAccountFilter) return false;
      return true;
    });

    // Prioritize failed items at top when showing "all" like the Figma screen
    const ordered = [...filtered].sort((a, b) => {
      if (state.queueStatusFilter === "all") {
        if (a.status === "failed" && b.status !== "failed") return -1;
        if (b.status === "failed" && a.status !== "failed") return 1;
      }
      return new Date(a.scheduled_at) - new Date(b.scheduled_at);
    });

    const pageSize = 6;
    const totalPages = Math.max(1, Math.ceil(ordered.length / pageSize));
    if (state.queuePage > totalPages) state.queuePage = totalPages;
    const startIdx = (state.queuePage - 1) * pageSize;
    const pageRows = ordered.slice(startIdx, startIdx + pageSize);

    root.innerHTML = `
      <div class="kpi-strip">
        <div class="kpi-item">
          <div class="kpi-value">${pad2(counts.scheduled)}</div>
          <div class="kpi-meta"><span class="kpi-title">Agendados</span><span class="kpi-sub">Na fila</span></div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">${pad2(counts.processing)}</div>
          <div class="kpi-meta"><span class="kpi-title">Em processamento</span><span class="kpi-sub">Publicando agora</span></div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">${pad2(counts.failed)}</div>
          <div class="kpi-meta"><span class="kpi-title">Com falha</span><span class="kpi-sub">Precisam de atenção</span></div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">${pad2(counts.published)}</div>
          <div class="kpi-meta"><span class="kpi-title">Publicados</span><span class="kpi-sub">Concluídos</span></div>
        </div>
      </div>

      <div class="toolbar-row">
        <div class="filter-pills">
          ${[
            ["all", "Todos"],
            ["scheduled", "Agendados"],
            ["published", "Publicados"],
            ["failed", "Com falha"],
          ]
            .map(
              ([val, label]) =>
                `<button type="button" class="filter-pill${state.queueStatusFilter === val ? " active" : ""}" data-q-status="${val}">${label}</button>`,
            )
            .join("")}
        </div>
        <select id="queue-acc-filter" class="select-input">
          <option value="all">Todas as contas</option>
          ${state.accounts
            .map(
              (a) =>
                `<option value="${escapeHtml(a.id)}"${state.queueAccountFilter === a.id ? " selected" : ""}>@${escapeHtml(a.username)}</option>`,
            )
            .join("")}
        </select>
      </div>

      ${
        pageRows.length
          ? `<div class="queue-table-wrap">
              <table class="queue-table">
                <thead>
                  <tr>
                    <th>PUBLICAÇÃO</th>
                    <th>CONTA</th>
                    <th>DATA E HORA</th>
                    <th>SITUAÇÃO</th>
                    <th style="text-align:right;">AÇÃO</th>
                  </tr>
                </thead>
                <tbody>
                  ${pageRows
                    .map((post) => {
                      const acc = accountMap.get(post.account_id);
                      const isFailed = post.status === "failed";
                      return `
                        <tr class="${isFailed ? "is-failed" : ""}">
                          <td>
                            <div class="queue-pub-cell">
                              <div class="queue-thumb">
                                <img class="post-thumb-art" src="${renderThumbSvgDataUrl(post.id, post.caption)}" alt="" />
                              </div>
                              <div>
                                <div class="queue-title" data-open-post="${escapeHtml(post.id)}">${escapeHtml(firstLineTitle(post.caption))}</div>
                                <div class="queue-sub">Reel</div>
                                ${
                                  post.latest_attempt_error
                                    ? `<div class="queue-error-hint">${escapeHtml(post.latest_attempt_error)}</div>`
                                    : ""
                                }
                              </div>
                            </div>
                          </td>
                          <td>${acc ? `@${escapeHtml(acc.username)}` : "Instagram"}</td>
                          <td><span style="font-family:var(--font-mono);font-size:12px;">${formatShortDateTime(post.scheduled_at)}</span></td>
                          <td>${statusPillHtml(post.status)}</td>
                          <td style="text-align:right;">
                            <div style="display:inline-flex;align-items:center;gap:6px;">
                              ${
                                isFailed
                                  ? `<button type="button" class="btn btn-primary btn-sm" data-retry-post="${escapeHtml(post.id)}">↻ Tentar de novo</button>`
                                  : post.permalink
                                    ? `<a class="btn btn-secondary btn-sm" href="${escapeHtml(post.permalink)}" target="_blank" rel="noopener noreferrer">↗ Abrir</a>`
                                    : `<button type="button" class="btn btn-secondary btn-sm" data-open-post="${escapeHtml(post.id)}">↗ Abrir</button>`
                              }
                              <button type="button" class="btn btn-secondary btn-icon" data-open-post="${escapeHtml(post.id)}" title="Mais ações">···</button>
                            </div>
                          </td>
                        </tr>
                      `;
                    })
                    .join("")}
                </tbody>
              </table>
            </div>
            <div class="pagination-bar">
              <span>${startIdx + 1}–${startIdx + pageRows.length} de ${ordered.length} publicações</span>
              <div class="pagination-pages">
                <button type="button" class="page-btn" id="q-prev-page">‹</button>
                ${Array.from({ length: totalPages })
                  .map(
                    (_, i) =>
                      `<button type="button" class="page-btn${state.queuePage === i + 1 ? " active" : ""}" data-q-page="${i + 1}">${i + 1}</button>`,
                  )
                  .join("")}
                <button type="button" class="page-btn" id="q-next-page">›</button>
              </div>
            </div>`
          : `<div class="empty-state">
              <h3>Nenhuma publicação encontrada</h3>
              <p>Altere os filtros acima ou crie um novo agendamento.</p>
              <button type="button" class="btn btn-primary btn-sm" id="q-empty-new">+ Novo post</button>
            </div>`
      }
    `;

    root.querySelectorAll("[data-q-status]").forEach((btn) => {
      btn.onclick = () => {
        state.queueStatusFilter = btn.getAttribute("data-q-status");
        state.queuePage = 1;
        render();
      };
    });
    document.getElementById("queue-acc-filter").onchange = (e) => {
      state.queueAccountFilter = e.target.value;
      state.queuePage = 1;
      render();
    };
    root.querySelectorAll("[data-open-post]").forEach((el) => {
      el.onclick = () => openPostDetailModal(el.getAttribute("data-open-post"));
    });
    root.querySelectorAll("[data-retry-post]").forEach((btn) => {
      btn.onclick = () => triggerPublishNow(btn.getAttribute("data-retry-post"));
    });
    root.querySelectorAll("[data-q-page]").forEach((btn) => {
      btn.onclick = () => {
        state.queuePage = Number(btn.getAttribute("data-q-page"));
        render();
      };
    });
    const prev = document.getElementById("q-prev-page");
    if (prev) prev.onclick = () => { if (state.queuePage > 1) { state.queuePage -= 1; render(); } };
    const next = document.getElementById("q-next-page");
    if (next) next.onclick = () => { if (state.queuePage < totalPages) { state.queuePage += 1; render(); } };
    const qNew = document.getElementById("q-empty-new");
    if (qNew) qNew.onclick = () => navigate("composer");
  }

  function renderAccounts(root) {
    root.innerHTML = `
      <div class="section-head">
        <h2 class="section-title">Seus perfis</h2>
        <span class="pill pill-active"><span class="pill-dot"></span>${state.accounts.length} ${state.accounts.length === 1 ? "conta ativa" : "contas ativas"}</span>
      </div>

      ${
        state.accounts.length
          ? `<div class="profiles-grid">
              ${state.accounts
                .map((acc, idx) => {
                  const expiresAt = new Date(acc.token_expires_at);
                  const expired = expiresAt <= new Date();
                  return `
                    <article class="profile-card">
                      <div class="profile-cover${idx % 2 === 1 ? " alt" : ""}">
                        <span class="profile-platform-badge">${IG_ICON_SVG}</span>
                      </div>
                      <div class="profile-body">
                        <div class="profile-head">
                          <div>
                            <h3 class="profile-name">@${escapeHtml(acc.username)}</h3>
                            <span class="profile-sub">Instagram / ${escapeHtml(acc.account_type === "business" ? "Business" : "Creator")}</span>
                          </div>
                          <span class="pill ${expired ? "pill-failed" : "pill-active"}">
                            <span class="pill-dot"></span>${expired ? "Token expirado" : "Ativa"}
                          </span>
                        </div>
                        <div class="profile-meta-list">
                          <div class="profile-meta-row">
                            <span class="profile-meta-label">Última sincronização</span>
                            <strong>${formatShortDateTime(acc.updated_at)}</strong>
                          </div>
                          <div class="profile-meta-row">
                            <span class="profile-meta-label">Expira em</span>
                            <strong>${formatShortDateTime(acc.token_expires_at)}</strong>
                          </div>
                          <div class="profile-meta-row">
                            <span class="profile-meta-label">Permissões</span>
                            <button type="button" class="section-link" data-acc-perms="${escapeHtml(acc.username)}">Ver detalhes ↗</button>
                          </div>
                        </div>
                        <div style="display:flex;align-items:center;justify-content:space-between;">
                          <a class="btn btn-secondary btn-sm" href="/auth/instagram/login">⚙ Gerenciar conexão</a>
                          <button type="button" class="btn btn-secondary btn-icon" data-acc-filter="${escapeHtml(acc.id)}" title="Ver posts da conta">···</button>
                        </div>
                      </div>
                    </article>
                  `;
                })
                .join("")}
            </div>`
          : `<div class="empty-state" style="margin-bottom:30px;">
              <h3>Nenhuma conta conectada</h3>
              <p>Use o Instagram Login oficial (sem Página do Facebook) para conectar sua conta Business ou Creator.</p>
            </div>`
      }

      <div class="section-head">
        <h2 class="section-title">Adicionar uma conta</h2>
        <a class="btn btn-primary" href="/auth/instagram/login">+ Conectar com a Meta</a>
      </div>

      <div class="onboarding-grid">
        <div class="onboarding-card">
          <div class="onboarding-top"><span>01</span><span>→</span></div>
          <h3 class="onboarding-title">Escolha o perfil</h3>
          <p class="onboarding-desc">Selecione uma conta profissional (Business ou Creator) do Instagram para publicar Reels via API oficial.</p>
        </div>
        <div class="onboarding-card">
          <div class="onboarding-top"><span>02</span><span>→</span></div>
          <h3 class="onboarding-title">Autorize o acesso</h3>
          <p class="onboarding-desc">Confira e aceite as permissões no Instagram Login; tokens de longa duração são criptografados no banco.</p>
        </div>
        <div class="onboarding-card">
          <div class="onboarding-top"><span>03</span><span>↗</span></div>
          <h3 class="onboarding-title">Programe o primeiro post</h3>
          <p class="onboarding-desc">Volte ao editor e escolha a conta conectada como destino do próximo Reel ou lote da pasta local.</p>
        </div>
      </div>
    `;

    root.querySelectorAll("[data-acc-perms]").forEach((btn) => {
      btn.onclick = () => openPermissionsModal(btn.getAttribute("data-acc-perms"));
    });
    root.querySelectorAll("[data-acc-filter]").forEach((btn) => {
      btn.onclick = () => {
        state.queueAccountFilter = btn.getAttribute("data-acc-filter");
        navigate("queue");
      };
    });
  }

  function renderHealth(root) {
    const s = state.systemStatus || buildDemoData().systemStatus;
    const isOk = s.overall_status === "operational";
    const activeCount = s.services.filter((svc) => svc.status === "operational").length;
    const queuedTotal = (s.queue_counts?.scheduled || 0) + (s.queue_counts?.processing || 0);
    const checkedLabel = s.checked_at ? formatTimeOnly(s.checked_at) : "agora";

    const bars = Array.from({ length: 90 })
      .map((_, idx) => {
        if (!isOk && idx >= 84) {
          return `<span class="uptime-bar ${s.services.some((x) => x.status === "down") ? "down" : "warn"}"></span>`;
        }
        return `<span class="uptime-bar"></span>`;
      })
      .join("");

    root.innerHTML = `
      <div class="uptime-banner">
        <div class="uptime-top">
          <div>
            <div class="uptime-kicker">DISPONIBILIDADE  /  MONITORAMENTO EM TEMPO REAL</div>
            <h2 class="uptime-headline">${isOk ? "Todos os serviços operacionais" : "Atenção: serviços degradados ou indisponíveis"}</h2>
          </div>
          <span class="pill ${isOk ? "pill-operational" : "pill-failed"}">
            <span class="pill-dot"></span>${isOk ? "Online" : "Degradado"}
          </span>
        </div>
        <div class="uptime-bars">${bars}</div>
        <div class="mono-caption" style="color:var(--muted-light);">
          AMBIENTE ${escapeHtml(s.app_env.toUpperCase())}  /  ${activeCount} DE ${s.services.length} SERVIÇOS RESPONDENDO
        </div>
      </div>

      <div class="kpi-strip cols-3">
        <div class="kpi-item">
          <div class="kpi-value">${pad2(queuedTotal)}</div>
          <div class="kpi-meta">
            <span class="kpi-title">Na fila</span>
            <span class="kpi-sub">${s.queue_counts?.processing || 0} em processamento</span>
          </div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">${pad2(activeCount)}</div>
          <div class="kpi-meta">
            <span class="kpi-title">Serviços ativos</span>
            <span class="kpi-sub">${activeCount} de ${s.services.length} respondendo</span>
          </div>
        </div>
        <div class="kpi-item">
          <div class="kpi-value">v${escapeHtml(s.version)}</div>
          <div class="kpi-meta">
            <span class="kpi-title">Versão instalada</span>
            <span class="kpi-sub">Docker · self-hosted</span>
          </div>
        </div>
      </div>

      <div class="section-head">
        <h2 class="section-title">Serviços da instância</h2>
        <div class="toolbar-group">
          <span class="mono-caption">Verificado às ${escapeHtml(checkedLabel)}</span>
          <button type="button" class="btn btn-secondary btn-sm" id="health-refresh-btn">↻ Verificar agora</button>
        </div>
      </div>

      <div class="services-list">
        ${s.services
          .map((svc) => {
            const pillCls =
              svc.status === "operational"
                ? "pill-operational"
                : svc.status === "degraded"
                  ? "pill-degraded"
                  : "pill-down";
            const pillText =
              svc.status === "operational"
                ? "Operacional"
                : svc.status === "degraded"
                  ? "Pendente"
                  : "Indisponível";
            return `
              <div class="service-row">
                <div class="service-left">
                  <span class="service-icon-box">●</span>
                  <strong>${escapeHtml(svc.name)}</strong>
                </div>
                <span style="color:var(--muted);">${escapeHtml(svc.technology)}</span>
                <span style="color:var(--muted);">${escapeHtml(svc.detail)}</span>
                <div style="text-align:right;">
                  <span class="pill ${pillCls}"><span class="pill-dot"></span>${pillText}</span>
                </div>
              </div>
            `;
          })
          .join("")}
      </div>

      <div class="health-footer">
        <span>Storage: <strong>${escapeHtml(s.storage_backend)}</strong> · Limpeza: <strong>${escapeHtml(s.media_cleanup_policy)}</strong></span>
        <div class="toolbar-group">
          <a class="section-link" href="/docs" target="_blank" rel="noopener noreferrer">Documentação ↗</a>
          <button type="button" class="section-link" id="health-logs-btn">Ver logs ↗</button>
        </div>
      </div>
    `;

    document.getElementById("health-refresh-btn").onclick = () => loadAllData();
    document.getElementById("health-logs-btn").onclick = openLogsModal;
  }

  function renderDrafts(root) {
    root.innerHTML = state.drafts.length
      ? `<div class="card-grid-2">
          ${state.drafts
            .map(
              (d) => `
                <article class="panel-card">
                  <div class="section-head" style="margin-bottom:8px;">
                    <strong>${escapeHtml(firstLineTitle(d.caption, "Rascunho sem título"))}</strong>
                    <span class="mono-caption">${formatShortDateTime(d.updatedAt)}</span>
                  </div>
                  <p style="margin:0 0 14px;color:var(--muted);font-size:13px;">${escapeHtml(d.caption || "Sem legenda definida.")}</p>
                  <div class="toolbar-group">
                    <button type="button" class="btn btn-primary btn-sm" data-draft-load="${escapeHtml(d.id)}">Continuar editando</button>
                    <button type="button" class="btn btn-secondary btn-sm" data-draft-del="${escapeHtml(d.id)}">Excluir</button>
                  </div>
                </article>
              `,
            )
            .join("")}
        </div>`
      : `<div class="empty-state">
          <h3>Nenhum rascunho salvo</h3>
          <p>Clique em "Salvar rascunho" no editor para guardar ideias neste navegador.</p>
          <button type="button" class="btn btn-primary btn-sm" id="drafts-go-compose">Ir para o editor</button>
        </div>`;

    const goBtn = document.getElementById("drafts-go-compose");
    if (goBtn) goBtn.onclick = () => navigate("composer");

    root.querySelectorAll("[data-draft-load]").forEach((btn) => {
      btn.onclick = () => {
        const d = state.drafts.find((x) => x.id === btn.getAttribute("data-draft-load"));
        if (!d) return;
        state.composer.accountId = d.accountId || state.composer.accountId;
        state.composer.mediaUrl = d.mediaUrl || "";
        state.composer.caption = d.caption || "";
        if (d.date) state.composer.date = d.date;
        if (d.time) state.composer.time = d.time;
        state.composer.mode = "single";
        navigate("composer");
      };
    });
    root.querySelectorAll("[data-draft-del]").forEach((btn) => {
      btn.onclick = () => {
        state.drafts = state.drafts.filter((x) => x.id !== btn.getAttribute("data-draft-del"));
        persistDrafts();
        render();
      };
    });
  }

  function renderLibrary(root) {
    const backend = state.systemStatus?.storage_backend || "s3";
    root.innerHTML = `
      <div class="toolbar-row">
        <div class="toolbar-group">
          <span class="mono-caption">MODO DE ARMAZENAMENTO: ${escapeHtml(backend.toUpperCase())}</span>
        </div>
        <div class="toolbar-group">
          <label class="btn btn-primary btn-sm" style="cursor:pointer;">
            <input type="file" id="lib-upload-input" class="hidden" accept=".mp4,.mov,video/mp4,video/quicktime" />
            + Enviar MP4 / MOV
          </label>
          <button type="button" class="btn btn-secondary btn-sm" id="lib-folder-batch">Agendar pasta em lote</button>
        </div>
      </div>

      ${
        backend !== "local"
          ? `<div class="empty-state">
              <h3>Armazenamento S3 / R2 ativo</h3>
              <p>Neste modo, envie um arquivo MP4/MOV acima para receber a URL pública automaticamente e agendar no editor.</p>
            </div>`
          : state.localMedia.length
            ? `<div class="card-grid-2">
                ${state.localMedia
                  .map(
                    (f) => `
                      <article class="panel-card">
                        <div class="section-head" style="margin-bottom:8px;">
                          <strong>${escapeHtml(f.object_key)}</strong>
                          <span class="mono-caption">${(f.size_bytes / (1024 * 1024)).toFixed(1)} MB</span>
                        </div>
                        <div style="font-size:12px;color:var(--muted);word-break:break-all;margin-bottom:12px;">${escapeHtml(f.media_url)}</div>
                        <button type="button" class="btn btn-primary btn-sm" data-use-media="${escapeHtml(f.media_url)}">Usar no editor</button>
                      </article>
                    `,
                  )
                  .join("")}
              </div>`
            : `<div class="empty-state">
                <h3>Pasta local vazia</h3>
                <p>Coloque vídeos MP4/MOV na pasta configurada em LOCAL_MEDIA_DIR ou faça upload acima.</p>
              </div>`
      }
    `;

    document.getElementById("lib-upload-input").onchange = async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      await uploadMediaFile(file);
      state.composer.mode = "single";
      navigate("composer");
    };
    document.getElementById("lib-folder-batch").onclick = () => {
      state.composer.mode = "folder";
      navigate("composer");
    };
    root.querySelectorAll("[data-use-media]").forEach((btn) => {
      btn.onclick = () => {
        state.composer.mode = "single";
        state.composer.mediaUrl = btn.getAttribute("data-use-media");
        navigate("composer");
      };
    });
  }

  function renderSettings(root) {
    const s = state.systemStatus || buildDemoData().systemStatus;
    root.innerHTML = `
      <div class="card-grid-2">
        <article class="panel-card">
          <h2 class="section-title" style="margin-bottom:12px;">Ambiente e Armazenamento</h2>
          <div class="profile-meta-list" style="margin-bottom:0;">
            <div class="profile-meta-row"><span class="profile-meta-label">Ambiente</span><strong>${escapeHtml(s.app_env)}</strong></div>
            <div class="profile-meta-row"><span class="profile-meta-label">Backend de mídia</span><strong>${escapeHtml(s.storage_backend)}</strong></div>
            <div class="profile-meta-row"><span class="profile-meta-label">Limpeza pós-publicação</span><strong>${escapeHtml(s.media_cleanup_policy)}</strong></div>
            <div class="profile-meta-row"><span class="profile-meta-label">Limite de upload</span><strong>${s.max_upload_mb} MB</strong></div>
          </div>
        </article>
        <article class="panel-card">
          <h2 class="section-title" style="margin-bottom:12px;">API Oficial da Meta</h2>
          <div class="profile-meta-list" style="margin-bottom:14px;">
            <div class="profile-meta-row"><span class="profile-meta-label">Versão da Graph API</span><strong>${escapeHtml(s.meta_api_version)}</strong></div>
            <div class="profile-meta-row"><span class="profile-meta-label">Fluxo de login</span><strong>Instagram Login</strong></div>
            <div class="profile-meta-row"><span class="profile-meta-label">Contas permitidas</span><strong>Business / Creator</strong></div>
          </div>
          <p style="margin:0;font-size:12.5px;color:var(--muted);">Alterações de credenciais e variáveis devem ser feitas no arquivo <code>.env</code> e aplicadas reiniciando os serviços Docker.</p>
        </article>
      </div>
    `;
  }

  async function triggerPublishNow(postId) {
    if (state.demoMode) {
      showToast("Modo demonstração: publicação real requer PostgreSQL + Celery.");
      return;
    }
    try {
      await apiJson(`/posts/${postId}/publish-now`, { method: "POST" });
      showToast("Publicação imediata enfileirada no worker.");
      await loadAllData();
    } catch (err) {
      showToast(`Erro: ${err.message}`, true);
    }
  }

  async function triggerCancelPost(postId) {
    if (state.demoMode) {
      showToast("Modo demonstração: cancelamento real requer PostgreSQL.");
      return;
    }
    try {
      await apiJson(`/posts/${postId}/cancel`, { method: "POST" });
      showToast("Post cancelado.");
      closeModal();
      await loadAllData();
    } catch (err) {
      showToast(`Erro: ${err.message}`, true);
    }
  }

  async function openPostDetailModal(postId) {
    const localPost = state.posts.find((p) => p.id === postId);
    if (!localPost) return;

    let detail = { ...localPost, attempts: [] };
    if (!state.demoMode) {
      detail = await apiJson(`/posts/${postId}`).catch(() => detail);
    }

    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";
    modal.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <div>
            <div class="mono-caption" style="margin-bottom:4px;">DETALHE DO REEL</div>
            <h2 class="section-title">${escapeHtml(firstLineTitle(detail.caption))}</h2>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Fechar</button>
        </div>
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:14px;">
          ${statusPillHtml(detail.status)}
          <span class="mono-caption">${formatShortDateTime(detail.scheduled_at)}</span>
        </div>
        <p style="margin:0 0 12px;white-space:pre-wrap;">${escapeHtml(detail.caption || "(Sem legenda)")}</p>
        <div style="font-size:12px;color:var(--muted);word-break:break-all;margin-bottom:14px;">
          Mídia: ${escapeHtml(detail.media_url)}
          ${detail.permalink ? `<br>Permalink: <a href="${escapeHtml(detail.permalink)}" target="_blank" rel="noopener noreferrer" style="text-decoration:underline;">${escapeHtml(detail.permalink)}</a>` : ""}
        </div>
        <h3 style="font-size:14px;margin:16px 0 8px;">Tentativas de publicação (${detail.attempts.length})</h3>
        ${
          detail.attempts.length
            ? detail.attempts
                .map(
                  (a) => `
                    <div class="panel-card" style="padding:10px 12px;margin-bottom:8px;">
                      <div style="display:flex;justify-content:space-between;font-family:var(--font-mono);font-size:11.5px;">
                        <strong>${escapeHtml(a.status_code)}</strong>
                        <span>${formatShortDateTime(a.tried_at)}</span>
                      </div>
                      ${a.error ? `<div style="color:var(--error);font-size:12px;margin-top:4px;">${escapeHtml(a.error)}</div>` : ""}
                    </div>
                  `,
                )
                .join("")
            : `<p style="font-size:12.5px;color:var(--muted);margin:0 0 16px;">Nenhuma tentativa registrada ainda.</p>`
        }
        <div class="toolbar-group" style="margin-top:16px;">
          ${
            detail.status === "scheduled" || detail.status === "failed"
              ? `<button type="button" class="btn btn-primary btn-sm" id="modal-publish-now">Publicar agora</button>`
              : ""
          }
          ${
            detail.status === "scheduled"
              ? `<button type="button" class="btn btn-secondary btn-sm" id="modal-cancel-post">Cancelar agendamento</button>`
              : ""
          }
        </div>
      </div>
    `;

    document.getElementById("modal-close-btn").onclick = closeModal;
    modal.onclick = (e) => { if (e.target === modal) closeModal(); };
    const pubBtn = document.getElementById("modal-publish-now");
    if (pubBtn) pubBtn.onclick = () => triggerPublishNow(detail.id);
    const cancelBtn = document.getElementById("modal-cancel-post");
    if (cancelBtn) cancelBtn.onclick = () => triggerCancelPost(detail.id);
  }

  function openPermissionsModal(username) {
    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";
    modal.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <div>
            <div class="mono-caption" style="margin-bottom:4px;">INSTAGRAM LOGIN</div>
            <h2 class="section-title">Permissões de @${escapeHtml(username)}</h2>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Fechar</button>
        </div>
        <p style="font-size:13px;color:var(--muted);margin-top:0;">Escopos oficiais solicitados em <code>graph.instagram.com</code>:</p>
        <ul style="font-size:13px;line-height:1.7;">
          <li><code>instagram_business_basic</code> — leitura de perfil Business/Creator conectado.</li>
          <li><code>instagram_business_content_publish</code> — criação e publicação de contêineres de Reels.</li>
        </ul>
      </div>
    `;
    document.getElementById("modal-close-btn").onclick = closeModal;
    modal.onclick = (e) => { if (e.target === modal) closeModal(); };
  }

  function openLogsModal() {
    const recentErrors = state.posts.filter((p) => p.latest_attempt_error || p.status === "published").slice(0, 10);
    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";
    modal.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <div>
            <div class="mono-caption" style="margin-bottom:4px;">HISTÓRICO RECENTE</div>
            <h2 class="section-title">Últimas execuções</h2>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Fechar</button>
        </div>
        ${
          recentErrors.length
            ? recentErrors
                .map(
                  (p) => `
                    <div class="panel-card" style="padding:10px 12px;margin-bottom:8px;">
                      <div style="display:flex;justify-content:space-between;">
                        <strong>${escapeHtml(firstLineTitle(p.caption))}</strong>
                        ${statusPillHtml(p.status)}
                      </div>
                      ${p.latest_attempt_error ? `<div style="color:var(--error);font-size:12px;margin-top:4px;">${escapeHtml(p.latest_attempt_error)}</div>` : ""}
                    </div>
                  `,
                )
                .join("")
            : `<p style="color:var(--muted);font-size:13px;">Nenhuma execução recente registrada.</p>`
        }
      </div>
    `;
    document.getElementById("modal-close-btn").onclick = closeModal;
    modal.onclick = (e) => { if (e.target === modal) closeModal(); };
  }

  function openSearchModal() {
    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";
    modal.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <input id="global-search-input" class="text-input" style="width:100%;" type="search" placeholder="Buscar posts por legenda, status ou @conta..." autofocus />
          <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Esc</button>
        </div>
        <div id="global-search-results"></div>
      </div>
    `;
    const input = document.getElementById("global-search-input");
    const resultsEl = document.getElementById("global-search-results");

    const drawResults = () => {
      const q = input.value.trim().toLowerCase();
      const matched = state.posts
        .filter((p) => !q || (p.caption || "").toLowerCase().includes(q) || p.status.includes(q))
        .slice(0, 8);
      resultsEl.innerHTML = matched.length
        ? matched
            .map(
              (p) => `
                <div class="account-summary-row" style="cursor:pointer;" data-search-post="${escapeHtml(p.id)}">
                  <div>
                    <div class="account-handle">${escapeHtml(firstLineTitle(p.caption))}</div>
                    <div class="account-platform">${formatShortDateTime(p.scheduled_at)}</div>
                  </div>
                  ${statusPillHtml(p.status)}
                </div>
              `,
            )
            .join("")
        : `<p style="color:var(--muted);font-size:13px;">Nenhum resultado encontrado.</p>`;

      resultsEl.querySelectorAll("[data-search-post]").forEach((row) => {
        row.onclick = () => openPostDetailModal(row.getAttribute("data-search-post"));
      });
    };

    input.oninput = drawResults;
    drawResults();
    document.getElementById("modal-close-btn").onclick = closeModal;
    modal.onclick = (e) => { if (e.target === modal) closeModal(); };
    setTimeout(() => input.focus(), 20);
  }

  function closeModal() {
    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop hidden";
    modal.innerHTML = "";
  }

  function navigate(view) {
    state.view = view;
    window.location.hash = view;
    window.scrollTo(0, 0);
    document.getElementById("sidebar").classList.remove("open");
    document.getElementById("mobile-backdrop").classList.add("hidden");
    render();
  }

  function render() {
    renderSidebarState();
    renderHeader();
    renderModeBanner();
    const root = document.getElementById("view-root");
    const views = {
      dashboard: renderDashboard,
      calendar: renderCalendar,
      composer: renderComposer,
      queue: renderQueue,
      drafts: renderDrafts,
      library: renderLibrary,
      accounts: renderAccounts,
      settings: renderSettings,
      health: renderHealth,
    };
    const fn = views[state.view] || renderDashboard;
    fn(root);
  }

  function bindGlobalEvents() {
    document.querySelectorAll("[data-nav]").forEach((btn) => {
      btn.onclick = (e) => {
        e.preventDefault();
        navigate(btn.getAttribute("data-nav"));
      };
    });
    document.querySelectorAll("[data-quick-compose]").forEach((btn) => {
      btn.onclick = () => navigate("composer");
    });
    document.getElementById("workspace-switcher").onclick = () => navigate("accounts");

    const sidebar = document.getElementById("sidebar");
    const backdrop = document.getElementById("mobile-backdrop");
    document.getElementById("mobile-menu-btn").onclick = () => {
      sidebar.classList.toggle("open");
      backdrop.classList.toggle("hidden");
    };
    backdrop.onclick = () => {
      sidebar.classList.remove("open");
      backdrop.classList.add("hidden");
    };

    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openSearchModal();
      } else if (e.key === "Escape") {
        closeModal();
      }
    });

    window.addEventListener("hashchange", () => {
      const hashView = window.location.hash.replace(/^#/, "");
      if (hashView && hashView !== state.view) {
        state.view = hashView;
        render();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    const initialHash = window.location.hash.replace(/^#/, "");
    if (initialHash) state.view = initialHash;
    bindGlobalEvents();
    loadAllData();
  });
})();
