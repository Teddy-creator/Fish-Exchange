const AUTO_SYNC_KEY = "fish-exchange-expanded-auto-sync";
const VIEW_MODE_KEY = "fish-exchange-view-mode";
const POSITIONS_VIEW_LEGACY_KEY = "fish-exchange-positions-view";
const POSITIONS_VIEW_COMPACT_KEY = "fish-exchange-positions-view-compact";
const POSITIONS_VIEW_EXPANDED_KEY = "fish-exchange-positions-view-expanded";
const AUTO_SYNC_MS = 15000;
const STATE_POLL_MS = 5000;
const TRADE_FEEDBACK_MS = 2600;

const queryParams = new URLSearchParams(window.location.search);
const isDesktopShell = queryParams.get("desktop") === "tauri";

function requestedViewMode() {
  const value = String(queryParams.get("view") || "").trim().toLowerCase();
  if (value === "expanded" || value === "compact") {
    return value;
  }
  return null;
}

const initialViewMode = requestedViewMode() || window.localStorage.getItem(VIEW_MODE_KEY) || "compact";

function defaultPositionsView(mode) {
  return mode === "expanded" ? "book" : "log";
}

function positionsViewStorageKey(mode) {
  return mode === "expanded" ? POSITIONS_VIEW_EXPANDED_KEY : POSITIONS_VIEW_COMPACT_KEY;
}

function storedPositionsView(mode) {
  const scoped = window.localStorage.getItem(positionsViewStorageKey(mode));
  if (scoped === "book" || scoped === "log") {
    return scoped;
  }
  if (mode === "expanded") {
    const legacy = window.localStorage.getItem(POSITIONS_VIEW_LEGACY_KEY);
    if (legacy === "book" || legacy === "log") {
      return legacy;
    }
  }
  return defaultPositionsView(mode);
}

document.body.classList.toggle("is-desktop-shell", isDesktopShell);

const state = {
  now: new Date(),
  lastSyncAt: null,
  autoSync: window.localStorage.getItem(AUTO_SYNC_KEY) !== "0",
  syncing: false,
  payload: null,
  fetchInFlight: false,
  tradeInFlight: false,
  tradeKey: "",
  tradeFeedbacks: {},
  viewMode: initialViewMode,
  positionsView: storedPositionsView(initialViewMode),
  threadFinderQuery: "",
  threadFinderResults: null,
  threadFinderLoading: false,
  threadFinderTimer: null,
};

const els = {
  terminalRoot: document.querySelector("#terminal-root"),
  regimeText: document.querySelector("#regime-text"),
  time: document.querySelector("#current-time"),
  sessionValue: document.querySelector("#session-value"),
  sessionHint: document.querySelector("#session-hint"),
  lastSyncAge: document.querySelector("#last-sync-age"),
  compactMarketPrimary: document.querySelector("#compact-market-primary"),
  compactMarketSecondary: document.querySelector("#compact-market-secondary"),
  autoSyncToggle: document.querySelector("#auto-sync-toggle"),
  syncButton: document.querySelector("#sync-button"),
  viewToggle: document.querySelector("#view-toggle"),
  addCurrentButton: document.querySelector("#add-current-button"),
  metricLiquidity: document.querySelector("#metric-liquidity"),
  metricTickets: document.querySelector("#metric-tickets"),
  metricVolatility: document.querySelector("#metric-volatility"),
  metricInterrupt: document.querySelector("#metric-interrupt"),
  metricMintRate: document.querySelector("#metric-mint-rate"),
  threadSummary: document.querySelector("#thread-summary"),
  threadList: document.querySelector("#thread-list"),
  finderSummary: document.querySelector("#finder-summary"),
  threadSearchInput: document.querySelector("#thread-search-input"),
  recentList: document.querySelector("#recent-list"),
  strategyPanel: document.querySelector("#strategy-panel"),
  strategyText: document.querySelector("#strategy-text"),
  strategyExplain: document.querySelector("#strategy-explain"),
  strategyGrid: document.querySelector("#strategy-grid"),
  strategyActions: document.querySelector("#strategy-actions"),
  finderPanel: document.querySelector("#finder-panel"),
  positionsSummary: document.querySelector("#positions-summary"),
  positionsViewToggle: document.querySelector("#positions-view-toggle"),
  positions: document.querySelector("#positions"),
  tickerTrack: document.querySelector("#ticker-track"),
};

function pad2(value) {
  return String(value).padStart(2, "0");
}

function formatClock(date) {
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

function formatSyncAge(now, lastSyncAt) {
  if (!(lastSyncAt instanceof Date)) {
    return "--";
  }
  const seconds = Math.max(0, Math.floor((now.getTime() - lastSyncAt.getTime()) / 1000));
  return formatAgeCompact(seconds);
}

function parseIsoDate(value) {
  if (!value) {
    return null;
  }
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function safeNumber(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function truncateText(value, maxLength = 22) {
  const text = String(value || "").trim();
  if (!text) {
    return "";
  }
  return text.length > maxLength ? `${text.slice(0, maxLength - 3)}...` : text;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function regimeTone(regime) {
  if (regime === "Swing-Open") {
    return "var(--teal)";
  }
  if (regime === "Risk-Off") {
    return "var(--red)";
  }
  return "var(--amber)";
}

function formatAgeCompact(seconds) {
  const value = Math.max(0, Math.floor(seconds));
  if (value < 60) {
    return `${value}s`;
  }
  const minutes = Math.floor(value / 60);
  if (minutes < 60) {
    return `${minutes}m`;
  }
  const hours = Math.floor(minutes / 60);
  if (hours < 24) {
    return `${hours}h`;
  }
  return `${Math.floor(hours / 24)}d`;
}

function secondsSince(value) {
  const date = parseIsoDate(value);
  if (!(date instanceof Date)) {
    return null;
  }
  return Math.max(0, Math.floor((state.now.getTime() - date.getTime()) / 1000));
}

function requestSyncAge(payload) {
  return parseIsoDate(payload?.codexMonitor?.lastSyncAt) || parseIsoDate(payload?.session?.updatedAt);
}

function threadRows(payload) {
  if (Array.isArray(payload?.threadMarkets) && payload.threadMarkets.length) {
    return payload.threadMarkets;
  }
  if (Array.isArray(payload?.codexMonitor?.threads)) {
    return payload.codexMonitor.threads;
  }
  return [];
}

function shortThreadId(threadId, length = 6) {
  const value = String(threadId || "").trim();
  if (!value) {
    return "------";
  }
  return value.slice(-length);
}

function annotateThreadClient(thread) {
  const watchIds = Array.isArray(state.payload?.codexMonitor?.watchThreadIds)
    ? state.payload.codexMonitor.watchThreadIds
    : [];
  const selectedId = String(state.payload?.codexMonitor?.selectedThreadId || "").trim();
  return {
    ...thread,
    inWatchlist: thread.inWatchlist || watchIds.includes(thread.threadId),
    selected: thread.selected || thread.threadId === selectedId,
  };
}

function threadPillClass(thread) {
  const threadState = String(thread?.threadState || "").toLowerCase();
  if (threadState === "live" || threadState === "watch" || threadState === "settled" || threadState === "idle") {
    return threadState;
  }
  if (safeNumber(thread?.runningCount) > 0) {
    return "live";
  }
  if (safeNumber(thread?.waitingCount) > 0) {
    return "watch";
  }
  if (safeNumber(thread?.agentCount) > 0) {
    return "settled";
  }
  return "idle";
}

function threadPillLabel(thread) {
  const threadState = String(thread?.threadState || "").toLowerCase();
  if (threadState === "live") {
    return "LIVE";
  }
  if (threadState === "watch") {
    return "WATCH";
  }
  if (threadState === "settled") {
    return "SETTLED";
  }
  if (threadState === "idle") {
    return "IDLE";
  }
  if (safeNumber(thread?.runningCount) > 0) {
    return "LIVE";
  }
  if (safeNumber(thread?.waitingCount) > 0) {
    return "WATCH";
  }
  if (safeNumber(thread?.agentCount) > 0) {
    return "SETTLED";
  }
  return "IDLE";
}

function threadMarketText(thread) {
  const market = thread?.market || {};
  const heat = String(thread?.heat || "IDLE").toUpperCase();
  return `L ${safeNumber(market.liquidity).toFixed(0)} · V ${safeNumber(market.volatility).toFixed(0)} · I ${safeNumber(market.interruptRisk).toFixed(0)} · ${heat}`;
}

function threadMetaText(thread) {
  const age = secondsSince(thread?.lastActivityAt);
  const counts = `${safeNumber(thread?.runningCount)}R / ${safeNumber(thread?.waitingCount)}W`;
  const shortId = `#${shortThreadId(thread?.threadId)}`;
  const activity = truncateText(thread?.activityLabel || "", state.viewMode === "expanded" ? 28 : 18);
  const ageText = age === null ? "静默" : `${formatAgeCompact(age)} 前`;
  if (activity) {
    return `${shortId} · ${counts} · ${activity} · ${ageText}`;
  }
  if (age === null) {
    return `${shortId} · ${counts} · 静默`;
  }
  return `${shortId} · ${counts} · ${formatAgeCompact(age)} 前`;
}

function monitorWatchCount(payload) {
  const monitor = payload?.codexMonitor || {};
  const watchIds = Array.isArray(monitor.watchThreadIds) ? monitor.watchThreadIds : [];
  if (watchIds.length) {
    return watchIds.length;
  }
  return threadRows(payload).length;
}

function compactSyncHealthLabel(payload) {
  const monitor = payload?.codexMonitor || {};
  const warningCount = safeNumber(monitor.skippedWatchCount);
  if (state.syncing) {
    return "SYNC...";
  }
  if (warningCount > 0) {
    return `WARN ${warningCount}`;
  }
  const watchCount = monitorWatchCount(payload);
  if (!watchCount) {
    return "LOCAL";
  }
  const syncAge = formatSyncAge(state.now, state.lastSyncAt);
  return syncAge === "--" ? "SYNC --" : `SYNC ${syncAge}`;
}

function compactFocusMetaText(thread, payload) {
  const marketCount = monitorWatchCount(payload);
  const age = secondsSince(thread?.lastActivityAt);
  const ageText = age === null ? "静默" : `${formatAgeCompact(age)} 前`;
  return [
    "主市场",
    `${marketCount} 市场`,
    compactSyncHealthLabel(payload),
    ageText,
  ].join(" · ");
}

function sessionDisplay(payload) {
  const monitor = payload?.codexMonitor || {};
  const watchIds = Array.isArray(monitor.watchThreadIds) ? monitor.watchThreadIds : [];
  const selected = truncateText(monitor.selectedThreadTitle || monitor.boundThreadTitle || "", 20);
  const selectedHeadline = truncateText(monitor.selectedThreadHeadline || monitor.headline || "", 30);
  const warningCount = safeNumber(monitor.skippedWatchCount);
  const warningSuffix = warningCount > 0 ? ` · 跳过 ${warningCount} 个异常线程` : "";
  const running = safeNumber(monitor.runningCount);
  const waiting = safeNumber(monitor.waitingCount);
  const total = safeNumber(monitor.agentCount);

  if (!watchIds.length) {
    return {
      status: warningCount > 0 ? "WARN" : "LOCAL",
      hint: `未接入市场 watchlist${warningSuffix}`,
      color: warningCount > 0 ? "var(--amber)" : "var(--muted)",
    };
  }
  if (running > 0) {
    return {
      status: "LIVE",
      hint: selectedHeadline
        ? `${selected ? `${selected} · ` : ""}${selectedHeadline}${warningSuffix}`
        : `${watchIds.length} 市场联动 · ${running} 运行 / ${waiting} 等待${selected ? ` · ${selected}` : ""}${warningSuffix}`,
      color: "var(--teal)",
    };
  }
  if (waiting > 0) {
    return {
      status: "WATCH",
      hint: selectedHeadline
        ? `${selected ? `${selected} · ` : ""}${selectedHeadline}${warningSuffix}`
        : `${watchIds.length} 市场观察席 · ${waiting} 等待${selected ? ` · ${selected}` : ""}${warningSuffix}`,
      color: "var(--amber)",
    };
  }
  if (total > 0) {
    return {
      status: "SETTLED",
      hint: selectedHeadline
        ? `${selected ? `${selected} · ` : ""}${selectedHeadline}${warningSuffix}`
        : `${watchIds.length} 市场已结算${selected ? ` · ${selected}` : ""}${warningSuffix}`,
      color: "var(--muted)",
    };
  }
  return {
    status: warningCount > 0 ? "WARN" : "BOUND",
    hint: `${watchIds.length} 市场已接入${selected ? ` · ${selected}` : ""}${warningSuffix}`,
    color: warningCount > 0 ? "var(--amber)" : "var(--teal)",
  };
}

function flashMetric(node) {
  node.classList.remove("metric-flash");
  void node.offsetWidth;
  node.classList.add("metric-flash");
}

async function requestJson(url, options) {
  const response = await fetch(url, options);
  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch (error) {
      payload = null;
    }
  }
  if (!response.ok) {
    const detail = payload?.error || payload?.message || text || `Request failed: ${response.status}`;
    throw new Error(detail);
  }
  return payload;
}

function activeTradeFeedbacks() {
  const now = Date.now();
  return Object.entries(state.tradeFeedbacks)
    .map(([tradeKey, feedback]) => ({ ...feedback, tradeKey }))
    .filter((feedback) => safeNumber(feedback.expiresAt, now + 1) > now)
    .sort((left, right) => safeNumber(right.createdAt) - safeNumber(left.createdAt));
}

function getTradeFeedback(tradeKey) {
  if (!tradeKey) {
    return null;
  }
  return activeTradeFeedbacks().find((feedback) => feedback.tradeKey === tradeKey) || null;
}

function clearTradeFeedback(tradeKey, createdAt = null) {
  const feedback = state.tradeFeedbacks[tradeKey];
  if (!feedback) {
    return;
  }
  if (createdAt !== null && feedback.createdAt !== createdAt) {
    return;
  }
  if (feedback.timerId) {
    window.clearTimeout(feedback.timerId);
  }
  delete state.tradeFeedbacks[tradeKey];
}

function setTradeFeedback(tradeKey, feedback) {
  if (!tradeKey || !feedback?.label) {
    return;
  }
  clearTradeFeedback(tradeKey);
  const createdAt = Date.now();
  state.tradeFeedbacks[tradeKey] = {
    ...feedback,
    createdAt,
    expiresAt: createdAt + TRADE_FEEDBACK_MS,
    timerId: window.setTimeout(() => {
      clearTradeFeedback(tradeKey, createdAt);
      renderAll(state.payload);
    }, TRADE_FEEDBACK_MS),
  };
  renderAll(state.payload);
}

function tradeFeedbackClass(feedback) {
  if (!feedback) {
    return "";
  }
  return feedback.tone === "error" ? "trade-feedback-error" : "trade-feedback-success";
}

function createTradeFeedback(label, tone, headline, detail = "") {
  return {
    label,
    tone,
    message: [label, headline, truncateText(detail, 40)].filter(Boolean).join(" · "),
  };
}

function renderHeader() {
  const payload = state.payload;
  const regime = payload?.market?.regime || "VOLATILE";
  const session = sessionDisplay(payload);
  els.regimeText.textContent = String(regime).toUpperCase();
  els.regimeText.style.color = regimeTone(regime);
  els.time.textContent = formatClock(state.now);
  els.sessionValue.textContent = session.status;
  els.sessionValue.style.color = session.color;
  els.sessionHint.textContent = session.hint;
  els.lastSyncAge.textContent = formatSyncAge(state.now, state.lastSyncAt);
  els.autoSyncToggle.classList.toggle("is-on", state.autoSync);
  els.syncButton.textContent = state.syncing ? "SYNC..." : "SYNC";
  els.syncButton.disabled = state.syncing;
  els.viewToggle.textContent = state.viewMode === "expanded" ? "MINI" : "FULL";
  els.terminalRoot.classList.toggle("is-expanded", state.viewMode === "expanded");
}

function renderMetrics(previousPayload) {
  const payload = state.payload;
  const market = payload?.market || {};
  const treasury = payload?.treasury || {};

  els.metricLiquidity.textContent = safeNumber(market.liquidity).toFixed(2);
  els.metricTickets.textContent = `${Math.round(safeNumber(treasury.balance))} tickets`;
  els.metricVolatility.textContent = `${safeNumber(market.volatility).toFixed(1)}%`;
  els.metricInterrupt.textContent = safeNumber(market.interruptRisk).toFixed(1);
  els.metricMintRate.textContent = safeNumber(market.mintRate).toFixed(1);

  if (previousPayload) {
    flashMetric(els.metricLiquidity);
    flashMetric(els.metricVolatility);
    flashMetric(els.metricInterrupt);
    flashMetric(els.metricMintRate);
  }
}

function renderCompactMarket() {
  const payload = state.payload;
  const market = payload?.market || {};
  const treasury = payload?.treasury || {};
  const discipline = payload?.discipline || {};
  const watchCount = monitorWatchCount(payload);
  els.compactMarketPrimary.textContent = [
    `L ${safeNumber(market.liquidity).toFixed(0)}`,
    `V ${safeNumber(market.volatility).toFixed(0)}`,
    `I ${safeNumber(market.interruptRisk).toFixed(0)}`,
    `M ${safeNumber(market.mintRate).toFixed(1)}`,
  ].join("  ·  ");
  els.compactMarketSecondary.textContent = [
    `${Math.round(safeNumber(treasury.balance))} tickets`,
    `DISC ${Math.round(safeNumber(discipline.score, treasury.disciplineRating || 70))}`,
    `${watchCount} 市场`,
    compactSyncHealthLabel(payload),
  ].join("  ·  ");
}

function renderThreads() {
  const threads = threadRows(state.payload);
  const runningMarkets = threads.filter((thread) => threadPillClass(thread) === "live").length;

  if (!threads.length) {
    els.threadSummary.textContent = "0 市场";
    els.threadList.innerHTML = `<p class="thread-empty">还没有加入任何线程市场。先点 ADD CUR，或从 Thread Finder 加入。</p>`;
    return;
  }

  const selectedId = String(state.payload?.codexMonitor?.selectedThreadId || "").trim();
  if (state.viewMode !== "expanded") {
    const focusThread = threads.find((thread) => thread.threadId === selectedId) || threads[0];
    const otherThreads = threads.filter((thread) => thread.threadId !== focusThread.threadId).slice(0, 3);
    const warningCount = safeNumber(state.payload?.codexMonitor?.skippedWatchCount);
    els.threadSummary.textContent = [
      otherThreads.length ? `FOCUS +${otherThreads.length}` : "FOCUS",
      warningCount > 0 ? `W${warningCount}` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    const focusTitle = escapeHtml(truncateText(focusThread.threadTitle || focusThread.threadId, 34));
    const focusMarket = escapeHtml(threadMarketText(focusThread));
    const focusMeta = escapeHtml(compactFocusMetaText(focusThread, state.payload));
    const focusPillClass = threadPillClass(focusThread);
    const focusPillLabel = threadPillLabel(focusThread);
    const otherSummary = otherThreads
      .map((thread) => {
        const title = escapeHtml(truncateText(thread.threadTitle || thread.threadId, 12));
        const pillLabel = escapeHtml(threadPillLabel(thread));
        return `
          <button
            class="thread-inline-chip ${threadPillClass(thread)}"
            type="button"
            data-thread-id="${escapeHtml(thread.threadId)}"
          >${title} ${pillLabel}</button>
        `;
      })
      .join("");

    els.threadList.innerHTML = `
      <article class="thread-row thread-row-focus is-selected" data-thread-id="${escapeHtml(focusThread.threadId)}">
        <div class="thread-top">
          <p class="thread-name">${focusTitle}</p>
          <div class="strip-actions">
            <span class="thread-pill mono ${focusPillClass}">${focusPillLabel}</span>
            <button class="mini-button" type="button" data-action="remove-thread" data-thread-id="${escapeHtml(focusThread.threadId)}">DROP</button>
          </div>
        </div>
        <div class="thread-bottom thread-bottom-compact">
          <p class="thread-market mono">${focusMarket}</p>
          <p class="thread-meta mono">${focusMeta}</p>
        </div>
      </article>
      ${otherSummary ? `<div class="thread-inline-summary mono">${otherSummary}</div>` : ""}
    `;
    return;
  }

  els.threadSummary.textContent = `${runningMarkets} / ${threads.length} 活跃`;
  els.threadList.innerHTML = threads
    .map((thread) => {
      const selected = thread.threadId === selectedId;
      const title = escapeHtml(truncateText(thread.threadTitle || thread.threadId, 40));
      const market = escapeHtml(threadMarketText(thread));
      const meta = escapeHtml(threadMetaText(thread));
      const pillClass = threadPillClass(thread);
      const pillLabel = threadPillLabel(thread);
      return `
        <article class="thread-row ${selected ? "is-selected" : ""}" data-thread-id="${escapeHtml(thread.threadId)}">
          <div class="thread-top">
            <p class="thread-name">${title}</p>
            <div class="strip-actions">
              <span class="thread-pill mono ${pillClass}">${pillLabel}</span>
              <button class="mini-button" type="button" data-action="remove-thread" data-thread-id="${escapeHtml(thread.threadId)}">DROP</button>
            </div>
          </div>
          <div class="thread-bottom">
            <p class="thread-market mono">${market}</p>
            <p class="thread-meta mono">${meta}</p>
          </div>
        </article>
      `;
    })
    .join("");
}

function finderRows() {
  if (!state.threadFinderQuery.trim()) {
    return [];
  }
  const baseRows = Array.isArray(state.threadFinderResults) ? state.threadFinderResults : [];
  return baseRows.map(annotateThreadClient).slice(0, 1);
}

function clearThreadFinder(shouldRender = true) {
  window.clearTimeout(state.threadFinderTimer);
  state.threadFinderQuery = "";
  state.threadFinderResults = null;
  state.threadFinderLoading = false;
  if (els.threadSearchInput) {
    els.threadSearchInput.value = "";
  }
  if (shouldRender) {
    renderThreadFinder();
  }
}

function renderThreadFinder() {
  const rows = finderRows();
  const query = state.threadFinderQuery.trim();
  const idle = !query && !state.threadFinderLoading;
  els.finderPanel?.classList.toggle("is-idle", idle);
  els.finderSummary.textContent = state.threadFinderLoading
    ? "SEARCH..."
    : query
      ? rows.length ? "BEST HIT" : "NO HIT"
      : "LOCATE";

  if (idle) {
    els.recentList.innerHTML = "";
    return;
  }

  if (state.threadFinderLoading && query) {
    els.recentList.innerHTML = `<p class="recent-empty">正在搜索线程...</p>`;
    return;
  }

  if (!rows.length) {
    els.recentList.innerHTML = `<p class="recent-empty">没有找到匹配的线程。</p>`;
    return;
  }

  els.recentList.innerHTML = rows
    .map((thread) => {
      const title = escapeHtml(truncateText(thread.threadTitle || thread.threadId, 52));
      const updatedAge = secondsSince(thread.updatedAt);
      const threadCode = `#${shortThreadId(thread.threadId)}`;
      const meta = updatedAge === null ? threadCode : `${threadCode} · ${formatAgeCompact(updatedAge)} 前`;
      const actionLabel = thread.inWatchlist ? (thread.selected ? "LIVE" : "FOCUS") : "WATCH";
      const action = thread.inWatchlist ? "select-thread" : "watch-thread";
      return `
        <button
          class="recent-row ${thread.selected ? "is-selected" : ""}"
          type="button"
          data-action="${action}"
          data-thread-id="${escapeHtml(thread.threadId)}"
        >
          <span>
            <p class="recent-name">${title}</p>
            <p class="recent-meta mono">${escapeHtml(meta)}</p>
          </span>
          <span class="mini-button ${thread.inWatchlist ? "is-active" : ""}">${actionLabel}</span>
        </button>
      `;
    })
    .join("");
}

function buildStrategyText() {
  const strategyDesk = state.payload?.strategyDesk;
  const market = state.payload?.market;
  if (strategyDesk?.headline) {
    const note = state.viewMode === "expanded" ? strategyDesk.windowNote : "";
    return [strategyDesk.headline, note].filter(Boolean).join(" ");
  }
  return strategyDesk?.headline || market?.marketCall || "等待市场开盘。";
}

function buildCompactStrategyText() {
  const desk = state.payload?.strategyDesk || {};
  const market = state.payload?.market || {};
  if (String(desk.windowBand || "").toUpperCase() === "NOPE" || String(market.regime || "") === "Risk-Off") {
    return "盘面过脆，先空仓观察。";
  }
  if (String(desk.windowBand || "").toUpperCase() === "SCALP") {
    return "盘面未稳，先按超短线。";
  }
  if (String(desk.windowBand || "").toUpperCase() === "CLIP") {
    return "窗口已开，可轻仓延长一点。";
  }
  if (String(desk.windowBand || "").toUpperCase() === "SWING") {
    return "流动性够，允许试探拉长。";
  }
  return "先按轻仓终端处理。";
}

function buildCompactStrategyInlineItems() {
  const desk = state.payload?.strategyDesk || {};
  return [
    {
      value: desk.windowBand || desk.windowBandLabel || "--",
      tone: strategyChipTone("window", desk.windowBand),
    },
    {
      value: desk.windowLabel || "--",
      tone: "default",
    },
    {
      value: desk.seatLabel || desk.seatSize || "--",
      tone: strategyChipTone("seat", desk.seatSize),
    },
    {
      value: desk.confidence || desk.confidenceLabel || "--",
      tone: strategyChipTone("confidence", desk.confidence),
    },
  ];
}

function buildStrategyExplainHtml() {
  if (state.viewMode !== "expanded") {
    return "";
  }
  const desk = state.payload?.strategyDesk || {};
  const items = [];
  if (desk.supportSummary) {
    items.push(`
      <span class="strategy-explain-item">
        <span class="strategy-explain-label strategy-explain-label-support mono">支撑</span>
        <span class="strategy-explain-text">${escapeHtml(desk.supportSummary)}</span>
      </span>
    `);
  }
  if (desk.riskSummary) {
    items.push(`
      <span class="strategy-explain-item">
        <span class="strategy-explain-label strategy-explain-label-risk mono">风险</span>
        <span class="strategy-explain-text">${escapeHtml(desk.riskSummary)}</span>
      </span>
    `);
  }
  return items.join('<span class="strategy-explain-sep">/</span>');
}

function strategyChipTone(kind, value) {
  const normalized = String(value || "").toUpperCase();
  if (kind === "window") {
    if (normalized === "NOPE") {
      return "warn";
    }
    if (normalized === "SCALP") {
      return "amber";
    }
    return "teal";
  }
  if (kind === "seat") {
    if (normalized === "FLAT") {
      return "muted";
    }
    if (normalized === "LIGHT") {
      return "amber";
    }
    return "teal";
  }
  if (kind === "confidence") {
    if (normalized === "LOW") {
      return "warn";
    }
    if (normalized === "MED") {
      return "amber";
    }
    return "teal";
  }
  return "default";
}

function buildStrategyMetaItems() {
  const desk = state.payload?.strategyDesk || {};
  return [
    {
      label: "窗口",
      value: desk.windowBand ? `${desk.windowBandLabel || desk.windowBand} · ${desk.windowBand}` : "--",
      tone: strategyChipTone("window", desk.windowBand),
      title: desk.windowNote || "",
    },
    {
      label: "时长",
      value: desk.windowLabel || "--",
      tone: "default",
      title: desk.windowNote || "",
    },
    {
      label: "仓位",
      value: desk.seatLabel || desk.seatSize || "--",
      tone: strategyChipTone("seat", desk.seatSize),
      title: "",
    },
    {
      label: "把握",
      value: desk.confidence ? `${desk.confidenceLabel || desk.confidence} · ${desk.confidence}` : "--",
      tone: strategyChipTone("confidence", desk.confidence),
      title: "",
    },
  ];
}

function strategyActionRows() {
  const desk = state.payload?.strategyDesk || {};
  const suggestions = Array.isArray(desk.suggestions) ? desk.suggestions : [];
  const openAssets = new Set(
    (state.payload?.positions || [])
      .filter((position) => position.status === "open")
      .map((position) => String(position.asset || "")),
  );
  return suggestions
    .filter((item) => item.asset && item.asset !== "NO-TRADE")
    .slice(0, state.viewMode === "expanded" ? 3 : 1)
    .map((item) => {
      const asset = String(item.asset || "");
      return {
        asset,
        style: String(item.style || "maker"),
        cost: Math.round(safeNumber(item.cost)),
        horizon: String(item.horizon || "-"),
        rationale: String(item.rationale || ""),
        alreadyOpen: Boolean(item.alreadyOpen || openAssets.has(asset)),
      };
    });
}

function renderStrategy() {
  els.strategyText.textContent = state.viewMode === "expanded" ? buildStrategyText() : buildCompactStrategyText();
  if (els.strategyExplain) {
    const explainHtml = buildStrategyExplainHtml();
    els.strategyExplain.innerHTML = explainHtml;
    els.strategyExplain.hidden = !explainHtml;
  }
  if (!els.strategyGrid) {
    return;
  }
  if (state.viewMode === "expanded") {
    const items = buildStrategyMetaItems();
    els.strategyGrid.innerHTML = items
      .map((item) => {
        const titleAttr = item.title ? ` title="${escapeHtml(item.title)}"` : "";
        return `
          <div class="strategy-chip strategy-chip-${escapeHtml(item.tone)}"${titleAttr}>
            <span class="strategy-chip-label mono">${escapeHtml(item.label)}</span>
            <span class="strategy-chip-value">${escapeHtml(item.value)}</span>
          </div>
        `;
      })
      .join("");
  } else {
    const compactItems = buildCompactStrategyInlineItems();
    els.strategyGrid.innerHTML = `
      <div class="strategy-inline-row">
        ${compactItems
          .map(
            (item) => `
              <span class="strategy-inline-chip strategy-inline-chip-${escapeHtml(item.tone)} mono">${escapeHtml(item.value)}</span>
            `,
          )
          .join("")}
      </div>
    `;
  }

  if (!els.strategyActions) {
    return;
  }
  const actions = strategyActionRows();
  if (!actions.length) {
    els.strategyActions.innerHTML = "";
    return;
  }
  if (state.viewMode !== "expanded") {
    const item = actions[0];
    const actionKey = `open:${item.asset}`;
    const busy = state.tradeInFlight && state.tradeKey === actionKey;
    const feedback = getTradeFeedback(actionKey);
    const disabled = item.alreadyOpen || state.tradeInFlight || Boolean(feedback);
    const buttonLabel = busy ? "..." : feedback?.label || (item.alreadyOpen ? "OPEN" : "BUY");
    const toneClass = tradeFeedbackClass(feedback);
    els.strategyActions.innerHTML = `
      <div class="strategy-inline-cta-row">
        <span class="strategy-inline-cta-meta mono">${escapeHtml(`${item.asset} · ${item.cost} FT · ${item.horizon}`)}</span>
        <button
          class="mini-button strategy-inline-cta ${item.alreadyOpen ? "is-active" : ""} ${escapeHtml(toneClass)}"
          type="button"
          data-action="open-position"
          data-asset="${escapeHtml(item.asset)}"
          data-style="${escapeHtml(item.style)}"
          ${disabled ? "disabled" : ""}
        >${escapeHtml(buttonLabel)}</button>
      </div>
    `;
    return;
  }
  els.strategyActions.innerHTML = actions
    .map((item) => {
      const actionKey = `open:${item.asset}`;
      const busy = state.tradeInFlight && state.tradeKey === actionKey;
      const feedback = getTradeFeedback(actionKey);
      const disabled = item.alreadyOpen || state.tradeInFlight || Boolean(feedback);
      const buttonLabel = busy ? "..." : feedback?.label || (item.alreadyOpen ? "OPEN" : "BUY");
      const toneClass = tradeFeedbackClass(feedback);
      return `
        <div class="strategy-row">
          <div class="strategy-row-main">
            <span class="strategy-row-asset mono">${escapeHtml(item.asset)}</span>
            <span class="strategy-row-meta mono">${escapeHtml(`${item.cost} FT · ${item.horizon}`)}</span>
          </div>
          <div class="strategy-row-side">
            <span class="strategy-row-note">${escapeHtml(truncateText(item.rationale, state.viewMode === "expanded" ? 44 : 24))}</span>
            <button
              class="mini-button strategy-trade-button ${item.alreadyOpen ? "is-active" : ""} ${escapeHtml(toneClass)}"
              type="button"
              data-action="open-position"
              data-asset="${escapeHtml(item.asset)}"
              data-style="${escapeHtml(item.style)}"
              ${disabled ? "disabled" : ""}
            >${escapeHtml(buttonLabel)}</button>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderPositions() {
  els.terminalRoot.dataset.positionsView = state.positionsView;
  const allPositions = state.payload?.positions || [];
  const openPositions = allPositions.filter((position) => position.status === "open");
  const recentSettled = allPositions
    .filter((position) => position.status !== "open")
    .sort((left, right) => {
      const leftTime = parseIsoDate(left.closedAt)?.getTime() || 0;
      const rightTime = parseIsoDate(right.closedAt)?.getTime() || 0;
      return rightTime - leftTime;
    });
  const displayPositions = [...openPositions, ...recentSettled].slice(0, 3);
  const blotter = Array.isArray(state.payload?.blotter) ? state.payload.blotter : [];
  const discipline = state.payload?.discipline || {};
  const recap = state.payload?.sessionRecap || {};

  els.terminalRoot.classList.toggle("is-positionless", displayPositions.length === 0);
  if (els.positionsViewToggle) {
    els.positionsViewToggle.querySelectorAll("[data-view]").forEach((button) => {
      button.classList.toggle("is-active", button.dataset.view === state.positionsView);
    });
  }

  if (state.positionsView === "log") {
    const score = Math.round(safeNumber(discipline.score, 70));
    els.positionsSummary.textContent = `DISC ${score}`;
    renderPositionsLog(blotter, discipline, recap);
    return;
  }

  if (openPositions.length && recentSettled.length) {
    els.positionsSummary.textContent = `${openPositions.length} OPEN · ${Math.min(
      recentSettled.length,
      Math.max(0, 3 - openPositions.length),
    )} RECENT`;
  } else if (openPositions.length) {
    els.positionsSummary.textContent = `${openPositions.length} OPEN`;
  } else if (recentSettled.length) {
    els.positionsSummary.textContent = `${Math.min(recentSettled.length, 3)} RECENT`;
  } else {
    els.positionsSummary.textContent = "0 OPEN";
  }

  if (!displayPositions.length) {
    els.positions.innerHTML = `<p class="position-empty mono">NO POSITIONS</p>`;
    return;
  }

  els.positions.innerHTML = displayPositions
    .map((position) => {
      const isOpen = position.status === "open";
      const side = String(position.style || "OPEN").toUpperCase();
      const stateLabel = String(position.displayStatusLabel || (isOpen ? side : position.status || "CLOSED")).toUpperCase();
      const tone = String(position.displayTone || "neutral").toLowerCase();
      const sideClass =
        tone === "positive" ? "long" : tone === "negative" ? "short" : side === "SCALP" || side === "PROBE" || side === "MAKER" ? "long" : "neutral";
      const pnlClass = tone === "positive" ? "positive" : tone === "negative" ? "negative" : "neutral";
      const auxText = position.displayAux || (isOpen ? position.horizon || "-" : "已结算");
      const metaText = position.displayMeta || position.reason || position.horizon || "-";
      const thesisText = String(position.positionThesis || "").trim();
      const invalidationText = String(position.positionInvalidation || "").trim();
      const exitPlanText = String(position.positionExitPlan || "").trim();
      const notePrimary = isOpen ? thesisText || metaText : metaText;
      const noteSecondary = isOpen ? exitPlanText || invalidationText : "";
      const actionKey = `close:${position.id}`;
      const busy = state.tradeInFlight && state.tradeKey === actionKey;
      const feedback = getTradeFeedback(actionKey);
      const buttonLabel = busy ? "..." : feedback?.label || "CLOSE";
      const feedbackBadge = !isOpen && feedback
        ? `<span class="mini-button trade-feedback-badge ${escapeHtml(tradeFeedbackClass(feedback))}">${escapeHtml(feedback.label)}</span>`
        : "";
      return `
        <article class="position-row position-row-${escapeHtml(tone)} ${isOpen ? "is-open" : "is-settled"}">
          <div class="position-topline">
            <div class="position-left mono">
              <span class="position-symbol">${escapeHtml(position.asset)}</span>
              <span class="position-side ${sideClass}">${escapeHtml(side)}</span>
            </div>
            <div class="position-right mono">
              <span class="position-price">${escapeHtml(auxText)}</span>
              <span class="position-pnl ${pnlClass}">${escapeHtml(position.displayPnlLabel || `${Math.round(safeNumber(position.cost))} FT`)}</span>
              <span class="position-state ${pnlClass}">${escapeHtml(stateLabel)}</span>
              ${isOpen ? `
                <button
                  class="mini-button position-close-button ${escapeHtml(tradeFeedbackClass(feedback))}"
                  type="button"
                  data-action="close-position"
                  data-position-id="${escapeHtml(position.id)}"
                  ${state.tradeInFlight || feedback ? "disabled" : ""}
                >${escapeHtml(buttonLabel)}</button>
              ` : feedbackBadge}
            </div>
          </div>
          <p class="position-note">
            <span class="position-note-label mono">${isOpen ? "逻辑" : "战报"}</span>
            <span class="position-note-text">${escapeHtml(notePrimary)}</span>
          </p>
          ${noteSecondary ? `
            <p class="position-note position-note-secondary">
              <span class="position-note-label mono">退出</span>
              <span class="position-note-text">${escapeHtml(noteSecondary)}</span>
            </p>
          ` : ""}
        </article>
      `;
    })
    .join("");
}

function buildDisciplineSparkline(values) {
  const points = Array.isArray(values)
    ? values.map((value) => safeNumber(value)).filter((value) => Number.isFinite(value))
    : [];
  if (!points.length) {
    return "";
  }
  const min = Math.min(...points);
  const max = Math.max(...points);
  const range = Math.max(1, max - min);
  return points
    .map((point, index) => {
      const height = 4 + Math.round(((point - min) / range) * 8);
      const lastClass = index === points.length - 1 ? " is-last" : "";
      return `<span class="discipline-bar${lastClass}" style="height:${height}px" title="${escapeHtml(String(point))}"></span>`;
    })
    .join("");
}

function renderPositionsLog(blotter, discipline, recap) {
  const maxRows = state.viewMode === "expanded" ? 6 : 3;
  const rows = blotter.slice(0, maxRows);
  const wins = Math.round(safeNumber(discipline.wins));
  const flats = Math.round(safeNumber(discipline.flats));
  const stops = Math.round(safeNumber(discipline.stops));
  const score = Math.round(safeNumber(discipline.score, 70));
  const avgHold = discipline.avgHoldLabel || "-";
  const disciplineHeadline = String(discipline.headline || "").trim();
  const recapHeadline = String(recap.headline || "").trim();
  const recapSubline = String(recap.subline || "").trim();
  const sparklineHtml = buildDisciplineSparkline(discipline.sparkline);

  const stripHtml = `
    <section class="discipline-strip ${state.viewMode === "expanded" ? "is-expanded" : "is-compact"}">
      <div class="discipline-topline">
        <div class="discipline-main">
          <span class="discipline-score mono">DISC ${escapeHtml(String(score))}</span>
          <span class="discipline-stats mono">${escapeHtml(`${wins}W ${flats}F ${stops}S · AVG ${avgHold}`)}</span>
        </div>
        <div class="discipline-sparkline" aria-hidden="true">${sparklineHtml}</div>
      </div>
      ${disciplineHeadline ? `<p class="discipline-headline">${escapeHtml(disciplineHeadline)}</p>` : ""}
    </section>
  `;

  if (!rows.length) {
    const compactRecap = [recapHeadline, recapSubline].filter(Boolean).join(" ");
    els.positions.innerHTML = `
      ${stripHtml}
      <div class="positions-log-empty">
        <p class="position-empty mono">NO FILLS TODAY</p>
        ${compactRecap ? `<p class="positions-recap-line">${escapeHtml(compactRecap)}</p>` : ""}
      </div>
    `;
    return;
  }

  const rowsHtml = rows
    .map((row) => {
      const tone = String(row.displayTone || "neutral").toLowerCase();
      const pnlClass = tone === "positive" ? "positive" : tone === "negative" ? "negative" : "neutral";
      const stateLabel = String(row.displayStatusLabel || row.status || "CLOSED").toUpperCase();
      return `
        <article class="position-row blotter-row position-row-${escapeHtml(tone)}">
          <div class="position-topline">
            <div class="position-left mono">
              <span class="position-symbol">${escapeHtml(row.asset || "-")}</span>
            </div>
            <div class="position-right mono">
              <span class="blotter-hold">${escapeHtml(row.holdLabel || "-")}</span>
              <span class="position-pnl ${pnlClass}">${escapeHtml(row.pnlLabel || "0 FT")}</span>
              <span class="position-state ${pnlClass}">${escapeHtml(stateLabel)}</span>
            </div>
          </div>
          <p class="position-note blotter-note">
            <span class="position-note-label mono">战报</span>
            <span class="position-note-text">${escapeHtml(row.battleReportShort || row.battleReport || "-")}</span>
          </p>
        </article>
      `;
    })
    .join("");

  const recapHtml = state.viewMode === "expanded"
    ? `
      <div class="positions-recap">
        ${recapHeadline ? `<p class="positions-recap-line">${escapeHtml(recapHeadline)}</p>` : ""}
        ${recapSubline ? `<p class="positions-recap-line positions-recap-subline">${escapeHtml(recapSubline)}</p>` : ""}
      </div>
    `
    : `
      <div class="positions-recap positions-recap-compact">
        <p class="positions-recap-line">${escapeHtml([recapHeadline, recapSubline].filter(Boolean).join(" "))}</p>
      </div>
    `;

  els.positions.innerHTML = `${stripHtml}${rowsHtml}${recapHtml}`;
}

function buildTickerItems() {
  const feedbackItems = activeTradeFeedbacks()
    .map((feedback) => feedback.message)
    .filter(Boolean)
    .slice(0, 2);
  const feedItems = (state.payload?.feed || []).map((item) => item.message).filter(Boolean);
  if (feedItems.length) {
    return [...feedbackItems, ...feedItems].slice(0, 6);
  }
  const threads = threadRows(state.payload);
  const monitor = state.payload?.codexMonitor;
  const strategyDesk = state.payload?.strategyDesk;
  const market = state.payload?.market;
  return [
    ...feedbackItems,
    monitor?.headline,
    ...threads.slice(0, 3).map((thread) => `${thread.threadTitle}: ${thread.headline}`),
    strategyDesk?.headline,
    market?.marketCall,
    "等待新的市场事件。",
  ].filter(Boolean).slice(0, 6);
}

function renderTicker() {
  const items = buildTickerItems();
  const repeated = [...items, ...items, ...items];
  els.tickerTrack.innerHTML = repeated
    .map((item) => `<span class="ticker-item">${escapeHtml(item)}</span>`)
    .join("");
}

function renderAll(previousPayload = null) {
  renderHeader();
  renderCompactMarket();
  renderMetrics(previousPayload);
  renderThreads();
  renderThreadFinder();
  renderStrategy();
  renderPositions();
  renderTicker();
  syncDesktopWindowSize();
}

function applyPayload(nextPayload) {
  const previousPayload = state.payload;
  state.payload = nextPayload;
  const syncedAt = requestSyncAge(nextPayload);
  if (syncedAt) {
    state.lastSyncAt = syncedAt;
  } else if (!state.lastSyncAt) {
    state.lastSyncAt = new Date();
  }
  renderAll(previousPayload);
}

async function loadState() {
  if (state.fetchInFlight) {
    return;
  }
  state.fetchInFlight = true;
  try {
    const payload = await requestJson("/api/state");
    applyPayload(payload);
  } catch (error) {
    console.error(error);
  } finally {
    state.fetchInFlight = false;
  }
}

async function syncRequest(url, body) {
  if (state.syncing) {
    return;
  }
  state.syncing = true;
  renderHeader();
  try {
    const payload = await requestJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (payload?.state) {
      applyPayload(payload.state);
    }
  } catch (error) {
    console.error(error);
  } finally {
    state.syncing = false;
    renderHeader();
  }
}

async function tradeRequest(url, body, tradeKey, feedbackPlan = {}) {
  if (state.tradeInFlight) {
    return;
  }
  state.tradeInFlight = true;
  state.tradeKey = tradeKey || "";
  let feedback = null;
  renderAll(state.payload);
  try {
    const payload = await requestJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (payload?.state) {
      applyPayload(payload.state);
    }
    feedback = createTradeFeedback(
      feedbackPlan.successLabel || "FILLED",
      "success",
      feedbackPlan.successHeadline || "交易完成",
      feedbackPlan.successDetail || "",
    );
  } catch (error) {
    console.error(error);
    feedback = createTradeFeedback(
      feedbackPlan.errorLabel || "REJECT",
      "error",
      feedbackPlan.errorHeadline || "交易被驳回",
      error instanceof Error ? error.message : String(error || ""),
    );
  } finally {
    state.tradeInFlight = false;
    state.tradeKey = "";
    if (feedback) {
      setTradeFeedback(tradeKey, feedback);
      return;
    }
    renderAll(state.payload);
  }
}

function syncCurrentThread(quiet) {
  return syncRequest("/api/sync-current-thread", { quiet });
}

function syncWatchlist(quiet) {
  return syncRequest("/api/sync-watchlist", { quiet });
}

async function searchThreads(query) {
  const trimmed = String(query || "").trim();
  state.threadFinderQuery = trimmed;
  if (!trimmed) {
    state.threadFinderLoading = false;
    state.threadFinderResults = null;
    renderThreadFinder();
    return;
  }
  state.threadFinderLoading = true;
  renderThreadFinder();
  try {
    const searchPayload = await requestJson(`/api/thread-search?q=${encodeURIComponent(trimmed)}&limit=18`);
    if (state.threadFinderQuery !== trimmed) {
      return;
    }
    state.threadFinderResults = Array.isArray(searchPayload?.results) ? searchPayload.results : [];
  } catch (error) {
    console.error(error);
    if (state.threadFinderQuery === trimmed) {
      state.threadFinderResults = [];
    }
  } finally {
    if (state.threadFinderQuery === trimmed) {
      state.threadFinderLoading = false;
      renderThreadFinder();
    }
  }
}

function watchThread(thread, select = true) {
  return syncRequest("/api/watch-thread", { thread, select, sync: true });
}

function selectThread(threadId) {
  return syncRequest("/api/select-thread", { threadId });
}

function unwatchThread(threadId) {
  return syncRequest("/api/unwatch-thread", { threadId });
}

async function syncDesktopWindowSize() {
  const invoke = window.__TAURI__?.core?.invoke;
  if (!invoke) {
    return;
  }
  try {
    await new Promise((resolve) => window.requestAnimationFrame(resolve));
    const contentHeight = Array.from(els.terminalRoot.children).reduce((sum, child) => {
      return sum + child.getBoundingClientRect().height;
    }, 0);
    const frameBuffer = state.viewMode === "expanded" ? 48 : 40;
    const measuredHeight = Math.ceil(contentHeight + frameBuffer);
    const compactHeight = state.viewMode === "expanded" ? null : measuredHeight;
    const expandedHeight = state.viewMode === "expanded" ? measuredHeight : null;
    await invoke("set_window_mode", {
      expanded: state.viewMode === "expanded",
      compactHeight,
      expandedHeight,
    });
  } catch (error) {
    console.error(error);
  }
}

function setViewMode(nextMode) {
  state.viewMode = nextMode === "expanded" ? "expanded" : "compact";
  window.localStorage.setItem(VIEW_MODE_KEY, state.viewMode);
  state.positionsView = storedPositionsView(state.viewMode);
  renderHeader();
  renderAll(state.payload);
}

function setPositionsView(nextView) {
  state.positionsView = nextView === "log" ? "log" : "book";
  window.localStorage.setItem(positionsViewStorageKey(state.viewMode), state.positionsView);
  window.localStorage.setItem(POSITIONS_VIEW_LEGACY_KEY, state.positionsView);
  renderAll(state.payload);
}

function updateClock() {
  state.now = new Date();
  renderHeader();
}

function bindEvents() {
  els.autoSyncToggle.addEventListener("click", () => {
    state.autoSync = !state.autoSync;
    window.localStorage.setItem(AUTO_SYNC_KEY, state.autoSync ? "1" : "0");
    renderHeader();
  });

  els.syncButton.addEventListener("click", () => {
    const watchIds = Array.isArray(state.payload?.codexMonitor?.watchThreadIds)
      ? state.payload.codexMonitor.watchThreadIds
      : [];
    if (watchIds.length) {
      syncWatchlist(false);
      return;
    }
    syncCurrentThread(false);
  });

  els.addCurrentButton.addEventListener("click", () => {
    watchThread("current", true);
  });

  els.viewToggle.addEventListener("click", () => {
    setViewMode(state.viewMode === "expanded" ? "compact" : "expanded");
  });

  els.positionsViewToggle?.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    const button = target.closest("[data-view]");
    if (!(button instanceof HTMLElement)) {
      return;
    }
    const nextView = button.dataset.view;
    if (!nextView || nextView === state.positionsView) {
      return;
    }
    setPositionsView(nextView);
  });

  els.threadList.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    const removeButton = target.closest("[data-action='remove-thread']");
    if (removeButton instanceof HTMLElement) {
      const threadId = removeButton.dataset.threadId;
      if (threadId) {
        event.stopPropagation();
        unwatchThread(threadId);
      }
      return;
    }
    const row = target.closest("[data-thread-id]");
    if (!(row instanceof HTMLElement)) {
      return;
    }
    const threadId = row.dataset.threadId;
    if (threadId) {
      selectThread(threadId);
    }
  });

  els.recentList.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    const row = target.closest("[data-action]");
    if (!(row instanceof HTMLElement)) {
      return;
    }
    const threadId = row.dataset.threadId;
    const action = row.dataset.action;
    if (!threadId) {
      return;
    }
    clearThreadFinder(false);
    renderThreadFinder();
    if (action === "select-thread") {
      selectThread(threadId);
      return;
    }
    if (action === "watch-thread") {
      watchThread(threadId, true);
    }
  });

  els.strategyPanel?.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    const button = target.closest("[data-action='open-position']");
    if (!(button instanceof HTMLElement) || button.hasAttribute("disabled")) {
      return;
    }
    const asset = button.dataset.asset;
    const style = button.dataset.style || "maker";
    if (!asset) {
      return;
    }
    tradeRequest("/api/open-position", { asset, style }, `open:${asset}`, {
      successLabel: "FILLED",
      successHeadline: `${asset} 已成交入场`,
      successDetail: `style ${style}`,
      errorLabel: "REJECT",
      errorHeadline: `${asset} 开仓失败`,
    });
  });

  els.positions.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    const button = target.closest("[data-action='close-position']");
    if (!(button instanceof HTMLElement) || button.hasAttribute("disabled")) {
      return;
    }
    const positionId = button.dataset.positionId;
    if (!positionId) {
      return;
    }
    const position = (state.payload?.positions || []).find((item) => item.id === positionId);
    const asset = position?.asset || `POSITION ${shortThreadId(positionId, 4)}`;
    tradeRequest("/api/close-position", { id: positionId, reason: "dashboard close" }, `close:${positionId}`, {
      successLabel: "EXITED",
      successHeadline: `${asset} 已平仓离场`,
      successDetail: position?.displayStatusLabel || position?.displayPnlLabel || "",
      errorLabel: "REJECT",
      errorHeadline: `${asset} 平仓失败`,
    });
  });

  els.threadSearchInput.addEventListener("input", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) {
      return;
    }
    window.clearTimeout(state.threadFinderTimer);
    state.threadFinderTimer = window.setTimeout(() => {
      searchThreads(target.value);
    }, 160);
  });
}

function schedulePolling() {
  window.setInterval(updateClock, 1000);
  window.setInterval(loadState, STATE_POLL_MS);
  window.setInterval(() => {
    if (!state.autoSync) {
      return;
    }
    const watchIds = Array.isArray(state.payload?.codexMonitor?.watchThreadIds)
      ? state.payload.codexMonitor.watchThreadIds
      : [];
    if (watchIds.length) {
      syncWatchlist(true);
      return;
    }
    syncCurrentThread(true);
  }, AUTO_SYNC_MS);
}

async function init() {
  renderHeader();
  bindEvents();
  schedulePolling();
  await loadState();
  if (isDesktopShell) {
    await syncCurrentThread(true);
  }
}

init();
