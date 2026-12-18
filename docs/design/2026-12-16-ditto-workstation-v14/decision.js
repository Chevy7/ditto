// Desktop design fixtures only. The ruler's dots and ticks never move to make room for text.
window.DECISION = (() => {
  const D = window.DITTO_DATA;
  const price = (n) => n.toFixed(n < 10 ? 3 : 2);
  function ruler(row, quote = row.live ?? row.px) {
    const { stop, target, entry, cost } = row;
    const ref = entry ?? cost;
    const lo = Math.min(stop, quote, ref),
      hi = Math.max(target, ref, quote);
    const pos = (x) => ((100 * (x - lo)) / (hi - lo)).toFixed(3);
    const tick = (v, type, name, lane) => `
      <span class="mark ${type} ${lane}" style="left:${pos(v)}%" data-price="${v}">
        <span>${name} <b>${price(v)}</b></span>
      </span>`;
    return `<div class="price-rule num ${(quote - stop) / quote < 0.035 ? "near-stop" : ""}" role="group" aria-label="价格标尺">
      <div class="rule-head"><b>计划区间</b><span class="stop-distance">${quote < stop ? "低于止损" : "距止损"} <b>${Math.abs(quote - stop).toFixed(quote < 10 ? 3 : 2)}</b> 元 · ${((Math.abs(quote - stop) * 100) / quote).toFixed(1)}%</span></div>
      <div class="rule-axis">
        <i style="left:${Math.min(pos(stop), pos(quote))}%;width:${Math.abs(pos(quote) - pos(stop))}%"></i>
        ${tick(stop, "plan", "止损", "below start")}
        ${tick(target, "plan", "目标", "below end")}
        ${tick(quote, "quote", "现价", "above")}
        ${tick(ref, entry != null ? "plan" : "fact", entry != null ? "入场" : "成本", "upper")}
      </div>
    </div>`;
  }
  const validTime = (value) => /^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$/.test(value);
  const snapshot = "2026-05-20";
  const archivedNav = D.nav.filter((d) => d.date <= snapshot);
  // The overview sets the frame. Detail picks never change the frame. Arrow keys pan at its edges.
  function navWindow(s) {
    const hist = s.sessionMode === "hist";
    const nav = hist ? archivedNav : D.nav;
    const index = hist ? (s.historyIndex ?? nav.length - 1) : s.navIndex;
    const range = hist ? s.historyRange : s.navRange;
    let start = nav.findIndex((d) => d.date === "2026-08-03");
    let end = nav.findIndex((d) => d.date === "2026-10-30");
    if (range) {
      start = range.start;
      end = range.end;
    } else if (index < start || index > end) {
      start = Math.min(Math.max(0, index - 2), nav.length - 5);
      end = start + 4;
    }
    return { nav, index, selected: nav[index], start, end };
  }
  function readNav(s, index, overview = false) {
    const { nav, start, end } = navWindow(s);
    const i = Math.max(0, Math.min(nav.length - 1, index));
    const shift = i < start ? i - start : i > end ? i - end : 0;
    const frame = overview ? null : { start: start + shift, end: end + shift };
    if (s.sessionMode === "hist") Object.assign(s, { historyIndex: i, historyRange: frame });
    else Object.assign(s, { navIndex: i, navRange: frame });
  }
  function noteExcerpt(s, subject) {
    const notes = s.historyNotes.filter((n) => n.subject === subject && n.date === snapshot);
    const last = notes.at(-1);
    return `<div class="note-excerpt">
      <div class="duo"><b>历史研究手记 · ${notes.length} 条</b><span>仅本页</span></div>
      ${
        last
          ? `<small>${D.escape(last.context)}</small><p>${D.escape(last.text)}</p>`
          : "<span>可记下回看时的判断，账本和计划保持不变。</span>"
      }
    </div>`;
  }
  function recorded(s, i) {
    return (s.fillsByPlan[i] || []).reduce((n, part) => n + part.shares, 0);
  }
  function planState(s, i) {
    if (s.sessionMode === "hist" || i < 0) return "";
    if (s.vetoedSignals[i]) return "已否决";
    if (s.committedSignals[i]) return "已登记";
    if (s.signalExecutedFact[i]) return "已成交，待登记";
    if (recorded(s, i)) return "部分已登记";
    return "";
  }
  function mayVeto(s, i) {
    return s.sessionMode !== "hist" && D.signals[i]?.shares > 0 && !planState(s, i);
  }
  function done(s, i) {
    return Boolean(s.committedSignals[i] || s.vetoedSignals[i]);
  }
  const pending = (s) => D.signals.filter((_, i) => !done(s, i)).length;
  const urgent = (s) => s.sessionMode !== "hist" && !s.quiet && !done(s, 3);
  function alignRulers() {
    document.querySelectorAll(".rule-axis").forEach((el) => {
      const width = el.clientWidth;
      el.querySelectorAll(".mark").forEach((mark) => {
        const label = mark.firstElementChild;
        const x = (parseFloat(mark.style.left) * width) / 100;
        label.style.left =
          Math.min(width - x - label.offsetWidth, Math.max(-x, -label.offsetWidth / 2)) + "px";
      });
    });
  }
  const actualTf = (s) => (s.chartDegraded ? "日线" : s.chartTf);
  function replayTime(step) {
    const minutes = 615 + (step - 9) * 5 + (step > 24 ? 90 : 0);
    return [Math.floor(minutes / 60), minutes % 60].map((n) => String(n).padStart(2, "0")).join(":");
  }

  function chartModel(s) {
    const inst = D.getInstrument(s.chartSymbol);
    const idx = D.signals.findIndex((x) => x.id === inst.id);
    const signal = D.signals[idx];
    const event =
      s.returnRoute === "review" && s.chartTf === "日线" && s.sessionMode !== "hist"
        ? D.waterfallSteps[5].trades.find((t) => t.id === inst.id)
        : undefined;
    if (inst.badge === "halt" && s.sessionMode !== "hist")
      return { ...inst, halted: true, planLabel: "原计划", notePin: "原买入计划已拦截 · 仅供历史回看" };
    if (event)
      return {
        ...inst,
        event,
        planEntry: inst.target,
        planLabel: "原目标",
        notePin: event.action + " " + price(event.price) + "　·　原目标 " + price(inst.target),
      };
    const state = planState(s, idx);
    if (state) {
      const fill = s.signalExecutedFact[idx];
      return {
        ...inst,
        state,
        status: state,
        planLabel: "原计划",
        planEntry: signal.planPrice,
        mineNote: "原" + (signal.side === "sell" ? "退出" : "买入") + "计划 " + price(signal.planPrice),
        notePin: fill
          ? `${state} · 本笔 ${fill.shares.toLocaleString()} 股 × ${price(fill.price)} 元`
          : `已登记 ${recorded(s, idx)} 股 · 待核 ${signal.shares - recorded(s, idx)} 股`,
      };
    }
    if (s.returnRoute === "watchlist")
      return {
        ...inst,
        planEntry: D.watchlist.find((x) => x.id === inst.id)?.entry ?? inst.planEntry,
        planLabel: "入场",
      };
    if (s.returnRoute === "signals" && signal) {
      const shares = s.signalShares[idx] ?? signal.shares;
      return {
        ...inst,
        planEntry: signal.planPrice,
        planLabel: signal.side === "sell" ? "退出" : "买入",
        notePin: signal.source + "　·　" + shares.toLocaleString() + " 股　·　" + signal.auctionLabel,
      };
    }
    return inst;
  }
  const holdingStudy = (month, regime) => month === 6 || month === 7 || (month == null && regime === "chop");
  const regimeNames = { all: "全周期", crash: "急跌", exp: "扩张", chop: "震荡", rec: "复苏" };
  const sampleName = (stress) => (stress ? "剔除 4、7 月" : "全样本 · 未做剔除");
  const studyContext = ({ regime, month }) =>
    "研究环境 " +
    regimeNames[regime] +
    " · " +
    (month == null ? "未指定观察月" : "观察 " + D.factorMonths[month].m);
  const studyId = ({ preset, period, regime, stress }) =>
    ["draft", preset, regime, Number(stress), Number(period)].join("-");
  const observationName = (month, stress) => {
    const m = D.factorMonths[month];
    if (!m) return "未指定观察月";
    return `观察月 20${m.m} · ${regimeNames[m.regime]}${stress && [9, 12].includes(month) ? " · 本次已剔除" : ""}`;
  };
  const inversionGap = (i) => (D.factorMonths[i].q4 - D.factorMonths[i].q5).toFixed(3);
  const distance = (n) => (n > 0 ? "+" : n < 0 ? "−" : "") + Math.abs(n).toFixed(1) + "%";
  const holdings = (s) =>
    [...D.holdings].sort((a, b) => (s.todaySort === "risk" ? a.riskRank - b.riskRank : b.dayPnl - a.dayPnl));
  return {
    validTime,
    snapshot,
    noteExcerpt,
    navWindow,
    readNav,
    holdingStudy,
    inversionGap,
    regimeNames,
    sampleName,
    studyContext,
    studyId,
    observationName,
    actualTf,
    replayTime,
    distance,
    holdings,
    chartModel,
    ruler,
    alignRulers,
    pending,
    done,
    mayVeto,
    recorded,
    planState,
    urgent,
  };
})();
