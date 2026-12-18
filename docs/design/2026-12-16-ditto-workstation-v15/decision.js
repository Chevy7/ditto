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
  function timeIssue(s, value, date = "2026-12-15") {
    const today = "2026-12-15";
    if (
      !/^\d{4}-\d\d-\d\d$/.test(date) ||
      !Number.isFinite(Date.parse(date)) ||
      new Date(date).toISOString().slice(0, 10) !== date
    )
      return "请核对成交日期";
    if (date > today) return "晚于样例日期 " + today;
    if (!validTime(value)) return "请填成交时刻，如 10:15:00";
    const live = date === today && s.sessionMode === "live";
    const limit = live ? "10:35" : "15:00";
    return (value.length === 5 ? value + ":00" : value) > limit + ":00"
      ? "晚于样例" + (live ? "当前时刻 " : "收盘 ") + limit
      : "";
  }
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
  const validPrice = (v, i) =>
    (D.signals[i].live < 10 ? /^\d{1,6}(\.\d{1,3})?$/ : /^\d{1,6}(\.\d{1,2})?$/).test(v) && Number(v) > 0;
  const quote = (s, i) => (s.sessionMode === "live" ? D.signals[i].live : D.signals[i].close);
  function plan(s, i) {
    const sig = D.signals[i];
    const total = s.signalShares[i] ?? sig.shares;
    const booked = recorded(s, i);
    const fact = s.signalExecutedFact[i];
    const fixed = fact?.shares ?? 0;
    const remaining = total - booked - fixed;
    const qty = fact?.shares ?? (sig.side === "sell" ? s.exitQty : null) ?? remaining;
    const px = fact?.price ?? (validPrice(s.prices[i], i) ? +s.prices[i] : quote(s, i));
    return { total, booked, fixed, remaining, qty, px, fact };
  }
  function progress(s, i) {
    if (i < 0 || s.sessionMode === "hist") return "";
    if (s.vetoedSignals[i]) return "已否决";
    const { total, booked, fixed, remaining } = plan(s, i);
    const units = (n) => n.toLocaleString();
    if (fixed) return `待登记 ${units(fixed)} 股` + (remaining ? ` · 余 ${units(remaining)} 股` : "");
    if (booked)
      return (
        `已登记 ${units(booked)} / ${units(total)} 股` + (remaining ? ` · 余 ${units(remaining)} 股` : "")
      );
    return "";
  }
  // Booked fills move the opening balance once. A confirmed fill survives removal of its remainder.
  function scenario(s, ids, { batch = false, sizes = s.signalShares, audit = null, leg = false } = {}) {
    const include = new Set(ids);
    if (batch) for (const i of Object.keys(s.signalExecutedFact)) include.add(+i);
    const amounts = {},
      orders = [];
    for (const i of include) {
      const { booked, qty, px, fixed } = plan(s, i);
      const shares = ids.includes(i) ? (sizes[i] ?? D.signals[i].shares) - booked : fixed;
      const priced = i === audit ? qty : fixed;
      const estimate = leg && i === audit ? 0 : Math.max(0, shares - priced);
      amounts[i] = Math.round(priced * px) + Math.round(estimate * quote(s, i));
      const sig = D.signals[i];
      const risk = D.computeSignalRisk(
        sig,
        s.sessionMode === "live",
        priced + estimate,
        priced ? px : quote(s, i),
      );
      orders.push({ i, sig, risk, amount: amounts[i], fixed, priced, estimate, selected: ids.includes(i) });
    }
    return {
      ...D.computeScenario([...include], s.sessionMode === "live", sizes, s.fillsByPlan, amounts),
      orders,
    };
  }
  const batchScenario = (s, ids, sizes) => scenario(s, ids, { batch: true, sizes });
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

  function work(s, id) {
    const candidate = D.screenerRows.find((r) => r.id === id && r.status === "new");
    const i = D.signals.findIndex((r) => r.id === id);
    const historical = s.sessionMode === "hist";
    const dual = !!candidate && !historical && i >= 0;
    const observe =
      !historical &&
      !!candidate &&
      (i < 0 || (s.chartWork ?? (s.returnRoute === "screener" ? "candidate" : "plan")) === "candidate");
    return { i, dual, observe, candidate, live: s.sessionMode === "live" };
  }
  function marketQuote(s, inst) {
    if (s.sessionMode !== "eod" || inst.badge === "halt") return inst;
    return { ...inst, live: inst.close, chg: 100 * (inst.close / inst.prevClose - 1) };
  }
  function chartModel(s) {
    const inst = marketQuote(s, D.getInstrument(s.chartSymbol));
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
    const { observe, candidate } = work(s, inst.id);
    if (observe)
      return {
        ...inst,
        planLabel: "观察",
        notePin: `排名 ${candidate.prevRank} → ${candidate.rank}　·　${candidate.hitReason}`,
        mineNote: "候选观察线 " + price(inst.planEntry),
      };
    const state = planState(s, idx);
    if (state) {
      const fill = s.signalExecutedFact[idx];
      return {
        ...inst,
        state: progress(s, idx) || state,
        status: state,
        planLabel: "原计划",
        planEntry: signal.planPrice,
        mineNote: "原" + (signal.side === "sell" ? "退出" : "买入") + "计划 " + price(signal.planPrice),
        notePin: fill
          ? `${state} · 本笔 ${fill.shares.toLocaleString()} 股 × ${price(fill.price)} 元`
          : s.vetoedSignals[idx]
            ? "已否决"
            : progress(s, idx),
      };
    }
    if (s.returnRoute === "watchlist")
      return {
        ...inst,
        planEntry: D.watchlist.find((x) => x.id === inst.id)?.entry ?? inst.planEntry,
        planLabel: "入场",
      };
    if ((s.returnRoute === "signals" || s.chartWork === "plan") && signal) {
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
  const studyId = ({ preset, period, stress, failures }) =>
    ["draft", preset, stress ? "stress" : "full", period ? "pair" : failures ? "2of3" : "3of3"].join("-");
  const scopeName = ({ period, failures }) =>
    period ? "倒挂 2 个月" : failures ? "仅验证失效月 2 / 3" : "全部急跌月 3 / 3";
  const crashMonths = D.factorMonths.flatMap((m, i) => (m.regime === "crash" ? [i] : []));
  const icText = (n) => (n >= 0 ? "+" : "−") + Math.abs(n).toFixed(2);
  const observationName = (month, stress) => {
    const m = D.factorMonths[month];
    if (!m) return "未指定观察月";
    return `观察月 20${m.m} · ${regimeNames[m.regime]}${stress && [9, 12].includes(month) ? " · 本次已剔除" : ""}`;
  };
  const inversionGap = (i) => (D.factorMonths[i].q4 - D.factorMonths[i].q5).toFixed(3);
  const distance = (n) => (n > 0 ? "+" : n < 0 ? "−" : "") + Math.abs(n).toFixed(1) + "%";
  function holdings(s) {
    const positions = [...D.holdings];
    if (s.sessionMode !== "hist" && recorded(s, 0)) {
      const inst = D.getInstrument(D.signals[0].id);
      positions.push({
        ...inst,
        shares: 0,
        cost: s.fillsByPlan[0][0].price,
        dayPnl: 0,
        riskRank: 9,
        riskLevel: "ok",
      });
    }
    return positions
      .map((h) => {
        const i = D.signals.findIndex((sig) => sig.id === h.id);
        if (i < 0 || s.sessionMode === "hist" || !recorded(s, i)) return h;
        const shares = h.shares + recorded(s, i) * (D.signals[i].side === "sell" ? -1 : 1);
        const cost =
          D.signals[i].side === "buy"
            ? (h.shares * h.cost + s.fillsByPlan[i].reduce((n, p) => n + p.shares * p.price, 0)) / shares
            : h.cost;
        const dayPnl =
          h.dayPnl +
          s.fillsByPlan[i].reduce(
            (n, p) => n + Math.round(p.shares * (h.live - p.price)) * (D.signals[i].side === "sell" ? -1 : 1),
            0,
          );
        return {
          ...h,
          shares,
          cost,
          dayPnl,
          val: Math.round(shares * h.live),
          risk1r: Math.max(0, Math.round(shares * (h.live - h.stop))),
        };
      })
      .filter((h) => h.shares > 0)
      .sort((a, b) => (s.todaySort === "risk" ? a.riskRank - b.riskRank : b.dayPnl - a.dayPnl));
  }
  return {
    validTime,
    timeIssue,
    validPrice,
    plan,
    progress,
    scenario,
    batchScenario,
    quote,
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
    scopeName,
    crashMonths,
    icText,
    observationName,
    actualTf,
    replayTime,
    distance,
    holdings,
    work,
    chartModel,
    marketQuote,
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
