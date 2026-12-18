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
    return `<div class="price-rule num" role="group" aria-label="价格标尺">
      <div class="rule-head"><b>计划区间</b><span class="c-warn">${quote < stop ? "低于止损" : "距止损"} <b>${Math.abs(quote - stop).toFixed(quote < 10 ? 3 : 2)}</b> 元</span></div>
      <div class="rule-axis">
        <i style="left:${Math.min(pos(stop), pos(quote))}%;width:${Math.abs(pos(quote) - pos(stop))}%"></i>
        ${tick(stop, "plan", "止损", "below start")}
        ${tick(target, "plan", "目标", "below end")}
        ${tick(quote, "quote", "现价", "above")}
        ${tick(ref, entry != null ? "plan" : "fact", entry != null ? "入场" : "成本", "upper")}
      </div>
    </div>`;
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
        label.style.left = Math.min(width - x - label.offsetWidth, Math.max(-x, -label.offsetWidth / 2)) + "px";
      });
    });
  }
  function chartModel(s) {
    const inst = D.getInstrument(s.chartSymbol);
    const idx = D.signals.findIndex((x) => x.id === inst.id);
    const signal = D.signals[idx];
    const event =
      s.returnRoute === "review" && s.chartTf === "日线" && s.sessionMode !== "hist"
        ? D.waterfallSteps[5].trades.find((t) => t.id === inst.id)
        : undefined;
    if (event)
      return {
        ...inst,
        event,
        planEntry: inst.target,
        planLabel: "原目标",
        notePin: event.actual + "　·　" + event.impact,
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
  const holdings = (s) =>
    [...D.holdings].sort((a, b) => (s.todaySort === "risk" ? a.riskRank - b.riskRank : b.dayPnl - a.dayPnl));
  return { holdings, chartModel, ruler, alignRulers, pending, done, urgent };
})();
