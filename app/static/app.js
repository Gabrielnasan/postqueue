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
    integrationConfig: null,
    integrationForm: {
      storageProvider: "local",
      localMediaDir: "./media",
      localMediaPublicBaseUrl: "http://localhost:8000/media/files",
      mediaCleanupPolicy: "none",
      r2AccountId: "",
      s3EndpointUrl: "",
      s3PublicBaseUrl: "",
      s3Bucket: "",
      s3Region: "us-east-1",
      s3AccessKeyId: "",
      s3SecretAccessKey: "",
      metaAppId: "",
      metaAppSecret: "",
      metaAuthMode: "unified_login",
      metaConfigId: "",
      metaRedirectUri: `${window.location.origin}/auth/instagram/callback`,
      metaApiVersion: "v22.0",
      hasS3Secret: false,
      hasMetaSecret: false,
      metaConfigured: false,
      defaultMediaRoot: "./media",
      storageTestResult: null,
      metaTestResult: null,
      savingStorage: false,
      savingMeta: false,
      testingStorage: false,
      testingMeta: false,
      importingFolder: false,
    },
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

  function formatApiErrorDetail(detail, fallbackStatus) {
    if (Array.isArray(detail)) {
      const formatted = detail.map((item) => {
        if (!item || typeof item !== "object") return String(item || "");
        const loc = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : "";
        const msg = String(item.msg || "");
        if (loc === "media_url" && /http or https|valid host/i.test(msg)) {
          return "A URL do vídeo precisa começar com http:// ou https:// (ou faça upload do arquivo MP4/MOV).";
        }
        if (loc === "scheduled_at" && /future/i.test(msg)) {
          return "A data e hora de agendamento precisam estar no futuro.";
        }
        if (loc === "caption" && /2200/i.test(msg)) {
          return "A legenda ultrapassa o limite de 2.200 caracteres.";
        }
        return loc ? `${loc}: ${msg}` : msg;
      }).filter(Boolean);
      if (formatted.length) return formatted.join(" ");
    }
    if (typeof detail === "string" && detail.trim()) {
      return detail;
    }
    if (detail && typeof detail === "object") {
      return JSON.stringify(detail);
    }
    return `Erro HTTP ${fallbackStatus}`;
  }

  async function apiRequest(url, options = {}) {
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
      const rawDetail = data && (data.detail ?? data.message);
      throw new Error(formatApiErrorDetail(rawDetail, resp.status));
    }
    return { data, headers: resp.headers };
  }

  async function apiJson(url, options = {}) {
    const { data } = await apiRequest(url, options);
    return data;
  }

  function syncIntegrationForm(cfg) {
    if (!cfg) return;
    const f = state.integrationForm;
    const endpoint = cfg.s3_endpoint_url || "";
    const r2Match = endpoint.match(/^https?:\/\/([a-z0-9-]+)\.r2\.cloudflarestorage\.com/i);
    f.storageProvider =
      cfg.storage_provider ||
      (cfg.storage_backend === "local" ? "local" : r2Match ? "r2" : "s3");
    f.localMediaDir = cfg.local_media_dir || "./media";
    f.localMediaPublicBaseUrl =
      cfg.local_media_public_base_url || `${window.location.origin}/media/files`;
    f.mediaCleanupPolicy = cfg.media_cleanup_policy || "none";
    f.r2AccountId = r2Match ? r2Match[1] : f.r2AccountId;
    f.s3EndpointUrl = endpoint;
    f.s3PublicBaseUrl = cfg.s3_public_base_url || "";
    f.s3Bucket = cfg.s3_bucket || "";
    f.s3Region = cfg.s3_region || "us-east-1";
    f.s3AccessKeyId = cfg.s3_access_key_id || "";
    f.s3SecretAccessKey = "";
    f.metaAppId = cfg.meta_app_id || "";
    f.metaAppSecret = "";
    f.metaAuthMode = cfg.meta_auth_mode || "unified_login";
    f.metaConfigId = cfg.meta_config_id || "";
    f.metaRedirectUri = cfg.meta_redirect_uri || `${window.location.origin}/auth/instagram/callback`;
    f.metaApiVersion = cfg.meta_api_version || "v22.0";
    f.hasS3Secret = Boolean(cfg.has_s3_secret_access_key);
    f.hasMetaSecret = Boolean(cfg.has_meta_app_secret);
    f.metaConfigured = Boolean(cfg.meta_configured);
    f.defaultMediaRoot = cfg.default_media_root || "./media";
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

    const [statusResp, configResp] = await Promise.all([
      apiJson("/system/status").catch(() => null),
      apiJson("/integrations/config").catch(() => null),
    ]);
    state.systemStatus = statusResp;
    state.integrationConfig = configResp;
    syncIntegrationForm(configResp);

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

    const activeBackend = configResp?.storage_backend || statusResp?.storage_backend;
    if (activeBackend === "local") {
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
                  <p>Conecte sua conta Business ou Creator pela API oficial da Meta.</p>
                  <button type="button" class="btn btn-primary btn-sm" data-connect-meta="token">+ Conectar com a Meta</button>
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
      const url = c.mediaUrl.trim();
      if (!url) {
        return { ok: false, message: "Faça upload de um MP4/MOV ou informe a URL pública." };
      }
      if (!/^https?:\/\/\S+/i.test(url)) {
        return {
          ok: false,
          message: "Informe uma URL pública válida começando com http:// ou https:// (ou faça upload de um MP4/MOV).",
        };
      }
      if (/drive\.google\.com|dropbox\.com|wetransfer\.com|we\.tl/i.test(url)) {
        return { ok: false, message: "Links do Drive, Dropbox ou WeTransfer não funcionam na API da Meta." };
      }
    }
    if (!c.publishNow) {
      const scheduledDt = new Date(`${c.date}T${c.time}:00`);
      if (Number.isNaN(scheduledDt.getTime()) || scheduledDt.getTime() <= Date.now()) {
        return { ok: false, message: "Escolha uma data e hora no futuro para o agendamento." };
      }
    }
    return { ok: true, message: "Formato compatível com o Instagram Reels" };
  }

  function refreshComposerValidationBanner() {
    const box = document.querySelector(".validation-note");
    if (!box) return;
    const v = validateComposerLive();
    box.className = `validation-note${v.ok ? "" : " invalid"}`;
    box.innerHTML = `<span>${v.ok ? "✓" : "!"}</span><span>${escapeHtml(v.message)}</span>`;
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
                    <button type="button" class="btn btn-primary btn-sm" data-connect-meta="token">+ Conectar com a Meta</button>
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
                  <div style="margin-top:8px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:12px;color:var(--muted);">
                    <span>
                      Entrega ativa:
                      <strong>${
                        state.integrationForm.storageProvider === "r2"
                          ? "Cloudflare R2 (URL pública HTTPS)"
                          : state.integrationForm.storageProvider === "local"
                            ? /^https?:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/i.test(
                                c.mediaUrl || state.integrationForm.localMediaPublicBaseUrl || "",
                              )
                              ? "Envio direto à Meta (rupload — Login Unificado)"
                              : "Pasta local + URL pública HTTPS"
                            : "S3 / MinIO"
                      }</strong>
                    </span>
                    <button type="button" class="section-link" id="composer-go-settings">Alternar Pasta local / Cloudflare R2 →</button>
                  </div>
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
        refreshComposerValidationBanner();
      };
    }

    const compGoSettings = document.getElementById("composer-go-settings");
    if (compGoSettings) {
      compGoSettings.onclick = () => navigate("settings");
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
      refreshComposerValidationBanner();
    };

    document.getElementById("insert-hashtag-btn").onclick = () => {
      const prefix = state.composer.caption && !state.composer.caption.endsWith(" ") ? " " : "";
      state.composer.caption += `${prefix}#reels `;
      render();
    };

    document.getElementById("schedule-date-input").onchange = (e) => {
      state.composer.date = e.target.value;
      refreshComposerValidationBanner();
    };
    document.getElementById("schedule-time-input").onchange = (e) => {
      state.composer.time = e.target.value;
      refreshComposerValidationBanner();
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
        const msg = formatApiErrorDetail(data.detail || data.message, resp.status);
        const hint = resp.status === 502 ? " Confira o modo de armazenamento em Configurações." : "";
        throw new Error(`${msg}${hint}`);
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
    const validation = validateComposerLive();
    if (!validation.ok) {
      showToast(validation.message, true);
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
        const invalidUrl = urls.find((u) => !/^https?:\/\/\S+/i.test(u));
        if (invalidUrl) {
          showToast("Todas as URLs do lote precisam começar com http:// ou https://.", true);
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
                  const isUnified = acc.auth_mode === "unified_login";
                  return `
                    <article class="profile-card">
                      <div class="profile-cover${idx % 2 === 1 ? " alt" : ""}">
                        <span class="profile-platform-badge">${IG_ICON_SVG}</span>
                      </div>
                      <div class="profile-body">
                        <div class="profile-head">
                          <div>
                            <h3 class="profile-name">@${escapeHtml(acc.username)}</h3>
                            <span class="profile-sub">Instagram / ${escapeHtml(acc.account_type === "business" ? "Business" : "Creator")} · ${isUnified ? "Login Unificado" : "Instagram Login"}</span>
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
                          ${
                            acc.client_business_id
                              ? `<div class="profile-meta-row">
                                  <span class="profile-meta-label">Portfólio Meta</span>
                                  <code>${escapeHtml(acc.client_business_id)}</code>
                                </div>`
                              : ""
                          }
                          <div class="profile-meta-row">
                            <span class="profile-meta-label">Permissões</span>
                            <button type="button" class="section-link" data-acc-perms="${escapeHtml(acc.username)}">Ver detalhes ↗</button>
                          </div>
                        </div>
                        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                          <div class="toolbar-group">
                            <button type="button" class="btn btn-secondary btn-sm" data-acc-manage="${escapeHtml(acc.id)}">⚙ Gerenciar conexão</button>
                            <button type="button" class="btn btn-secondary btn-sm" data-acc-quota="${escapeHtml(acc.id)}">Cota ao vivo</button>
                          </div>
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
              <p>Use o Login Unificado da Meta (ou Token / Instagram Login) para conectar suas contas Business ou Creator.</p>
            </div>`
      }

      <div class="section-head">
        <h2 class="section-title">Adicionar uma conta</h2>
        <div class="toolbar-group">
          <button type="button" class="btn btn-secondary" id="accounts-go-settings">Configurar Storage / Meta</button>
          <button type="button" class="btn btn-primary" data-connect-meta="token">+ Conectar com a Meta</button>
        </div>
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
          <p class="onboarding-desc">Confira e aceite as permissões no Login OAuth (Meta) ou cole seu token oficial; tokens são criptografados no banco.</p>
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
    root.querySelectorAll("[data-acc-manage]").forEach((btn) => {
      btn.onclick = () => openManageAccountModal(btn.getAttribute("data-acc-manage"));
    });
    root.querySelectorAll("[data-acc-quota]").forEach((btn) => {
      btn.onclick = () => checkLiveAccountQuota(btn.getAttribute("data-acc-quota"));
    });
    root.querySelectorAll("[data-acc-filter]").forEach((btn) => {
      btn.onclick = () => {
        state.queueAccountFilter = btn.getAttribute("data-acc-filter");
        navigate("queue");
      };
    });
    const goSettingsBtn = document.getElementById("accounts-go-settings");
    if (goSettingsBtn) goSettingsBtn.onclick = () => navigate("settings");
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

  async function uploadMultipleMediaFiles(fileList) {
    const allowed = Array.from(fileList || []).filter((file) =>
      /\.(mp4|mov)$/i.test(file.name),
    );
    if (!allowed.length) {
      showToast("Nenhum vídeo MP4 ou MOV encontrado na pasta selecionada.", true);
      return;
    }

    state.integrationForm.importingFolder = true;
    render();
    let uploaded = 0;
    let failed = 0;

    for (const file of allowed) {
      const form = new FormData();
      form.append("file", file);
      try {
        const resp = await fetch("/media/upload", { method: "POST", body: form });
        if (!resp.ok) {
          failed += 1;
        } else {
          uploaded += 1;
        }
      } catch {
        failed += 1;
      }
    }

    state.integrationForm.importingFolder = false;
    if (uploaded > 0) {
      showToast(`${uploaded} vídeo(s) importado(s)${failed ? ` (${failed} falhou)` : ""}.`);
    } else {
      showToast("Falha ao importar vídeos da pasta selecionada.", true);
    }
    await loadAllData();
  }

  function renderLibrary(root) {
    const cfg = state.integrationConfig;
    const provider =
      cfg?.storage_provider ||
      (state.systemStatus?.storage_backend === "local" ? "local" : "s3");
    const backend = cfg?.storage_backend || state.systemStatus?.storage_backend || "s3";
    const providerLabels = {
      local: "Pasta local",
      r2: "Cloudflare R2",
      s3: "Amazon S3",
      minio: "MinIO / S3",
    };

    root.innerHTML = `
      <div class="toolbar-row">
        <div class="toolbar-group">
          <span class="pill pill-active"><span class="pill-dot"></span>${escapeHtml(providerLabels[provider] || backend)}</span>
          <button type="button" class="btn btn-secondary btn-sm" id="lib-switch-mode">Trocar modo de conexão →</button>
        </div>
        <div class="toolbar-group">
          <label class="btn btn-secondary btn-sm" style="cursor:pointer;">
            <input type="file" id="lib-folder-import" class="hidden" webkitdirectory directory multiple />
            ${state.integrationForm.importingFolder ? "Importando pasta..." : "Importar pasta do PC"}
          </label>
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
              <h3>Armazenamento ${escapeHtml(providerLabels[provider] || "S3")} ativo</h3>
              <p>Envie um arquivo ou importe uma pasta do seu computador acima para gerar URLs públicas automaticamente e agendar no editor.</p>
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
                <h3>Pasta local vazia (${escapeHtml(cfg?.local_media_dir || "./media")})</h3>
                <p>Coloque vídeos MP4/MOV na pasta configurada, importe uma pasta do seu computador acima ou selecione outra pasta em Configurações.</p>
              </div>`
      }
    `;

    document.getElementById("lib-switch-mode").onclick = () => navigate("settings");
    document.getElementById("lib-folder-import").onchange = async (e) => {
      if (e.target.files?.length) await uploadMultipleMediaFiles(e.target.files);
    };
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

  async function openFolderPickerModal() {
    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";
    modal.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <div>
            <div class="mono-caption" style="margin-bottom:4px;">PASTA LOCAL</div>
            <h2 class="section-title">Selecionar pasta de vídeos</h2>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Fechar</button>
        </div>
        <div id="folder-picker-body">
          <p class="field-hint">Carregando pastas disponíveis...</p>
        </div>
      </div>
    `;
    document.getElementById("modal-close-btn").onclick = closeModal;
    modal.onclick = (e) => { if (e.target === modal) closeModal(); };

    const drawFolders = async () => {
      const body = document.getElementById("folder-picker-body");
      try {
        const data = await apiJson("/integrations/local/folders");
        const currentDir = state.integrationForm.localMediaDir;
        body.innerHTML = `
          <p class="field-hint" style="margin-bottom:12px;">
            Raiz montada no container: <code>${escapeHtml(data.root_dir)}</code>
          </p>
          <div class="folder-list">
            ${
              data.folders.length
                ? data.folders
                    .map(
                      (folder) => `
                        <button type="button" class="folder-row${folder.full_path === currentDir || (folder.relative_path === "" && currentDir === state.integrationForm.defaultMediaRoot) ? " selected" : ""}" data-select-folder="${escapeHtml(folder.full_path)}">
                          <span>
                            <strong style="display:block;font-size:13.5px;">${escapeHtml(folder.name)}</strong>
                            <span style="font-size:11.5px;color:var(--muted);">${escapeHtml(folder.full_path)}</span>
                          </span>
                          <span class="mono-caption">${folder.video_count} vídeo(s)</span>
                        </button>
                      `,
                    )
                    .join("")
                : `<p class="field-hint">Nenhuma subpasta encontrada nesta raiz.</p>`
            }
          </div>
          <div class="input-with-btn">
            <input id="new-subfolder-input" class="text-input" type="text" placeholder="Nova subpasta (ex.: cortes-semana)" />
            <button type="button" class="btn btn-primary btn-sm" id="create-subfolder-btn">+ Criar pasta</button>
          </div>
        `;

        body.querySelectorAll("[data-select-folder]").forEach((btn) => {
          btn.onclick = () => {
            state.integrationForm.localMediaDir = btn.getAttribute("data-select-folder");
            state.integrationForm.storageTestResult = null;
            closeModal();
            render();
            showToast("Pasta selecionada. Clique em 'Salvar conexão' para aplicar.");
          };
        });

        document.getElementById("create-subfolder-btn").onclick = async () => {
          const nameInput = document.getElementById("new-subfolder-input");
          const rel = nameInput.value.trim();
          if (!rel) return;
          try {
            const created = await apiJson("/integrations/local/folders", {
              method: "POST",
              body: JSON.stringify({ relative_path: rel }),
            });
            state.integrationForm.localMediaDir = created.full_path;
            showToast(`Pasta '${created.name}' criada e selecionada.`);
            await drawFolders();
            render();
          } catch (err) {
            showToast(`Erro ao criar pasta: ${err.message}`, true);
          }
        };
      } catch (err) {
        body.innerHTML = `<p style="color:var(--error);font-size:13px;">Erro ao listar pastas: ${escapeHtml(err.message)}</p>`;
      }
    };

    await drawFolders();
  }

  function buildStoragePayload() {
    const f = state.integrationForm;
    const provider = f.storageProvider;
    const backend = provider === "local" ? "local" : "s3";
    const payload = {
      storage_backend: backend,
      storage_provider: provider,
      media_cleanup_policy: f.mediaCleanupPolicy,
    };
    if (backend === "local") {
      payload.local_media_dir = f.localMediaDir.trim();
      payload.local_media_public_base_url = f.localMediaPublicBaseUrl.trim();
    } else {
      payload.s3_endpoint_url = f.s3EndpointUrl.trim();
      payload.s3_public_base_url = f.s3PublicBaseUrl.trim();
      payload.s3_bucket = f.s3Bucket.trim();
      payload.s3_region = f.s3Region.trim() || "us-east-1";
      payload.s3_access_key_id = f.s3AccessKeyId.trim();
      if (f.s3SecretAccessKey.trim()) {
        payload.s3_secret_access_key = f.s3SecretAccessKey.trim();
      }
    }
    return payload;
  }

  function buildMetaPayload() {
    const f = state.integrationForm;
    const payload = {
      meta_auth_mode: f.metaAuthMode || "unified_login",
      meta_app_id: f.metaAppId.trim(),
      meta_config_id: f.metaConfigId.trim(),
      meta_redirect_uri: f.metaRedirectUri.trim(),
      meta_api_version: f.metaApiVersion.trim() || "v22.0",
    };
    if (f.metaAppSecret.trim()) {
      payload.meta_app_secret = f.metaAppSecret.trim();
    }
    return payload;
  }

  function renderSettings(root) {
    const f = state.integrationForm;
    const isLocal = f.storageProvider === "local";
    const isR2 = f.storageProvider === "r2";
    const s = state.systemStatus;

    root.innerHTML = `
      <div class="settings-stack">
        <article class="panel-card">
          <div class="section-head">
            <div>
              <div class="mono-caption" style="margin-bottom:4px;">01  /  MODO DE CONEXÃO DE MÍDIA</div>
              <h2 class="section-title">Armazenamento e entrega dos Reels</h2>
            </div>
            <span class="pill ${isLocal ? "pill-scheduled" : "pill-active"}">
              <span class="pill-dot"></span>${isLocal ? "Pasta local" : isR2 ? "Cloudflare R2" : "S3 / MinIO"}
            </span>
          </div>

          <div class="format-tabs" style="margin-bottom:18px;">
            <button type="button" class="format-tab${isLocal ? " active" : ""}" data-storage-mode="local">Pasta local (Envio direto Meta)</button>
            <button type="button" class="format-tab${isR2 ? " active" : ""}" data-storage-mode="r2">Cloudflare R2 (CDN pública)</button>
            <button type="button" class="format-tab${f.storageProvider === "s3" || f.storageProvider === "minio" ? " active" : ""}" data-storage-mode="s3">S3 / MinIO</button>
          </div>

          ${
            isLocal
              ? `
                <div class="panel-card" style="background:var(--stone);margin-bottom:14px;padding:12px 14px;">
                  <div style="font-size:12.5px;line-height:1.55;">
                    <strong>Opção 1 (100% local):</strong> com <strong>Login Unificado</strong>, o Postqueue envia o arquivo MP4/MOV diretamente da pasta local para os servidores da Meta (<code>rupload.facebook.com</code>) na hora agendada, sem precisar de URL pública ou Cloudflare.<br/>
                    <strong>Opção 2 (Fallback):</strong> caso algum Reel longo dê timeout no envio direto ou você use <em>Instagram Login legado</em>, alterne para a aba <strong>Cloudflare R2 (CDN pública)</strong> ao lado.
                  </div>
                </div>
                <div class="form-grid-2">
                  <div class="field-group">
                    <label class="field-label" for="cfg-local-dir">Pasta monitorada (container)</label>
                    <div class="input-with-btn">
                      <input id="cfg-local-dir" class="text-input" type="text" value="${escapeHtml(f.localMediaDir)}" placeholder="/app/media" />
                      <button type="button" class="btn btn-secondary btn-sm" id="cfg-browse-folder-btn">Selecionar pasta</button>
                    </div>
                    <p class="field-hint">No Docker Compose, a pasta <code>./media</code> do projeto já está montada em <code>/app/media</code>.</p>
                  </div>

                  <div class="field-group">
                    <label class="field-label" for="cfg-local-url">URL base local / túnel (opcional para Login Unificado)</label>
                    <input id="cfg-local-url" class="text-input" type="url" value="${escapeHtml(f.localMediaPublicBaseUrl)}" placeholder="http://localhost:8000/media/files" />
                    <p class="field-hint">No Login Unificado pode manter <code>localhost:8000</code>. Túnel HTTPS só é necessário para Instagram Login legado ou acesso externo.</p>
                  </div>
                </div>

                <div style="margin-top:14px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:12px 14px;background:var(--stone);border-radius:10px;">
                  <div>
                    <strong style="font-size:13px;display:block;">Importar vídeos de uma pasta do computador</strong>
                    <span class="field-hint">Escolha qualquer pasta do Windows para enviar os MP4/MOV diretamente para a pasta do Postqueue.</span>
                  </div>
                  <label class="btn btn-secondary btn-sm" style="cursor:pointer;">
                    <input type="file" id="cfg-pc-folder-import" class="hidden" webkitdirectory directory multiple />
                    ${f.importingFolder ? "Enviando vídeos..." : "Selecionar pasta do PC"}
                  </label>
                </div>
              `
              : `
                ${
                  isR2
                    ? `<div class="panel-card" style="background:var(--stone);margin-bottom:14px;padding:12px 14px;">
                        <div style="font-size:12.5px;line-height:1.55;">
                          <strong>Cloudflare R2 (Opção 2 / Fallback CDN pública):</strong><br/>
                          <strong>1.</strong> No painel da Cloudflare → <strong>R2 Object Storage</strong>, crie um bucket e ative a <strong>Public Development URL</strong> (<code>https://pub-xxxx.r2.dev</code>) ou domínio customizado.<br/>
                          <strong>2.</strong> Em <strong>Manage R2 API Tokens</strong>, gere uma chave com permissão de <em>Object Read & Write</em> para o bucket.<br/>
                          <strong>3.</strong> Preencha abaixo, clique em <strong>Testar conexão</strong> e depois em <strong>Salvar conexão</strong>.
                        </div>
                      </div>`
                    : ""
                }
                <div class="form-grid-2">
                  ${
                    isR2
                      ? `
                        <div class="field-group">
                          <label class="field-label" for="cfg-r2-account">Cloudflare Account ID</label>
                          <input id="cfg-r2-account" class="text-input" type="text" value="${escapeHtml(f.r2AccountId)}" placeholder="ex.: 4a1b2c3d4e5f67890abcdef" />
                          <p class="field-hint">Preenche automaticamente o endpoint S3 da Cloudflare R2 e região <code>auto</code>.</p>
                        </div>
                      `
                      : `
                        <div class="field-group">
                          <label class="field-label" for="cfg-s3-region">Região S3</label>
                          <input id="cfg-s3-region" class="text-input" type="text" value="${escapeHtml(f.s3Region)}" placeholder="us-east-1" />
                        </div>
                      `
                  }

                  <div class="field-group">
                    <label class="field-label" for="cfg-s3-endpoint">${isR2 ? "Endpoint R2" : "Endpoint URL (S3 / MinIO)"}</label>
                    <input id="cfg-s3-endpoint" class="text-input" type="url" value="${escapeHtml(f.s3EndpointUrl)}" placeholder="${isR2 ? "https://<account-id>.r2.cloudflarestorage.com" : "http://minio:9000"}" />
                  </div>

                  <div class="field-group">
                    <label class="field-label" for="cfg-s3-public">URL pública do bucket (HTTPS)</label>
                    <input id="cfg-s3-public" class="text-input" type="url" value="${escapeHtml(f.s3PublicBaseUrl)}" placeholder="${isR2 ? "https://pub-xxxx.r2.dev" : "https://cdn.seudominio.com/postqueue-media"}" />
                  </div>

                  <div class="field-group">
                    <label class="field-label" for="cfg-s3-bucket">Nome do Bucket</label>
                    <input id="cfg-s3-bucket" class="text-input" type="text" value="${escapeHtml(f.s3Bucket)}" placeholder="postqueue-media" />
                  </div>

                  <div class="field-group">
                    <label class="field-label" for="cfg-s3-key">Access Key ID (Token R2 / S3)</label>
                    <input id="cfg-s3-key" class="text-input" type="text" value="${escapeHtml(f.s3AccessKeyId)}" placeholder="Access Key ID" autocomplete="off" />
                  </div>

                  <div class="field-group">
                    <label class="field-label" for="cfg-s3-secret">
                      <span>Secret Access Key / Token</span>
                      ${f.hasS3Secret ? `<span class="pill pill-active" style="padding:2px 8px;font-size:11px;"><span class="pill-dot"></span>Token salvo</span>` : ""}
                    </label>
                    <input id="cfg-s3-secret" class="text-input" type="password" value="${escapeHtml(f.s3SecretAccessKey)}" placeholder="${f.hasS3Secret ? "•••••••• (salvo — deixe vazio para manter)" : "Cole sua Secret Access Key"}" autocomplete="new-password" />
                  </div>
                </div>
              `
          }

          <div class="toolbar-row" style="margin-top:18px;margin-bottom:0;">
            <div class="toolbar-group">
              <span class="mono-caption">LIMPEZA PÓS-PUBLICAÇÃO:</span>
              <div class="segmented">
                ${[
                  ["none", "Manter"],
                  ["archive", "Arquivar"],
                  ["delete", "Excluir"],
                ]
                  .map(
                    ([val, label]) =>
                      `<button type="button" class="segmented-btn${f.mediaCleanupPolicy === val ? " active" : ""}" data-cleanup-mode="${val}">${label}</button>`,
                  )
                  .join("")}
              </div>
            </div>

            <div class="toolbar-group">
              <button type="button" class="btn btn-secondary" id="cfg-test-storage-btn"${f.testingStorage ? " disabled" : ""}>
                ${f.testingStorage ? "Testando..." : "Testar conexão"}
              </button>
              <button type="button" class="btn btn-primary" id="cfg-save-storage-btn"${f.savingStorage ? " disabled" : ""}>
                ${f.savingStorage ? "Salvando..." : "Salvar conexão"}
              </button>
            </div>
          </div>

          ${
            f.storageTestResult
              ? `<div class="test-result-box ${f.storageTestResult.ok ? "ok" : "err"}">${escapeHtml(f.storageTestResult.message)}</div>`
              : ""
          }
        </article>

        <article class="panel-card">
          <div class="section-head">
            <div>
              <div class="mono-caption" style="margin-bottom:4px;">02  /  API OFICIAL DA META</div>
              <h2 class="section-title">${f.metaAuthMode === "unified_login" ? "Login Unificado da Meta (Recomendado)" : "Instagram Login (Legado)"}</h2>
            </div>
            <span class="pill ${f.metaConfigured ? "pill-active" : "pill-degraded"}">
              <span class="pill-dot"></span>${f.metaConfigured ? "Credenciais salvas" : "Credenciais pendentes"}
            </span>
          </div>

          <div class="format-tabs" style="grid-template-columns:1fr 1fr;margin-bottom:16px;">
            <button type="button" class="format-tab${f.metaAuthMode === "unified_login" ? " active" : ""}" data-meta-auth-mode="unified_login">
              Login Unificado (Meta App + Config ID)
            </button>
            <button type="button" class="format-tab${f.metaAuthMode === "instagram_login" ? " active" : ""}" data-meta-auth-mode="instagram_login">
              Instagram Login (Legado)
            </button>
          </div>

          <div class="form-grid-2">
            <div class="field-group">
              <label class="field-label" for="cfg-meta-id">${f.metaAuthMode === "unified_login" ? "Meta App ID" : "Instagram App ID"}</label>
              <input id="cfg-meta-id" class="text-input" type="text" value="${escapeHtml(f.metaAppId)}" placeholder="${f.metaAuthMode === "unified_login" ? "ID do app em developers.facebook.com" : "ID em Instagram → API setup with Instagram business login"}" autocomplete="off" />
            </div>

            <div class="field-group">
              <label class="field-label" for="cfg-meta-secret">
                <span>${f.metaAuthMode === "unified_login" ? "Meta App Secret" : "Instagram App Secret"}</span>
                ${f.hasMetaSecret ? `<span class="pill pill-active" style="padding:2px 8px;font-size:11px;"><span class="pill-dot"></span>Secret salvo</span>` : ""}
              </label>
              <input id="cfg-meta-secret" class="text-input" type="password" value="${escapeHtml(f.metaAppSecret)}" placeholder="${f.hasMetaSecret ? "•••••••• (criptografado no banco)" : "App Secret do aplicativo na Meta"}" autocomplete="new-password" />
            </div>

            ${
              f.metaAuthMode === "unified_login"
                ? `<div class="field-group">
                    <label class="field-label" for="cfg-meta-config-id">Config ID (Facebook Login for Business)</label>
                    <input id="cfg-meta-config-id" class="text-input" type="text" value="${escapeHtml(f.metaConfigId)}" placeholder="ID da configuração com instagram_basic e instagram_content_publish" autocomplete="off" />
                  </div>`
                : ""
            }

            <div class="field-group">
              <label class="field-label" for="cfg-meta-redirect">Redirect URI (OAuth Callback)</label>
              <div class="input-with-btn">
                <input id="cfg-meta-redirect" class="text-input" type="url" value="${escapeHtml(f.metaRedirectUri)}" placeholder="https://seu-dominio/auth/instagram/callback" />
                <button type="button" class="btn btn-secondary btn-sm" id="cfg-use-origin-btn">Usar URL atual</button>
              </div>
            </div>

            <div class="field-group">
              <label class="field-label" for="cfg-meta-version">Versão da Graph API</label>
              <input id="cfg-meta-version" class="text-input" type="text" value="${escapeHtml(f.metaApiVersion)}" placeholder="v22.0" />
            </div>
          </div>

          <div class="toolbar-row" style="margin-top:18px;margin-bottom:0;">
            <span class="field-hint">Os segredos são criptografados com Fernet no PostgreSQL. Também é possível conectar direto com o Token gerado no painel da Meta.</span>
            <div class="toolbar-group">
              <button type="button" class="btn btn-secondary" id="cfg-test-meta-btn"${f.testingMeta ? " disabled" : ""}>
                ${f.testingMeta ? "Validando..." : "Testar configuração"}
              </button>
              <button type="button" class="btn btn-secondary" id="cfg-save-meta-btn"${f.savingMeta ? " disabled" : ""}>
                ${f.savingMeta ? "Salvando..." : "Salvar Meta"}
              </button>
              <button type="button" class="btn btn-primary" data-connect-meta="token">+ Conectar Instagram</button>
            </div>
          </div>

          ${
            f.metaTestResult
              ? `<div class="test-result-box ${f.metaTestResult.ok ? "ok" : "err"}">${escapeHtml(f.metaTestResult.message)}</div>`
              : ""
          }
        </article>

        <article class="panel-card">
          <div class="section-head" style="margin-bottom:8px;">
            <h2 class="section-title">Resumo da instância</h2>
            <span class="mono-caption">AMBIENTE ${escapeHtml((s?.app_env || "development").toUpperCase())}</span>
          </div>
          <div class="profile-meta-list" style="margin-bottom:0;">
            <div class="profile-meta-row"><span class="profile-meta-label">Fluxo de autenticação</span><strong>${f.metaAuthMode === "unified_login" ? "Login Unificado (graph.facebook.com)" : "Instagram Login (graph.instagram.com)"}</strong></div>
            <div class="profile-meta-row"><span class="profile-meta-label">Limite de upload de vídeo</span><strong>${s?.max_upload_mb || 300} MB (MP4 / MOV)</strong></div>
            <div class="profile-meta-row"><span class="profile-meta-label">Cota de publicação</span><strong>Consultada ao vivo via content_publishing_limit</strong></div>
          </div>
        </article>
      </div>
    `;

    root.querySelectorAll("[data-storage-mode]").forEach((btn) => {
      btn.onclick = () => {
        const nextMode = btn.getAttribute("data-storage-mode");
        f.storageProvider = nextMode;
        f.storageTestResult = null;
        if (nextMode === "r2") {
          f.s3Region = "auto";
          if (f.s3EndpointUrl === "http://minio:9000" || f.s3EndpointUrl === "http://localhost:9000") {
            f.s3EndpointUrl = "";
          }
          if (
            f.s3PublicBaseUrl === "http://localhost:9000/postqueue-media" ||
            f.s3PublicBaseUrl.startsWith("http://minio:9000")
          ) {
            f.s3PublicBaseUrl = "";
          }
          if (f.r2AccountId && !f.s3EndpointUrl.includes("r2.cloudflarestorage.com")) {
            f.s3EndpointUrl = `https://${f.r2AccountId}.r2.cloudflarestorage.com`;
          }
        }
        render();
      };
    });

    root.querySelectorAll("[data-cleanup-mode]").forEach((btn) => {
      btn.onclick = () => {
        f.mediaCleanupPolicy = btn.getAttribute("data-cleanup-mode");
        render();
      };
    });

    const localDirEl = document.getElementById("cfg-local-dir");
    if (localDirEl) localDirEl.oninput = (e) => { f.localMediaDir = e.target.value; };
    const localUrlEl = document.getElementById("cfg-local-url");
    if (localUrlEl) localUrlEl.oninput = (e) => { f.localMediaPublicBaseUrl = e.target.value; };
    const browseBtn = document.getElementById("cfg-browse-folder-btn");
    if (browseBtn) browseBtn.onclick = openFolderPickerModal;
    const pcImportEl = document.getElementById("cfg-pc-folder-import");
    if (pcImportEl) {
      pcImportEl.onchange = async (e) => {
        if (e.target.files?.length) await uploadMultipleMediaFiles(e.target.files);
      };
    }

    const r2AccEl = document.getElementById("cfg-r2-account");
    if (r2AccEl) {
      r2AccEl.oninput = (e) => {
        f.r2AccountId = e.target.value.trim();
        if (f.r2AccountId) {
          f.s3EndpointUrl = `https://${f.r2AccountId}.r2.cloudflarestorage.com`;
          f.s3Region = "auto";
          const epEl = document.getElementById("cfg-s3-endpoint");
          if (epEl) epEl.value = f.s3EndpointUrl;
        }
      };
    }
    const s3RegEl = document.getElementById("cfg-s3-region");
    if (s3RegEl) s3RegEl.oninput = (e) => { f.s3Region = e.target.value; };
    const s3EpEl = document.getElementById("cfg-s3-endpoint");
    if (s3EpEl) s3EpEl.oninput = (e) => { f.s3EndpointUrl = e.target.value; };
    const s3PubEl = document.getElementById("cfg-s3-public");
    if (s3PubEl) s3PubEl.oninput = (e) => { f.s3PublicBaseUrl = e.target.value; };
    const s3BucketEl = document.getElementById("cfg-s3-bucket");
    if (s3BucketEl) s3BucketEl.oninput = (e) => { f.s3Bucket = e.target.value; };
    const s3KeyEl = document.getElementById("cfg-s3-key");
    if (s3KeyEl) s3KeyEl.oninput = (e) => { f.s3AccessKeyId = e.target.value; };
    const s3SecEl = document.getElementById("cfg-s3-secret");
    if (s3SecEl) s3SecEl.oninput = (e) => { f.s3SecretAccessKey = e.target.value; };

    root.querySelectorAll("[data-meta-auth-mode]").forEach((btn) => {
      btn.onclick = () => {
        f.metaAuthMode = btn.getAttribute("data-meta-auth-mode") || "unified_login";
        f.metaTestResult = null;
        render();
      };
    });

    document.getElementById("cfg-meta-id").oninput = (e) => { f.metaAppId = e.target.value; };
    document.getElementById("cfg-meta-secret").oninput = (e) => { f.metaAppSecret = e.target.value; };
    const cfgMetaConfigEl = document.getElementById("cfg-meta-config-id");
    if (cfgMetaConfigEl) cfgMetaConfigEl.oninput = (e) => { f.metaConfigId = e.target.value; };
    document.getElementById("cfg-meta-redirect").oninput = (e) => { f.metaRedirectUri = e.target.value; };
    document.getElementById("cfg-meta-version").oninput = (e) => { f.metaApiVersion = e.target.value; };
    document.getElementById("cfg-use-origin-btn").onclick = () => {
      f.metaRedirectUri = `${window.location.origin}/auth/instagram/callback`;
      render();
    };

    document.getElementById("cfg-test-storage-btn").onclick = async () => {
      if (state.demoMode) {
        showToast("Saia do modo demonstração para testar a conexão real.");
        return;
      }
      f.testingStorage = true;
      render();
      try {
        f.storageTestResult = await apiJson("/integrations/storage/test", {
          method: "POST",
          body: JSON.stringify(buildStoragePayload()),
        });
      } catch (err) {
        f.storageTestResult = { ok: false, message: err.message };
      } finally {
        f.testingStorage = false;
        render();
      }
    };

    document.getElementById("cfg-save-storage-btn").onclick = async () => {
      if (state.demoMode) {
        showToast("Saia do modo demonstração para salvar no PostgreSQL.");
        return;
      }
      f.savingStorage = true;
      render();
      try {
        const updated = await apiJson("/integrations/config", {
          method: "PUT",
          body: JSON.stringify(buildStoragePayload()),
        });
        syncIntegrationForm(updated);
        showToast("Modo de conexão salvo com sucesso.");
        await loadAllData();
      } catch (err) {
        showToast(`Erro ao salvar conexão: ${err.message}`, true);
      } finally {
        f.savingStorage = false;
        render();
      }
    };

    document.getElementById("cfg-test-meta-btn").onclick = async () => {
      if (state.demoMode) {
        showToast("Saia do modo demonstração para validar as credenciais Meta.");
        return;
      }
      f.testingMeta = true;
      render();
      try {
        f.metaTestResult = await apiJson("/integrations/meta/test", {
          method: "POST",
          body: JSON.stringify(buildMetaPayload()),
        });
      } catch (err) {
        f.metaTestResult = { ok: false, message: err.message };
      } finally {
        f.testingMeta = false;
        render();
      }
    };

    document.getElementById("cfg-save-meta-btn").onclick = async () => {
      if (state.demoMode) {
        showToast("Saia do modo demonstração para salvar credenciais Meta.");
        return;
      }
      f.savingMeta = true;
      render();
      try {
        const updated = await apiJson("/integrations/config", {
          method: "PUT",
          body: JSON.stringify(buildMetaPayload()),
        });
        syncIntegrationForm(updated);
        showToast("Credenciais da Meta criptografadas e salvas.");
        await loadAllData();
      } catch (err) {
        showToast(`Erro ao salvar Meta: ${err.message}`, true);
      } finally {
        f.savingMeta = false;
        render();
      }
    };
  }

  function openConnectMetaModal(initialTab = "token") {
    let activeTab = initialTab === "oauth" ? "oauth" : "token";
    let tokenAuthMode = "auto";
    let tokenValue = "";
    let expiresDays = 60;
    let errorMsg = "";
    let busy = false;
    const f = state.integrationForm;

    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";

    const draw = () => {
      const isUnifiedOAuth = f.metaAuthMode === "unified_login";
      modal.innerHTML = `
        <div class="modal-card">
          <div class="modal-head">
            <div>
              <div class="mono-caption" style="margin-bottom:4px;">API OFICIAL DA META</div>
              <h2 class="section-title">Conectar conta do Instagram</h2>
            </div>
            <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Fechar</button>
          </div>

          <div class="format-tabs" style="grid-template-columns:1fr 1fr;margin-bottom:16px;">
            <button type="button" class="format-tab${activeTab === "token" ? " active" : ""}" data-meta-tab="token">Token oficial da Meta</button>
            <button type="button" class="format-tab${activeTab === "oauth" ? " active" : ""}" data-meta-tab="oauth">Login OAuth (Meta)</button>
          </div>

          ${
            activeTab === "token"
              ? `
                <div class="format-tabs" style="grid-template-columns:1fr 1fr 1fr;margin-bottom:12px;">
                  <button type="button" class="format-tab${tokenAuthMode === "auto" ? " active" : ""}" data-token-auth-mode="auto">Detectar automático</button>
                  <button type="button" class="format-tab${tokenAuthMode === "unified_login" ? " active" : ""}" data-token-auth-mode="unified_login">Login Unificado (EAA)</button>
                  <button type="button" class="format-tab${tokenAuthMode === "instagram_login" ? " active" : ""}" data-token-auth-mode="instagram_login">Instagram Login (IGAA)</button>
                </div>
                <div class="panel-card" style="background:var(--stone);margin-bottom:14px;padding:12px 14px;">
                  <div style="font-size:12.5px;line-height:1.55;">
                    <strong>Login Unificado (<code>EAA...</code>):</strong> tokens do Facebook Login for Business importam automaticamente todas as contas Instagram Business/Creator vinculadas em <code>/me/assigned_instagram_accounts</code>.<br/>
                    <strong>Instagram Login legado (<code>IGAA...</code>):</strong> tokens gerados em <em>API setup with Instagram business login</em> conectam diretamente via <code>graph.instagram.com</code>.
                  </div>
                </div>
                <div class="field-group" style="margin-bottom:12px;">
                  <label class="field-label" for="meta-direct-token-input">Token gerado na Meta</label>
                  <input id="meta-direct-token-input" class="text-input" type="password" value="${escapeHtml(tokenValue)}" placeholder="${tokenAuthMode === "instagram_login" ? "IGAA..." : tokenAuthMode === "unified_login" ? "EAA..." : "EAA... ou IGAA..."}" autocomplete="off" />
                </div>
                <div class="field-group" style="margin-bottom:16px;">
                  <label class="field-label" for="meta-token-days-input">Validade estimada (1 a 365 dias)</label>
                  <input id="meta-token-days-input" class="text-input" type="number" min="1" max="365" value="${expiresDays}" />
                </div>
                <div class="toolbar-group" style="justify-content:flex-end;">
                  <button type="button" class="btn btn-primary" id="meta-token-submit-btn"${busy ? " disabled" : ""}>
                    ${busy ? "Validando na Meta..." : "Validar e conectar conta"}
                  </button>
                </div>
              `
              : `
                <div class="format-tabs" style="grid-template-columns:1fr 1fr;margin-bottom:12px;">
                  <button type="button" class="format-tab${isUnifiedOAuth ? " active" : ""}" data-modal-meta-mode="unified_login">Login Unificado (Recomendado)</button>
                  <button type="button" class="format-tab${!isUnifiedOAuth ? " active" : ""}" data-modal-meta-mode="instagram_login">Instagram Login (Legado)</button>
                </div>
                <div class="form-grid-2" style="margin-bottom:12px;">
                  <div class="field-group">
                    <label class="field-label" for="modal-meta-id">${isUnifiedOAuth ? "Meta App ID" : "Instagram App ID"}</label>
                    <input id="modal-meta-id" class="text-input" type="text" value="${escapeHtml(f.metaAppId)}" placeholder="${isUnifiedOAuth ? "ID do app da Meta" : "ID do app Instagram"}" autocomplete="off" />
                  </div>
                  <div class="field-group">
                    <label class="field-label" for="modal-meta-secret">
                      <span>${isUnifiedOAuth ? "Meta App Secret" : "Instagram App Secret"}</span>
                      ${f.hasMetaSecret ? `<span class="pill pill-active" style="padding:2px 8px;font-size:11px;"><span class="pill-dot"></span>Salvo</span>` : ""}
                    </label>
                    <input id="modal-meta-secret" class="text-input" type="password" value="${escapeHtml(f.metaAppSecret)}" placeholder="${f.hasMetaSecret ? "•••••••• (mantido)" : "App Secret"}" autocomplete="new-password" />
                  </div>
                </div>
                ${
                  isUnifiedOAuth
                    ? `<div class="field-group" style="margin-bottom:12px;">
                        <label class="field-label" for="modal-meta-config-id">Config ID (Facebook Login for Business)</label>
                        <input id="modal-meta-config-id" class="text-input" type="text" value="${escapeHtml(f.metaConfigId)}" placeholder="ID da configuração na Meta" autocomplete="off" />
                      </div>`
                    : ""
                }
                <div class="field-group" style="margin-bottom:12px;">
                  <label class="field-label" for="modal-meta-redirect">Redirect URI (cadastre exatamente esta URL na Meta)</label>
                  <div class="input-with-btn">
                    <input id="modal-meta-redirect" class="text-input" type="url" value="${escapeHtml(f.metaRedirectUri)}" />
                    <button type="button" class="btn btn-secondary btn-sm" id="modal-use-origin-btn">Usar URL atual</button>
                  </div>
                </div>
                <div class="toolbar-group" style="justify-content:flex-end;">
                  <button type="button" class="btn btn-primary" id="meta-oauth-launch-btn"${busy ? " disabled" : ""}>
                    ${busy ? "Salvando..." : isUnifiedOAuth ? "Salvar e abrir Login Unificado" : "Salvar e abrir Instagram Login"}
                  </button>
                </div>
              `
          }

          ${errorMsg ? `<div class="test-result-box err">${escapeHtml(errorMsg)}</div>` : ""}
        </div>
      `;

      document.getElementById("modal-close-btn").onclick = closeModal;
      modal.onclick = (e) => { if (e.target === modal) closeModal(); };
      modal.querySelectorAll("[data-meta-tab]").forEach((btn) => {
        btn.onclick = () => {
          activeTab = btn.getAttribute("data-meta-tab");
          errorMsg = "";
          draw();
        };
      });

      if (activeTab === "token") {
        modal.querySelectorAll("[data-token-auth-mode]").forEach((btn) => {
          btn.onclick = () => {
            tokenAuthMode = btn.getAttribute("data-token-auth-mode") || "auto";
            errorMsg = "";
            draw();
          };
        });
        const tokInput = document.getElementById("meta-direct-token-input");
        const daysInput = document.getElementById("meta-token-days-input");
        tokInput.oninput = (e) => { tokenValue = e.target.value; };
        daysInput.onchange = (e) => { expiresDays = Number(e.target.value) || 60; };
        document.getElementById("meta-token-submit-btn").onclick = async () => {
          if (state.demoMode) {
            errorMsg = "Saia do modo demonstração para conectar uma conta real.";
            draw();
            return;
          }
          if (!tokenValue.trim()) {
            errorMsg = "Cole o token gerado no painel da Meta.";
            draw();
            return;
          }
          busy = true;
          errorMsg = "";
          draw();
          try {
            const { data: acc, headers } = await apiRequest("/auth/instagram/token", {
              method: "POST",
              body: JSON.stringify({
                access_token: tokenValue.trim(),
                expires_in_days: expiresDays,
                auth_mode: tokenAuthMode,
              }),
            });
            const importedCount = Number(headers.get("X-Connected-Accounts-Count") || "1");
            closeModal();
            showToast(
              importedCount > 1
                ? `${importedCount} contas conectadas (principal: @${acc.username})!`
                : `Conta @${acc.username} conectada com sucesso!`
            );
            await loadAllData();
            navigate("accounts");
          } catch (err) {
            errorMsg = err.message;
            busy = false;
            draw();
          }
        };
      } else {
        modal.querySelectorAll("[data-modal-meta-mode]").forEach((btn) => {
          btn.onclick = () => {
            f.metaAuthMode = btn.getAttribute("data-modal-meta-mode") || "unified_login";
            errorMsg = "";
            draw();
          };
        });
        document.getElementById("modal-meta-id").oninput = (e) => { f.metaAppId = e.target.value; };
        document.getElementById("modal-meta-secret").oninput = (e) => { f.metaAppSecret = e.target.value; };
        const modalConfigEl = document.getElementById("modal-meta-config-id");
        if (modalConfigEl) modalConfigEl.oninput = (e) => { f.metaConfigId = e.target.value; };
        document.getElementById("modal-meta-redirect").oninput = (e) => { f.metaRedirectUri = e.target.value; };
        document.getElementById("modal-use-origin-btn").onclick = () => {
          f.metaRedirectUri = `${window.location.origin}/auth/instagram/callback`;
          draw();
        };
        document.getElementById("meta-oauth-launch-btn").onclick = async () => {
          if (state.demoMode) {
            errorMsg = "Saia do modo demonstração para iniciar o login oficial.";
            draw();
            return;
          }
          if (!f.metaAppId.trim() || (!f.metaAppSecret.trim() && !f.hasMetaSecret)) {
            errorMsg = "Informe o App ID e o App Secret.";
            draw();
            return;
          }
          if (f.metaAuthMode === "unified_login" && !f.metaConfigId.trim()) {
            errorMsg = "Informe o Config ID para o Login Unificado.";
            draw();
            return;
          }
          busy = true;
          errorMsg = "";
          draw();
          try {
            const updated = await apiJson("/integrations/config", {
              method: "PUT",
              body: JSON.stringify(buildMetaPayload()),
            });
            syncIntegrationForm(updated);
            window.location.href = "/auth/instagram/login";
          } catch (err) {
            errorMsg = err.message;
            busy = false;
            draw();
          }
        };
      }
    };

    draw();
  }

  async function checkLiveAccountQuota(accountId) {
    if (state.demoMode) {
      showToast("Modo demonstração: cota ao vivo requer conta real conectada.");
      return;
    }
    try {
      const q = await apiJson(`/auth/accounts/${accountId}/quota`);
      showToast(`Cota @${q.username}: ${q.quota_usage} / ${q.quota_total} usadas (${q.remaining} restantes).`);
    } catch (err) {
      showToast(`Erro ao consultar cota: ${err.message}`, true);
    }
  }

  function openManageAccountModal(accountId) {
    const acc = state.accounts.find((a) => a.id === accountId);
    if (!acc) return;
    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";
    modal.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <div>
            <div class="mono-caption" style="margin-bottom:4px;">CONTA CONECTADA</div>
            <h2 class="section-title">@${escapeHtml(acc.username)}</h2>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Fechar</button>
        </div>
        <div class="profile-meta-list" style="margin-bottom:16px;">
          <div class="profile-meta-row"><span class="profile-meta-label">Tipo de conta</span><strong>${escapeHtml(acc.account_type)}</strong></div>
          <div class="profile-meta-row"><span class="profile-meta-label">Autenticação</span><strong>${acc.auth_mode === "unified_login" ? "Login Unificado (Meta)" : "Instagram Login"}</strong></div>
          ${acc.client_business_id ? `<div class="profile-meta-row"><span class="profile-meta-label">Portfólio Empresarial</span><code>${escapeHtml(acc.client_business_id)}</code></div>` : ""}
          <div class="profile-meta-row"><span class="profile-meta-label">IG User ID</span><code>${escapeHtml(acc.ig_user_id)}</code></div>
          <div class="profile-meta-row"><span class="profile-meta-label">Token válido até</span><strong>${formatShortDateTime(acc.token_expires_at)}</strong></div>
        </div>
        <div class="toolbar-group" style="justify-content:space-between;">
          <button type="button" class="btn btn-secondary btn-sm" id="manage-acc-disconnect" style="color:var(--error);">Desconectar conta</button>
          <div class="toolbar-group">
            <button type="button" class="btn btn-secondary btn-sm" id="manage-acc-quota">Testar cota ao vivo</button>
            <button type="button" class="btn btn-primary btn-sm" id="manage-acc-reconnect">Atualizar token</button>
          </div>
        </div>
      </div>
    `;
    document.getElementById("modal-close-btn").onclick = closeModal;
    modal.onclick = (e) => { if (e.target === modal) closeModal(); };
    document.getElementById("manage-acc-quota").onclick = () => checkLiveAccountQuota(acc.id);
    document.getElementById("manage-acc-reconnect").onclick = () => openConnectMetaModal("token");
    document.getElementById("manage-acc-disconnect").onclick = async () => {
      if (state.demoMode) {
        showToast("Modo demonstração.");
        return;
      }
      try {
        await apiJson(`/auth/accounts/${acc.id}`, { method: "DELETE" });
        closeModal();
        showToast(`Conta @${acc.username} removida.`);
        await loadAllData();
      } catch (err) {
        showToast(`Erro ao remover conta: ${err.message}`, true);
      }
    };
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
    const acc = state.accounts.find((a) => a.username === username);
    const isUnified = acc?.auth_mode === "unified_login";
    const modal = document.getElementById("modal-root");
    modal.className = "modal-backdrop";
    modal.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <div>
            <div class="mono-caption" style="margin-bottom:4px;">${isUnified ? "LOGIN UNIFICADO DA META" : "INSTAGRAM LOGIN"}</div>
            <h2 class="section-title">Permissões de @${escapeHtml(username)}</h2>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" id="modal-close-btn">Fechar</button>
        </div>
        ${
          isUnified
            ? `<p style="font-size:13px;color:var(--muted);margin-top:0;">Escopos oficiais solicitados em <code>graph.facebook.com</code>:</p>
               <ul style="font-size:13px;line-height:1.7;">
                 <li><code>instagram_basic</code> — leitura de perfil e contas Instagram Business/Creator vinculadas.</li>
                 <li><code>instagram_content_publish</code> — criação e publicação de contêineres de Reels.</li>
                 <li><code>business_management</code> <em>(opcional)</em> — necessário apenas para renovação automática de tokens empresariais.</li>
               </ul>`
            : `<p style="font-size:13px;color:var(--muted);margin-top:0;">Escopos oficiais solicitados em <code>graph.instagram.com</code>:</p>
               <ul style="font-size:13px;line-height:1.7;">
                 <li><code>instagram_business_basic</code> — leitura de perfil Business/Creator conectado.</li>
                 <li><code>instagram_business_content_publish</code> — criação e publicação de contêineres de Reels.</li>
               </ul>`
        }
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
    document.addEventListener("click", (e) => {
      const connectBtn = e.target.closest("[data-connect-meta]");
      if (connectBtn) {
        e.preventDefault();
        openConnectMetaModal(connectBtn.getAttribute("data-connect-meta") || "token");
      }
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
    const params = new URLSearchParams(window.location.search);
    const connected = params.get("connected");
    const oauthError = params.get("oauth_error");
    if (connected || oauthError) {
      if (connected) showToast(`Conta @${connected} conectada com sucesso!`);
      if (oauthError) showToast(`Falha na autorização Meta: ${oauthError}`, true);
      params.delete("connected");
      params.delete("oauth_error");
      const cleanUrl = new URL(window.location.href);
      cleanUrl.search = params.toString();
      window.history.replaceState({}, "", cleanUrl.toString());
    }
    const initialHash = window.location.hash.replace(/^#/, "");
    if (initialHash) state.view = initialHash;
    bindGlobalEvents();
    loadAllData();
  });
})();
