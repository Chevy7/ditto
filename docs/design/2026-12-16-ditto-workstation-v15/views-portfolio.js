window.VIEWS_PORTFOLIO = (function () {
  const D = window.DITTO_DATA;
  const fmtP = (v) => (v >= 10 ? v.toFixed(2) : v.toFixed(3));
  const fmtY = (v) => {
    const value = Math.abs(Math.round(v * 100) / 100);
    return (
      (v < 0 ? "−¥" : "¥") +
      value.toLocaleString("en-US", { minimumFractionDigits: Number.isInteger(value) ? 0 : 2 })
    );
  };

  const budgetLabel = (r) =>
    r.draftPct === 1 && r.draftRisk !== r.budgetYuan
      ? ((100 * r.draftRisk) / D.EQUITY_LIVE).toFixed(4).replace(/0$/, "")
      : r.draftPct.toFixed(2);

  // The confirmation and the resulting batch share the same budget and sector checks.
  function checks(b) {
    const orders = [...b.orders].sort((a, b) => a.i - b.i);
    const sectors = b.sectorLimits.filter((row) => orders.some(({ sig }) => sig.sector === row.sector));
    const breaches = sectors.filter((row) => row.breached);
    const buys = orders.filter(({ sig }) => sig.side === "buy");
    const over = buys.filter(({ risk }) => risk.overBudget);
    return {
      orders,
      sectors,
      breaches,
      buys,
      over,
      conflicts: breaches.length + over.length + Number(!b.cashOk),
    };
  }

  function undoVeto(S, i) {
    const { reason, restore } = S.vetoedSignals[i];
    const sig = D.signals[i];
    const reinstated = restore && DECISION.batchScenario(S, restore);
    const summary = restore
      ? `恢复后现金 ${fmtY(reinstated.postCash)}　·　${checks(reinstated).conflicts} 项超限`
      : `当前 ${S.batchSelected.length} 笔选择不变`;
    return `<div class="undo-veto num" role="status">
      <div class="duo"><b>已否决${sig.name}${sig.side === "sell" ? "退出" : "买入"}　<small>${reason}</small></b>
        <button class="btn-link" data-action="undoVetoSignal" data-idx="${i}">${restore ? "撤销否决，恢复原 " + restore.length + " 笔" : "撤销否决，恢复待复核（不勾选）"}</button></div>
      <div class="c-2">${summary}</div></div>`;
  }

  // The same selection, quantities and price basis determine every endpoint, including zero.
  function cashScale(S, ids, before) {
    const rows = ids.map((i) => {
      const rest = ids.filter((j) => j !== i);
      const balance = DECISION.batchScenario(S, rest);
      return { i, rest, balance };
    });
    const values = [0, before, ...rows.map((x) => x.balance.postCash)];
    const lo = Math.min(...values);
    const span = Math.max(...values) - lo || 1;
    const x = (v) => 10 + ((v - lo) * 280) / span;
    return { rows, x, before };
  }

  function cashDistance({ x, before }, after, compact = false) {
    const a = x(before),
      b = x(after),
      zero = x(0);
    const delta = after - before;
    const label = delta ? (delta < 0 ? "少回笼 " : "少支出 ") + fmtY(Math.abs(delta)) : "本批变化 ¥0";
    const color = after < 0 ? "warn" : "steel";
    const bar = (end, y, tone) =>
      `<rect x="${Math.min(zero, end)}" y="${y}" width="${Math.abs(end - zero)}" height="4" fill="var(--${tone})"/>`;
    return `<div class="cash-delta num" role="img" aria-label="可用现金从 ${fmtY(before)} 到 ${fmtY(after)}，${label}">
      ${compact ? "" : `<span>当前 ${fmtY(before)}<b>${label}</b></span>`}
      <div class="balance-axis" aria-hidden="true">
      <svg viewBox="0 0 300 44" preserveAspectRatio="none">
        <path class="origin" d="M${zero} 0V44" stroke="var(--ink-3)" stroke-dasharray="2 2"/>
        ${
          compact
            ? `<path d="M10 22H290" stroke="var(--bd-strong)"/>
          <path d="M${a} 6V38" stroke="var(--ink-2)" stroke-width="2"/>
          <path class="difference" d="M${a} 22H${b}" stroke="var(--${color})" stroke-width="5"/>`
            : `${bar(a, 5, "ink-3")}${bar(b, 34, color)}
          <path class="difference" d="M${a} 2V21H${b}V33" stroke="var(--${color})" stroke-width="1.6" fill="none"/>`
        }
      </svg>
      <i class="${compact || Math.abs(b - zero) < 8 ? "end-tick" : ""}" style="left:${b / 3}%;top:${compact ? 50 : (100 * 36) / 44}%;background:var(--${color})"></i></div>
    </div>`;
  }

  function cashOptions(S, b) {
    const scale = cashScale(S, S.batchSelected, b.postCash);
    const origin = scale.x(0) / 3;
    const current = scale.x(b.postCash) / 3;
    return `<div class="batch-head duo"><h2>逐笔比较</h2>
        <button data-action="compareCash" class="btn-link">返回 ${scale.rows.length} 笔核对</button></div>
      <div class="batch-body num cash-options">
        <div class="duo"><span>计入所选 ${scale.rows.length} 笔及已确认成交</span><strong class="${b.cashOk ? "" : "c-warn"}">${b.cashOk ? "可用 " : "缺口 "}${fmtY(Math.abs(b.postCash))}</strong></div>
        <div class="option-labels"><span>暂不计入</span><span class="money-axis" style="--origin:${origin}%;--current:${current}%">
          <span>¥0</span><b class="${Math.abs(origin - current) < 28 ? "offset" : ""}">当前 ${fmtY(b.postCash)}</b></span><span>比较后可用</span></div>
        ${scale.rows
          .map(({ i, rest, balance }) => {
            const sig = D.signals[i];
            const diff = balance.postCash - b.postCash;
            const { conflicts } = checks(balance);
            const { fixed, booked, remaining, total } = DECISION.plan(S, i);
            const part = fixed || booked;
            if (!remaining)
              return `<button data-compare-order="${i}" class="fixed-row">
              <span><b>${sig.name}</b><small>${booked ? "已登记 " + booked + " 股 · 余量已确认" : "已全部确认 " + total.toLocaleString() + " 股"}</small></span>
              <span>无可移除余量</span><b class="c-steel">查看记录 →</b></button>`;
            return `<button data-compare-order="${i}" class="${part ? "fixed-part" : ""}">
            <span><b>${sig.name}</b><small>${part ? "暂不计入余下" : sig.side === "sell" ? "退出" : "买入"} ${remaining.toLocaleString()} 股</small>
            ${part ? `<small class="c-steel">${fixed ? "已确认 " + fixed : "已登记 " + booked} 股固定</small>` : ""}</span>
            <span class="option-diff ${balance.cashOk ? "c-steel" : "c-warn"}">${diff > 0 ? "+" : ""}${fmtY(diff)}${cashDistance(scale, balance.postCash, true)}</span>
            <span><b class="${balance.cashOk ? "" : "c-warn"}">${balance.cashOk ? "可用 " + fmtY(balance.postCash) : "缺口 " + fmtY(-balance.postCash)}</b><small class="${conflicts ? "over-limit" : ""}">${conflicts ? conflicts + " 项超限" : "无超限"}</small></span>
          </button>`;
          })
          .join("")}
        <div class="cash-legend">
        <span>虚线为零，长刻线为当前现金，短刻线为余款。</span></div>
      </div>`;
  }

  function vetoPanel(S, i, included, fromBatch) {
    const sig = D.signals[i];
    const sell = sig.side === "sell";
    const side = sell ? "退出" : "买入";
    const qty = (S.signalShares[i] ?? sig.shares).toLocaleString();
    const outside = fromBatch && !included;
    const separate =
      !fromBatch && !included && S.batchSelected.length ? DECISION.batchScenario(S, S.batchSelected) : null;
    const ids = included || fromBatch ? S.batchSelected : [i];
    const remaining = ids.filter((id) => id !== i);
    const scenario = (list) => {
      const b = DECISION.batchScenario(S, list);
      return { ...b, ...checks(b), sector: b.sectorLimits.find((x) => x.sector === sig.sector) };
    };
    const now = scenario(ids),
      after = scenario(remaining);
    const r = after.sector;
    const amount = Math.abs(now.postCash - after.postCash);
    const gap = !after.cashOk;
    const count = included ? remaining.length : S.batchSelected.length;
    const next = included || fromBatch ? (count ? "，返回 " + count + " 笔核对" : "，返回批量") : "计划";
    const context = outside
      ? `本笔未勾选。只记录对${sig.name}的否决，所选 ${count} 笔不变。`
      : included
        ? after.orders
            .map(({ sig, risk }) => sig.name + " " + risk.shares.toLocaleString() + " 股")
            .join("　·　") || "本批不再有待执行计划"
        : "仅对照单笔计划与当前实盘。";
    const issues = [
      ...after.breaches.map((x) => x.sector + "超 " + (x.postPct - x.lim).toFixed(1) + " 个百分点"),
      ...after.over.map(({ sig, risk }) => sig.name + "超 " + fmtY(risk.overYuan)),
      ...(gap ? ["现金不足"] : []),
    ];
    const note = after.conflicts
      ? (after.conflicts > now.conflicts ? "新增" : "仍有") +
        (after.conflicts > now.conflicts ? after.conflicts - now.conflicts : after.conflicts) +
        " 项超限"
      : now.conflicts
        ? "原 " + now.conflicts + " 项均解除"
        : "均在限额内";
    const solo = outside && scenario([i]);
    const actual = outside && scenario([]);
    const buyReasons = ["竞价跳空追高", "行业仓位超限", "临近解禁"];
    const exitReasons = ["流动性偏紧", "等待价格回到计划区间", "已有替代计划"];
    const main = sell ? exitReasons : buyReasons;
    const more = sell ? ["暂缓退出", "等待事件落地", "调整退出节奏"] : exitReasons;
    const picked = S.vetoReason;
    const primary = more.includes(picked) ? [...main.slice(0, 2), picked] : main;
    const secondary = [...main, ...more].filter((x) => !primary.includes(x));
    const reasons = (items) =>
      items
        .map(
          (reason) =>
            `<button class="btn btn-subtle" aria-pressed="${picked === reason}" data-reason="${reason}">${reason}</button>`,
        )
        .join("");
    const row = (label, before, result, effect, alert = false) =>
      `<tr${alert ? ' class="at-limit"' : ""}><th scope="row">${label}</th><td>${before}</td><td>${result}</td><td>${effect}</td></tr>`;
    return `<div class="veto-preview num">
      <h3>${outside ? `否决${sig.name}${side}，仍核对原 ${count} 笔` : `否决${side}，${sell ? "保留" : "不再买入"}${sig.name} ${qty} 股`}</h3>
      <div class="veto-context">${included && count ? "余下 " + count + " 笔　" : ""}${context}
      ${separate ? `<b class="other-batch ${separate.cashOk ? "c-2" : "c-warn"}">原 ${S.batchSelected.length} 笔勾选不变，${separate.cashOk ? "仍余 " + fmtY(separate.postCash) : "仍缺 " + fmtY(-separate.postCash)}</b>` : ""}</div>
      <div class="veto-result ${gap ? "deficit" : ""}" role="status">
        <div><span>${included || fromBatch ? (outside ? "所选 " : "余下 ") + count + " 笔 · " : ""}${gap ? (now.cashOk ? "新增现金缺口" : "现金缺口") : "可用现金"}${outside ? "不变" : ""}</span>
          <strong>${fmtY(Math.abs(after.postCash))}</strong></div>
        ${
          outside
            ? `<div class="unchanged">
          <div class="duo"><span>本批变化</span><b>¥0</b></div>
          <div class="duo"><span>预计可用现金</span><b>${fmtY(after.postCash)}</b></div>
        </div>`
            : cashDistance(cashScale(S, ids, now.postCash), after.postCash)
        }
        <div class="veto-limits ${after.conflicts ? "c-warn" : ""}"><b>${after.conflicts ? (outside || after.conflicts <= now.conflicts ? "仍有 " : "共 ") + after.conflicts + " 项超限" : note}</b><span>${issues.join("　·　")}</span></div>
      </div>
      ${
        outside
          ? `<div class="duo solo-label"><b>单笔假设 · ${sig.name}</b><small>不计入所选 ${count} 笔</small></div>
      <table class="veto-table solo" aria-label="单笔假设">
        <thead><tr><th>仅看本笔</th><th>单独${side}</th><th>维持原持仓</th><th>本批变化</th></tr></thead>
        <tbody>
        ${row(sell ? "退出回笼" : "买入支出", fmtY(sell ? solo.sellAmt : solo.buyAmt), "¥0", "¥0")}
        ${row("可用现金", fmtY(solo.postCash), fmtY(actual.postCash), "¥0")}
        ${row(r.sector + "占比", solo.sector.postPct.toFixed(1) + "%", actual.sector.postPct.toFixed(1) + "%", "0 个百分点")}
        </tbody>
      </table>`
          : `<table class="veto-table" aria-label="否决前后对照">
        <thead><tr><th>核对项目</th><th>${included ? "当前 " + ids.length + " 笔" : "执行单笔"}</th>
        <th>${included ? "否决后 " + count + " 笔" : "否决后"}</th><th>对组合的影响</th></tr></thead>
        <tbody>
        ${row(sell ? "退出回笼" : "买入支出", fmtY(sell ? now.sellAmt : now.buyAmt), fmtY(sell ? after.sellAmt : after.buyAmt), "减少 " + fmtY(amount))}
        ${row("预计可用现金", fmtY(now.postCash), fmtY(after.postCash), gap ? "缺口 " + fmtY(-after.postCash) : now.cashOk ? "余额充足" : "缺口已消除", gap)}
        ${row(r.sector + "占比 <small>上限 " + r.lim + "%</small>", now.sector.postPct.toFixed(1) + "%", r.postPct.toFixed(1) + "%", r.breached ? "超出 " + (r.postPct - r.lim).toFixed(1) + " 个百分点" : "限额内")}
        ${row("超限项目", now.conflicts + " 项", after.conflicts + " 项", note)}
        </tbody>
      </table>`
      }
      <div class="duo reason-heading"><b>否决理由</b><small>写入本次复盘手记</small></div>
      <div class="reasons">${reasons(primary)}
        <button class="btn-link" aria-expanded="${S.moreReasons}" data-action="moreReasons">${S.moreReasons ? "收起" : "其他原因"}</button>
      </div>
      ${S.moreReasons ? `<div class="reasons secondary-reasons">${reasons(secondary)}</div>` : ""}
      <footer><div class="actions">
        <button class="btn btn-subtle" data-action="cancelVeto">${fromBatch || included ? "返回，不改 " + ids.length + " 笔" : "返回，不否决"}</button>
        <button class="btn btn-primary" data-confirm-veto="${picked}" ${picked ? "" : "disabled"}>${outside ? "记录否决" : "否决" + side}${next}</button>
      </div><small>只更新待复核计划，实盘账本保持不变。</small></footer>
    </div>`;
  }

  function fillLog(S, idx) {
    const parts = S.fillsByPlan[idx] || [];
    const sig = D.signals[idx];
    const { booked, total, fixed } = DECISION.plan(S, idx);
    if (!parts.length) return "";
    return `<div class="fill-log num">
      ${parts
        .map(
          (part, j) => `<div class="duo">
        <span>第 ${j + 1} 笔　${part.time}</span><b>${sig.side === "sell" ? "卖出" : "买入"} ${part.shares.toLocaleString()} 股 × ${fmtP(part.price)} 元</b>
        ${
          j < parts.length - 1
            ? ""
            : fixed
              ? `<span class="c-warn">请先处理第 ${j + 2} 笔确认</span>`
              : `<button class="btn-link undo-part" data-action="undoCommitSignal" data-idx="${idx}">撤销第 ${j + 1} 笔登记 · ${part.shares} 股<small>撤销后累计 ${booked - part.shares} 股</small></button>`
        }
      </div>`,
        )
        .join("")}
      <div class="duo"><b>累计已登记 ${booked.toLocaleString()} 股</b><span>${booked === total ? "全部登记完成" : "当前剩余 " + (total - booked) + " 股"}</span></div>
    </div>`;
  }

  function renderSignals(S) {
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const sigIdx = S.selectedSignal;
    const sig = D.signals[sigIdx] || D.signals[0];
    const overrideSh = S.signalShares[sigIdx] != null ? S.signalShares[sigIdx] : sig.shares;
    const draft = DECISION.plan(S, sigIdx);
    const risk = D.computeSignalRisk(sig, live, overrideSh, draft.px);
    const singleScen = DECISION.scenario(S, [sigIdx], { audit: sigIdx });
    const batchScen = DECISION.batchScenario(S, S.batchSelected);
    const committed = S.committedSignals[sigIdx];
    const vetoed = S.vetoedSignals[sigIdx];
    const isSell = sig.side === "sell";
    const isBlocked = sig.auctionVerdict === "blocked_limit_or_halt";
    const fact = S.signalExecutedFact[sigIdx];
    const recorded = DECISION.recorded(S, sigIdx);
    const state = DECISION.planState(S, sigIdx);

    const fromBatch = S.returnRoute === "signals" && S.returnLabel === "批量";
    const included = S.batchSelected.includes(sigIdx);
    const compare = included && S.batchSelected.length > 1;
    const pendingCnt = DECISION.pending(S);
    const doneCnt = 12 + Object.keys(S.committedSignals).length;
    const vetoCnt = 4 + Object.keys(S.vetoedSignals).length;

    const batch = S.sigLayout === "batch";
    function groupStatus() {
      const { breaches: otherLimits, over } = checks(batchScen);
      const issues = otherLimits.map((r) => `${r.sector}超出 ${(r.postPct - r.lim).toFixed(1)} 个百分点`);
      for (const { sig, risk } of over) issues.push(`${sig.name}单笔超出 ${fmtY(risk.overYuan)}`);
      if (!batchScen.cashOk) issues.push("现金缺口 " + fmtY(-batchScen.postCash));
      return `<div class="group-status num">
        <div class="duo"><b>所选 ${S.batchSelected.length} 笔合计</b><span>预计现金　<b>${fmtY(batchScen.postCash)}</b></span></div>
        <div class="${issues.length ? "c-warn" : "c-2"}">${issues.join("　·　") || "行业和单笔风险均在限额内"}</div>
      </div>`;
    }
    const ratioCols =
      S.sigLayout === "browse" ? "62fr 38fr" : S.sigLayout === "batch" ? "59fr 41fr" : "48fr 52fr";

    return `
      <div class="dyn-split inbox" style="grid-template-columns:${ratioCols}">
        <section class="hair-r" style="display:flex;flex-direction:column;min-height:0;overflow-y:auto">
          <div class="hair-b" style="padding:13px 20px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
            <div style="display:flex;align-items:center;gap:10px">
              ${S.returnRoute ? `<button class="btn-link" data-action="returnBack">← 返回${S.returnLabel || ""}</button>` : ""}
              <h1 class="disp" style="font-size:19px;font-weight:600">次日信号</h1>
              <span class="sec-meta num">${hist ? "2026-05-20 收盘" : `待复核 ${pendingCnt} · 已录 ${doneCnt} · 否决 ${vetoCnt}`}</span>
            </div>
            <div class="seg" title="信号处理方式">
              <button class="${S.sigLayout === "browse" ? "active" : ""}" data-sig-layout="browse">浏览 </button>
              <button class="${S.sigLayout === "audit" ? "active" : ""}" data-sig-layout="audit">核对 </button>
              <button class="${S.sigLayout === "batch" ? "active" : ""}" data-sig-layout="batch">批量 </button>
            </div>
          </div>

          ${
            hist
              ? `
            <div class="alert-ribbon">
              <div><b class="c-warn">历史快照 · 2026-05-20 收盘</b>　账本与计划只读，不能登记或否决。</div>
              <button class="btn btn-subtle btn-sm" data-set-session="live">切回实时</button>
            </div>
          `
              : ""
          }

          <div style="padding:4px 8px">
            <table class="dt ${batch ? "batch-table" : ""}">
              <thead>
                <tr>
                  <th style="width:32px">选择</th>
                  <th>${hist ? "标的" : "标的 · 实盘 → 模型目标"}</th>
                  <th>${hist ? "当日记录" : "建议"}</th>
                  <th class="r">${hist ? "快照收盘" : live ? "现价 / 跳空" : "收盘 / 涨跌"}</th>
                  ${batch && !hist ? '<th class="r">数量（股）</th><th class="r">现金变动</th>' : S.sigLayout !== "audit" && !hist ? "<th>预检</th>" : ""}
                </tr>
              </thead>
              <tbody>
                ${D.signals
                  .map((r, i) => {
                    const pct = live ? r.chg : DECISION.marketQuote(S, D.getInstrument(r.id)).chg;
                    const chk = S.batchSelected.includes(i);
                    const disabled =
                      hist ||
                      r.auctionVerdict === "blocked_limit_or_halt" ||
                      !!S.committedSignals[i] ||
                      !!S.vetoedSignals[i];
                    const { total, booked, fixed, remaining } = DECISION.plan(S, i);
                    const qty = total - booked;
                    const detail = DECISION.progress(S, i);
                    const flow =
                      Math.round((S.signalExecutedFact[i]?.price ?? 0) * fixed) +
                      (chk ? Math.round(remaining * DECISION.quote(S, i)) : 0);
                    return `
                    <tr tabindex="-1" class="${i === sigIdx ? "sel" : ""}" aria-current="${S.sigLayout === "batch" && i === sigIdx}" data-select-signal="${i}" style="${hist ? "opacity:0.75" : ""}">
                      <td>${fixed && !remaining && !hist ? '<b class="fixed-mark">固定</b>' : `<input type="checkbox" aria-label="勾选 ${r.name}${fixed ? "余下 " + remaining + " 股" : ""}" ${chk && !disabled ? "checked" : ""} ${disabled ? "disabled" : ""} data-batch-idx="${i}">`}</td>
                      <td>
                        <div style="font-weight:500">${r.name} <span class="num c-3">${r.id.slice(0, 6)}</span>
                          ${!detail && DECISION.planState(S, i) ? `<span class="plan-state">${DECISION.planState(S, i)}</span>` : ""}
                        </div>
                        <div class="num ${detail ? "c-steel" : "c-3"}" style="font-size:${detail ? 13 : 12}px">${hist ? "历史快照" : detail || r.wManual + " → " + r.wModel}</div>
                      </td>
                      <td><span class="stamp stamp-${r.actType === "neutral" ? "neutral" : "steel"}">${hist ? r.histCompliance.split(" ").slice(1).join(" ") : DECISION.planState(S, i) ? "原计划 · " + (r.side === "sell" ? "退出" : "买入") : r.action}</span></td>
                      <td class="r num">
                        ${
                          hist
                            ? fmtP(r.close * 0.89)
                            : r.auctionVerdict === "blocked_limit_or_halt"
                              ? `<b class="c-warn">无报价</b><div class="c-3">昨收 ${fmtP(r.close)}</div>`
                              : `
                        <span style="font-weight:500">${fmtP(live ? r.live : r.close)}</span>
                        <div class="${pct >= 0 ? "c-up" : "c-down"}" style="font-size:12px">${live ? r.gapAtr : `${pct >= 0 ? "+" : "−"}${Math.abs(pct).toFixed(2)}%`}</div>`
                        }
                      </td>
                      ${
                        batch && !hist
                          ? `<td class="r num ${total !== r.shares ? "c-steel" : "c-2"}">${disabled ? "—" : (chk ? qty : fixed || qty).toLocaleString()}${total !== r.shares ? '<div class="c-3">已缩量</div>' : ""}</td>
                           <td class="r num">${
                             disabled
                               ? `<span class="c-3">${DECISION.planState(S, i) || "停牌"}</span>`
                               : chk || fixed
                                 ? `<b>${r.side === "sell" ? "+" : "−"}${fmtY(flow)}</b>`
                                 : '<span class="c-3">未计入</span>'
                           }</td>`
                          : S.sigLayout === "audit" || hist
                            ? ""
                            : `<td class="${r.auctionVerdict !== "executable" ? "c-warn" : "c-3"}">${hist ? r.histCompliance : r.auctionLabel}</td>`
                      }
                    </tr>
                  `;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>

          ${batch && !hist && S.lastVeto != null ? undoVeto(S, S.lastVeto) : ""}
          ${batch && !hist && (S.batchSelected.length || Object.keys(S.signalExecutedFact).length) ? cashLedger(batchScen) : ""}
          ${!batch && fromBatch && !hist && S.batchSelected.length ? groupStatus() : ""}
        </section>
        <aside class="pane-sub sig-panel ${S.vetoOpen ? "veto-mode" : ""} ${batch && !hist && S.batchSelected.length ? "batch-summary" : ""} ${fromBatch && !batch ? "from-batch" : ""}" aria-live="polite">
          ${S.sigLayout === "batch" ? batchPanel(S, batchScen) : S.sigLayout === "browse" ? browsePanel(S) : audit()}
        </aside>
      </div>`;

    function audit() {
      const sector = singleScen.sectorLimits.find((r) => r.sector === sig.sector);
      const cut = overrideSh !== sig.shares;
      const delta = (x, y, n = 0) =>
        x === y
          ? "—"
          : (y > x ? "+" : "−") +
            Math.abs(y - x).toLocaleString("en-US", { minimumFractionDigits: n, maximumFractionDigits: n });
      const px = sig.live < 10 ? 3 : 2;
      const row = (title, a, b, n = 0, unit = "") =>
        `<tr><th>${title}</th>${[a, b].map((v) => `<td>${v.toLocaleString("en-US", { minimumFractionDigits: n, maximumFractionDigits: n })}${unit}</td>`).join("")}<td>${delta(a, b, n)}${a === b ? "" : unit}</td></tr>`;
      const heading = `<div class="duo"><h2>${sig.name} <small>${sig.id}　${hist ? "归档" : state || sig.action}</small></h2>
        <button class="btn-link" data-open-inst="${sig.id}" data-open-tf="15m">看图 ↗</button></div>`;
      if (hist) return heading + `<p>${sig.histCompliance}</p>`;
      if (isBlocked)
        return (
          heading +
          `<div class="blocked-plan num">
        <h3 class="c-warn">重大事项停牌 · 无报价</h3>
        <p>原计划已拦截，本笔不占用资金。复牌后需重新核对。</p>
        <div class="duo"><b>${sig.source} · 原买入计划</b><b>${fmtP(sig.planPrice)} 元</b></div>
        <div class="duo"><span>计划止损 ${fmtP(sig.stop)}</span><span>目标 ${fmtP(sig.target)}</span></div>
        <div class="duo"><span>模型目标 ${sig.wModel}</span><span>可执行 0 股</span></div>
      </div>`
        );
      if (vetoed)
        return (
          heading +
          undoVeto(S, sigIdx) +
          '<button class="btn btn-subtle" data-action="nextPendingSignal">下一笔 →</button>'
        );
      const side = isSell ? "卖出" : "买入";
      const { qty, remaining: pending, px: price } = draft;
      const time = S.times[sigIdx] ?? sig.executedAtDefault;
      const fills = fillLog(S, sigIdx);
      if (committed)
        return (
          heading +
          `<div class="reading"><h3>登记完成</h3><p>实盘主账本 · 模拟　${committed.entryId}</p>${fills}</div>
          <button class="btn btn-primary" data-action="nextPendingSignal">下一笔 →</button>`
        );
      const units = qty.toLocaleString() + " 股";
      const input = S.prices[sigIdx] ?? fmtP(price);
      const valid = DECISION.validPrice(input, sigIdx);
      const qtyField =
        isSell && !fact
          ? `<label>本笔卖出　<select class="field" data-exit-qty aria-label="本笔卖出股数">
        ${Array.from({ length: pending / 100 }, (_, j) => pending - j * 100)
          .map(
            (q) =>
              `<option value="${q}" ${qty === q ? "selected" : ""}>${q} 股${q === overrideSh ? " · 整笔" : q === pending ? " · 余量" : " · 分笔"}</option>`,
          )
          .join("")}
        </select></label>`
          : `<b>本笔${side} ${units}</b>`;
      const checkbox = `<label class="fact-label"><input type="checkbox" data-action="toggleExecutedFact" data-idx="${sigIdx}" ${fact ? "checked" : valid ? "" : "disabled"}> 已实际${side} ${units}</label>`;
      const lockedPrice = `<b>×　¥${fmtP(price)}</b>`;
      const priceField = `<label class="trade-price">成交价　<input class="field num" inputmode="decimal" value="${D.escape(input)}" data-price-input required aria-label="本笔成交价" aria-invalid="${!valid}"> 元</label>
        <span class="c-3" data-price-note>${valid ? (S.prices[sigIdx] != null ? "按成交单更正" : "试算价带入，按成交单核对") : "价格无效，暂按参考价"}</span>`;
      const remainingText = pending ? "余 " + pending + " 股待核" : "已全部确认";
      const issue = DECISION.timeIssue(S, time);
      const registration = fact
        ? `<section class="registration num">
        <div class="duo"><b>已成交，待登记</b><span>${sig.name} · 12-15</span></div>
        <div class="duo fact-check"><div>${checkbox}　${lockedPrice}</div>
          <label>成交时刻　<input class="field num" required data-time="${sigIdx}" aria-describedby="time-error" aria-invalid="${!!issue}" aria-label="成交时刻" placeholder="时:分:秒" maxlength="8" value="${D.escape(time)}"></label></div>
        ${isSell ? `<div class="fill-balance">已登记 ${recorded} 股　·　本笔 ${qty} 股回笼 ${fmtY(qty * price)}　·　${remainingText}</div>` : ""}
        <div class="duo registration-actions"><button class="btn btn-primary" data-action="commitSignal" ${issue ? "disabled" : ""}>登记${sig.name}${side} ${units}</button>
        <button class="btn-link c-warn" data-action="fixTime" id="time-error" ${issue ? "" : "hidden"}>${issue} · 更正</button>
        <button class="btn-link" data-action="withdrawFact">撤回本笔确认</button></div></section>`
        : `<div class="entry-line num duo exit-plan">${qtyField}${priceField}</div>
        <div class="duo fact-check"><div>${checkbox}，核对成交时刻</div>
        <span>${isSell ? `本笔回笼 <b data-leg-amount>${valid ? fmtY(qty * price) : "—"}</b>　·　登记后还剩 ${pending - qty} 股` : "确认后按成交单登记"}</span></div>
        <div class="duo register-preview">${recorded ? "<span>第 " + ((S.fillsByPlan[sigIdx]?.length || 0) + 1) + " 笔 · 待核对</span>" : '<button class="btn btn-subtle" data-action="openVeto">否决计划 (V)</button>'}
        <button class="btn btn-primary" data-action="commitSignal" disabled>登记${sig.name}${side} ${units}</button></div>`;
      function exposure() {
        const others = S.batchSelected.filter((i) => i !== sigIdx);
        const describe = (i) => {
          const x = D.signals[i];
          return (
            x.name +
            (x.side === "sell" ? "退出" : "买入") +
            " " +
            (S.signalShares[i] ?? x.shares).toLocaleString() +
            " 股"
          );
        };
        const canResize = sig.resized1RShares < sig.shares && (risk.overBudget || cut);
        const sizes = canResize ? [sig.shares, sig.resized1RShares] : [overrideSh];
        const scope = (ids, label, detail) => {
          const find = (scen) => scen.sectorLimits.find((x) => x.sector === sector.sector);
          const cells = sizes.map((qty) => {
            const row = find(DECISION.batchScenario(S, ids, { ...S.signalShares, [sigIdx]: qty }));
            return `<td class="${qty === overrideSh ? "current-size" : ""}">${row.postPct.toFixed(1)}%</td>`;
          });
          const after = find(ids.length === 1 ? singleScen : batchScen);
          const elsewhere =
            ids.length > 1 &&
            batchScen.sectorLimits.find((row) => row.breached && row.sector !== sector.sector);
          return `<tr><th>${label}<small>${detail}</small></th>
            ${cells.join("")}
            <td class="${after.breached ? "c-warn" : "c-2"}">${after.breached ? "超出 " + (after.postPct - sector.lim).toFixed(1) + " 个百分点" : elsewhere ? sector.sector + "在限额内<small class='c-warn'>另有" + elsewhere.sector + "超限</small>" : "限额内"}</td></tr>`;
        };
        return `<table class="scopes num"><thead><tr><th>${sector.sector}占比 · 上限 ${sector.lim}%</th>
          ${sizes.map((qty) => `<th class="${qty === overrideSh ? "current-size" : ""}">${qty === overrideSh ? "当前" : cut ? "原量" : "缩至"} ${qty.toLocaleString()} 股</th>`).join("")}
          <th>当前试算</th></tr></thead><tbody>
          ${scope([sigIdx], (isSell ? "仅退出" : "仅买入") + sig.name, "不含" + others.map((i) => D.signals[i].name).join("、"))}
          ${scope(S.batchSelected, "所选 " + S.batchSelected.length + " 笔合计", "含" + (others.length > 1 ? others.map((i) => D.signals[i].name).join("、") : others.map(describe).join("、")))}
        </tbody></table>`;
      }
      if (S.vetoOpen && !fact) return heading + vetoPanel(S, sigIdx, included, fromBatch);
      const quotePanel = `<button class="acc-btn" data-toggle-acc="auction" aria-expanded="${S.sigAccAuction}">竞价与盘口　<span class="c-3">点差 ${sig.spreadBps} bp　·　占深度 ${sig.orderToDepthPct}%</span><span>${S.sigAccAuction ? "收起" : "展开"}</span></button>
        ${S.sigAccAuction ? `<p>${sig.auctionTrend}　·　量比 ${sig.auctionVolRatio}　·　五档买盘深度 ¥${sig.depth5Wan} 万　·　OBI ${sig.obi5}</p>` : ""}`;
      if (isSell) {
        const scale = Array.from(
          { length: overrideSh / 100 },
          (_, j) =>
            `<i class="${j < recorded / 100 ? "booked" : j < (recorded + (fact ? qty : 0)) / 100 ? "fixed" : !fact && j < (recorded + qty) / 100 ? "draft" : ""}"></i>`,
        ).join("");
        const net = DECISION.scenario(S, [sigIdx], { audit: sigIdx });
        return (
          heading +
          `<div data-estimate><section class="exit-summary num">
          <div class="duo"><h3>计划退出 ${overrideSh} 股</h3><span>12-15 计划　·　依据 12-14 收盘</span></div>
          <div class="duo"><span>计划价 ${fmtP(sig.planPrice)}　→　${live ? "盘口 10:35" : "收盘"} ${fmtP(DECISION.quote(S, sigIdx))} 元</span><span>整笔回笼 <b>${fmtY(net.sellAmt + (S.fillsByPlan[sigIdx] || []).reduce((sum, f) => sum + Math.round(f.price * f.shares), 0))}</b></span></div>
          <div class="share-scale" aria-hidden="true">${scale}</div>
          <div class="duo"><span>已登记 <b>${recorded} 股</b></span>
          <b class="c-steel">${fact ? "已确认 " + units + " · 待登记" : "拟登记 " + units}</b>
          <span>${fact ? remainingText : "当前剩余 " + pending + " 股"}</span></div>
        </section>${fills}
        <div class="duo adjust"><button class="btn-link" data-action="openRiskFromSignal" data-leg="part" ${valid ? "" : "disabled"}>本笔 ${qty} / 整笔 ${overrideSh} 股 · 对比影响 →</button>
        <button class="btn-link" data-action="openRiskFromSignal" data-leg="whole">整笔试算 ${fmtY(net.postCash)} →</button></div></div>
        ${
          fromBatch && !fact && !recorded
            ? `<div class="duo back-batch"><button class="btn btn-subtle" data-action="openVeto">否决信号 (V)</button>
        <button class="btn btn-subtle" data-action="registerSingle">去单笔登记</button>
        <button class="btn btn-primary return-quantity" data-action="returnBack">返回批量 · 保留原选择 →</button></div>`
            : registration
        }
        <div class="duo batch-shortcut"><span class="c-3">${fact || recorded ? "已登记和已确认成交固定" : "拟填数量只影响本笔预览"}</span>
        <button class="btn-link" data-action="comparePlan">逐笔比较 · ${D.signals.filter((r, i) => r.shares && !DECISION.done(S, i)).length} 笔计划 →</button></div>
        ${quotePanel}`
        );
      }
      const adjustable = !isSell && ((risk.overBudget && sig.resized1RShares < sig.shares) || cut);
      const originalQty = D.computeSignalRisk(sig, live, sig.shares, risk.draftPx);
      const proceeds = Math.round(risk.draftPx * overrideSh);
      const before = Math.round(risk.draftPx * sig.shares);
      const plan = Math.round(sig.planPrice * sig.shares);
      const basis = (label, first, samePx, now, digits = 0) => {
        const show = (v) =>
          v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
        return `<tr><th>${label}</th><td>${show(first)}</td><td>${show(samePx)}</td><td>${show(now)}</td>
          <td>${delta(first, now, digits)}</td><td>${delta(samePx, now, digits)}</td></tr>`;
      };
      return (
        heading +
        `<div data-estimate><div class="plan-caption">${sig.source}　·　12-15 计划　·　依据 12-14 收盘</div>
        ${
          sig.resized1RShares < sig.shares || cut
            ? `<table class="basis num" aria-label="原计划与同价调整对照">
          <thead><tr><th>核对项目</th><th>原计划</th><th>同价原量</th><th>当前试算</th><th>较原计划</th><th>本次调整</th></tr></thead>
          <tbody>${basis("价格（元）", sig.planPrice, risk.draftPx, risk.draftPx, px)}
            ${basis("数量（股）", sig.shares, sig.shares, overrideSh)}
            ${basis("买入金额（元）", plan, before, proceeds)}
            ${basis("止损风险（元）", risk.planRisk, originalQty.draftRisk, risk.draftRisk)}
          </tbody></table>
          <div class="basis-note num">${
            cut
              ? `<b>本次缩量释放 ${fmtY(before - proceeds)}</b>　同价 ${fmtP(risk.draftPx)} 元，止损风险减少 ${fmtY(originalQty.draftRisk - risk.draftRisk)}`
              : `本次调整以 ${fmtP(risk.draftPx)} 元 × ${sig.shares.toLocaleString()} 股为基准，未调整数量。`
          }</div>`
            : `<table class="audit-table num"><thead><tr><th>核对项目</th><th><span class="tri tri-plan">原计划</span></th>
          <th><span class="tri tri-draft">当前试算</span></th><th>较原计划</th></tr></thead>
          <tbody>${row("价格（元）", sig.planPrice, risk.draftPx, px)}
          ${row("数量（股）", sig.shares, overrideSh)}
          ${row(isSell ? "整笔回笼（元）" : "买入金额（元）", Math.round(sig.planPrice * sig.shares), Math.round(risk.draftPx * overrideSh))}
          ${isSell ? row("全部卖出后持有（股）", 0, 0) : row("止损风险（元）", risk.planRisk, risk.draftRisk)}
          </tbody></table>`
        }
        <div class="paired-limits num">
          <div><span>单票 ${budgetLabel(risk)}% / 1%</span>
            <b class="${risk.overBudget ? "c-warn" : "c-steel"}">${risk.overBudget ? "超出 " + fmtY(risk.overYuan) : "限内"}</b></div>
          <div><span>${sector.sector} ${sector.postPct.toFixed(1)}% / ${sector.lim}%</span>
            <b class="${sector.breached ? "c-warn" : "c-steel"}">${sector.breached ? "超 " + (sector.postPct - sector.lim).toFixed(1) + " 个百分点" : "限内"}</b></div>
        </div>
        <div class="duo size-decision">
          <span>预算 ${fmtY(risk.budgetYuan)}　·　止损 ${fmtP(sig.stop)} 元</span>
          ${adjustable && !fact ? `<button class="btn ${cut ? "btn-subtle" : "btn-primary"}" data-action="resizeSignal1R" data-idx="${sigIdx}">${cut ? "恢复 " + sig.shares.toLocaleString() + " 股" : "试算缩至 " + sig.resized1RShares.toLocaleString() + " 股"}</button>` : ""}
        </div>
        <div class="duo adjust"><span>${compare ? "所选 " + S.batchSelected.length + " 笔中，调整 " + sig.name : "仅试算" + sig.name + (!included && S.batchSelected.length ? " · 未勾选" : "")}</span>
          <button class="btn-link" data-action="openRiskFromSignal">查看单笔对组合的影响 →</button></div>
        ${compare ? `<div class="paired exposure">${exposure()}</div>` : ""}</div>
        ${
          fromBatch && !fact
            ? `<div class="duo back-batch"><button class="btn btn-subtle" data-action="openVeto">否决信号 (V)</button>
          <button class="btn btn-subtle" data-action="registerSingle">去单笔登记</button>
          <button class="btn ${risk.overBudget ? "btn-subtle" : "btn-primary"} return-quantity" data-action="returnBack">${included ? "按 " + overrideSh.toLocaleString() + " 股返回批量核对" : "返回批量 · 保留原选择"} →</button></div>`
            : registration
        }${quotePanel}`
      );
    }
  }

  function browsePanel(S) {
    const i = S.selectedSignal,
      s = D.signals[i],
      r = D.computeSignalRisk(s, S.sessionMode === "live", S.signalShares[i]);
    if (S.sessionMode === "hist") return `<h2>${s.name}</h2><p>${s.histCompliance}</p>`;
    const reason = DECISION.planState(S, i)
      ? DECISION.progress(S, i) || DECISION.planState(S, i)
      : r.overBudget
        ? "单笔风险超出预算 " + fmtY(r.overYuan)
        : s.auctionLabel;
    return `<h2>${s.name} <small>${s.action}</small></h2><div class="reading">
      <h3 class="c-warn">${reason}</h3><p>${s.auctionTrend}</p>
      <div class="duo"><span>计划价 ${fmtP(s.planPrice)} → 试算价 ${fmtP(r.draftPx)}</span><b>${s.gapAtr}</b></div></div>
      <button class="btn btn-primary" data-sig-layout="audit">${DECISION.done(S, i) ? "查看处理记录" : DECISION.planState(S, i) ? "继续登记" : "核对" + s.name} →</button>
      <div class="reading"><h3>其他待关注信号</h3>
      ${D.signals.map((a, j) => (i === j || DECISION.done(S, j) ? "" : `<button class="duo hair-b" data-select-signal="${j}">${a.name}<span>${D.computeSignalRisk(a, S.sessionMode === "live", S.signalShares[j]).overBudget ? "单笔风险超出预算" : a.auctionLabel}　→</span></button>`)).join("")}</div>`;
  }

  function cashLedger(b) {
    const movement = b.postCash - b.baseCash;
    return `<section class="cash-ledger num">
      <div class="duo"><h2>所选信号的资金变化</h2><small>${b.baseCash !== D.CASH_LIVE ? "起点含已登记 · " : ""}已确认成交固定，勾选调整余量</small></div>
      <div class="cash-path">
        <span>可用现金<b>${fmtY(b.baseCash)}</b></span>
        <span>买入占用<b>${b.buyAmt ? "−" : ""}${fmtY(b.buyAmt)}</b></span>
        <span>退出回笼<b>${b.sellAmt ? "+" : ""}${fmtY(b.sellAmt)}</b></span>
        <span>现金净变化<b>${movement < 0 ? "−" : "+"}${fmtY(Math.abs(movement))}</b></span>
      </div></section>`;
  }

  function batchPanel(S, b) {
    const selected = S.batchSelected,
      n = selected.length;
    const offList = Object.keys(S.signalExecutedFact).filter((i) => !selected.includes(+i));
    const fixedNote = offList
      .map((i) => D.signals[i].name + "已确认 " + S.signalExecutedFact[i].shares + " 股")
      .join("、");
    if (!n && fixedNote && S.sessionMode !== "hist")
      return `<h2>已确认成交固定计入</h2><p>${fixedNote}</p><b>预计可用 ${fmtY(b.postCash)}</b><p>勾选尚未确认的余量，继续比较。</p>`;
    if (!n || S.sessionMode === "hist")
      return `<h2>批量试算</h2><p>${S.sessionMode === "hist" ? "历史快照仅供查看。" : "勾选左侧信号，合并查看可用现金和行业占比。停牌和已处理的信号无法加入。"}</p>`;
    const live = S.sessionMode === "live";
    if (S.compareCash && n > 1) return cashOptions(S, b);
    const { orders, sectors, breaches, buys, over, conflicts } = checks(b);
    const drafts = orders.filter(({ i, selected }) => selected && DECISION.plan(S, i).remaining > 0);
    const adjusted = buys.filter(({ sig, risk }) => !risk.overBudget && risk.shares !== sig.shares);
    const passed = sectors.filter((row) => !row.breached);
    const within = buys.filter(({ sig, risk }) => !risk.overBudget && risk.shares === sig.shares);
    const total = passed.length + within.length;
    const original = DECISION.batchScenario(S, selected, {});
    const adjustment = b.postCash - original.postCash;
    return `<div class="batch-head duo">
        <h2>${selected.some((i) => S.signalExecutedFact[i] && !DECISION.plan(S, i).remaining) ? "计入" : "已选"} ${n} 笔　<span class="${conflicts ? "c-warn" : "c-steel"}">${conflicts ? conflicts + " 项超限" : "均在限额内"}</span></h2>
        ${drafts.length ? `<button class="btn-link" data-action="clearBatch">${Object.keys(S.signalExecutedFact).length ? "清空未确认选择" : "清空选择"}</button>` : ""}
      </div>
      <div class="batch-body num">
        ${fixedNote ? `<div class="c-steel">另计入${fixedNote}</div>` : ""}
        ${
          conflicts
            ? `<section class="breaches" aria-label="超限项">
          ${breaches
            .map(
              (row) => `<div class="breach">
            <div class="duo"><strong>${row.sector}超出 ${(row.postPct - row.lim).toFixed(1)} 个百分点</strong>
              <b>${row.basePct.toFixed(1)}% → ${row.postPct.toFixed(1)}%</b></div>
            ${limitBar(row)}
            <div class="duo"><small>行业上限 ${row.lim}%</small><small>${orders.length} 笔合计</small></div>
          </div>`,
            )
            .join("")}
          ${over
            .map(
              ({ i, sig, risk }) => `<button class="check-link duo" data-audit="${i}">
            <b>${sig.name}单笔 ${budgetLabel(risk)}%　超出 ${fmtY(risk.overYuan)}</b><span>${S.signalExecutedFact[i] ? "查看成交" : "单笔调整"} →</span>
          </button>`,
            )
            .join("")}
          ${!b.cashOk ? `<b class="gap-line">现金缺口 ${fmtY(-b.postCash)}</b>` : ""}
        </section>`
            : ""
        }
        ${adjusted
          .map(
            ({ i, sig, risk }) => `<button class="duo adjustment hair-b" data-audit="${i}">
          <b>${sig.name}单笔 ${budgetLabel(risk)}%　已回到预算内</b><span class="c-steel">${S.signalExecutedFact[i] ? "查看成交" : "复核数量"} →</span>
        </button>`,
          )
          .join("")}
        <section class="cash-after">
          <div class="duo"><b class="tri tri-draft">预计可用现金</b>${n > 1 ? `<button class="btn-link" data-action="compareCash">逐笔比较</button>` : ""}<strong class="figure ${b.cashOk ? "" : "c-warn"}">${fmtY(b.postCash)}</strong></div>
          ${adjustment ? `<div class="duo change-line"><span>同价缩量前 ${fmtY(original.postCash)}</span><b>本次释放 +${fmtY(adjustment)}</b></div>` : ""}
        </section>
        ${
          total > 0
            ? `<details class="passed">
          <summary class="duo"><span>${total} 项在限额内</span><span class="c-steel">展开明细</span></summary>
          ${passed.map((row) => `<div class="duo"><span>${row.sector}行业 · 上限 ${row.lim}%</span><b>${row.basePct.toFixed(1)}% → ${row.postPct.toFixed(1)}%</b></div>`).join("")}
          ${within.map(({ i, sig, risk }) => `<button class="duo" data-audit="${i}"><span>${sig.name}单笔 · 上限 1%</span><b>${budgetLabel(risk)}%　核对 →</b></button>`).join("")}
        </details>`
            : ""
        }
        <button class="btn-link risk-jump" data-action="openRiskFromBatch">查看所选 ${n} 笔的组合风险 →</button>
      </div>
      <div class="batch-foot">
        ${
          S.batchDraftNotice
            ? `<details class="receipt"><summary class="duo"><b>${S.batchDraftNotice}</b><span class="c-steel">查看草稿</span></summary>
          <div class="receipt-list">${drafts.map(({ i, sig, risk }) => `<div class="duo hair-b"><span>${sig.name} · ${sig.side === "sell" ? "退出" : "买入"}</span><b>${DECISION.plan(S, i).remaining.toLocaleString()} 股 × ${fmtP(DECISION.quote(S, i))} 元</b></div>`).join("")}</div>
          </details>`
            : `<button class="btn btn-primary" data-action="generateBatchDrafts" ${drafts.length ? "" : "disabled"}>${drafts.length ? "生成 " + drafts.length + " 笔待核对草稿" : "已全部确认，无新草稿"}</button>`
        }
        <p>${conflicts ? "保留 " + conflicts + " 项超限提示，" : ""}草稿不写入实盘账本。</p>
      </div>`;
  }

  function limitBar(row) {
    const scale = (value) => (value / 50) * 100;
    const edge = Math.min(row.lim, row.postPct);
    return `<div class="limit-bar" aria-hidden="true"><span style="width:${scale(Math.min(edge, row.basePct))}%"></span>
      <span style="width:${scale(Math.max(0, edge - row.basePct))}%;background:var(--steel)"></span>
      <span style="width:${scale(row.postPct - edge)}%;background:var(--warn)"></span>
      <i style="left:${scale(row.lim)}%"></i></div>`;
  }

  function cashChange(d) {
    if (d.side !== "cash" && (!(Number(d.price) > 0) || !(Number(d.shares) > 0))) return null;
    if (d.side === "cash") {
      const value = Number(d.amount);
      if (
        !(value > 0) ||
        !Number.isSafeInteger(Math.round(value * 100)) ||
        Number(value.toFixed(2)) !== value
      )
        return null;
      return d.direction === "out" ? -value : value;
    }
    const amount = Math.round(Number(d.price) * Number(d.shares));
    return Number.isFinite(amount) ? amount * (d.side === "buy" ? -1 : 1) : null;
  }
  function cashEquation(d, S) {
    const balance = DECISION.scenario(S, []).baseCash;
    const change = cashChange(d);
    if (d.side === "cash" && !change) return "请输入大于 0 的金额，最多保留两位小数。";
    if (!change) return "请填写有效的正数价格与股数";
    const result = Math.round((balance + change) * 100) / 100;
    const flow =
      d.side === "cash" ? (change > 0 ? "转入" : "转出") : d.side === "buy" ? "买入支出" : "卖出回笼";
    return `<span class="cash-flow">${flow}</span> ${fmtY(balance)} ${change < 0 ? "−" : "+"} ${fmtY(Math.abs(change))} = <b class="${result < 0 ? "c-danger" : ""}">${fmtY(result)}</b>${result < 0 ? `<div class="c-warn">余额不足，还差 ${fmtY(-result)}</div>` : ""}`;
  }
  const purposeOf = (d) =>
    d.side === "buy" ? "买入" : d.side === "sell" ? "卖出" : d.direction === "out" ? "转出" : "转入";
  function canRegister(d, S) {
    const amount = cashChange(d);
    if (!amount || DECISION.scenario(S, []).baseCash + amount < 0) return false;
    if (d.side === "cash") return true;
    return !!d.symbol.trim() && Number.isSafeInteger(+d.shares) && !DECISION.timeIssue(S, d.time, d.date);
  }
  function ticket(d) {
    const name =
      d.symbol
        .trim()
        .replace(/\s*\d{6}\.(SH|SZ|BJ)$/i, "")
        .trim() || d.symbol.trim();
    return {
      name,
      units:
        +d.shares > 0 && Number.isSafeInteger(+d.shares) ? Number(d.shares).toLocaleString() + " 股" : "",
    };
  }
  function ledgerAction(d) {
    if (d.side !== "cash") {
      const { name, units } = ticket(d);
      return name && units ? `登记${name}${purposeOf(d)} ${units}` : `补全${purposeOf(d)}登记单`;
    }
    const amount = cashChange(d);
    return "登记" + purposeOf(d) + (amount ? " " + fmtY(Math.abs(amount)) + " " : "") + "至实盘主账本";
  }
  function renderAccounts(S) {
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const tab = S.accTab,
      acc = { ...(D.accounts[tab] || D.accounts.manual) };
    const manual = tab === "manual" && !hist;
    if (manual) acc.cash = DECISION.scenario(S, []).baseCash;
    const linked = manual
      ? D.signals.flatMap((sig, i) => (DECISION.progress(S, i) && !S.vetoedSignals[i] ? [i] : []))
      : [];
    const d = S.manualDraft;
    const purpose = purposeOf(d);
    const other = S.ledgerDrafts[d.direction === "out" ? "in" : "out"];
    const previous = cashChange({ side: "cash", amount: other?.amount });

    return `
      <div class="dyn-split" style="grid-template-columns:1fr 428px">
        <section class="hair-r" style="display:grid;grid-template-rows:auto 184px 1fr;min-height:0">
          <div class="hair-b" style="padding:14px 22px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
            <div style="display:flex;align-items:baseline;gap:14px;flex-wrap:wrap">
              <span class="figure c-1" style="font-size:28px"><span class="f-sym">¥</span>${acc.equity.toLocaleString()}<span class="f-dec">.00</span></span>
              <span class="num c-up" style="font-size:14px;font-weight:600">${hist ? "" : acc.twrPeriod + " " + acc.twr1y}</span>
              <span class="c-3" style="font-size:12px">${acc.writable && !hist ? "可登记实盘" : "只读核对"}</span>
            </div>
            <div class="seg">
              <button class="${tab === "model" ? "active" : ""}" data-acc-tab="model">Model 目标</button>
              <button class="${tab === "paper" ? "active" : ""}" data-acc-tab="paper">Paper 模拟</button>
              <button class="${tab === "manual" ? "active" : ""}" data-acc-tab="manual">Manual 实盘</button>
            </div>
          </div>

          <div class="hair-b" style="padding:10px 22px;display:flex;flex-direction:column;gap:4px">
            ${
              hist
                ? `<div class="sec-head"><span class="sec-title">账户快照 · ${DECISION.snapshot} 收盘</span><span class="sec-meta">仅供核对</span></div>
              <div class="history-reading num"><div class="duo"><b>${acc.label}</b><span>可用现金　${fmtY(acc.cash)}</span></div>
              <div class="duo"><span>历史快照未提供同窗收益序列。</span><button class="btn-link" data-set-session="live">切回实时查看完整对比</button></div></div>`
                : `<div class="sec-head"><span class="sec-title">三账户近 1 年同窗 TWR</span><span class="sec-meta num">Model +21.40% · Paper +19.10% · Manual +18.42%</span></div>
            <div style="flex:1;position:relative;overflow:hidden"><canvas id="acc-twr" style="position:absolute;inset:0;width:100%;height:100%;display:block"></canvas></div>`
            }
          </div>

          <div style="display:flex;flex-direction:column;min-height:0;padding:10px 10px 4px">
            ${
              linked.length
                ? `<div class="linked-plans">${linked
                    .map(
                      (i) => `<div>
              <div class="duo"><b>${D.signals[i].name}　·　${DECISION.progress(S, i)}</b><button class="btn-link" data-open-signal="${i}" data-from-label="账本">核对 12-15 计划 →</button></div>
              ${S.signalExecutedFact[i] ? `<span>待登记 ${S.signalExecutedFact[i].shares} 股 × ${fmtP(S.signalExecutedFact[i].price)} 元　${D.escape(S.times[i] ?? D.signals[i].executedAtDefault) || "待补时刻"}</span>` : ""}
              ${fillLog(S, i)}</div>`,
                    )
                    .join("")}</div>`
                : ""
            }
            <div style="padding:0 12px 6px;display:flex;justify-content:space-between"><span class="sec-title">${acc.label} 持仓</span><span class="sec-meta num">可用现金 ${fmtY(acc.cash)}</span></div>
            <div style="flex:1;overflow-y:auto">
              <table class="dt">
                <thead><tr><th>标的</th><th class="r">股数</th><th class="r">成本 / ${hist ? "收盘" : "现价"}</th><th class="r">市值</th><th class="r">距止损</th></tr></thead>
                <tbody>
                  ${(manual ? DECISION.holdings(S) : D.holdings)
                    .slice(0, 6)
                    .map((r) => {
                      const px = hist
                        ? +(r.close * 0.89).toFixed(r.close >= 10 ? 2 : 3)
                        : live
                          ? r.live
                          : r.close;
                      const buf = (((px - r.stop) / px) * 100).toFixed(1);
                      return `<tr data-open-inst="${r.id}"><td><b>${r.name}</b> <span class="num c-3">${r.id.slice(0, 6)}</span></td><td class="r num">${r.shares.toLocaleString()}</td><td class="r num c-2">${fmtP(r.cost)} / <b class="c-1">${fmtP(px)}</b></td><td class="r num">${fmtY(r.shares * px)}</td><td class="r num ${Number(buf) < 3.5 ? "c-warn" : "c-2"}">${DECISION.distance(Number(buf))}</td></tr>`;
                    })
                    .join("")}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <aside class="pane-sub" style="padding:18px 22px;display:flex;flex-direction:column;gap:14px;overflow-y:auto">
          ${
            tab === "model"
              ? `
            <div class="sec-head"><span class="sec-title">Model 目标偏差核对（只读）</span><span class="c-steel" style="font-size:12px">不可录单</span></div>
            <table class="dt" style="font-size:12.5px">
              <thead><tr><th>标的</th><th class="r">模型计划</th><th class="r">实盘持仓</th><th class="r">偏离</th></tr></thead>
              <tbody>
                <tr><td>中芯国际</td><td class="r num">11.7%</td><td class="r num c-3">0.0%</td><td class="r num c-warn">−11.7 个百分点</td></tr>
                <tr><td>中际旭创</td><td class="r num">17.3%</td><td class="r num">13.7%</td><td class="r num c-warn">−3.6 个百分点</td></tr>
                <tr><td>韦尔股份</td><td class="r num">0.0%</td><td class="r num">5.7%</td><td class="r num c-warn">+5.7 个百分点 应清</td></tr>
                <tr><td>黄金ETF</td><td class="r num">15.5%</td><td class="r num">11.3%</td><td class="r num c-2">−4.2 个百分点</td></tr>
              </tbody>
            </table>
            <div style="display:flex;gap:8px;padding-top:6px">
              <button class="btn btn-subtle" style="flex:1" data-acc-tab="manual">切换实盘主账本</button>
              <button class="btn btn-ghost" data-nav="signals">次日信号</button>
            </div>
          `
              : tab === "paper"
                ? `
            <div class="sec-head"><span class="sec-title">Paper 自动跟跑审计（只读）</span><span class="c-paper" style="font-size:12px">策略 v3.4</span></div>
            <table class="dt" style="font-size:12.5px">
              <thead><tr><th>日期 / 标的</th><th>撮合结果</th><th class="r">成交价</th></tr></thead>
              <tbody>
                <tr><td>12-15 黄金ETF</td><td class="c-ok">● 开盘成交</td><td class="r num">6.188</td></tr>
                <tr><td>12-15 中际旭创</td><td class="c-ok">● 开盘成交</td><td class="r num">148.20</td></tr>
                <tr><td>12-15 海光信息</td><td class="c-warn">跳过（停牌）</td><td class="r num c-3">—</td></tr>
              </tbody>
            </table>
          `
                : hist
                  ? `
            <div class="sec-head"><span class="sec-title">历史账本分录 · 2026-05-20</span><span class="stamp stamp-warn">账本只读</span></div>
            <div class="c-2" style="font-size:12.5px">私人研究手记单独关联快照。切回实时后可继续登记交易。</div>
            <button class="btn btn-primary" data-set-session="live">切回 2026-12-15 实时模式</button>
          `
                  : `
            <div class="sec-head">
              <span class="sec-title">实盘登记单</span>
              <div class="seg">
                <button class="${d.side === "buy" ? "active" : ""}" data-draft-side="buy">买入</button>
                <button class="${d.side === "sell" ? "active" : ""}" data-draft-side="sell">卖出</button>
                <button class="${d.side === "cash" ? "active" : ""}" data-draft-side="cash">出入金</button>
              </div>
            </div>
            ${
              d.side === "cash"
                ? ""
                : `<div role="status" class="draft-feedback">${
                    S.restored
                      ? "已恢复" +
                        purpose +
                        "草稿　·　" +
                        D.escape([ticket(d).name, ticket(d).units].filter(Boolean).join(" ") || "待填写")
                      : "本页保留买卖两份草稿 · 切换方向可继续填写"
                  }</div>`
            }
            ${
              S.prefill && d.side === "buy"
                ? `<div class="duo"><button class="btn-link" data-action="applyPrefill">用${D.getInstrument(S.prefill).name}替换当前买入草稿</button>
            <button class="btn-link" data-action="dropPrefill">保留原稿</button></div>`
                : ""
            }
            <div style="display:flex;flex-direction:column;gap:10px;font-size:12.5px">
              ${
                d.side === "cash"
                  ? `<div class="duo"><span>资金方向</span><div role="group" aria-label="资金方向" class="seg">
                    <button data-draft-side="cash" data-direction="in" class="${d.direction !== "out" ? "active" : ""}">转入</button>
                    <button data-draft-side="cash" data-direction="out" class="${d.direction === "out" ? "active" : ""}">转出</button>
                    </div></div>
                    <div class="duo"><label for="transfer-amount">${purpose}金额（元）</label>${previous ? `<button class="btn-link" data-action="carryAmount" ${d.amount ? "hidden" : ""}>沿用 ${fmtY(previous)}</button>` : ""}</div>
                    <input id="transfer-amount" class="field num" data-draft-field="amount" type="number" min="0.01" step="0.01" placeholder="请输入正数" value="${D.escape(d.amount || "")}">`
                  : `
              <div><div class="c-3" style="margin-bottom:3px">标的</div><input class="field" data-draft-field="symbol" aria-label="标的" value="${D.escape(d.symbol)}"></div>
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
                <div><div class="c-3" style="margin-bottom:3px">成交日期</div><input class="field num" data-draft-field="date" aria-describedby="ledger-issue" aria-label="成交日期" value="${D.escape(d.date)}"></div>
                <div><div class="c-3" style="margin-bottom:3px">成交时刻</div><input class="field num" data-draft-field="time" aria-describedby="ledger-issue" aria-label="成交时刻" value="${D.escape(d.time)}"></div>
              </div>
              <div id="ledger-issue" role="status" class="c-warn">${DECISION.timeIssue(S, d.time, d.date)}</div>
              <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px">
                <div><div class="c-3" style="margin-bottom:3px">成交价</div><input class="field num" data-draft-field="price" aria-label="成交价" value="${D.escape(d.price)}"></div>
                <div><div class="c-3" style="margin-bottom:3px">股数</div><input class="field num" data-draft-field="shares" aria-label="股数" value="${D.escape(d.shares)}"></div>
                <div><div class="c-3" style="margin-bottom:3px">1R 止损</div><input class="field num" data-draft-field="stop" aria-label="1R 止损" value="${D.escape(d.stop)}"></div>
              </div>
              `
              }
              <div class="hair-t hair-b cash-sum">
                <div class="duo"><span>可用现金</span><span class="c-3">本次登记后的预计余额</span></div>
                <div id="cash-sum" aria-live="polite">${cashEquation(d, S)}</div>
              </div>
              <div><div class="c-3" style="margin-bottom:3px">${purpose}手记　·　${d.side === "cash" ? "金额和手记按方向分别保留" : "与本笔标的、量价和时间一起保留"}</div><textarea aria-label="${purpose}手记" class="field" data-draft-field="note" style="height:74px;resize:none;line-height:1.5">${D.escape(d.note)}</textarea></div>
              <button class="btn btn-primary btn-lg" ${canRegister(d, S) ? "" : "disabled"} data-action="commitManualLedger">${D.escape(ledgerAction(d))}</button>
            </div>
          `
          }
        </aside>
      </div>
    `;
  }

  function renderRisk(S) {
    const empty = S.riskEmptyDemo,
      live = S.sessionMode === "live";
    const hasSingle = S.returnRoute === "signals" && S.sigLayout === "audit";
    const missing =
      (S.riskScenario === "batch" && !S.batchSelected.length) ||
      (S.riskScenario === "selected" && !hasSingle);
    const mode = missing ? "base" : S.riskScenario;
    const custom = mode === "selected" || mode === "batch";
    const source = mode === "base" ? "基准" : custom ? "本次核对" : "预设情景";
    const option = (id, text) =>
      `<button class="${mode === id ? "active" : ""}" data-risk-scen="${id}">${text}</button>`;
    const indices =
      mode === "selected"
        ? [S.selectedSignal]
        : mode === "smic_only"
          ? [0]
          : mode === "swap_weir_smic"
            ? [0, 3]
            : mode === "batch"
              ? S.batchSelected
              : [];
    const order = DECISION.plan(S, S.selectedSignal);
    const split = mode === "selected" && D.signals[S.selectedSignal].side === "sell";
    const part = split && S.riskLeg === "part";
    const scenarioFor = (leg) =>
      DECISION.scenario(S, indices, {
        batch: mode === "batch",
        audit: mode === "selected" ? S.selectedSignal : null,
        leg,
      });
    const scen = scenarioFor(part);
    const extraFills = scen.orders.filter((r) => !r.selected);
    const contextRow = ({ sig, risk, fixed, selected }) =>
      `${sig.name} ${sig.side === "sell" ? "−" : "+"}${risk.shares.toLocaleString()} 股${mode === "selected" ? " × " + fmtP(risk.draftPx) + " 元" : fixed && selected ? "（含已确认 " + fixed + " 股）" : ""}`;
    function fixedSummary() {
      if (!extraFills.length) return "";
      return `<div class="fixed-note duo">${extraFills.map((row) => `<b>另计已确认 · ${contextRow(row)}　${row.sig.side === "sell" ? "回笼 +" : "占用 −"}${fmtY(row.amount)}</b>`).join("")}</div>`;
    }
    function alternatives() {
      const { qty, booked, total, fixed, px } = order;
      return `<section class="alternatives num hair-b">
        <div class="duo"><b>韦尔股份 · 计划退出 ${total} 股</b><span>同一起点　${fmtY(scen.baseCash)}${booked ? " · 含已登记 " + booked + " 股" : " · 本笔登记前"}</span></div>
        <div class="leg-grid"><span>试算情景</span><span>本次卖出</span><span>回笼</span><span>预计可用</span></div>
        ${[true, false]
          .map((leg) => {
            const x = scenarioFor(leg);
            return `<button class="leg-grid" data-action="pickLeg" data-leg="${leg ? "part" : "whole"}" aria-pressed="${part === leg}">
            <span>${part === leg ? "<i>当前</i>" : ""}${leg ? "本笔 · " + (fixed ? "已确认" : "拟登记") + " × " + fmtP(px) : "整笔 " + total + " 股 · " + (booked ? "余量" : "含本笔")}</span>
            <b>−${leg ? qty : total - booked} 股</b><b>+${fmtY(x.sellAmt)}</b><b>${fmtY(x.postCash)}</b></button>`;
          })
          .join("")}
        <div class="duo"><span>${DECISION.progress(S, S.selectedSignal) || "尚未确认成交"}</span><span>两种情景择一，余量按 ${fmtP(DECISION.quote(S, S.selectedSignal))} 元估算</span></div>
      </section>`;
    }

    const worst = checks(scen).buys.sort((a, b) => b.risk.draftRisk - a.risk.draftRisk)[0];
    const scenarioName = {
      base: "当前实盘",
      smic_only: "单买中芯",
      swap_weir_smic: "退出韦尔及买入中芯",
      selected: D.signals[S.selectedSignal].name + (split ? (part ? "本笔" : "整笔") : "单笔"),
      batch: "所选 " + indices.length + (extraFills.length ? " 笔＋固定成交" : " 笔合计"),
    }[mode];
    const corrLabels = ["旭创", "华创", "300E", "黄金", "茅台", "比亚", "韦尔"];
    const corr = [
      [1.0, 0.72, 0.44, -0.18, 0.21, 0.36, 0.68],
      [0.72, 1.0, 0.48, -0.12, 0.19, 0.33, 0.74],
      [0.44, 0.48, 1.0, -0.05, 0.62, 0.51, 0.49],
      [-0.18, -0.12, -0.05, 1.0, -0.09, -0.11, -0.14],
      [0.21, 0.19, 0.62, -0.09, 1.0, 0.41, 0.28],
      [0.36, 0.33, 0.51, -0.11, 0.41, 1.0, 0.35],
      [0.68, 0.74, 0.49, -0.14, 0.28, 0.35, 1.0],
    ];
    const stOf = (v) => (v >= 0.7 ? "p4" : v >= 0.45 ? "p2" : v >= 0.2 ? "p1" : v >= -0.05 ? "0" : "n2");

    if (empty)
      return `
      <div style="flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;text-align:center;padding:36px">
        <span class="stamp stamp-warn">无持仓样本</span>
        <div class="disp" style="font-size:21px;font-weight:600">暂无持仓，风险指标不可计算</div>
        <div class="c-2" style="max-width:460px">当前账户权益为 ¥0，波动率、最大回撤与 VaR 统一显示「—」。</div>
        <button class="btn btn-primary btn-sm" data-action="toggleRiskEmpty">切回实盘主账本</button>
      </div>
    `;

    return `
      <div class="dyn-split" style="grid-template-columns:1.38fr 0.92fr">
        <section class="hair-r" style="display:flex;flex-direction:column;min-height:0;overflow-y:auto">
          <div class="risk-head hair-b">
            <div class="duo"><h1 class="disp">组合风险与增量约束</h1>
              ${S.returnRoute === "signals" ? '<button class="btn-link" data-action="returnBack">← 返回核对</button>' : ""}
            </div>
            <div class="risk-switch">
              <div role="group" aria-label="本次核对"><span>本次核对</span>
                <div class="seg">${option("base", "当前实盘")}
                ${hasSingle ? option("selected", split ? "分笔退出" : "本次单笔") : ""}
                ${S.batchSelected.length ? option("batch", "所选 " + S.batchSelected.length + " 笔") : ""}</div>
              </div>
              <div role="group" aria-label="预设情景"><span>预设情景</span>
                <div class="seg">${option("smic_only", "单买中芯")}${option("swap_weir_smic", "退韦尔、买中芯")}</div>
              </div>
            </div>
          </div>

          ${
            split
              ? alternatives()
              : `<div class="risk-source"><div class="risk-context hair-b num ${mode === "base" ? "actual" : ""}">
            <b class="${indices.length ? "tri tri-draft" : "tri tri-fact"}">${source} · ${scenarioName}</b>
            <span>${
              scen.orders
                .filter((row) => row.selected)
                .map(contextRow)
                .join("　") || "未计入任何拟调整信号"
            }</span>
          </div>${fixedSummary()}</div>`
          }
          <div class="risk-data hair-b ${mode === "base" ? "base-only" : ""}">
            <table class="dt" style="font-size:13px">
              <thead><tr><th>约束指标</th><th class="r">● 当前</th><th class="r">◇ ${scenarioName}</th><th class="r">约束</th><th class="r">结论</th></tr></thead>
              <tbody>
                <tr><td style="font-weight:500">电子行业暴露（申万一级）</td><td class="r num">${scen.baseElecPct.toFixed(1)}%</td><td class="r num ${scen.elecBreached ? "c-warn" : "c-2"}" style="font-weight:600">${scen.postElecPct.toFixed(1)}%</td><td class="r num c-3">30.0%</td><td class="r num ${scen.elecBreached ? "c-warn" : "c-2"}" style="font-weight:600">${scen.elecBreached ? `超出 ${(scen.postElecPct - 30).toFixed(1)} 个百分点` : "余量安全"}</td></tr>
                <tr class="risk-cash"><td>可用现金储备</td><td class="r num">${fmtY(scen.baseCash)}</td>
                  <td class="r num ${scen.cashOk ? "" : "c-warn"}"><b>${fmtY(scen.postCash)}</b></td><td class="r num c-3">≥ ¥0</td>
                  <td class="r num"><b class="${scen.cashOk ? "c-2" : "c-warn"}">${scen.cashOk ? "余额充足" : "现金缺口 " + fmtY(-scen.postCash)}</b>
                    <small>净变化 ${scen.postCash > scen.baseCash ? "+" : ""}${fmtY(scen.postCash - scen.baseCash)}</small></td></tr>
                ${
                  worst
                    ? `<tr class="risk-budget">
                  <td>最高单笔风险 · ${worst.sig.name}</td><td class="r c-3">—</td>
                  <td class="r num ${worst.risk.overBudget ? "c-warn" : ""}"><b>${budgetLabel(worst.risk)}%</b></td>
                  <td class="r num c-3">1.00%</td>
                  <td class="r num ${worst.risk.overBudget ? "c-warn" : "c-2"}"><b>${worst.risk.overBudget ? "超出 " + fmtY(worst.risk.overYuan) : "预算内"}</b></td>
                </tr>`
                    : ""
                }
                <tr><td style="font-weight:500">120 日情景 95% VaR</td><td class="r num">−2.12%</td><td class="r num ${custom ? "c-3" : "c-1"}" style="font-weight:600">${mode === "smic_only" ? "−2.54%" : mode === "swap_weir_smic" ? "−2.31%" : mode === "base" ? "−2.12%" : "未重算"}</td><td class="r num c-3">−3.00%</td><td class="r num c-3">${custom ? "暂不能判断" : "限额内"}</td></tr>
              </tbody>
            </table>
          </div>

          <div class="hair-b risk-scale" style="padding:16px 24px;display:flex;flex-direction:column;gap:11px">
            <div class="sec-head">
              <span class="sec-title">行业暴露标尺（0% — 50%）</span><span class="sec-meta">原有占用 · <b class="c-steel">新增</b> · <b class="c-warn">超限</b></span>
              <button class="btn-link" data-action="toggleElecBreakdown">${S.riskExpandElec ? "收起电子构成" : "展开电子构成"}</button>
            </div>
            ${scen.sectorLimits
              .map((x) => {
                return `
                <div style="display:grid;grid-template-columns:136px 1fr 116px 68px;align-items:center;gap:12px;font-size:12.5px">
                  <span class="${x.breached ? "c-1" : "c-2"}" style="font-weight:${x.breached ? 600 : 400}">${x.label}</span>
                  ${limitBar(x)}
                  <span class="num ${x.breached ? "c-warn" : "c-1"}" style="text-align:right;font-weight:600">${x.basePct.toFixed(1)}%${x.postPct !== x.basePct ? ` → ${x.postPct.toFixed(1)}%` : ""}</span>
                  <span class="num c-3" style="text-align:right;font-size:12px">${x.days}</span>
                </div>
              `;
              })
              .join("")}
            ${
              S.riskExpandElec
                ? `
              <div class="well num" style="padding:10px 12px;font-size:12px;display:flex;flex-direction:column;gap:4px">
                <div class="duo"><b>原有持仓 · 实盘</b><b>市值（占比）</b></div>
                <div style="display:flex;justify-content:space-between"><span>${DECISION.holdings(S)
                  .filter((h) => h.sector === "电子")
                  .map((h) => h.name + " " + h.shares + " 股")
                  .join(" + ")}</span><span>${scen.baseElecPct.toFixed(1)}%</span></div>
                ${scen.orders.some(({ sig }) => sig.sector === "电子") ? `<div class="duo hair-t c-steel" style="padding-top:6px"><b>${source} · 变动</b><b>持仓市值增减</b></div>` : ""}
                ${scen.orders
                  .filter(({ sig }) => sig.sector === "电子")
                  .map(({ sig, risk, amount, selected }) => {
                    return `<div class="duo"><span class="tri tri-draft">${!selected ? "已确认 · " : ""}${sig.side === "buy" ? "买入" : "卖出"}${sig.name}　${risk.shares.toLocaleString()} 股</span><b>${sig.side === "buy" ? "+" : "−"}${fmtY(amount)}</b></div>`;
                  })
                  .join("")}
              </div>
            `
                : ""
            }
          </div>

          <div class="band" style="grid-template-columns:repeat(3,1fr);border-bottom:none">
            ${
              custom
                ? '<div class="band-cell" style="grid-column:1/-1"><b>压力测试待重算</b><span class="c-3">可用现金、行业占比与单笔预算已按本次计划更新。</span></div>'
                : `
            <div class="band-cell"><span class="c-3" style="font-size:12px">压力 · 沪深300 −5%</span><span class="num c-down" style="font-size:18px;font-weight:600">${mode !== "base" ? "−4.62%" : "−3.84%"}</span></div>
            <div class="band-cell"><span class="c-3" style="font-size:12px">压力 · 电子 −10%</span><span class="num c-down" style="font-size:18px;font-weight:600">${mode === "smic_only" ? "−4.06%" : mode === "swap_weir_smic" ? "−3.49%" : "−2.89%"}</span></div>
            <div class="band-cell"><span class="c-3" style="font-size:12px">外盘跌 + 黄金 +3%</span><span class="num c-warn" style="font-size:18px;font-weight:600">−1.45%</span></div>`
            }
          </div>
        </section>

        <aside class="pane-sub" style="padding:16px 20px;display:flex;flex-direction:column;gap:16px;overflow-y:auto">
          <div style="display:flex;flex-direction:column;gap:6px;font-size:12.5px">
            <div class="sec-head"><span class="sec-title">12-14 持仓 · 相关性最高的三组</span><span class="sec-meta">120 日相关</span></div>
            <div class="hair-t num" style="padding:8px 0;display:flex;justify-content:space-between"><span>北方华创 ↔ 韦尔股份（电子）</span><b class="c-warn">0.74</b></div>
            <div class="hair-t num" style="padding:8px 0;display:flex;justify-content:space-between"><span>中际旭创 ↔ 北方华创（电子）</span><b class="c-warn">0.72</b></div>
            <div class="hair-t num" style="padding:8px 0;display:flex;justify-content:space-between"><span>黄金ETF ↔ 电子组合（对冲）</span><b class="c-steel">−0.18</b></div>
          </div>

          <div class="hair-t" style="padding-top:14px;display:flex;flex-direction:column;gap:8px">
            <div class="sec-head"><span class="sec-title">12-14 持仓相关性矩阵</span><span class="sec-meta">对角已降噪</span></div>
            <table class="num" style="width:100%;border-collapse:separate;border-spacing:3px;font-size:12px">
              <thead><tr class="c-3"><th></th>${corrLabels.map((l) => `<th>${l}</th>`).join("")}</tr></thead>
              <tbody>
                ${corr
                  .map(
                    (row, ri) => `
                  <tr><th class="c-3" style="text-align:right;padding-right:4px">${corrLabels[ri]}</th>${row
                    .map((v, ci) =>
                      ri === ci
                        ? `<td style="text-align:center;border-radius:2px;padding:4px 1px;background:var(--bg-well);color:var(--ink-3)">—</td>`
                        : `<td style="text-align:center;border-radius:2px;padding:4px 1px;font-weight:500;background:var(--st-${stOf(v)});color:var(--st-${stOf(v)}-fg)">${v.toFixed(2)}</td>`,
                    )
                    .join("")}</tr>
                `,
                  )
                  .join("")}
              </tbody>
            </table>
          </div>

          <div class="hair-t" style="padding-top:14px;display:flex;flex-direction:column;gap:7px;font-size:12.5px">
            <div class="sec-title">激活因子健康</div>
            <div style="display:flex;justify-content:space-between"><span><span class="code">Mom_20d</span> <span class="c-3 num">252/252</span></span><span class="c-ok num">IC 0.084</span></div>
            <div style="display:flex;justify-content:space-between"><span><span class="code">ETF_Slope_10d</span> <span class="c-warn num">105/252</span></span><span class="c-warn">样本不足 · 暂不评长期</span></div>
          </div>
        </aside>
      </div>
    `;
  }

  const signed = (v, precision = 1) => (v < 0 ? "−" : "+") + Math.abs(v).toFixed(precision);
  const impact = (v) => (v > 0 ? "+" : "") + fmtY(v);
  function executionEvidence(S) {
    const bucket = D.intradayTca.buckets[S.reviewSlot];
    const records = D.fills.filter((r) => r.slot === S.reviewSlot);
    const fill = D.fills[S.reviewFill];
    return `<section class="review-detail num">
      <div class="duo"><h2>${bucket.slot}</h2><span>${records.length} 笔 · 成交额占 ${bucket.amtShare}</span></div>
      <div class="duo review-stat"><span>时段 VWAP 超额 <b>${signed(bucket.vwapBps)} bp</b></span>
        <span>最大不利变动 <b>${signed(bucket.maeR, 2)}R</b></span></div>
      <div class="review-list">
        <div><span>成交时间</span><span>标的</span><span>费后超额</span></div>
        ${records
          .map(
            (r) => `<button data-review-fill="${D.fills.indexOf(r)}" aria-pressed="${r === fill}">
          <span>${r.stamp}</span><b>${r.name}</b><b class="${r.net < 0 ? "c-down" : "c-up"}">${signed(r.net)} bp</b></button>`,
          )
          .join("")}
      </div>
      <div class="duo"><b>${fill.name}　${fill.stamp}</b><span>相对当日 VWAP</span></div>
      <div class="fill-cost">
        <span>成交价差<b>${signed(fill.net + fill.fee)} bp</b></span>
        <span>交易费用<b>−${fill.fee.toFixed(1)} bp</b></span>
        <span>费后超额<b>${signed(fill.net)} bp</b></span>
      </div>
      <div class="duo"><span>纪律标签</span>
      ${fill.tag == null ? `<span>未标注</span>` : `<button class="btn-link" data-review-tag="${fill.tag}">${D.discipline[fill.tag].name} →</button>`}</div>
      <p>正值表示执行价优于 VWAP，已扣交易费用。</p>
    </section>`;
  }

  function tagEvidence(S) {
    const tag = D.discipline[S.reviewTag];
    return `<section class="review-detail num">
      <div class="duo"><h2>${tag.name}</h2><span>${tag.records.length} 笔 · 胜率 ${tag.win}</span></div>
      <div class="duo review-stat"><span>平均影响 <b>${signed(tag.average, 2)}R</b></span>
        <span>净影响 <b>${impact(tag.effect)}</b></span></div>
      <p>${tag.note}</p>
      <div class="review-list tag-list">
        <div><span>记录时间</span><span>标的</span><span>${S.reviewTag === 1 ? "否决依据" : "影响"}</span><span>净影响</span></div>
        ${tag.records
          .map((r) => {
            const open = r.slot != null;
            const row = `<span>${r.stamp}</span><b>${r.name}</b><span>${r.reason ?? signed(r.r, 2) + "R"}</span>
            <b class="${r.effect < 0 ? "c-down" : "c-up"}">${impact(r.effect)}</b>`;
            return open
              ? `<button data-review-fill="${D.fills.indexOf(r)}" ${S.tagRead[S.reviewTag] === D.fills.indexOf(r) ? 'aria-current="true" title="上次读到这里"' : ""}>${row}</button>`
              : `<div>${row}</div>`;
          })
          .join("")}
      </div>
      <p>${S.reviewTag === 1 ? "否决记录不计入成交成本。" : "点选一笔查看时段与成本拆解。"}${S.reviewTag === 3 ? "胜率按实际盈亏统计，影响按原计划对照。" : ""}</p>
      ${S.reviewTag === 3 ? `<div class="duo">${D.waterfallSteps[5].trades.map((t) => `<button class="btn-link" data-open-inst="${t.id}" data-open-tf="日线">回看 ${t.date} ${t.sym.split(" ")[0]} →</button>`).join("")}</div>` : ""}
    </section>`;
  }

  function renderReview(S) {
    const blindMode = S.revSubTab === "blind";
    const costs = S.revSubTab === "tca";
    const tagMode = S.revSubTab === "tags";
    const wfSel = D.waterfallSteps[S.wfSelected] || D.waterfallSteps[5];
    const noComp = S.revNoComparator,
      tca = D.intradayTca;

    /* FULL-CANVAS ISOLATED BLIND REPLAY MODE */
    if (blindMode) {
      const lock = S.blindLock;
      const step = lock?.step ?? S.replayStep;
      const time = DECISION.replayTime(step);
      const seen = lock?.seen ?? S.replaySeen;
      const bars = DITTO_CHARTS.replayBars();
      const price = Number(bars[step - 1].c.toFixed(2));
      const endPrice = lock ? Number(bars.at(-1).c.toFixed(2)) : null;
      const dec = lock?.choice || S.blindDecision;
      const older = Object.entries(S.replayDrafts).filter(([i, d]) => +i !== step && (d.choice || d.note));
      const retry = seen === bars.length;
      const known = seen - step,
        fresh = bars.length - seen;
      const extent = retry
        ? "再次练习 · 后续 " + known + " 根均已看过"
        : known
          ? `此前已看至 ${DECISION.replayTime(seen)}　·　${known} 根已看　·　${fresh} 根首次揭示`
          : `从 ${time} 起，首次揭示后续 ${fresh} 根行情。`;
      const status = retry
        ? "再次练习 · 已看至 13:20"
        : seen > step
          ? `已看过 ${DECISION.replayTime(seen)} 的行情，本次标为回看。`
          : `首次观察 · 只看到 ${time} 的行情`;
      return `<div class="blind-workspace num">
        <div class="duo hair-b replay-header">
          <div><b class="disp">中芯国际</b>　<span class="c-3">688981.SH</span>　<span>5 分钟回放</span>　<span class="c-3">第 ${lock ? 28 : step} / 28 根</span></div>
          <div class="duo">
            ${
              lock
                ? '<span class="c-steel">已揭示至 13:20</span>'
                : `<button ${step <= 9 ? "disabled" : ""} class="btn btn-ghost btn-sm" data-action="replayPrev">后退 1 根　[</button>
            <button ${step >= 24 ? "disabled" : ""} class="btn btn-subtle btn-sm" data-action="replayNext">推进 1 根　]</button>`
            }
            <button class="btn-link" data-rev-tab="alpha">退出盲测</button>
          </div>
        </div>
        <div class="dyn-split replay-split">
          <div class="hair-r replay-plot"><canvas id="rev-replay"></canvas></div>
          <aside class="pane-sub replay-panel">
            <div class="replay-origin">
              <div class="duo"><b class="tri tri-fact">原始买入</b><b>10:15　94.12 元</b></div>
              <div class="duo"><span class="tri tri-plan">原计划 · 入场 / 止损 / 目标</span><span>94.80 / 87.40 / 113.30</span></div>
              <div class="duo"><span>买入时市场宽度</span><span>64%</span></div>
            </div>
            <section class="replay-judgment">
              <div class="duo"><h2>${lock ? "本次判断" : "观察至"} <time>${time}</time></h2>
                <span class="c-steel">${lock ? "已锁定" : seen > step ? "回看" : "待判断"}</span>
              </div>
              <div class="duo observe-close"><span>本根收盘价</span><b>${fmtP(price)} 元</b></div>
              <p role="status" class="seen-line ${seen > step ? "c-warn" : "c-3"}">${lock ? extent : status}</p>
              ${
                !lock
                  ? `<fieldset>
                <legend>在 ${time}，你会怎么做？</legend>
                ${["按计划继续持有", "减仓一半", "全部退出"]
                  .map(
                    (opt) =>
                      `<button type="button" class="replay-option" aria-pressed="${dec === opt}" data-blind-choice="${opt}"><i></i>${opt}</button>`,
                  )
                  .join("")}
              </fieldset>
              <label for="judgment-note">判断理由 <span class="c-3">（可选）</span></label>
              <textarea id="judgment-note" class="field" rows="3" placeholder="哪条证据影响了你的判断？" data-blind-note>${D.escape(S.blindNote)}</textarea>
              <button class="btn btn-primary btn-lg" ${!dec ? "disabled" : ""} data-action="revealBlind">锁定 ${time} 的${seen > step ? "回看" : "判断"}，${retry ? "再看后续行情" : "揭示后续行情"}</button>
              <p class="c-3">${older.length > 3 ? `另有 ${older.length} 个时刻的草稿，回到对应时刻可继续。` : older.length ? `草稿保留在 ${older.map(([i]) => DECISION.replayTime(+i)).join("、")}。` : "切换时刻会分别保留本轮草稿。"}</p>`
                  : `<div class="locked-choice">
                <h3>${dec}</h3>
                <p>${D.escape(lock.note) || "未填写判断理由"}</p>
              </div>
              <div class="replay-consequence">
                <div class="duo"><b>原始记录</b><b>冲高提前止盈</b></div>
                <div class="duo c-3"><span>当时理由</span><span>未记录</span></div>
                <div class="duo"><b>后续行情</b><b>13:20　${fmtP(endPrice)} 元</b></div>
                <div class="duo"><span>较 ${time} 收盘价</span><b>${(endPrice > price ? "+" : "") + (endPrice - price).toFixed(2).replace("-", "−")} 元 / 股</b></div>
              </div>
              <button class="btn btn-subtle" data-action="resetBlind">再练本段</button>`
              }
            </section>
          </aside>
        </div>
      </div>`;
    }

    return `
      <div style="display:grid;grid-template-rows:auto 1fr;flex:1;min-height:0">
        <div class="hair-b" style="padding:18px 28px 16px;display:flex;justify-content:space-between;align-items:flex-end;gap:20px;flex-wrap:wrap">
          <div class="editorial">
            ${
              costs || tagMode
                ? `<h1>${costs ? "成交时段与执行成本" : "交易纪律与计划偏差"}</h1>
            <div class="c-3 num">12 月 9 日至 15 日　·　${costs ? "18 笔可核对，7 笔缺少成交时刻" : "胜率按盈亏统计，净影响与原计划对照"}</div>`
                : `
            <h1>本周盈利 4.14%${noComp ? "" : "，落后模型 1.62 个百分点"}</h1>
            ${noComp ? "" : `<p>两次提前止盈拖累 <b>1.60</b> 个百分点，三次主动否决贡献 <b>1.12</b> 个百分点。</p>`}
            <div class="c-3 num">12 月 9 日至 15 日　·　实盘收益 +¥52,380　·　外部净入金 +¥10,000</div>`
            }
          </div>
          <div style="display:flex;gap:10px;align-items:center">
            <div class="seg">
              <button class="${S.revSubTab === "alpha" ? "active" : ""}" data-rev-tab="alpha">三账户归因</button>
              <button class="${S.revSubTab === "tca" ? "active" : ""}" data-rev-tab="tca">日内成本 TCA</button>
              <button class="${S.revSubTab === "tags" ? "active" : ""}" data-rev-tab="tags">纪律标签</button>
              <button data-rev-tab="blind">独立盲测</button>
            </div>
            <button class="btn btn-ghost btn-sm" data-toast="已导出本周研究复盘归档">导出手记</button>
          </div>
        </div>

        <div class="dyn-split" style="grid-template-columns:1.42fr 1fr">
          <section class="hair-r" style="padding:18px 28px;display:flex;flex-direction:column;gap:12px;min-height:0">
            ${
              S.revSubTab === "tca"
                ? `
              <div class="sec-head">
                <span class="sec-title">A 股 T+1 日内执行成本（TCA）</span>
                <span class="sec-meta num">每个时段不足 20 笔，仅供个案复核</span>
              </div>
              <div class="band" style="grid-template-columns:repeat(4,1fr);margin:0">
                <div class="band-cell"><span class="c-3" style="font-size:12px">隔夜跳空成本</span><span class="num c-manual" style="font-size:19px;font-weight:600">+${tca.overnightGapBps} bp</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">VWAP 超额（额权）</span><span class="num c-up" style="font-size:19px;font-weight:600">+${tca.vsVwapAmountWeighted} bp</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">VWAP 超额（等权）</span><span class="num c-up" style="font-size:19px;font-weight:600">+${tca.vsVwapEqualWeighted} bp</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">T+0 锁仓 MAE</span><span class="num c-down" style="font-size:19px;font-weight:600">${tca.t0MaePct}%</span></div>
              </div>
              <table class="dt" style="font-size:13px">
                <thead><tr><th>成交时段 · 选一行看明细</th><th class="r">N / 额占</th><th class="r">胜率</th><th class="r">VWAP 超额</th><th class="r">期望 R</th></tr></thead>
                <tbody>
                  ${tca.buckets.map((b, i) => `<tr data-review-slot="${i}" class="${i === S.reviewSlot ? "sel" : ""}"><td><button aria-pressed="${i === S.reviewSlot}" data-review-slot="${i}">${b.slot}</button></td><td class="r num c-2">${b.n} · ${b.amtShare}</td><td class="r num">${b.win}</td><td class="r num ${b.vwapBps >= 0 ? "c-up" : "c-down"}" style="font-weight:600">${b.vwapBps >= 0 ? "+" : "−"}${Math.abs(b.vwapBps).toFixed(1)} bp</td><td class="r num ${b.expR >= 0 ? "c-up" : "c-down"}" style="font-weight:600">${b.expR >= 0 ? "+" : "−"}${Math.abs(b.expR).toFixed(2)}R</td></tr>`).join("")}
                </tbody>
              </table>
            `
                : S.revSubTab === "tags"
                  ? `
              <div class="sec-head"><span class="sec-title">交易纪律 · 相对计划的影响</span><span class="sec-meta num">仅纳入风险预算大于零的记录</span></div>
              <table class="dt" style="font-size:13px">
                <thead><tr><th>标签</th><th class="r">笔数</th><th class="r">胜率</th><th class="r">平均 R</th><th class="r">净影响</th></tr></thead>
                <tbody>
                  ${D.discipline
                    .map(
                      (tag, i) => `<tr data-review-tag="${i}" class="${i === S.reviewTag ? "sel" : ""}">
                    <td><button data-review-tag="${i}" aria-pressed="${i === S.reviewTag}">${tag.name}</button></td>
                    <td class="r num">${tag.records.length}</td><td class="r num">${tag.win}</td>
                    <td class="r num ${tag.average < 0 ? "c-down" : "c-up"}">${signed(tag.average, 2)}R</td>
                    <td class="r num ${tag.effect < 0 ? "c-down" : "c-up"}">${impact(tag.effect)}</td>
                  </tr>`,
                    )
                    .join("")}
                </tbody>
              </table>
            `
                  : noComp
                    ? `
              <div style="flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;text-align:center">
                <span class="stamp stamp-warn">独立比较对象不足</span>
                <div class="disp" style="font-size:19px;font-weight:600">未指定独立 Model 与 Paper 基准</div>
                <div class="c-2" style="max-width:420px">上方净损益仍可核对，绑定独立比较对象后方展示归因瀑布。</div>
                <button class="btn btn-subtle btn-sm" data-action="toggleNoComp">绑定 Model v3.4 与 Paper 主验证</button>
              </div>
            `
                    : `
              <div class="sec-head">
                <span class="sec-title">模型 → 模拟 → 实盘</span>
                <span class="sec-meta">收益率用 %，贡献用百分点　·　聚焦图后 ← → 切换　Tab 查看证据</span>
              </div>
              <div style="flex:1;min-height:0;position:relative;overflow:hidden"><canvas id="rev-wf" tabindex="0" role="slider" aria-label="周归因，左右切换"
              aria-valuemin="1" aria-valuemax="${D.waterfallSteps.length}" aria-valuenow="${S.wfSelected + 1}"
              aria-valuetext="${wfSel.full} ${signed(wfSel.val, 2)}${wfSel.isTotal ? "%" : " 个百分点"}，第 ${S.wfSelected + 1} 项，共 ${D.waterfallSteps.length} 项" style="position:absolute;inset:0;width:100%;height:100%;display:block;cursor:pointer"></canvas></div>
              <div class="hair-t" style="padding-top:8px;display:flex;justify-content:space-between;font-size:12px;color:var(--ink-3)">
                <span>算术对平：Model 5.76% − 0.62 − 0.94 = Paper 4.20% + 1.12 − 1.60 + 0.42 = Manual 4.14%</span>

              </div>
            `
            }
          </section>

          <aside class="pane-sub" style="padding:18px 24px;display:flex;flex-direction:column;gap:16px;overflow-y:auto">
            ${
              S.revSubTab !== "alpha"
                ? `
                <div class="duo week-return"><span>${noComp ? "周归因 · 无独立对照" : "周归因 · " + wfSel.full + "　" + signed(wfSel.val, 2) + (wfSel.isTotal ? "%" : " 个百分点")}</span>
                  <button class="btn-link" data-rev-tab="alpha">返回周归因</button></div>
                ${S.revSubTab === "tca" ? executionEvidence(S) : tagEvidence(S)}`
                : noComp
                  ? "尚未选择比较账户。"
                  : `
            <div style="display:flex;flex-direction:column;gap:6px">
              <div class="sec-head">
                <span class="sec-title">${wfSel.full}</span>
                <span class="num ${wfSel.val >= 0 ? "c-up" : "c-down"}" style="font-size:16px;font-weight:600">${wfSel.isTotal ? `+${wfSel.val.toFixed(2)}%` : `${wfSel.val >= 0 ? "+" : "−"}${Math.abs(wfSel.val).toFixed(2)} 个百分点`}</span>
              </div>
              <p class="c-2" style="font-size:13px;line-height:1.55">${wfSel.desc}</p>
            </div>

            <div style="display:flex;flex-direction:column">
              <div class="sec-meta" style="padding-bottom:8px;font-weight:600;color:var(--ink-1)">逐笔证据</div>
              ${wfSel.trades
                .map((t) =>
                  t.id
                    ? `<button class="trade-link hair-t" data-open-inst="${t.id}" data-open-tf="日线">
                    <span class="duo"><b>${t.sym}</b><b class="num">${t.impact}</b></span>
                    <span class="c-3 tri tri-plan">原计划　${t.plan}</span>
                    <span class="duo"><span class="tri tri-fact">${t.date}　${t.action}　${fmtP(t.price)} 元</span>
                    <b class="c-steel">回看 ${t.date} ↗</b></span></button>`
                    : `
                <div class="hair-t evidence-row" tabindex="0" role="group" aria-label="${t.sym} ${t.impact}" style="padding:11px 0;display:flex;flex-direction:column;gap:4px;font-size:13px">
                  <div style="display:flex;justify-content:space-between"><b>${t.sym}</b><span class="num" style="font-weight:600">${t.impact}</span></div>
                  <div class="c-3"><span class="tri tri-plan">原计划</span> ${t.plan}</div>
                  <div class="duo"><span><span class="tri tri-fact">实绩</span> ${t.actual}</span>
                  </div>
                </div>
              `,
                )
                .join("")}
            </div>

            <div class="memo">
              <h2>下周复查</h2>
              <p>${["模型在期初选择了哪些标的？", "哪些成本来自同一笔交易的多次拆分？", "开盘后推迟成交，依据是什么？", "模拟账户的跟跑差距来自哪几笔成交？", "否决时依据的是解禁日期，还是跳空幅度？", "两次提前退出时，价格走势支持这个决定吗？", "现金时点和取整能否解释这部分差额？", "实盘相对模拟账户的差距来自哪些决定？"][S.wfSelected]}</p>
              <small>${S.wfSelected === 5 ? "先重看当时的判断，再对照原定止盈条件。" : "复核当时的记录，再决定是否修改规则。"}</small>
            </div>
            `
            }
            ${S.revSubTab === "alpha" ? `<button class="btn btn-subtle" style="margin-top:auto;min-height:38px" data-rev-tab="blind">独立样本盲测 →</button>` : ""}
          </aside>
        </div>
      </div>
    `;
  }

  return {
    cashEquation,
    cashChange,
    canRegister,
    ledgerAction,
    renderSignals,
    renderAccounts,
    renderRisk,
    renderReview,
  };
})();
