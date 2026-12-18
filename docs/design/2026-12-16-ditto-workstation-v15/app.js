(function () {
  const D = window.DITTO_DATA;
  const C = window.DITTO_CHARTS;

  const S = {
    theme: "mist",
    density: "standard",
    colorMode: "cn",
    sessionMode: "live",
    historyNotes: [],
    route: "today",
    quiet: false,
    times: {},
    prices: {},
    riskLeg: "whole",
    vetoReason: "",
    peers: D.instruments,
    barOffset: null,
    returnRoute: "",
    returnLabel: "",

    // Today
    todaySort: "risk",
    selectedHolding: 0,
    splitOpen: false,
    todayRecon: false,

    // Markets / Screener / Watchlist / Chart / Calendar
    screenerSector: "",
    screenerTab: "all",
    selectedScreener: 0,
    watchCommonDay: false,
    selectedWatch: 0,
    chartSymbol: "688981.SH",
    chartWork: null,
    observations: {},
    chartTf: "15m",
    chartDegraded: false,
    chartFocus: false,
    chartLayers: { vwap: true, vpoc: true, decision: true, riskBand: true },
    calDay: 28,

    // Exploratory Factor Lab & Research
    factorPreset: "etf",
    facRegime: "all",
    facPeriod: false,
    facHighlightMonth: null,
    facDropBest2: false,
    facPinned: null,
    crashPair: false,
    facFailures: false,
    strategies: JSON.parse(JSON.stringify(D.baseStrategies)),
    studioIdx: 0,
    lastStudy: null,
    studioDraftMaxW: 15,
    studioRerunDiff: null,
    btRightTab: "diff",
    comparisons: [],
    navIndex: D.nav.findIndex((d) => d.date === D.divergenceDate),

    // Signals Dynamic Layout + Progressive Disclosure
    sigLayout: "audit",
    sigAccAuction: false,
    selectedSignal: 0,
    batchSelected: [],
    compareCash: false,
    signalShares: {},
    signalExecutedFact: {},
    fillsByPlan: {},
    exitQty: null,
    committedSignals: {},
    vetoedSignals: {},
    lastVeto: null,
    moreReasons: false,
    vetoOpen: false,
    batchDraftNotice: "",

    // Accounts (Persistent Manual Draft)
    accTab: "manual",
    manualDraft: {
      side: "buy",
      symbol: "中芯国际 688981.SH",
      date: "2026-12-15",
      time: "09:35:00",
      price: "96.45",
      shares: "1400",
      stop: "87.40",
      note: "等竞价消化后，观察 15 分钟缺口回踩时是否缩量。",
    },

    // Risk
    riskScenario: "smic_only",
    riskEmptyDemo: false,
    riskExpandElec: false,

    // Deep Review
    revSubTab: "alpha",
    revNoComparator: false,
    wfSelected: 5,
    reviewSlot: 1,
    reviewTag: 2,
    tagRead: {},
    returnTag: null,
    reviewFill: 4,
    replayStep: 14,
    blindDecision: "",
    blindNote: "",
    replaySeen: 14,
    replayDrafts: {},
    blindLock: null,

    // Overlays
    cmdOpen: false,
    clockOpen: false,
    bellOpen: false,
    reviewMenuOpen: false,
    examples: false,
    waveIndex: null,
    ledgerDrafts: {},
    cashDirection: "in",
    restored: false,
  };

  const DOMAINS = [
    {
      key: "today",
      label: "今日",
      routes: ["today"],
      icon: '<circle cx="8" cy="8" r="6"/><path d="M8 4.5v3.8l2.6 1.5"/>',
    },
    {
      key: "markets",
      label: "市场",
      routes: ["markets", "screener", "watchlist", "chart", "calendar"],
      icon: '<path d="M2 12.5 6 8.5l3 2.5 5-6"/>',
    },
    {
      key: "research",
      label: "研究",
      routes: ["factors", "strategies", "studio", "backtests"],
      icon: '<path d="M8 2.5 13.5 13h-11Z"/>',
    },
    {
      key: "portfolio",
      label: "组合",
      routes: ["signals", "accounts", "risk", "review"],
      icon: '<rect x="2.5" y="2.5" width="11" height="11" rx="1"/><path d="M2.5 7.5h11M7.5 7.5v6"/>',
    },
    {
      key: "system",
      label: "系统",
      routes: ["system", "settings", "tokens"],
      icon: '<rect x="3" y="2.5" width="10" height="4" rx="1"/><rect x="3" y="9.5" width="10" height="4" rx="1"/>',
    },
  ];
  const SUBTABS = {
    today: [{ r: "today", t: "今日驾驶舱" }],
    markets: [
      { r: "markets", t: "市场全景" },
      { r: "screener", t: "选股器" },
      { r: "watchlist", t: "混合自选" },
      { r: "chart", t: "标的看图" },
      { r: "calendar", t: "事件日历" },
    ],
    research: [
      { r: "factors", t: "因子实验室" },
      { r: "strategies", t: "策略库" },
      { r: "studio", t: "策略工作室" },
      { r: "backtests", t: "回测记录" },
    ],
    portfolio: [
      { r: "signals", t: "次日信号", cnt: () => DECISION.pending(S) },
      { r: "accounts", t: "三账户账本" },
      { r: "risk", t: "组合风险" },
      { r: "review", t: "深度复盘" },
    ],
    system: [
      { r: "system", t: "数据与调度" },
      { r: "settings", t: "偏好设置" },
    ],
  };

  function domainOf(r) {
    return (DOMAINS.find((d) => d.routes.includes(r)) || DOMAINS[0]).key;
  }

  // A drill-down returns to the same reading position. Edits survive the trip.
  const trail = [];
  const positions = new Map();
  let rendered = "";
  const surfaces = () =>
    [...document.querySelectorAll("#ws, #ws *")].filter(
      (el) => el.scrollHeight > el.clientHeight && /auto|scroll/.test(getComputedStyle(el).overflowY),
    );
  const contextKey = () =>
    [
      S.route,
      S.route === "signals"
        ? S.sigLayout + (S.vetoOpen ? "veto" : "") + S.selectedSignal
        : S.route === "review"
          ? S.revSubTab
          : "",
    ].join("/");
  function remember(label) {
    const {
      route,
      returnRoute,
      returnLabel,
      chartSymbol,
      chartWork,
      chartFocus,
      chartTf,
      barOffset,
      sigLayout,
      selectedSignal,
      revSubTab,
      peers,
    } = S;
    trail.push({
      ...(route === "studio"
        ? {
            studioIdx: S.studioIdx,
            studioDraftMaxW: S.studioDraftMaxW,
            studyMonth: S.strategies[S.studioIdx].source?.month,
          }
        : {}),
      fromEvidence: document.activeElement?.closest(".trade-link")?.getAttribute("data-open-inst"),
      route,
      returnRoute,
      returnLabel,
      chartSymbol,
      chartWork,
      chartFocus,
      chartTf,
      barOffset,
      sigLayout,
      selectedSignal,
      revSubTab,
      peers,
      confirmPlan: S.vetoOpen ? { session: S.sessionMode, reason: S.vetoReason } : null,
    });
    S.returnRoute = route;
    S.returnLabel = label || SUBTABS[domainOf(route)].find((t) => t.r === route)?.t || "上一页";
  }
  function back() {
    if (trail.length) {
      const parent = trail.pop();
      if (S.route === "signals" && parent.route === "signals" && parent.sigLayout === "batch")
        parent.selectedSignal = S.selectedSignal;
      const { confirmPlan, compareOrder, quickCompare, fromEvidence, riskOrigin, studyMonth, ...screen } =
        parent;
      Object.assign(S, screen);
      if (S.route === "studio" && S.strategies[S.studioIdx].source) {
        S.strategies[S.studioIdx].source.month = studyMonth;
        S.facFailures = !!S.strategies[S.studioIdx].source.failures;
        resumeStudy(S.strategies[S.studioIdx]);
      }
      if (quickCompare) {
        S.compareCash = false;
        S.batchSelected = S.batchSelected.filter((i) => !DECISION.done(S, i));
      }
      S.vetoOpen = Boolean(
        confirmPlan && S.sessionMode === confirmPlan.session && DECISION.mayVeto(S, S.selectedSignal),
      );
      if (S.vetoOpen) S.vetoReason = confirmPlan.reason;
      render();
      if (fromEvidence)
        document
          .querySelector(`.trade-link[data-open-inst="${fromEvidence}"]`)
          ?.focus({ preventScroll: true });
      if (quickCompare) {
        document.querySelector("[data-action=comparePlan]")?.focus({ preventScroll: true });
      }
      if (S.route === "screener")
        document.querySelector("[data-select-screener].sel")?.focus({ preventScroll: true });
      if (S.route === "chart")
        document.querySelector(".quote-tools [data-open-signal]")?.focus({ preventScroll: true });
      if (!quickCompare && S.route === "signals" && S.sigLayout === "audit")
        document.querySelector("[data-select-signal].sel")?.focus({ preventScroll: true });
      if (S.route === "studio")
        document.querySelector("[data-scope][aria-pressed=true]")?.focus({ preventScroll: true });
      if (riskOrigin) document.querySelector(riskOrigin)?.focus({ preventScroll: true });
      if (compareOrder != null) {
        const options = [...document.querySelectorAll("[data-compare-order]")];
        const el =
          options.find((x) => +x.dataset.compareOrder === compareOrder) ??
          options.at(-1) ??
          document.querySelector(".batch-head button");
        el?.focus({ preventScroll: true });
      }
    }
  }
  function openChart(id, tf, peer = false) {
    if (S.route !== "chart") {
      remember();
      const ids =
        S.route === "today"
          ? [...document.querySelectorAll("[data-holding-id]")].map((el) => el.dataset.holdingId)
          : S.route === "review"
            ? D.waterfallSteps[5].trades.map((t) => t.id)
            : S.route === "watchlist"
              ? D.watchlist.map((x) => x.id)
              : S.route === "screener"
                ? screenRows().map((x) => x.id)
                : S.route === "signals"
                  ? D.signals.map((x) => x.id)
                  : [];
      S.peers = ids.includes(id) ? ids.map(D.getInstrument) : D.instruments;
      S.chartFocus = false;
      if (S.route !== "today" || tf !== "15m") S.barOffset = null;
    }
    if (!peer) S.chartTf = tf || "15m";
    S.chartWork = null;
    S.chartSymbol = id;
    S.route = "chart";
    if (DECISION.chartModel(S).event) S.barOffset = DECISION.chartModel(S).event.offset;
    S.cmdOpen = false;
    S.vetoOpen = false;
    render();
    ensureSelectedVisible();
  }
  function screenRows() {
    return D.screenerRows.filter(
      (r) =>
        (!S.screenerSector || S.screenerSector === r.sector) &&
        (S.screenerTab === "all" || S.screenerTab === r.status),
    );
  }
  function showAudit(i) {
    if (S.sigLayout === "batch" && S.batchSelected.length) {
      S.selectedSignal = i;
      remember("批量");
    }
    S.sigLayout = "audit";
    S.selectedSignal = i;
    S.vetoOpen = false;
    render();
  }
  function reviseBatch() {
    S.compareCash = false;
    S.batchDraftNotice = "";
    for (const entry of Object.values(S.vetoedSignals)) entry.restore = null;
  }
  function veto() {
    const i = S.selectedSignal;
    if (!DECISION.mayVeto(S, i) || S.sigLayout !== "audit") return;
    S.vetoOpen = true;
    S.vetoReason = "";
    S.moreReasons = false;
    render();
    document.querySelector("[data-reason]")?.focus({ preventScroll: true });
  }
  function batchHint() {
    const i = S.selectedSignal;
    const item = D.signals[i];
    const op =
      S.signalExecutedFact[i] && !DECISION.plan(S, i).remaining
        ? item.name + "已全部确认 · 固定"
        : S.sessionMode === "hist" || DECISION.done(S, i) || !item.shares
          ? item.name + "不可勾选"
          : "Space  " + (S.batchSelected.includes(i) ? "取消勾选" : "勾选") + item.name;
    return "J / K  切换　 " + op + "　 Enter  查看单笔　 Esc  返回";
  }

  // The checkbox owns focus. Rows mirror it, including Tab and pointer navigation.
  function batchFocus(i) {
    const row = document.querySelector(`.batch-table [data-select-signal="${i}"]`);
    if (!row) return;
    (row.querySelector("input:enabled") || row).focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
  }

  function syncFocus() {
    const table = document.querySelector(".batch-table");
    if (!table) return;
    const row = document.activeElement.closest(".batch-table [data-select-signal]");
    if (row) S.selectedSignal = Number(row.dataset.selectSignal);
    for (const el of table.tBodies[0].rows) {
      el.classList.toggle("sel", row === el);
      el.classList.toggle("last-read", !row && +el.dataset.selectSignal === S.selectedSignal);
      el.setAttribute("aria-current", String(row === el));
    }
    const label = document.getElementById("status-context");
    if (S.sessionMode !== "hist")
      label.textContent = row ? statusText() : "J / K  返回信号表　 Tab  切换操作　 Esc  返回　 T  切换主题";
  }
  document.addEventListener("focusin", syncFocus);
  document.addEventListener("focusout", () => queueMicrotask(syncFocus));

  function shortcuts() {
    const map = {
      backtests: "点全期图取景　 点局部图读数　 ← / → 逐个样本，越界才平移",
      strategies: "J / K  选择策略　 Enter  打开工作室",
      studio: S.returnRoute ? "Esc  返回" + S.returnLabel : "选择单票上限查看影响",
      risk: S.returnRoute ? "Esc  返回" + S.returnLabel : "选择情景比较仓位变化",
      today: `J / K  切换持仓　 Space  ${S.splitOpen ? "收起快览　 ← / →  逐根查看" : "快览"}　 Enter  查看${DECISION.holdings(S)[S.selectedHolding].name}`,
      watchlist: "J / K  切换自选　 Enter  看图",
      screener: "J / K  切换标的　 Enter  看图",
      chart: `J / K  ${DECISION.chartModel(S).event ? "切换成交" : "切换标的"}　 ← / →  逐根查看　 ${S.chartFocus ? "F / Esc  退出专注" : "F  专注" + (S.returnRoute ? "　 Esc  返回" + S.returnLabel : "")}`,
      signals:
        S.sigLayout === "audit" && S.signalExecutedFact[S.selectedSignal]
          ? "已成交，待登记　Tab 核对成交时刻和登记操作　撤回确认后可重新核对计划"
          : S.vetoOpen
            ? trail.at(-1)?.compareOrder != null
              ? "Esc  返回逐笔比较"
              : "Esc  取消否决"
            : S.sigLayout === "batch"
              ? batchHint()
              : S.sigLayout === "browse"
                ? "J / K  切换信号　 Enter  核对"
                : `J / K  切换信号　 ${DECISION.mayVeto(S, S.selectedSignal) ? "V  否决　 " : ""}Esc  返回${S.returnLabel || "浏览"}`,
      review:
        S.revSubTab === "blind"
          ? S.blindLock
            ? "Esc  退出盲测"
            : "[ / ]  逐根回放　 Esc  退出盲测"
          : S.revNoComparator
            ? "缺少独立对照"
            : S.revSubTab === "alpha"
              ? "聚焦瀑布图后用 ← → 切换归因　Tab 查看证据"
              : S.revSubTab === "tca"
                ? "选择时段和成交记录，查看单笔成本"
                : "选择标签，查看同类记录",
      factors:
        "聚焦月度 IC 后用 ← / → 选月　Home / End 首尾　Tab 离图" +
        (S.returnRoute === "studio" ? "　Esc  返回草稿" : ""),
    };
    return (map[S.route] || "⌘K  搜索与跳转") + "　 T  切换主题";
  }

  // Persist only the demo source selectors. No quotes, user notes or account data.
  const studyKey = "ditto.design.v15.studies";
  function studyDraft(src) {
    const etf = src.preset === "etf";
    const testHoldingPeriod = src.period ?? DECISION.holdingStudy(src.month, src.regime);
    const months = [...new Set([...(src.months || []), src.month])]
      .filter((m) => Number.isInteger(m) && D.factorMonths[m])
      .sort((a, b) => a - b);
    return {
      name: etf ? "ETF 10 日斜率动量" : "中证 800 动量质量",
      hash: DECISION.studyId({ ...src, period: testHoldingPeriod }),
      status: "draft",
      statusLabel: "草稿 · 未验证",
      stage: 1,
      universe: etf ? "20 只高流动宽基与商品 ETF（2025-07 至 2026-12）" : "中证 800（2025-07 至 2026-12）",
      formula: etf ? "ts_slope(etf.close, 10)" : "0.6 * z(Mom_20d) + 0.4 * z(ROE_TTM_PIT)",
      testHoldingPeriod,
      question: testHoldingPeriod
        ? "延长持有期能改善分组倒挂吗？"
        : src.failures
          ? "两次失效能否改善？"
          : "宽度过滤能改善急跌月表现吗？",
      condition: testHoldingPeriod ? "持有 10 至 15 日" : "市场宽度 ≥ 45%",
      breadthRule: testHoldingPeriod ? "待验证 · 持有 10 至 15 日" : "待验证 · 市场宽度 ≥ 45%",
      maxW: 15,
      cagr: "待验证",
      sharpe: "—",
      maxDd: "—",
      turnover: "—",
      wfo: "0 折",
      dsr: "—",
      pbo: "—",
      paperAccount: "未绑定",
      paperLastRun: "终验通过后开放",
      exception:
        (D.factorMonths[src.month]?.m ?? "市场切片") +
        (src.stress
          ? " · 剔除 4 月和 7 月后少 6.6 个百分点"
          : testHoldingPeriod
            ? " · 待验证持有期"
            : " · 待验证宽度条件"),
      rules: [],
      source: { ...src, months },
    };
  }
  try {
    const saved = JSON.parse(localStorage.getItem(studyKey) || "[]");
    for (const src of saved.items || []) {
      if (
        ["etf", "a800"].includes(src?.preset) &&
        ["all", "crash", "exp", "chop", "rec"].includes(src.regime) &&
        (src.month === null || (Number.isInteger(src.month) && D.factorMonths[src.month])) &&
        typeof src.stress === "boolean" &&
        typeof src.period === "boolean" &&
        (src.failures == null || typeof src.failures === "boolean") &&
        Array.isArray(src.months) &&
        !S.strategies.some((s) => s.hash === DECISION.studyId(src))
      )
        S.strategies.push(studyDraft(src));
    }
    S.lastStudy = S.strategies.find((st) => st.source && st.hash === saved.last)?.hash ?? null;
  } catch {
    /* Local storage can be unavailable with file URLs. */
  }

  function resumeStudy(st) {
    if (!st.source || S.sessionMode === "hist") return;
    const m = st.source.month;
    if (m != null) st.recent = [m, ...(st.recent || []).filter((i) => i !== m)].slice(0, 3);
    if (st.preview) {
      S.lastStudy = st.hash;
      return;
    }
    S.lastStudy = st.hash;
    const items = S.strategies
      .map((x) => (x.preview ? x.original : x))
      .filter((x) => x?.source)
      .map((x) => x.source);
    try {
      localStorage.setItem(studyKey, JSON.stringify({ items, last: st.hash }));
      st.transient = false;
    } catch {
      st.transient = true;
    }
  }
  function openStudy(src, preview = false) {
    src = { period: DECISION.holdingStudy(src.month, src.regime), ...src };
    const hash = DECISION.studyId(src);
    let idx = S.strategies.findIndex((s) => s.hash === hash);
    if (idx < 0) {
      idx = S.strategies.push({ ...studyDraft(src), preview }) - 1;
    } else {
      const current = S.strategies[idx];
      if (preview && !current.preview) {
        // A demo may have the same research question as a saved draft. Never write its demo months back.
        S.strategies[idx] = { ...studyDraft(src), preview, original: current };
      } else {
        const prior = !preview && current.preview ? current.original : current;
        if (prior) {
          const updated = studyDraft({
            ...prior.source,
            regime: src.regime,
            months: [...prior.source.months, ...(src.months || [])],
            month: src.month ?? prior.source.month,
          });
          prior.source = updated.source;
          prior.exception = updated.exception;
        }
        S.strategies[idx] = prior ?? studyDraft(src);
      }
    }
    if (!preview) resumeStudy(S.strategies[idx]);
    S.studioIdx = idx;
    S.studioDraftMaxW = S.strategies[idx].maxW;
  }

  function selectDraft(side, direction = S.cashDirection) {
    const d = S.manualDraft;
    const key = side === "cash" ? direction : side;
    if (key === (d.side === "cash" ? d.direction : d.side)) return;
    S.ledgerDrafts[d.side === "cash" ? d.direction : d.side] = d;
    S.restored = !!S.ledgerDrafts[key];
    if (side === "cash") S.cashDirection = direction;
    S.manualDraft =
      S.ledgerDrafts[key] ??
      (side === "cash"
        ? { side, direction, amount: "", note: "" }
        : { side, symbol: "", date: "2026-12-15", time: "", price: "", shares: "", stop: "", note: "" });
  }

  function loadScene() {
    const [key, theme] = location.hash.slice(1).split("/");
    if (SUBTABS[domainOf(key)].some((t) => t.r === key) || key === "tokens") S.route = key;
    const scenes = {
      cmd: { cmdOpen: true },
      edges: { route: "tokens", examples: true },
      frames: { route: "tokens", examples: "frames" },
      precision: { route: "tokens", examples: "precision" },
      "gray-precision": { route: "tokens", examples: "precision", gray: true },
      "gray-frames": { route: "tokens", examples: "frames", gray: true },
      outage: { route: "system", chartDegraded: true },
      transfer: { route: "accounts" },
      handoff: { route: "signals", sigLayout: "batch", batchSelected: [0, 3], selectedSignal: 3 },
      historical: { route: "chart", barOffset: 7 },
      paused: { route: "chart", chartDegraded: true, chartFocus: true },
      expanded: { route: "signals", sigAccAuction: true },
      tca: { route: "review", revSubTab: "tca" },
      tags: { route: "review", revSubTab: "tags" },
      model: { route: "accounts", accTab: "model" },
      paper: { route: "accounts", accTab: "paper" },
      calm: { quiet: true },
      split: { splitOpen: true },
      nas: { splitOpen: true, selectedHolding: 1 },
      weir: { route: "chart", chartSymbol: "603501.SH" },
      moutai: { route: "chart", chartSymbol: "600519.SH" },
      csi: { route: "chart", chartSymbol: "510300.SH" },
      focus: { route: "chart", chartFocus: true },
      stress: { route: "factors", facDropBest2: true, facHighlightMonth: 8 },
      neg: { route: "factors", facHighlightMonth: 8 },
      browse: { route: "signals", sigLayout: "browse" },
      batch: { route: "signals", sigLayout: "batch", batchSelected: [0, 3] },
      adjusted: { route: "signals", sigLayout: "batch", batchSelected: [0, 3], signalShares: { 0: 1400 } },
      returned: { route: "signals", sigLayout: "batch", batchSelected: [0, 3], signalShares: { 0: 1400 } },
      sell: { route: "signals", selectedSignal: 3 },
      resize: { route: "signals", signalShares: { 0: 1400 } },
      veto: { route: "signals", vetoOpen: true, vetoReason: "行业仓位超限" },
      blind: { route: "review", revSubTab: "blind" },
      decision: { route: "review", revSubTab: "blind", replayStep: 19, replaySeen: 19 },
      locked: {
        route: "review",
        revSubTab: "blind",
        replayStep: 19,
        replaySeen: 19,
        blindDecision: "按计划继续持有",
      },
      four: { route: "signals", sigLayout: "batch", batchSelected: [0, 1, 2, 3] },
      reduced: {
        route: "signals",
        sigLayout: "batch",
        batchSelected: [0, 1, 2, 3],
        signalShares: { 0: 1400 },
      },
      degraded: { route: "chart", chartDegraded: true },
      byd: { route: "chart", chartSymbol: "002594.SZ" },
      inversion: { route: "factors", facDropBest2: true, facHighlightMonth: 6, facPeriod: true },
      observe: { route: "factors", facRegime: "crash", facHighlightMonth: 9, facPeriod: true },
      choice: { route: "review", revSubTab: "blind", blindDecision: "按计划继续持有" },
      rule: { route: "studio", studioDraftMaxW: 5 },
    };
    scenes["compare-cut"] = { ...scenes.reduced, compareCash: true };
    scenes.missing = { route: "backtests", navIndex: D.nav.findIndex((d) => d.benchmark == null) };
    scenes["tags-early"] = { route: "review", revSubTab: "tags", reviewTag: 3 };
    scenes["tca-late"] = { route: "review", revSubTab: "tca", reviewSlot: 4, reviewFill: 16 };
    scenes.confirmed = {
      route: "signals",
      signalShares: { 0: 1400 },
      signalExecutedFact: { 0: { shares: 1400, price: D.signals[0].live } },
    };
    scenes["history-home"] = { route: "today", sessionMode: "hist" };
    scenes["history-book"] = { route: "accounts", sessionMode: "hist" };
    scenes["history-plan"] = { route: "signals", sessionMode: "hist" };
    scenes["veto-chart"] = { route: "chart", vetoedSignals: { 0: { reason: "行业仓位超限" } } };
    scenes["tag-return"] = {
      route: "review",
      revSubTab: "tags",
      reviewTag: 0,
      tagRead: { 0: D.fills.indexOf(D.discipline[0].records[4]) },
    };
    scenes["solo-gap"] = { route: "signals", selectedSignal: 3, batchSelected: [0, 1, 2], vetoOpen: true };
    scenes.partial = {
      route: "signals",
      selectedSignal: 3,
      fillsByPlan: { 3: [{ time: "10:15:00", shares: 400, price: D.signals[3].live }] },
      times: { 3: "10:25:00" },
    };
    scenes.candidate = { route: "chart", returnRoute: "screener", chartWork: "candidate", barOffset: 7 };
    scenes.tomorrow = { ...scenes.candidate, sessionMode: "eod" };
    scenes.existing = { ...scenes.candidate, chartWork: "plan" };
    scenes["candidate-only"] = { ...scenes.candidate, chartSymbol: "688256.SH" };
    scenes.leg = { route: "signals", selectedSignal: 3, exitQty: 300 };
    scenes.filled = { ...scenes.leg, signalExecutedFact: { 3: { shares: 300, price: 106.9 } } };
    scenes.impact = {
      ...scenes.filled,
      route: "risk",
      returnRoute: "signals",
      riskScenario: "selected",
      riskLeg: "part",
    };
    scenes.snapshot = { route: "backtests", sessionMode: "hist" };
    scenes["snapshot-stock"] = { route: "screener", sessionMode: "hist" };
    scenes.crash = { route: "factors", facHighlightMonth: 8, crashPair: true, facRegime: "crash" };
    scenes.positive = { ...scenes.crash, facHighlightMonth: 14 };
    if (["all-months", "failures"].includes(key)) {
      Object.assign(S, scenes.positive, { facFailures: key === "failures" });
      remember();
      openStudy(
        { period: false, preset: "etf", regime: "crash", stress: false, month: 14, failures: S.facFailures },
        true,
      );
      S.strategies[S.studioIdx].checkedWeight = S.studioDraftMaxW;
      S.route = "studio";
    }
    scenes.exit = { route: "screener", screenerTab: "exit" };
    scenes.compare = { ...scenes.four, compareCash: true };
    scenes.fixed = {
      ...scenes.compare,
      selectedSignal: 3,
      signalExecutedFact: { 3: { shares: 300, price: 106.9 } },
    };
    scenes["all-fixed"] = { ...scenes.fixed, signalExecutedFact: { 3: { shares: 700, price: 106.9 } } };
    if (Object.hasOwn(scenes, key)) Object.assign(S, scenes[key]);
    if (["candidate", "tomorrow", "existing", "candidate-only"].includes(key)) {
      S.peers = screenRows().map((x) => D.getInstrument(x.id));
      S.selectedScreener = screenRows().findIndex((x) => x.id === S.chartSymbol);
      trail.push({ route: "screener", returnRoute: "", returnLabel: "", chartWork: null });
      S.returnLabel = "选股器";
    }
    if (key === "impact") {
      trail.push({ ...scenes.filled, returnRoute: "", returnLabel: "" });
      S.returnLabel = "本笔核对";
    }
    if (key === "restored" || key === "restoredcut")
      Object.assign(S, key === "restored" ? scenes.four : scenes.reduced, { selectedSignal: 3 });
    if (["kept", "keptcut", "changed", "shortfall"].includes(key)) {
      Object.assign(S, scenes.four, {
        selectedSignal: key === "changed" ? 0 : 3,
        lastVeto: 3,
        batchSelected: [0, 1, 2],
      });
      S.vetoedSignals[3] = { reason: "流动性偏紧", restore: key === "changed" ? null : [0, 1, 2, 3] };
      if (key === "keptcut" || key === "changed") S.signalShares = { 0: 1400 };
      if (key === "shortfall") {
        remember("批量核对");
        Object.assign(S, { route: "risk", riskScenario: "batch" });
      }
    }
    if (["omit0", "omit1", "omit2", "omit3"].includes(key)) {
      Object.assign(S, scenes.four, { selectedSignal: Number(key.at(-1)) });
      remember("批量");
      Object.assign(S, { sigLayout: "audit", vetoOpen: true });
    }
    if (["outside", "keep", "keepcut", "preset", "single"].includes(key)) {
      Object.assign(S, ["keep", "outside"].includes(key) ? scenes.four : scenes.reduced);
      if (key === "outside") Object.assign(S, scenes.four, { batchSelected: [0, 1, 2] });
      const compare = key === "single" || key === "preset";
      S.selectedSignal = compare ? 0 : 3;
      remember("批量");
      S.sigLayout = "audit";
      if (compare) {
        remember("单笔核对");
        Object.assign(S, { route: "risk", riskScenario: key === "preset" ? "smic_only" : "selected" });
      } else Object.assign(S, { vetoOpen: true, vetoReason: "流动性偏紧" });
    }
    if (key === "back" || key === "click") {
      Object.assign(S, scenes.decision, { replayStep: 18, blindDecision: key === "click" ? "减仓一半" : "" });
    }
    if (["chart-today", "chart-watchlist", "chart-sell", "halt"].includes(key)) {
      const route = key === "chart-sell" || key === "halt" ? "signals" : key.slice(6);
      Object.assign(S, {
        route,
        selectedSignal: 3,
        selectedWatch: 5,
        splitOpen: route === "today",
        watchCommonDay: route === "watchlist",
      });
      remember();
      Object.assign(S, scenes.weir, { chartFocus: true });
      if (key === "halt") S.chartSymbol = "688041.SH";
      S.peers = (
        route === "today" ? DECISION.holdings(S) : route === "signals" ? D.signals : D.watchlist
      ).map((r) => D.getInstrument(r.id));
    }
    if (["rewind", "seen", "again"].includes(key)) {
      Object.assign(S, scenes.blind, { replayStep: 16, replaySeen: key === "again" ? 28 : 24 });
      if (key === "again") S.replayStep = 14;
      else Object.assign(S, { blindDecision: "减仓一半", blindNote: "量能回落，先核对原来的风险预算。" });
    }
    if (["locked", "seen"].includes(key)) lockReplay();
    if (["twins", "find", "unchecked", "excluded", "answer"].includes(key)) {
      for (const stress of [false, true]) openStudy({ preset: "etf", month: 6, regime: "all", stress }, true);
      if (key === "unchecked") openStudy({ preset: "etf", month: 6, regime: "all", stress: false }, true);
      S.route = key === "twins" || key === "find" ? "strategies" : "today";
      if (S.route === "strategies") {
        S.cmdOpen = key === "find";
        S.studioIdx = 0;
        S.studioDraftMaxW = S.strategies[0].maxW;
      } else S.lastStudy = S.strategies[S.studioIdx].hash;
      if (key === "answer") {
        remember();
        S.route = "studio";
        S.strategies[S.studioIdx].checkedWeight = S.studioDraftMaxW;
      }
    }
    if (["transfer", "legs", "penny"].includes(key)) {
      S.route = "accounts";
      selectDraft("cash", "out");
      S.manualDraft.amount = "20000";
      if (key === "legs") {
        S.ledgerDrafts.in = { side: "cash", direction: "in", note: "转入 10,000 元", amount: "10000" };
        S.manualDraft.note = "转出 20,000 元";
      }
      if (key === "penny") S.manualDraft.amount = "253038.01";
    }
    if (key === "tickets") {
      S.route = "accounts";
      Object.assign(S.manualDraft, { shares: "100", note: "中芯国际 买入 100 股" });
      S.ledgerDrafts.sell = {
        side: "sell",
        symbol: "中际旭创 300308.SZ",
        date: "2026-12-15",
        time: "10:15:00",
        price: "150.40",
        shares: "300",
        stop: "132.30",
        note: "中际旭创 卖出 300 股",
      };
      S.restored = true;
    }
    if (["months", "bookmarks", "trial", "samples"].includes(key)) {
      if (key === "samples")
        openStudy({ preset: "etf", month: 9, regime: "all", period: true, stress: false }, true);
      for (const month of [6, 7, 12, 9])
        openStudy(
          { preset: "etf", month, regime: key === "trial" ? "crash" : "all", period: true, stress: true },
          true,
        );
      S.route = ["months", "samples"].includes(key) ? "strategies" : "studio";
      if (key === "trial") {
        S.studioDraftMaxW = 5;
        if (S.strategies[S.studioIdx].preview) S.strategies[S.studioIdx].checkedWeight = 5;
      }
    }
    if (key === "archive") {
      for (const month of D.factorMonths.keys())
        openStudy({ preset: "etf", month, regime: "all", period: true, stress: true }, true);
      S.route = "strategies";
      S.cmdOpen = true;
    }
    if (key === "studies") {
      for (const month of [8, 6]) openStudy({ preset: "etf", month, regime: "all", stress: true }, true);
      S.route = "strategies";
    }
    if (key === "draft") {
      Object.assign(S, scenes.stress);
      remember();
      openStudy({ preset: "etf", month: 8, regime: "all", stress: true }, true);
      S.route = "studio";
    }
    if (["both", "gold", "receipt"].includes(key)) {
      Object.assign(S, scenes.reduced);
      if (key === "receipt") S.batchDraftNotice = "已生成 4 笔待核对草稿";
      if (key === "gold") S.selectedSignal = 2;
    }
    if (["adjusted", "both", "gold"].includes(key)) {
      remember("批量");
      S.sigLayout = "audit";
    }
    if (key === "evidence" || key === "second" || key === "quote") {
      S.route = "review";
      remember();
      S.route = "chart";
      S.chartTf = "日线";
      S.peers = D.waterfallSteps[5].trades.map((t) => D.getInstrument(t.id));
      S.chartSymbol = S.peers[key === "evidence" ? 0 : 1].id;
      S.barOffset = DECISION.chartModel(S).event.offset;
      if (key === "quote") {
        remember("成交日");
        S.chartTf = "15m";
        S.barOffset = null;
        S.peers = D.instruments;
      }
    }
    if (theme === "carbon") S.theme = "carbon";
  }
  loadScene();

  let toastTimer = null;
  function showToast(msg) {
    const old = document.getElementById("toast-box");
    if (old) old.remove();
    const el = document.createElement("div");
    el.id = "toast-box";
    el.setAttribute("role", "status");
    el.className = "toast";
    el.textContent = msg;
    document.body.appendChild(el);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.remove(), 2600);
  }

  function historyDialog(trigger) {
    const { subject, context } = trigger.dataset;
    const dialog = document.createElement("dialog");
    dialog.className = "history-dialog";
    dialog.setAttribute("aria-labelledby", "note-heading");
    dialog.innerHTML = `<form method="dialog">
      <div class="duo"><h2 id="note-heading">历史研究手记</h2><span class="c-steel">${DECISION.snapshot} 收盘快照</span></div>
      ${
        subject
          ? `<b>${D.escape(subject)}</b><span class="num c-2">${D.escape(context)}</span>
        <label for="judgment">我的判断</label>
        <textarea class="field" maxlength="400" rows="4" id="judgment" placeholder="当时看到了什么？还有什么需要验证？" autofocus></textarea>
        <small>这是回看时写下的私人记录。仅保留在当前页面，刷新即清空。账本和计划不变。</small>
        <div class="duo"><button class="btn-link" value="cancel">取消</button><button disabled class="btn btn-primary" value="record">记录判断</button></div>`
          : `<section>${[...S.historyNotes]
              .reverse()
              .map(
                (n) =>
                  `<article class="note-excerpt"><b>${D.escape(n.subject)}</b><small>${D.escape(n.context)}</small><p>${D.escape(n.text)}</p></article>`,
              )
              .join("")}</section>
        <div class="duo"><small>仅保留在当前页面，刷新即清空。</small><button class="btn btn-subtle" value="close">关闭</button></div>`
      }
      </form>`;
    const input = dialog.querySelector("textarea");
    if (input)
      input.oninput = () => (dialog.querySelector('[value="record"]').disabled = !input.value.trim());
    dialog.onclose = () => {
      dialog.remove();
      if (dialog.returnValue !== "record" || !input?.value.trim() || S.sessionMode !== "hist") return;
      S.historyNotes.push({ subject, context, date: DECISION.snapshot, text: input.value.trim() });
      render();
      document.querySelector('[data-action="historyNote"]')?.focus({ preventScroll: true });
      showToast(`已记录 ${subject} · 关联 ${DECISION.snapshot} 快照 · 仅本页`);
    };
    document.body.append(dialog);
    dialog.showModal();
  }

  function applyVisualOnly() {
    if (S.route === "settings" || S.route === "tokens") {
      render();
      return;
    }
    document.documentElement.dataset.theme = S.theme;
    document.documentElement.dataset.density = S.density;
    document.documentElement.dataset.colormode = S.colorMode;
    document
      .querySelectorAll("[data-set-theme]")
      .forEach((b) => b.classList.toggle("active", b.dataset.setTheme === S.theme));
    document
      .querySelectorAll("[data-set-density]")
      .forEach((b) => b.classList.toggle("active", b.dataset.setDensity === S.density));
    document
      .querySelectorAll("[data-set-cm]")
      .forEach((b) => b.classList.toggle("active", b.dataset.setCm === S.colorMode));
    document
      .querySelectorAll(".theme-pair button,[data-set-cm]")
      .forEach((button) => button.setAttribute("aria-pressed", button.classList.contains("active")));
    const lbl = document.getElementById("status-theme-label");
    if (lbl) lbl.textContent = S.theme === "mist" ? "Ditto V15 · 银雾 · 模拟" : "Ditto V15 · 纯炭 · 模拟";
    drawCanvases();
  }

  function drawCanvases() {
    requestAnimationFrame(() => {
      DECISION.alignRulers();
      if (S.route === "today" && S.splitOpen) {
        const sorted = DECISION.holdings(S);
        const h = sorted[Math.min(S.selectedHolding, sorted.length - 1)] || sorted[0];
        C.drawInstrumentChart(document.getElementById("today-split-chart"), {
          inst: D.getInstrument(h.id),
          tf: "15m",
          actualTf: "15m",
          sessionMode: S.sessionMode,
          layers: { vwap: true, vpoc: false, decision: true, riskBand: false },
          compact: true,
          offset: S.barOffset,
        });
      }
      if (S.route === "tokens")
        C.drawInstrumentChart(document.getElementById("spec-chart"), {
          inst: D.getInstrument("603501.SH"),
          tf: "15m",
          sessionMode: "live",
          layers: { vwap: true, decision: true, riskBand: true, vpoc: false },
        });
      if (S.route === "markets")
        C.drawMarketsNorm(document.getElementById("mkt-norm"), S.sessionMode === "hist");
      if (S.route === "chart") {
        C.drawInstrumentChart(document.getElementById("inst-main-chart"), {
          inst: DECISION.chartModel(S),
          tf: S.chartTf,
          actualTf: DECISION.actualTf(S),
          sessionMode: S.sessionMode,
          layers: S.chartLayers,
          offset: S.barOffset,
          focus: S.chartFocus,
        });
      }
      if (S.route === "factors") {
        const fo = {
          period: S.facPeriod,
          crashPair: S.crashPair && !S.facPeriod,
          regime: S.facRegime,
          highlightMonth: S.facHighlightMonth,
          dropBest2: S.facDropBest2,
        };
        C.drawFactorQuintiles(document.getElementById("fac-q5"), fo);
        C.drawMonthlyIC(document.getElementById("fac-ic"), fo);
      }
      if (S.route === "backtests") {
        const frame = DECISION.navWindow(S);
        C.drawBacktestCompare(document.getElementById("strat-cmp"), frame);
        C.drawBacktestCompare(document.getElementById("strat-window"), frame, true);
      }
      if (S.route === "accounts" && S.sessionMode !== "hist")
        C.drawAccountsTwr(document.getElementById("acc-twr"), S.accTab);
      if (S.route === "review") {
        if (S.revSubTab === "blind")
          C.drawBlindReplay(document.getElementById("rev-replay"), S, C.replayBars());
        else if (S.revSubTab === "alpha" && !S.revNoComparator)
          C.drawWaterfall(document.getElementById("rev-wf"), S.wfSelected);
      }
    });
  }

  function renderWorkspace() {
    const T = window.VIEWS_TODAY_MARKETS,
      R = window.VIEWS_RESEARCH,
      P = window.VIEWS_PORTFOLIO,
      Y = window.VIEWS_SYSTEM;
    switch (S.route) {
      case "today":
        return T.renderToday(S);
      case "markets":
        return T.renderMarkets(S);
      case "screener":
        return T.renderScreener(S);
      case "watchlist":
        return T.renderWatchlist(S);
      case "chart":
        return T.renderChart(S);
      case "calendar":
        return T.renderCalendar(S);
      case "factors":
        return R.renderFactors(S);
      case "strategies":
        return R.renderStrategies(S);
      case "studio":
        return R.renderStudio(S);
      case "backtests":
        return R.renderBacktests(S);
      case "signals":
        return P.renderSignals(S);
      case "accounts":
        return P.renderAccounts(S);
      case "risk":
        return P.renderRisk(S);
      case "review":
        return P.renderReview(S);
      case "system":
        return Y.renderSystem(S);
      case "settings":
        return Y.renderSettings(S);
      case "tokens":
        return Y.renderTokens(S);
      default:
        return T.renderToday(S);
    }
  }

  function warnings() {
    const list = [];
    if (DECISION.urgent(S))
      list.push([
        3,
        DECISION.progress(S, 3)
          ? "韦尔股份 · " + DECISION.progress(S, 3)
          : "韦尔股份跌出缓冲带，12 月 28 日解禁",
      ]);
    if (!S.quiet && S.sessionMode === "live" && !DECISION.done(S, 0)) {
      const risk = DECISION.scenario(S, [0], { audit: 0 }).orders[0].risk;
      list.push([
        0,
        risk.overBudget
          ? "中芯国际单笔风险超出预算 ¥" + risk.overYuan.toLocaleString()
          : "中芯国际电子行业仍超限",
      ]);
    }
    return list;
  }
  function renderOverlays() {
    let html = "";
    if (S.clockOpen) {
      html += `
        <div class="pop-panel" style="top:46px;right:188px;width:292px;padding:12px 14px;display:flex;flex-direction:column;gap:8px;font-size:12.5px">
          <div style="font-weight:600">切换全局观察时点</div>
          <button class="btn ${S.sessionMode === "live" ? "btn-primary" : "btn-ghost"} btn-sm" style="justify-content:flex-start" data-set-session="live">盘中实时 · 2026-12-15 10:35</button>
          <button class="btn ${S.sessionMode === "eod" ? "btn-primary" : "btn-ghost"} btn-sm" style="justify-content:flex-start" data-set-session="eod">今日收盘 · 2026-12-15 盘后</button>
          <button class="btn ${S.sessionMode === "hist" ? "btn-primary" : "btn-ghost"} btn-sm" style="justify-content:flex-start" data-set-session="hist">05-20 收盘快照 · 账本与计划只读</button>
          ${S.historyNotes.length ? `<button class="btn-link" data-action="historyNote">查看 2026-05-20 的手记 · ${S.historyNotes.length} 条</button>` : ""}
        </div>
      `;
    }
    if (S.bellOpen) {
      html += `
        <div class="pop-panel" style="top:46px;right:234px;width:332px;padding:12px 14px;display:flex;flex-direction:column;gap:8px;font-size:12.5px">
          <div class="sec-head"><span style="font-weight:600">风控警示（${warnings().length}）</span><button class="c-3" data-action="closeOverlays">关闭</button></div>
          ${
            warnings()
              .map(
                ([i, title]) =>
                  `<button class="btn btn-ghost" data-open-signal="${i}" data-from-label="上一页">${title}</button>`,
              )
              .join("") || "暂无待处理警示"
          }
        </div>
      `;
    }
    if (S.reviewMenuOpen) {
      html += `
        <div class="pop-panel" style="bottom:36px;left:58px;width:274px;max-height:calc(100vh - 52px);overflow:auto;padding:12px 14px;display:flex;flex-direction:column;gap:7px;font-size:12.5px">
          <div class="sec-head"><span style="font-weight:600">评审与边界演示</span><button class="c-3" data-action="closeOverlays">关闭</button></div>
          <div class="demo-scenes">
            ${[
              ["confirmed", "确认成交"],
              ["partial", "分笔退出"],
              ["veto-chart", "否决后看图"],
              ["tickets", "买卖草稿"],
              ["snapshot", "历史手记"],
              ["leg", "分笔退出"],
              ["fixed", "已确认 300"],
              ["impact", "两种情景"],
              ["candidate", "候选看图"],
              ["all-months", "全部急跌月"],
              ["failures", "仅失效月"],
              ["crash", "反证月份"],
              ["missing", "固定取景"],
              ["archive", "按月搜索"],
              ["compare", "逐笔比较"],
              ["outside", "未勾选否决"],
              ["backtests", "回测分歧日"],
              ["halt", "停牌看图"],
              ["months", "四个观察月"],
              ["trial", "临时上限"],
              ["legs", "出入金草稿"],
              ["exit", "退出筛选"],
              ["tca", "单笔成本"],
              ["tags", "同类记录"],
              ["precision", "连续切换"],
              ["gray-precision", "去色核对"],
              ["keep", "否决前预览"],
              ["keepcut", "缩量后否决"],
              ["shortfall", "现金缺口"],
              ["single", "情景来源"],
              ["rewind", "退至 10:50"],
              ["seen", "首次揭示"],
              ["again", "再次练习"],
              ["twins", "同题双稿"],
              ["answer", "持有期对照"],
              ["frames", "跨帧规范"],
              ["edges", "边界对照"],
              ["second", "北方华创"],
              ["four", "四笔核对"],
              ["reduced", "缩量返回"],
              ["decision", "11:05 盲测"],
              ["locked", "锁定后"],
              ["inversion", "分组倒挂"],
              ["studies", "同源草稿"],
              ["degraded", "日线降级"],
              ["byd", "画外价签"],
              ["batch", "两笔试算"],
              ["adjusted", "缩量对照"],
              ["weir", "止损价签"],
              ["evidence", "成交日"],
              ["stress", "压力检验"],
              ["draft", "研究来源"],
            ]
              .map(
                ([key, title]) =>
                  `<a class="btn btn-subtle" href="#${key}/${S.theme}" target="_blank" rel="noopener">${title} ↗</a>`,
              )
              .join("")}
          </div>
          <button class="btn btn-subtle btn-sm" style="justify-content:flex-start" data-nav="tokens">查看设计系统与三态规范</button>
          <button class="btn btn-subtle btn-sm" style="justify-content:flex-start" data-action="toggleQuiet">${S.quiet ? "查看优先退出状态" : "查看常规今日状态"}</button>
          <button class="btn ${S.riskEmptyDemo ? "btn-primary" : "btn-ghost"} btn-sm" style="justify-content:flex-start" data-action="toggleRiskEmpty">${S.riskEmptyDemo ? "✓ " : ""}演示空账户风险边界</button>
          <button class="btn ${S.revNoComparator ? "btn-primary" : "btn-ghost"} btn-sm" style="justify-content:flex-start" data-action="toggleNoComp">${S.revNoComparator ? "✓ " : ""}演示复盘缺独立对照</button>
          <button class="btn ${S.chartDegraded ? "btn-primary" : "btn-ghost"} btn-sm" style="justify-content:flex-start" data-action="toggleChartDegraded">${S.chartDegraded ? "✓ " : ""}${S.chartDegraded ? "恢复原周期" : "演示行情降级"}</button>
        </div>
      `;
    }
    if (S.cmdOpen) {
      html += `
        <div class="modal-bg" data-action="closeOverlays">
          <div class="modal-card" role="dialog" aria-modal="true" aria-label="搜索与跳转">
            <div style="padding:11px 14px;border-bottom:1px solid var(--bd-hairline);display:flex;align-items:center;gap:8px">
              <input class="field" role="combobox" aria-controls="command-options" aria-expanded="true" aria-label="搜索标的、策略或操作" placeholder="标的、研究问题、观察月或操作" autofocus>
              <span class="kbd">↑ ↓ 选择</span>
              <span class="kbd">Esc</span>
            </div>
            <div id="command-options" role="listbox" aria-label="搜索结果" style="padding:8px;display:flex;flex-direction:column;gap:3px;font-size:13px">
              <button class="btn btn-ghost duo" data-open-inst="688981.SH" data-open-tf="15m">中芯国际 15 分钟图<span class="c-3">标的看图</span></button>
              <button class="btn btn-ghost duo" data-open-signal="3">核对韦尔股份退出信号<span class="c-3">次日信号</span></button>
              <button class="btn btn-ghost duo" data-nav="factors">查看分组净值与压力检验<span class="c-3">因子实验室</span></button>
              <button class="btn btn-ghost duo" data-nav="review" data-rev-tab="blind">独立盲测<span class="c-3">深度复盘</span></button>
              ${D.instruments.map((x) => `<button class="btn btn-ghost duo" data-search hidden data-open-inst="${x.id}">${x.name}<span class="c-3">${x.id}</span></button>`).join("")}
              ${S.strategies
                .map((x, i) =>
                  x.source
                    ? `<button class="btn btn-ghost study-hit" data-search hidden data-open-studio="${i}">
                    <span>${x.question}</span><strong>${x.testHoldingPeriod ? DECISION.sampleName(x.source.stress) : DECISION.scopeName(x.source)}</strong>
                    <small>${x.name}${!x.testHoldingPeriod ? " · " + DECISION.sampleName(x.source.stress) : ""}${x.source.months.length > 1 ? " · " + x.source.months.length + " 个观察月" : ""}</small><small>${DECISION.studyContext(x.source)}</small>
                  </button>`
                    : `<button class="btn btn-ghost duo" data-search hidden data-open-studio="${i}">${x.name}<span class="c-3">策略</span></button>`,
                )
                .join("")}
              ${Object.values(SUBTABS)
                .flat()
                .map(
                  (t) =>
                    `<button class="btn btn-ghost duo" data-search hidden data-nav="${t.r}">${t.t}<span class="c-3">工作区</span></button>`,
                )
                .join("")}
              <p id="no-match" hidden>未找到结果。可搜标的、研究问题或已保存的观察月，如 26-04。</p>
            </div>
          </div>
        </div>
      `;
    }
    return html;
  }

  function statusText() {
    if (S.sessionMode === "hist")
      return "2026-05-20 收盘快照　·　账本与计划只读　·　私人研究手记仅在本页保留";
    if (S.route === "review" && S.revSubTab === "blind")
      return (
        "盲测 · 12-11　" +
        (S.blindLock ? "判断已锁定 " : "观察至 ") +
        DECISION.replayTime(S.replayStep) +
        "　·　" +
        shortcuts()
      );
    const event = S.route === "chart" && DECISION.chartModel(S).event;
    if (event) return `成交日 ${event.date}　·　${shortcuts()}`;

    return (S.sessionMode === "live" ? "盘中 10:35" : "12-15 盘后") + "　·　" + shortcuts();
  }

  // Layer search over the current surface. Escape needs no reconstruction of its reading state.
  let searchOrigin = null,
    activeResult = -1;
  const searchResults = () => [...document.querySelectorAll(".modal-card button:not([hidden])")];
  function markResult(n) {
    const items = searchResults();
    activeResult = n;
    const choice = items[Math.max(0, n)];
    for (const item of document.querySelectorAll(".modal-card button")) {
      item.classList.toggle("default-result", item === choice);
      item.setAttribute("aria-selected", String(item === choice));
    }
    const input = document.querySelector(".modal-card input");
    if (choice) {
      input.setAttribute("aria-activedescendant", choice.id);
      choice.scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  }
  function initSearch() {
    const input = document.querySelector(".modal-card input");
    document.querySelectorAll(".modal-card button").forEach((item, i) => {
      item.id = "command-" + i;
      item.setAttribute("role", "option");
      item.tabIndex = -1;
    });
    input.focus({ preventScroll: true });
    markResult(-1);
  }
  function openSearch() {
    searchOrigin = document.activeElement;
    S.cmdOpen = true;
    S.clockOpen = S.bellOpen = S.reviewMenuOpen = false;
    document.querySelectorAll(".pop-panel").forEach((el) => el.remove());
    document.querySelector("#root").insertAdjacentHTML("beforeend", renderOverlays());
    initSearch();
  }
  function cancelSearch() {
    S.cmdOpen = false;
    document.querySelector(".modal-bg")?.remove();
    if (searchOrigin?.isConnected) searchOrigin.focus({ preventScroll: true });
    searchOrigin = null;
  }
  function render() {
    if (S.route === "today")
      S.selectedHolding = Math.min(Math.max(S.selectedHolding, 0), DECISION.holdings(S).length - 1);
    if (rendered)
      positions.set(
        rendered,
        surfaces().map((el) => el.scrollTop),
      );
    rendered = contextKey();
    document.documentElement.dataset.theme = S.theme;
    document.documentElement.dataset.density = S.density;
    document.documentElement.dataset.colormode = S.colorMode;

    const dom = domainOf(S.route);
    const tabs = SUBTABS[dom] || [];
    const clockLabel =
      S.sessionMode === "hist"
        ? "2026-05-20 历史快照 · 账本只读"
        : S.sessionMode === "live"
          ? "盘中 10:35"
          : "12-15 盘后";
    const replay = S.route === "chart" && DECISION.chartModel(S).event;
    const blind = S.sessionMode !== "hist" && S.route === "review" && S.revSubTab === "blind";
    const footStatus = statusText();
    const separate =
      S.sessionMode === "hist" &&
      ["calendar", "watchlist", "review", "risk", "studio", "strategies", "factors"].includes(S.route);

    document.getElementById("root").innerHTML = `
      <div class="app">
        ${!separate && S.route === "review" && S.revSubTab === "alpha" && !S.revNoComparator ? ' <button class="skip-ic skip-review btn-link" data-action="jumpReview">跳至归因瀑布图</button>' : ""}
        <nav class="nav-rail" aria-label="主工作域">
          <button class="brand-mark" data-nav="today" title="Ditto">D</button>
          ${DOMAINS.map(
            (d) => `
            <button class="rail-btn ${dom === d.key ? "active" : ""}" data-nav="${d.routes[0]}" aria-label="${d.label}">
              <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${d.icon}</svg>
              <span>${d.label}</span>
            </button>
          `,
          ).join("")}
          <div class="rail-spacer"></div>
          <button class="rail-mini ${S.reviewMenuOpen || S.route === "tokens" ? "active" : ""}" data-action="toggleReviewMenu" title="设计规范与演示菜单">评</button>
          <button class="rail-mini" data-action="openCmd" title="命令面板 (⌘K)">⌘K</button>
        </nav>

        <header class="topbar">
          <div class="subtabs">
            ${tabs.map((t) => `<button class="subtab ${S.route === t.r ? "active" : ""}" data-nav="${t.r}">${t.t}${t.cnt && S.sessionMode !== "hist" ? `<span class="cnt num">${t.cnt()}</span>` : ""}</button>`).join("")}
            ${S.route === "tokens" ? `<span class="subtab active">设计系统规范</span>` : ""}
          </div>
          <div class="top-right">
            <button class="search-box" data-action="openCmd"><span>搜索标的、策略或操作</span><span class="kbd">⌘K</span></button>
            ${replay || blind ? "" : `<button class="ctrl-btn" data-action="toggleBell"><span class="dot ${warnings().length ? "dot-warn" : "dot-ok"}"></span><span class="hide-narrow">${warnings().length ? warnings().length + " 条警示" : "暂无警示"}</span></button>`}
            ${blind ? `<span class="c-steel">独立盲测 · 2026-12-11</span>` : replay ? `<span class="c-steel">成交日回看 · 2026-${replay.date}</span>` : `<button class="ctrl-btn ${S.sessionMode === "hist" ? "hist" : ""}" data-action="toggleClock"><span class="dot ${S.sessionMode === "hist" ? "dot-warn" : "dot-ok"}"></span>${clockLabel}</button>`}
            <div class="theme-pair" role="group" aria-label="主题切换">
              <button class="${S.theme === "mist" ? "active" : ""}" data-set-theme="mist">银雾</button>
              <button class="${S.theme === "carbon" ? "active" : ""}" data-set-theme="carbon">纯炭</button>
            </div>
          </div>
        </header>

        <main class="workspace" id="ws">${
          separate
            ? `<div class="duo independent-sample">
          <span>独立示例 · 本页使用标注的原始时段，不随 05-20 快照回退。账本与计划仍只读。</span>
          <button class="btn-link" data-nav="backtests">查看快照内的回测 →</button></div>`
            : ""
        }${renderWorkspace()}</main>

        <footer class="statusbar">
          <div class="statusbar-left"><span class="dot ${S.sessionMode === "hist" ? "dot-warn" : "dot-ok"}"></span><span id="status-context">${footStatus}</span></div>
          <div id="status-theme-label" style="white-space:nowrap">${S.theme === "mist" ? "Ditto V15 · 银雾 · 模拟" : "Ditto V15 · 纯炭 · 模拟"}</div>
        </footer>
      </div>
      ${renderOverlays()}
    `;
    const blindNoteEl = document.getElementById("judgment-note");
    if (blindNoteEl) blindNoteEl.value = S.blindNote;
    const lockedNoteEl = document.querySelector("[data-locked-note]");
    if (lockedNoteEl) lockedNoteEl.textContent = S.blindLock?.note || "未填写判断理由";
    if (positions.has(rendered))
      surfaces().forEach((el, i) => (el.scrollTop = positions.get(rendered)[i] || 0));
    if (S.cmdOpen) initSearch();
    else searchOrigin = null;
    if (S.route === "signals" && S.sigLayout === "batch") {
      if (S.cmdOpen || S.bellOpen || S.clockOpen || S.reviewMenuOpen) syncFocus();
      else batchFocus(S.selectedSignal);
    }
    document
      .querySelectorAll(".seg button,.theme-pair button,[data-chart-layer]")
      .forEach((button) => button.setAttribute("aria-pressed", button.classList.contains("active")));
    drawCanvases();
  }

  function focusIC() {
    document.getElementById("fac-ic")?.focus({ preventScroll: true });
  }
  function ensureSelectedVisible() {
    requestAnimationFrame(() => {
      const el = document.querySelector(
        "#today-holdings-scroll tr.sel, #chart-peer-scroll .sel-peer, table.dt tr.sel",
      );
      if (el) el.scrollIntoView({ block: "nearest" });
    });
  }

  document.addEventListener("input", (e) => {
    if (e.target.matches(".modal-card input")) {
      const term = e.target.value.trim().toLowerCase();
      const items = Array.from(document.querySelectorAll(".modal-card button"));
      const stamp = term.match(/^(?:20)?(\d{2})[-/.年](\d{1,2})月?$/);
      for (const el of items) {
        if (el.classList.contains("study-hit")) {
          const src = S.strategies[+el.dataset.openStudio].source;
          const i = stamp
            ? src.months.find((n) => D.factorMonths[n].m === stamp[1] + "-" + stamp[2].padStart(2, "0"))
            : null;
          delete el.dataset.matchMonth;
          const caption = el.querySelector("small:last-child");
          caption.textContent = DECISION.studyContext(src);
          if (i != null) {
            el.dataset.matchMonth = i;
            caption.textContent = DECISION.observationName(i, src.stress)
              .replace("观察月 ", "命中 ")
              .replace(/ · (扩张|急跌|震荡|复苏)/, "");
          }
        }
        el.hidden = term
          ? !(el.hasAttribute("data-match-month") || el.textContent.toLowerCase().includes(term))
          : el.hasAttribute("data-search");
      }
      document.getElementById("no-match").hidden = items.some((el) => !el.hidden);
      markResult(-1);
      return;
    }
    if (e.target.matches("[data-price-input]")) {
      const i = S.selectedSignal;
      S.prices[i] = e.target.value;
      const valid = DECISION.validPrice(e.target.value, i);
      e.target.setAttribute("aria-invalid", String(!valid));
      document.querySelector("[data-price-note]").textContent = valid
        ? "按成交单更正"
        : "价格无效，暂按参考价";
      // Keep the active editor in place while the estimate changes table shape.
      const panel = document.createElement("div");
      panel.innerHTML = VIEWS_PORTFOLIO.renderSignals(S);
      document.querySelector("[data-estimate]").replaceWith(panel.querySelector("[data-estimate]"));
      document.querySelector("[data-action=toggleExecutedFact]").disabled = !valid;
      document.querySelectorAll("[data-action=openRiskFromSignal]").forEach((b) => (b.disabled = !valid));
      const amount = document.querySelector("[data-leg-amount]");
      if (amount)
        amount.textContent = valid
          ? "¥" + Math.round(+e.target.value * DECISION.plan(S, i).qty).toLocaleString()
          : "—";
      return;
    }
    if (e.target.dataset.time != null) {
      S.times[e.target.dataset.time] = e.target.value;
      const issue = DECISION.timeIssue(S, e.target.value);
      const valid = !issue;
      document.getElementById("time-error").textContent = issue ? issue + " · 更正" : "";
      document.querySelector("[data-action=commitSignal]").disabled = !valid;
      document.getElementById("time-error").hidden = valid;
      e.target.setAttribute("aria-invalid", String(!valid));
    }
    if (e.target.matches("[data-exit-qty]")) {
      S.exitQty = +e.target.value;
      render();
      document.querySelector("[data-exit-qty]")?.focus({ preventScroll: true });
      return;
    }
    const f = e.target.closest("[data-draft-field]");
    if (f) {
      S.manualDraft[f.dataset.draftField] = f.value;
      S.restored = false;
      const hint = document.querySelector(".draft-feedback");
      if (hint) hint.textContent = "本页保留买卖两份草稿 · 切换方向可继续填写";
      const v = window.VIEWS_PORTFOLIO;
      const issue = document.getElementById("ledger-issue");
      if (issue) issue.textContent = DECISION.timeIssue(S, S.manualDraft.time, S.manualDraft.date);
      document.getElementById("cash-sum").innerHTML = v.cashEquation(S.manualDraft, S);
      const button = document.querySelector('[data-action="commitManualLedger"]');
      button.disabled = !v.canRegister(S.manualDraft, S);
      button.textContent = v.ledgerAction(S.manualDraft);
      const copy = document.querySelector('[data-action="carryAmount"]');
      if (copy) copy.hidden = Boolean(S.manualDraft.amount);
      return;
    }
    if (e.target.matches("[data-blind-note]")) S.blindNote = e.target.value;
  });

  function focusTagRecord() {
    const row = document.querySelector('.tag-list [aria-current="true"]');
    row?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: "nearest" });
    return !!row;
  }

  document.addEventListener("click", (e) => {
    // The first click may replace a panel. Don't let the trailing click execute its successor.
    if (e.detail > 1 && e.target.closest("[data-action=generateBatchDrafts],[data-action=resetBlind]"))
      return;
    const reviewItem = e.target.closest("[data-review-slot],[data-review-tag],[data-review-fill]");
    if (reviewItem) {
      const { reviewSlot, reviewTag, reviewFill } = reviewItem.dataset;
      if (reviewSlot != null) {
        S.reviewSlot = +reviewSlot;
        S.reviewFill = D.fills.findIndex((r) => r.slot === S.reviewSlot);
        S.revSubTab = "tca";
      } else if (reviewTag != null) {
        S.reviewTag = +reviewTag;
        if (S.revSubTab === "tca") S.tagRead[S.reviewTag] = S.reviewFill;
        S.returnTag = null;
        S.revSubTab = "tags";
      }
      if (reviewFill != null) {
        if (S.revSubTab === "tags") {
          S.tagRead[S.reviewTag] = +reviewFill;
          S.returnTag = S.reviewTag;
        }
        S.reviewFill = +reviewFill;
        S.reviewSlot = D.fills[S.reviewFill].slot;
        S.revSubTab = "tca";
      }
      render();
      if (reviewTag != null && focusTagRecord()) return;
      const selector =
        reviewFill != null
          ? `[data-review-fill="${S.reviewFill}"]`
          : reviewTag != null
            ? `button[data-review-tag="${S.reviewTag}"]`
            : `button[data-review-slot="${S.reviewSlot}"]`;
      document.querySelector(selector)?.focus({ preventScroll: true });
      return;
    }
    if (e.target.matches("#strat-cmp,#strat-window") && e.target.pickDate) {
      const id = e.target.id;
      DECISION.readNav(
        S,
        e.target.pickDate(e.clientX - e.target.getBoundingClientRect().left),
        id === "strat-cmp",
      );
      render();
      document.getElementById(id).focus({ preventScroll: true });
      return;
    }
    if (e.target && e.target.id === "rev-wf") {
      const rect = e.target.getBoundingClientRect();
      const idx = C.hitTestWaterfall(e.clientX - rect.left, e.clientY - rect.top);
      if (idx >= 0) {
        S.wfSelected = idx;
        render();
        document.getElementById("rev-wf").focus({ preventScroll: true });
      }
      return;
    }
    if (e.target.id === "fac-q5" && e.target.dataset.range === "inversion") {
      const el = e.target;
      const i = Math.round(((e.clientX - el.getBoundingClientRect().left - 62) * 3) / (el.clientWidth - 150));
      if (i === 1 || i === 2) {
        S.facHighlightMonth = 5 + i;
        render();
      }
      return;
    }
    if (e.target && e.target.id === "fac-ic") {
      const rect = e.target.getBoundingClientRect();
      const idx = C.hitTestIC(e.clientX - rect.left, e.clientY - rect.top);
      if (idx >= 0) {
        S.facHighlightMonth = S.facHighlightMonth === idx ? null : idx;
        render();
        document.getElementById("fac-ic").focus({ preventScroll: true });
      }
      return;
    }

    if (e.target.closest(".modal-card") && !e.target.closest("button")) return;
    if (e.target.closest("[data-time],[data-price-input]")) return;
    const bookmark = e.target.closest("[data-bookmark]");
    if (bookmark) {
      const idx = +bookmark.dataset.study;
      const st = S.strategies[idx];
      if (S.route !== "studio") {
        remember();
        S.studioIdx = idx;
        S.studioDraftMaxW = st.maxW;
        S.route = "studio";
      }
      st.source.month = +bookmark.dataset.bookmark;
      resumeStudy(st);
      render();
      document.querySelector(`[data-bookmark="${st.source.month}"]`)?.focus({ preventScroll: true });
      return;
    }
    const strategy = e.target.closest("[data-strategy-row]");
    if (strategy && !e.target.closest("button")) {
      strategy.querySelector("[data-open-studio]").click();
      return;
    }
    const reason = e.target.closest("[data-reason]");
    if (reason) {
      S.vetoReason = reason.dataset.reason;
      S.moreReasons = false;
      render();
      document.querySelector('[data-reason][aria-pressed="true"]').focus({ preventScroll: true });
      return;
    }
    const option = e.target.closest("[data-compare-order]");
    if (option) {
      const i = +option.dataset.compareOrder;
      if (!DECISION.mayVeto(S, i)) {
        showAudit(i);
        trail.at(-1).compareOrder = i;
        return;
      }
      S.selectedSignal = i;
      remember("批量");
      trail.at(-1).compareOrder = i;
      S.sigLayout = "audit";
      veto();
      return;
    }
    const audit = e.target.closest("[data-audit]");
    if (audit) {
      showAudit(+audit.dataset.audit);
      return;
    }
    if (e.target.matches("#inst-main-chart, #today-split-chart")) {
      const el = e.target;
      if (!el.dataset.step || !el.dataset.bars) return;
      const dx = e.clientX - el.getBoundingClientRect().left;
      const idx = Math.max(
        0,
        Math.min(+el.dataset.bars - 1, Math.floor((dx - 16) / Number(el.dataset.step))),
      );
      const offset = Number(el.dataset.bars) - 1 - idx;
      S.barOffset = S.barOffset === offset ? null : offset;
      drawCanvases();
      return;
    }
    const chk = e.target.closest("[data-batch-idx]");
    if (chk) {
      e.stopPropagation();
      const idx = Number(chk.dataset.batchIdx);
      if (chk.checked) {
        if (!S.batchSelected.includes(idx)) S.batchSelected.push(idx);
      } else S.batchSelected = S.batchSelected.filter((i) => i !== idx);
      S.selectedSignal = idx;
      reviseBatch();
      if (S.returnRoute === "signals" && S.returnLabel === "批量调整") trail.pop();
      if (S.sigLayout !== "batch" && trail.at(-1)?.sigLayout === "batch") {
        back();
        return;
      }
      S.sigLayout = "batch";
      S.vetoOpen = false;
      render();
      return;
    }

    const t = e.target.closest(
      "[data-nav],[data-action],[data-set-theme],[data-set-density],[data-set-cm],[data-set-session],[data-open-inst],[data-open-signal],[data-select-holding],[data-today-sort],[data-focus-holding],[data-filter-sector],[data-scr-tab],[data-select-screener],[data-watch-common],[data-select-watch],[data-chart-tf],[data-chart-layer],[data-cal-day],[data-factor-preset],[data-fac-regime],[data-fac-month],[data-open-studio],[data-studio-maxw],[data-bt-tab],[data-sig-layout],[data-toggle-acc],[data-select-signal],[data-confirm-veto],[data-acc-tab],[data-draft-side],[data-risk-scen],[data-rev-tab],[data-blind-choice],[data-create-draft-for],[data-toast]",
    );
    if (!t) return;

    if (t.dataset.setTheme) {
      S.theme = t.dataset.setTheme;
      applyVisualOnly();
      return;
    }
    if (t.dataset.setDensity) {
      S.density = t.dataset.setDensity;
      render();
      return;
    }
    if (t.dataset.setCm) {
      S.colorMode = t.dataset.setCm;
      applyVisualOnly();
      return;
    }
    if (t.dataset.setSession) {
      document.getElementById("toast-box")?.remove();
      S.vetoOpen = false;
      reviseBatch();
      S.barOffset = null;
      S.sessionMode = t.dataset.setSession;
      S.clockOpen = false;
      render();
      return;
    }

    if (t.dataset.openSignal != null) {
      if (
        S.route === "chart" &&
        S.returnRoute === "signals" &&
        S.selectedSignal === Number(t.dataset.openSignal)
      ) {
        back();
        return;
      }
      remember(t.dataset.fromLabel);
      S.selectedSignal = Number(t.dataset.openSignal);
      S.sigLayout = "audit";
      S.vetoOpen = false;
      S.bellOpen = false;
      S.cmdOpen = false;
      S.route = "signals";
      render();
      return;
    }
    if (t.dataset.openInst) {
      if (t.matches(".trade-link")) t.focus({ preventScroll: true });
      openChart(t.dataset.openInst, t.dataset.openTf, t.hasAttribute("data-keep-tf"));
      return;
    }
    if (t.dataset.createDraftFor) {
      if (S.sessionMode === "hist") return;
      const inst = D.getInstrument(t.dataset.createDraftFor);
      remember();
      selectDraft("buy");
      S.prefill = inst.id;
      S.accTab = "manual";
      S.route = "accounts";
      render();
      document.querySelector("[data-action=applyPrefill]")?.focus();
      return;
    }
    if (t.dataset.nav) {
      if (t.closest(".nav-rail,.subtabs,.modal-card,.pop-panel")) {
        trail.length = 0;
        S.returnRoute = S.returnLabel = "";
        S.chartFocus = false;
        S.chartWork = null;
        S.peers = D.instruments;
        S.barOffset = null;
      } else if (t.dataset.nav !== S.route) remember();
      S.vetoOpen = false;
      S.route = t.dataset.nav;
      if (S.route === "factors" && t.hasAttribute("data-crash-pair")) {
        Object.assign(S, {
          factorPreset: "etf",
          facRegime: "crash",
          facFailures: false,
          facDropBest2: false,
          facPeriod: false,
          facHighlightMonth: 8,
          crashPair: true,
        });
      }
      if (S.route === "studio" && S.strategies[S.studioIdx].source) {
        S.studioDraftMaxW = S.strategies[S.studioIdx].maxW;
        resumeStudy(S.strategies[S.studioIdx]);
      }
      if (t.dataset.accTab) S.accTab = t.dataset.accTab;
      if (t.dataset.revTab) S.revSubTab = t.dataset.revTab;
      S.reviewMenuOpen = S.cmdOpen = S.bellOpen = S.clockOpen = false;
      render();
      if (t.hasAttribute("data-crash-pair")) focusIC();
      return;
    }
    if (t.dataset.focusHolding) {
      const sorted = DECISION.holdings(S);
      const idx = sorted.findIndex((h) => h.id === t.dataset.focusHolding);
      if (idx >= 0) {
        S.selectedHolding = idx;
        S.splitOpen = true;
        render();
        ensureSelectedVisible();
      }
      return;
    }
    if (t.dataset.selectHolding != null) {
      S.selectedHolding = Number(t.dataset.selectHolding);
      render();
      return;
    }
    if (t.dataset.todaySort) {
      const id = document.querySelector("[data-holding-id].sel")?.dataset.holdingId;
      S.todaySort = t.dataset.todaySort;
      S.selectedHolding = DECISION.holdings(S).findIndex((h) => h.id === id);
      render();
      return;
    }
    if (t.dataset.filterSector != null) {
      if (S.route !== "screener") remember();
      S.screenerTab = "all";
      S.screenerSector = t.dataset.filterSector;
      S.selectedScreener = 0;
      S.route = "screener";
      render();
      return;
    }
    if (t.dataset.scrTab) {
      S.screenerTab = t.dataset.scrTab;
      S.selectedScreener = 0;
      render();
      return;
    }
    if (t.dataset.selectScreener != null) {
      S.selectedScreener = Number(t.dataset.selectScreener);
      render();
      return;
    }
    if (t.dataset.watchCommon != null) {
      S.watchCommonDay = t.dataset.watchCommon === "1";
      render();
      return;
    }
    if (t.dataset.selectWatch != null) {
      S.selectedWatch = Number(t.dataset.selectWatch);
      render();
      return;
    }
    if (t.dataset.chartTf) {
      if (S.chartDegraded) return;
      S.chartTf = t.dataset.chartTf;
      S.barOffset = DECISION.chartModel(S).event?.offset ?? null;
      render();
      return;
    }
    if (t.dataset.chartLayer) {
      S.chartLayers[t.dataset.chartLayer] = !S.chartLayers[t.dataset.chartLayer];
      render();
      return;
    }
    if (t.dataset.calDay != null) {
      S.calDay = Number(t.dataset.calDay);
      render();
      return;
    }
    if (t.dataset.factorPreset) {
      S.factorPreset = t.dataset.factorPreset;
      render();
      document.querySelector("[data-factor-preset].active")?.focus({ preventScroll: true });
      return;
    }
    if (t.dataset.facRegime) {
      const pos = [...document.querySelectorAll(".regime-control")].indexOf(t);
      S.facRegime = t.dataset.facRegime;
      render();
      document.querySelectorAll(".regime-control")[pos]?.focus({ preventScroll: true });
      return;
    }
    if (t.dataset.facMonth != null) {
      S.facHighlightMonth = t.dataset.facMonth === "" ? null : Number(t.dataset.facMonth);
      if (t.closest(".challenges")) {
        S.facPeriod = S.facHighlightMonth === 6;
        S.crashPair = !S.facPeriod;
        if (!S.facPeriod) S.facRegime = "crash";
        if (!t.closest(".crash-links")) S.facFailures = false;
      }
      render();
      focusIC();
      return;
    }
    if (t.dataset.openStudio != null) {
      S.cmdOpen = false;
      remember();
      S.studioIdx = Number(t.dataset.openStudio);
      if (t.hasAttribute("data-match-month")) S.strategies[S.studioIdx].source.month = +t.dataset.matchMonth;
      resumeStudy(S.strategies[S.studioIdx]);
      S.studioDraftMaxW = S.strategies[S.studioIdx].maxW;
      S.studioRerunDiff = null;
      S.route = "studio";
      render();
      return;
    }
    if (t.dataset.studioMaxw != null) {
      S.studioDraftMaxW = Number(t.dataset.studioMaxw);
      render();
      return;
    }
    if (t.dataset.btTab) {
      S.btRightTab = t.dataset.btTab;
      render();
      return;
    }
    if (t.dataset.sigLayout) {
      if (t.dataset.sigLayout === "audit" && S.sigLayout === "batch") {
        showAudit(S.selectedSignal);
        return;
      }
      if (t.dataset.sigLayout === "batch" && S.returnLabel === "批量调整") trail.pop();
      if (t.dataset.sigLayout === "batch" && trail.at(-1)?.sigLayout === "batch") {
        back();
        return;
      }
      S.vetoOpen = false;
      S.sigLayout = t.dataset.sigLayout;
      render();
      return;
    }
    if (t.dataset.toggleAcc) {
      if (t.dataset.toggleAcc === "auction") S.sigAccAuction = !S.sigAccAuction;
      render();
      return;
    }
    if (t.dataset.selectSignal != null) {
      if (S.sigLayout === "batch") {
        showAudit(+t.dataset.selectSignal);
        return;
      }
      S.selectedSignal = Number(t.dataset.selectSignal);
      S.vetoOpen = false;
      render();
      return;
    }
    if (t.dataset.confirmVeto && S.vetoOpen && DECISION.mayVeto(S, S.selectedSignal)) {
      reviseBatch();
      const i = S.selectedSignal;
      const included = S.batchSelected.includes(i);
      S.vetoedSignals[i] = { reason: t.dataset.confirmVeto, restore: included ? [...S.batchSelected] : null };
      S.lastVeto = i;
      S.batchSelected = S.batchSelected.filter((id) => id !== i);
      S.vetoOpen = false;
      if (S.returnLabel === "批量调整") trail.pop();
      if (trail.at(-1)?.sigLayout === "batch" && trail.at(-1).route === "signals") return back();
      if (included) S.sigLayout = "batch";
      render();
      return;
    }
    if (t.dataset.accTab) {
      S.accTab = t.dataset.accTab;
      render();
      return;
    }
    if (t.dataset.draftSide) {
      selectDraft(t.dataset.draftSide, t.dataset.direction);
      render();
      const selector = t.dataset.direction
        ? `[data-direction="${S.cashDirection}"]`
        : `[data-draft-side="${S.manualDraft.side}"]`;
      document.querySelector(selector)?.focus({ preventScroll: true });
      return;
    }
    if (t.dataset.riskScen) {
      if (t.getAttribute("aria-pressed") === "true") return;
      S.riskScenario = t.dataset.riskScen;
      render();
      document.querySelector("[data-risk-scen].active")?.focus({ preventScroll: true });
      return;
    }
    if (t.dataset.revTab) {
      S.revSubTab = t.dataset.revTab;
      S.returnTag = null;
      render();
      if (S.revSubTab === "tags") focusTagRecord();
      return;
    }
    if (t.dataset.blindChoice) {
      S.blindDecision = t.dataset.blindChoice;
      render();
      document.querySelector('[data-blind-choice][aria-pressed="true"]')?.focus({ preventScroll: true });
      return;
    }

    switch (t.dataset.action) {
      case "returnBack":
        back();
        return;
      case "inspectWave": {
        S.waveIndex = +t.dataset.wave;
        const waveGroup = t.closest(".wave-clock") ? ".wave-clock" : ".schedule-table";
        render();
        document
          .querySelector(waveGroup + ' button[data-wave="' + S.waveIndex + '"]')
          ?.focus({ preventScroll: true });
        return;
      }
      case "examples":
        S.examples = ["frames", "precision"].includes(t.dataset.panel)
          ? t.dataset.panel
          : t.dataset.panel === "examples";
        render();
        return;
      case "gray":
        S.gray = !S.gray;
        render();
        return;
      case "toggleQuiet":
        S.quiet = !S.quiet;
        trail.length = 0;
        S.returnRoute = "";
        S.route = "today";
        S.splitOpen = false;
        S.reviewMenuOpen = false;
        render();
        return;
      case "todayQuote":
        remember("成交日");
        S.barOffset = null;
        S.chartTf = "15m";
        S.peers = D.instruments;
        render();
        ensureSelectedVisible();
        return;
      case "locateNote":
        S.chartLayers.decision = true;
        S.barOffset = DECISION.chartModel(S).event?.offset ?? 2;
        render();
        return;
      case "browseQueue":
        remember();
        S.route = "signals";
        S.sigLayout = "browse";
        S.selectedSignal = Math.max(
          0,
          D.signals.findIndex((_, i) => !DECISION.done(S, i)),
        );
        S.vetoOpen = false;
        render();
        return;
      case "moreReasons":
        S.moreReasons = !S.moreReasons;
        render();
        document
          .querySelector(S.moreReasons ? ".secondary-reasons button" : "[data-action=moreReasons]")
          ?.focus();
        return;
      case "divergence":
        if (S.sessionMode === "hist") return;
        DECISION.readNav(
          S,
          D.nav.findIndex((d) => d.date === D.divergenceDate),
          true,
        );
        S.btRightTab = "diff";
        render();
        return;
      case "compareCash":
        S.compareCash = !S.compareCash;
        render();
        document.querySelector("[data-action=compareCash]")?.focus();
        return;
      case "cancelVeto":
        if (S.returnLabel === "批量" && trail.length) return back();
        S.vetoOpen = false;
        render();
        return;
      case "toggleSplit":
        S.splitOpen = !S.splitOpen;
        render();
        ensureSelectedVisible();
        return;
      case "toggleRecon":
        S.todayRecon = !S.todayRecon;
        render();
        return;
      case "chooseWork":
        S.chartWork = DECISION.work(S, S.chartSymbol).observe ? "plan" : "candidate";
        render();
        document.querySelector("[data-action=chooseWork]")?.focus({ preventScroll: true });
        return;
      case "saveWatch": {
        const id = t.dataset.sym;
        if (S.sessionMode === "hist") return;
        S.observations[id] = S.sessionMode === "live" ? "12-15 10:35" : "12-15 收盘";
        render();
        document.querySelector("[data-action=saveWatch]")?.focus({ preventScroll: true });
        showToast("已保存 " + D.getInstrument(id).name + " 观察 · " + S.observations[id] + " · 本页保留");
        return;
      }
      case "toggleChartFocus":
        S.chartFocus = !S.chartFocus;
        render();
        return;
      case "saveComparison": {
        if (S.sessionMode === "hist") return;
        const { selected } = DECISION.navWindow(S);
        const tab = S.btRightTab;
        S.comparisons.unshift({
          tab,
          date: selected.date,
          index: S.navIndex,
          frame: S.navRange,
          label: { diff: "规则差", plateau: "参数高原", cost: "成本单" }[tab],
          data: selected.variant.toFixed(3) + " / " + selected.base.toFixed(3),
        });
        render();
        document.querySelector("[data-action=viewComparison]")?.focus({ preventScroll: true });
        return;
      }
      case "viewComparison": {
        const dialog = document.createElement("dialog");
        dialog.className = "history-dialog";
        dialog.innerHTML = `<form method="dialog">
          <div class="duo"><h2>比较证据 · v3.4 与 v3.3</h2><button class="btn btn-subtle">关闭</button></div>
          <p>仅本页保留，刷新即清空。选择记录回到当时的读数。</p>
          ${S.comparisons.map((item, i) => `<button class="duo evidence-link hair-t num" type="button" data-index="${i}"><b>${item.label}　${item.date}</b><span>${item.data}　→</span></button>`).join("")}</form>`;
        dialog.onclick = (event) => {
          const x = event.target.closest("[data-index]");
          if (!x) return;
          const item = S.comparisons[+x.dataset.index];
          S.navIndex = item.index;
          S.navRange = item.frame;
          S.btRightTab = item.tab;
          dialog.close();
          render();
          document.querySelector("#strat-window").focus({ preventScroll: true });
        };
        dialog.onclose = () => dialog.remove();
        document.body.append(dialog);
        dialog.showModal();
        return;
      }
      case "historyNote":
        historyDialog(t);
        return;
      case "toggleMonths": {
        const st = S.strategies[S.studioIdx];
        st.expanded = !st.expanded;
        render();
        document.querySelector(".more-months")?.focus({ preventScroll: true });
        return;
      }
      case "toggleFacDrop2":
        S.facDropBest2 = !S.facDropBest2;
        render();
        document.querySelector("[data-action=toggleFacDrop2]").focus({ preventScroll: true });
        return;
      case "toggleFacPin":
        if (!S.facPinned) {
          S.facPinned = {
            factorPreset: S.factorPreset,
            facHighlightMonth: S.facHighlightMonth,
            facRegime: S.facRegime,
            facPeriod: S.facPeriod,
            facDropBest2: S.facDropBest2,
            facFailures: S.facFailures,
            crashPair: S.crashPair,
          };
        } else {
          Object.assign(S, S.facPinned);
          S.facPinned = null;
        }
        render();
        return;
      case "openCmd":
        openSearch();
        return;
      case "toggleClock":
        S.clockOpen = !S.clockOpen;
        S.bellOpen = S.reviewMenuOpen = false;
        render();
        return;
      case "toggleBell":
        S.bellOpen = !S.bellOpen;
        S.clockOpen = S.reviewMenuOpen = false;
        render();
        return;
      case "toggleReviewMenu":
        S.reviewMenuOpen = !S.reviewMenuOpen;
        S.clockOpen = S.bellOpen = false;
        render();
        return;
      case "closeOverlays":
        if (S.cmdOpen) return cancelSearch();
        S.cmdOpen = S.clockOpen = S.bellOpen = S.reviewMenuOpen = false;
        render();
        return;
      case "toggleRiskEmpty":
        S.riskEmptyDemo = !S.riskEmptyDemo;
        S.reviewMenuOpen = false;
        S.route = "risk";
        render();
        return;
      case "toggleNoComp":
        S.revNoComparator = !S.revNoComparator;
        S.reviewMenuOpen = false;
        S.route = "review";
        render();
        return;
      case "toggleChartDegraded":
        S.chartDegraded = !S.chartDegraded;
        if (!DECISION.chartModel(S).event) S.barOffset = null;
        S.reviewMenuOpen = false;
        S.route = "chart";
        render();
        return;
      case "toggleElecBreakdown":
        S.riskExpandElec = !S.riskExpandElec;
        render();
        return;
      case "jumpReview":
        document.getElementById("rev-wf")?.focus();
        return;
      case "jumpIC":
        focusIC();
        return;
      case "studyScope": {
        if (S.sessionMode === "hist") return;
        const prior = S.strategies[S.studioIdx];
        const failures = t.dataset.scope === "failures";
        if (!!prior.source.failures === failures) return;
        const weight = S.studioDraftMaxW;
        const checked = prior.checkedWeight === weight;
        openStudy({ ...prior.source, failures }, prior.preview);
        S.studioDraftMaxW = weight;
        if (checked) S.strategies[S.studioIdx].checkedWeight = weight;
        S.facFailures = failures;
        render();
        document.querySelector("[data-action=studyScope][aria-pressed=true]")?.focus({ preventScroll: true });
        return;
      }
      case "factorToNewDraft": {
        if (S.sessionMode === "hist") return;
        remember();
        const source =
          S.route === "factors"
            ? {
                preset: S.factorPreset,
                month: S.facHighlightMonth,
                regime: S.facRegime,
                period: S.facPeriod,
                stress: S.facDropBest2,
                failures: !S.facPeriod && S.facFailures,
              }
            : { preset: "etf", month: null, regime: "all", stress: false };
        openStudy(source);
        S.studioRerunDiff = null;
        S.route = "studio";
        render();
        return;
      }
      case "studySource": {
        const { preset, month, regime, stress, failures, period } = S.strategies[S.studioIdx].source;
        S.facFailures = !!failures;
        S.crashPair = !period && regime === "crash";
        if (trail.at(-1)?.route === "factors") {
          S.facHighlightMonth = month;
          back();
        } else {
          remember();
          Object.assign(S, {
            route: "factors",
            factorPreset: preset,
            facHighlightMonth: month,
            facRegime: regime,
            facPeriod: S.strategies[S.studioIdx].testHoldingPeriod,
            facDropBest2: stress,
          });
          render();
        }
        return;
      }
      case "runStudioVerify": {
        const st = S.strategies[S.studioIdx];
        if (st.source) {
          st.checkedWeight = S.studioDraftMaxW;
          render();
          document.querySelector(".sample-result")?.focus({ preventScroll: true });
          return;
        }
        if (S.studioDraftMaxW !== st.maxW) {
          const oldW = st.maxW,
            newW = S.studioDraftMaxW,
            oldCagr = st.cagr,
            oldSharpe = st.sharpe,
            oldDd = st.maxDd;
          st.maxW = newW;
          st.name = st.name.includes("v3.4") ? "动量质量轮动 v3.5" : `${st.name} (${newW}%)`;
          st.hash = newW === 5 ? "9c7e4a12" : "b41f8e20";
          st.status = "active";
          st.statusLabel = "Track 2 已通过";
          st.stage = 3;
          st.cagr = newW === 5 ? "+21.9%" : "+25.4%";
          st.sharpe = newW === 5 ? "2.04" : "1.86";
          st.maxDd = newW === 5 ? "−8.9%" : "−13.1%";
          st.rules = [
            {
              id: "maxw",
              name: `单票权重上限 ${newW}%`,
              triggers: newW === 5 ? "触发 42 次裁剪" : "触发 4 次裁剪",
              ok: true,
            },
            ...st.rules.filter((r) => r.id !== "maxw"),
          ];
          S.studioRerunDiff = {
            stratHash: st.hash,
            oldW,
            newW,
            oldCagr,
            oldSharpe,
            oldDd,
            dCagr: newW === 5 ? "−2.7 个百分点" : "+0.8 个百分点",
            dSharpe: newW === 5 ? "+0.12 提升" : "−0.06",
            dDd: newW === 5 ? "收窄 2.5 个百分点" : "扩大 1.7 个百分点",
            triggers: newW === 5 ? "42 次裁剪" : "4 次裁剪",
          };
          render();
          return;
        }
        remember();
        S.route = "backtests";
        render();
        return;
      }
      case "clearBatch":
        S.batchSelected = S.batchSelected.filter(
          (i) => S.signalExecutedFact[i] && !DECISION.plan(S, i).remaining,
        );
        reviseBatch();
        render();
        return;
      case "generateBatchDrafts":
        reviseBatch();
        S.batchDraftNotice = `已生成 ${S.batchSelected.filter((i) => DECISION.plan(S, i).remaining > 0).length} 笔待核对草稿`;
        render();
        return;
      case "resizeSignal1R":
        {
          const i = +t.dataset.idx;
          if (!DECISION.mayVeto(S, i)) return;
          if (S.signalShares[i]) delete S.signalShares[i];
          else S.signalShares[i] = D.signals[i].resized1RShares;
          reviseBatch();
        }
        render();
        return;
      case "toggleExecutedFact":
      case "withdrawFact": {
        const i = S.selectedSignal;
        const sig = D.signals[i];
        if (S.sessionMode === "hist" || !sig.shares || DECISION.done(S, i)) return;
        if (S.signalExecutedFact[i]) delete S.signalExecutedFact[i];
        else {
          if (S.prices[i] != null && !DECISION.validPrice(S.prices[i], i)) return;
          const shares =
            sig.side === "sell"
              ? (S.exitQty ?? sig.shares - DECISION.recorded(S, i))
              : (S.signalShares[i] ?? sig.shares);
          S.signalExecutedFact[i] = { shares, price: DECISION.plan(S, i).px };
        }
        render();
        S.batchDraftNotice = "";
        const control = document.querySelector("[data-action=toggleExecutedFact]");
        control?.focus({ preventScroll: true });
        document.querySelector(".registration, .fact-check")?.scrollIntoView({ block: "nearest" });
        return;
      }
      case "registerSingle":
        remember("批量调整");
        render();
        return;
      case "pickLeg":
        S.riskLeg = t.dataset.leg;
        render();
        document.querySelector('[data-leg="' + S.riskLeg + '"]')?.focus({ preventScroll: true });
        return;
      case "comparePlan": {
        remember("本笔核对");
        trail.at(-1).batchSelected = [...S.batchSelected];
        trail.at(-1).batchDraftNotice = S.batchDraftNotice;
        S.batchDraftNotice = "";
        S.batchSelected = D.signals.flatMap((r, i) => (r.shares && !DECISION.done(S, i) ? [i] : []));
        S.sigLayout = "batch";
        S.compareCash = true;
        trail.at(-1).quickCompare = true;
        render();
        document
          .querySelector('[data-compare-order="' + S.selectedSignal + '"]')
          ?.focus({ preventScroll: true });
        return;
      }
      case "openRiskFromBatch":
        remember("批量核对");
        trail.at(-1).riskOrigin = "[data-action=openRiskFromBatch]";
        S.riskScenario = "batch";
        S.riskEmptyDemo = false;
        S.route = "risk";
        render();
        return;
      case "openRiskFromSignal":
        remember("单笔核对");
        trail.at(-1).riskOrigin =
          "[data-action=openRiskFromSignal]" + (t.dataset.leg ? "[data-leg=" + t.dataset.leg + "]" : "");
        S.riskLeg = t.dataset.leg || "whole";
        S.riskScenario = "selected";
        S.riskEmptyDemo = false;
        S.route = "risk";
        render();
        return;
      case "openVeto":
        veto();
        return;
      case "fixTime":
        document.querySelector("[data-time]")?.select();
        return;
      case "commitSignal": {
        const i = S.selectedSignal;
        const fact = S.signalExecutedFact[i];
        const sig = D.signals[i];
        const time = S.times[i] ?? sig.executedAtDefault;
        if (
          S.sessionMode === "hist" ||
          DECISION.timeIssue(S, time) ||
          !fact ||
          DECISION.done(S, i) ||
          S.vetoOpen
        )
          return;
        const total = S.signalShares[i] ?? sig.shares;
        const rest = total - DECISION.recorded(S, i) - fact.shares;
        if (rest < 0 || !fact.shares) return;
        reviseBatch();
        const parts = (S.fillsByPlan[i] ??= []);
        parts.push({ ...fact, time });
        delete S.signalExecutedFact[i];
        delete S.prices[i];
        if (!rest) S.batchSelected = S.batchSelected.filter((j) => j !== i);
        if (sig.side === "sell") S.exitQty = null;
        if (!rest)
          S.committedSignals[i] = {
            entryId: `#L-1215-08${i + 1}`,
            sideLabel: sig.side === "sell" ? "卖出" : "买入",
            shares: total,
            price: fact.price,
            time,
          };
        else S.times[i] = "";
        render();
        document
          .querySelector("[data-action=toggleExecutedFact],[data-action=undoCommitSignal]")
          ?.focus({ preventScroll: true });
        return;
      }
      case "undoCommitSignal": {
        const i = +t.dataset.idx;
        if (S.sessionMode === "hist" || S.signalExecutedFact[i]) return;
        S.selectedSignal = i;
        const last = S.fillsByPlan[i]?.pop();
        if (!last) return;
        reviseBatch();
        S.times[i] = last.time;
        S.prices[i] = last.price.toFixed(last.price < 10 ? 3 : 2);
        if (D.signals[i].side === "sell") S.exitQty = last.shares;
        delete S.committedSignals[i];
        if (S.route === "accounts") {
          remember("账本");
          S.route = "signals";
          S.sigLayout = "audit";
        }
        render();
        document.querySelector("[data-action=toggleExecutedFact]")?.focus({ preventScroll: true });
        return;
      }
      case "undoVetoSignal": {
        const i = Number(t.dataset.idx);
        const entry = S.vetoedSignals[i];
        if (!entry || S.sessionMode === "hist") return;
        // A later edit to the batch always wins. Undo then restores eligibility only.
        if (entry.restore) S.batchSelected = entry.restore;
        delete S.vetoedSignals[i];
        if (S.lastVeto === i) S.lastVeto = null;
        S.selectedSignal = i;
        if (S.sigLayout === "audit" && S.returnLabel === "批量") return back();
        render();
        return;
      }
      case "nextPendingSignal": {
        const n = D.signals.findIndex(
          (r, i) =>
            !S.committedSignals[i] && !S.vetoedSignals[i] && r.auctionVerdict !== "blocked_limit_or_halt",
        );
        if (n >= 0) S.selectedSignal = n;
        render();
        return;
      }
      case "openSignalForSymbol": {
        const idx = D.signals.findIndex((x) => x.id === t.dataset.sym);
        if (idx >= 0) {
          remember("自选");
          S.selectedSignal = idx;
          S.sigLayout = "audit";
          S.route = "signals";
          render();
        } else showToast("该标的今日无调仓信号");
        return;
      }
      case "applyPrefill":
      case "dropPrefill":
        if (t.dataset.action === "applyPrefill" && S.prefill && S.sessionMode !== "hist") {
          const inst = D.getInstrument(S.prefill);
          S.manualDraft = {
            side: "buy",
            symbol: `${inst.name} ${inst.id}`,
            date: "2026-12-15",
            price: String(inst.live),
            stop: String(inst.stop),
            time: "",
            shares: "",
            note: "",
          };
          S.restored = false;
        }
        S.prefill = null;
        render();
        document.querySelector("[data-draft-field=shares]")?.focus();
        return;
      case "carryAmount":
        S.manualDraft.amount = S.ledgerDrafts[S.manualDraft.direction === "out" ? "in" : "out"].amount;
        render();
        document.querySelector('[data-draft-field="amount"]').focus();
        return;
      case "commitManualLedger":
        if (S.sessionMode !== "hist" && VIEWS_PORTFOLIO.canRegister(S.manualDraft, S))
          showToast("已模拟登记，未写入真实账本");
        return;
      case "replayPrev":
      case "replayNext":
        moveReplay(t.dataset.action === "replayPrev" ? -1 : 1);
        return;
      case "revealBlind":
        lockReplay();
        render();
        return;
      case "resetBlind":
        S.blindDecision = "";
        S.blindNote = "";
        S.replayStep = 14;
        S.replaySeen = C.replayBars().length;
        S.replayDrafts = {};
        S.blindLock = null;
        render();
        return;
    }
    if (t.dataset.toast) showToast(t.dataset.toast);
  });

  function moveReplay(dir) {
    const next = S.replayStep + dir;
    if (S.blindLock || next < 9 || next > 24) return;
    const focusedChoice = document.activeElement?.dataset.blindChoice;
    const control = document.activeElement?.dataset.action;
    S.replayDrafts[S.replayStep] = { choice: S.blindDecision, note: S.blindNote };
    S.replayStep = next;
    S.replaySeen = Math.max(next, S.replaySeen);
    S.blindDecision = S.replayDrafts[next]?.choice || "";
    S.blindNote = S.replayDrafts[next]?.note || "";
    render();
    if (focusedChoice)
      document.querySelector(`[data-blind-choice="${focusedChoice}"]`)?.focus({ preventScroll: true });
    if (["replayPrev", "replayNext"].includes(control)) {
      const button = document.querySelector(`[data-action="${control}"]`);
      (button.disabled ? document.querySelector(".replay-header button:enabled") : button)?.focus({
        preventScroll: true,
      });
    }
  }

  function lockReplay() {
    if (S.blindLock || !S.blindDecision) return;
    S.blindLock = { step: S.replayStep, choice: S.blindDecision, note: S.blindNote, seen: S.replaySeen };
  }

  /* UNIFIED SITE-WIDE KEYBOARD MUSCLE MEMORY (J/K, Space, Enter, Esc, F, T, V, ⌘K) */
  document.addEventListener("keydown", (e) => {
    if (e.isComposing || e.target.closest("dialog")) return;
    if (
      e.target.matches("[data-time]") &&
      e.key.length === 1 &&
      !/[0-9:]/.test(e.key) &&
      !e.metaKey &&
      !e.ctrlKey
    ) {
      e.preventDefault();
      return;
    }
    const inInput = ["INPUT", "TEXTAREA", "SELECT"].includes(
      document.activeElement && document.activeElement.tagName,
    );
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (S.cmdOpen) cancelSearch();
      else openSearch();
      return;
    }
    if (
      e.target.matches("[data-action=toggleExecutedFact]") &&
      e.key.toLowerCase() === "v" &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey
    ) {
      e.preventDefault();
      if (!S.cmdOpen && !S.clockOpen && !S.bellOpen && !S.reviewMenuOpen) veto();
      return;
    }
    if (e.key === "Escape") {
      if (S.cmdOpen) return cancelSearch();
      if (S.clockOpen || S.bellOpen || S.reviewMenuOpen) {
        S.cmdOpen = S.clockOpen = S.bellOpen = S.reviewMenuOpen = false;
        render();
        return;
      }
      if (S.vetoOpen) {
        if (trail.at(-1)?.compareOrder != null) return back();
        S.vetoOpen = false;
        render();
        return;
      }
      if (S.route === "signals" && S.sigLayout === "batch" && S.compareCash) {
        if (trail.at(-1)?.quickCompare) return back();
        S.compareCash = false;
        render();
        return;
      }
      if (S.route === "chart" && S.chartFocus) {
        S.chartFocus = false;
        render();
        return;
      }
      if (S.route === "today" && S.splitOpen) {
        S.splitOpen = false;
        render();
        return;
      }
      if (S.route === "review" && S.revSubTab === "tca" && S.returnTag != null) {
        S.reviewTag = S.returnTag;
        S.revSubTab = "tags";
        S.returnTag = null;
        render();
        focusTagRecord();
        return;
      }
      if (S.route === "review" && S.revSubTab === "blind") {
        S.revSubTab = "alpha";
        render();
        return;
      }
      if (trail.length) {
        back();
        return;
      }
      if (S.route === "signals" && S.sigLayout !== "browse") {
        S.sigLayout = "browse";
        render();
        return;
      }
      return;
    }
    if (S.cmdOpen) {
      const items = searchResults();
      if (e.key === "Enter") {
        e.preventDefault();
        items[Math.max(activeResult, 0)]?.click();
      } else if (["ArrowDown", "ArrowUp", "Tab"].includes(e.key)) {
        e.preventDefault();
        if (!items.length) return;
        const dir = e.key === "ArrowUp" || (e.key === "Tab" && e.shiftKey) ? -1 : 1;
        markResult(
          activeResult === -1
            ? dir === 1
              ? 0
              : items.length - 1
            : (activeResult + dir + items.length) % items.length,
        );
      }
      return;
    }
    if (e.target.id === "rev-wf" && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
      e.preventDefault();
      const last = D.waterfallSteps.length - 1;
      S.wfSelected =
        e.key === "Home"
          ? 0
          : e.key === "End"
            ? last
            : Math.min(last, Math.max(0, S.wfSelected + (e.key === "ArrowRight" ? 1 : -1)));
      render();
      document.getElementById("rev-wf").focus({ preventScroll: true });
      return;
    }
    if (
      (inInput && !e.target.matches("[data-batch-idx]")) ||
      (S.vetoOpen && e.key.toLowerCase() !== "t") ||
      S.reviewMenuOpen ||
      S.clockOpen ||
      S.bellOpen ||
      e.metaKey ||
      e.ctrlKey ||
      e.altKey
    )
      return;
    if ((e.key === "Enter" || e.key === " ") && e.target.matches("button,summary,a[href]")) return;
    if (
      e.target.id === "fac-ic" &&
      ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)
    ) {
      e.preventDefault();
      const last = D.factorMonths.length - 1;
      const forward = ["ArrowUp", "ArrowRight"].includes(e.key);
      S.facHighlightMonth =
        e.key === "Home"
          ? 0
          : e.key === "End"
            ? last
            : Math.min(
                last,
                Math.max(0, (S.facHighlightMonth ?? (forward ? -1 : last + 1)) + (forward ? 1 : -1)),
              );
      render();
      document.getElementById("fac-ic").focus({ preventScroll: true });
      return;
    }
    if (S.route === "backtests" && ["ArrowLeft", "ArrowRight"].includes(e.key)) {
      e.preventDefault();
      DECISION.readNav(S, DECISION.navWindow(S).index + (e.key === "ArrowLeft" ? -1 : 1));
      render();
      if (e.target.matches("canvas")) document.getElementById(e.target.id)?.focus({ preventScroll: true });
      return;
    }
    if (
      (S.route === "chart" || (S.route === "today" && S.splitOpen)) &&
      ["ArrowLeft", "ArrowRight"].includes(e.key)
    ) {
      // The user can press an arrow before the canvas paints its first frame.
      const compact = S.route === "today";
      const n = C.visibleBars(
        compact ? "15m" : DECISION.actualTf(S),
        compact,
        !compact && S.chartFocus,
        S.barOffset,
      );
      S.barOffset = Math.min(n - 1, Math.max(0, (S.barOffset ?? 0) + (e.key === "ArrowLeft" ? 1 : -1)));
      e.preventDefault();
      drawCanvases();
      return;
    }

    const k = e.key.toLowerCase();
    if (S.route === "signals" && S.sigLayout === "batch" && e.key === " ") {
      e.preventDefault();
      if (e.target.matches("[data-batch-idx]") && !e.repeat) e.target.click();
      return;
    }
    if (k === "t") {
      S.theme = S.theme === "mist" ? "carbon" : "mist";
      applyVisualOnly();
      return;
    }
    if (k === "f" && S.route === "chart") {
      e.preventDefault();
      S.chartFocus = !S.chartFocus;
      render();
      return;
    }
    if (k === "j" || k === "k") {
      if (S.route === "strategies") {
        const order = Array.from(document.querySelectorAll("[data-strategy-row]"), (el) =>
          Number(el.dataset.strategyRow),
        );
        S.studioIdx =
          order[(order.indexOf(S.studioIdx) + (k === "j" ? 1 : -1) + order.length) % order.length];
        S.studioDraftMaxW = S.strategies[S.studioIdx].maxW;
        render();
        ensureSelectedVisible();
        return;
      }
      const dir = k === "j" ? 1 : -1;
      if (S.route === "today") {
        const count = DECISION.holdings(S).length;
        S.selectedHolding = (S.selectedHolding + dir + count) % count;
        render();
        ensureSelectedVisible();
      } else if (S.route === "chart") {
        const i = S.peers.findIndex((x) => x.id === S.chartSymbol);
        S.chartWork = null;
        S.chartSymbol = S.peers[(i + dir + S.peers.length) % S.peers.length].id;
        if (DECISION.chartModel(S).event) S.barOffset = DECISION.chartModel(S).event.offset;
        render();
        ensureSelectedVisible();
      } else if (S.route === "signals") {
        const next = (S.selectedSignal + dir + D.signals.length) % D.signals.length;
        if (S.sigLayout === "batch") return batchFocus(next);
        S.selectedSignal = next;
        S.vetoOpen = false;
        render();
        ensureSelectedVisible();
      } else if (S.route === "screener") {
        const len = screenRows().length;
        if (len) {
          S.selectedScreener = (S.selectedScreener + dir + len) % len;
          render();
          ensureSelectedVisible();
        }
      } else if (S.route === "watchlist") {
        S.selectedWatch = (S.selectedWatch + dir + D.watchlist.length) % D.watchlist.length;
        render();
        ensureSelectedVisible();
      }
      return;
    }
    if (e.key === " ") {
      if (S.route === "today") {
        e.preventDefault();
        S.splitOpen = !S.splitOpen;
        render();
        ensureSelectedVisible();
      }
      return;
    }
    if (e.key === "Enter") {
      if (S.route === "strategies") {
        document.querySelector("[data-strategy-row].sel [data-open-studio]").click();
        return;
      }
      if (S.route === "signals") {
        showAudit(S.selectedSignal);
        return;
      }
      if (S.route === "screener") {
        const r = screenRows()[S.selectedScreener];
        if (r) openChart(r.id, "15m");
        return;
      }
      if (S.route === "today") {
        const sorted = DECISION.holdings(S);
        const h = sorted[S.selectedHolding];
        if (h) openChart(h.id, "15m");
      } else if (S.route === "watchlist") {
        const w = D.watchlist[S.selectedWatch];
        if (w) openChart(w.id, "5m");
      }
      return;
    }
    if (k === "v" && S.route === "signals" && S.sessionMode !== "hist") {
      e.preventDefault();
      veto();
      return;
    }
    if (S.route === "review" && S.revSubTab === "blind" && !S.blindLock) {
      if (e.key === "[" || e.key === "]") moveReplay(e.key === "[" ? -1 : 1);
    }
  });

  window.addEventListener("resize", drawCanvases);
  window.addEventListener("hashchange", () => location.reload());
  render();
  if (S.route === "factors" && S.crashPair) focusIC();
  if (location.hash.split("/")[0] === "#find") {
    const search = document.querySelector(".modal-card input");
    search.value = "延长持有期";
    search.dispatchEvent(new Event("input", { bubbles: true }));
  }
  if (S.route === "chart") ensureSelectedVisible();
})();
