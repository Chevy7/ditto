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
  // Keep the event window fixed while stepping through it. Elsewhere use five dated observations.
  function navWindow(index) {
    const { nav } = D;
    const selected = nav[index];
    let start = nav.findIndex((d) => d.date === "2026-08-03");
    let end = nav.findIndex((d) => d.date === "2026-10-30");
    if (index < start || index > end) {
      start = Math.max(0, index - 2);
      end = Math.min(nav.length - 1, start + 4);
      start = end - 4;
    }
    return { selected, start, end };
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
    navWindow,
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
    urgent,
  };
})();
