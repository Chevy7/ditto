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

  // The confirmation and the resulting batch share the same budget and sector checks.
  function checks(S, selected, b) {
    const orders = [...selected]
      .sort((a, b) => a - b)
      .map((i) => ({
        i,
        sig: D.signals[i],
        risk: D.computeSignalRisk(D.signals[i], S.sessionMode === "live", S.signalShares[i]),
      }));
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
    const reinstated = restore && D.computeScenario(restore, S.sessionMode === "live", S.signalShares);
    const summary = restore
      ? `恢复后现金 ${fmtY(reinstated.postCash)}　·　${checks(S, restore, reinstated).conflicts} 项超限`
      : `当前 ${S.batchSelected.length} 笔选择不变`;
    return `<div class="undo-veto num" role="status">
      <div class="duo"><b>已否决${sig.name}${sig.side === "sell" ? "退出" : "买入"}　<small>${reason}</small></b>
        <button class="btn-link" data-action="undoVetoSignal" data-idx="${i}">${restore ? "撤销否决，恢复原 " + restore.length + " 笔" : "撤销否决，恢复待复核（不勾选）"}</button></div>
      <div class="c-2">${summary}</div></div>`;
  }

  function cashDistance(before, after) {
    // Each endpoint uses the same zero and scale, even across a cash shortfall.
    const lo = Math.min(0, before, after),
      hi = Math.max(0, before, after);
    const x = (v) => Math.round(6 + ((v - lo) * 282) / (hi - lo || 1));
    const a = x(before),
      b = x(after),
      zero = x(0);
    const delta = after - before;
    const label = (delta < 0 ? "少回笼 " : "少支出 ") + fmtY(Math.abs(delta));
    const bar = (end, y, color) =>
      `<rect x="${Math.min(zero, end)}" y="${y}" width="${Math.abs(end - zero)}" height="5" fill="var(--${color})"/>`;
    return `<div class="cash-delta num" role="img" aria-label="可用现金从 ${fmtY(before)} 到 ${fmtY(after)}，${label}">
      <span>${label}</span>
      <div><small>当前</small><small>否决后</small></div>
      <svg viewBox="0 0 294 52" preserveAspectRatio="none" aria-hidden="true">
        <path d="M${zero} 5V49" stroke="var(--ink-2)" />
        ${bar(a, 10, "ink-3")}${bar(b, 38, after < 0 ? "warn" : "steel")}
        <path d="M${a} 18V26.5H${b}V35" stroke="var(--warn)" stroke-width="1.5" fill="none"/>
      </svg>
    </div>`;
  }

  function vetoPanel(S, i, included, fromBatch) {
    const sig = D.signals[i];
    const sell = sig.side === "sell";
    const side = sell ? "退出" : "买入";
    const qty = (S.signalShares[i] ?? sig.shares).toLocaleString();
    const ids = included ? S.batchSelected : [i];
    const remaining = ids.filter((id) => id !== i);
    const scenario = (list) => {
      const b = D.computeScenario(list, S.sessionMode === "live", S.signalShares);
      return { ...b, ...checks(S, list, b), sector: b.sectorLimits.find((x) => x.sector === sig.sector) };
    };
    const now = scenario(ids),
      after = scenario(remaining);
    const r = after.sector;
    const amount = Math.abs(now.postCash - after.postCash);
    const gap = !after.cashOk;
    const count = included ? remaining.length : S.batchSelected.length;
    const next = included || fromBatch ? (count ? "，返回 " + count + " 笔核对" : "，返回批量") : "计划";
    const context = included
      ? after.orders
          .map(({ sig, risk }) => sig.name + " " + risk.shares.toLocaleString() + " 股")
          .join("　·　") || "本批不再有待执行计划"
      : S.batchSelected.length
        ? "本笔未勾选，仅对照单笔与实盘。所选 " + count + " 笔不变。"
        : "仅对照单笔计划与当前实盘。";
    const issue = after.over[0];
    const note = issue
      ? issue.sig.name + "仍超 " + fmtY(issue.risk.overYuan)
      : after.breaches.map((x) => x.sector + "超限").join("、") || (gap ? "现金不足" : "均在限额内");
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
      <h3>否决${side}，${sell ? "保留" : "不再买入"}${sig.name} ${qty} 股</h3>
      <div class="veto-context">${included && count ? "余下 " + count + " 笔　" : ""}${context}</div>
      <div class="veto-result ${gap ? "deficit" : ""}">
        <div><span>${gap ? (now.cashOk ? "新增现金缺口" : "现金缺口") : "否决后可用现金"}</span>
          <strong>${fmtY(Math.abs(after.postCash))}</strong></div>
        ${cashDistance(now.postCash, after.postCash)}
      </div>
      <table class="veto-table" aria-label="否决前后对照">
        <thead><tr><th>核对项目</th><th>${included ? "当前 " + ids.length + " 笔" : "执行单笔"}</th>
        <th>${included ? "否决后 " + count + " 笔" : "否决后"}</th><th>对组合的影响</th></tr></thead>
        <tbody>
        ${row(sell ? "退出回笼" : "买入支出", fmtY(sell ? now.sellAmt : now.buyAmt), fmtY(sell ? after.sellAmt : after.buyAmt), "减少 " + fmtY(amount))}
        ${row("预计可用现金", fmtY(now.postCash), fmtY(after.postCash), gap ? "缺口 " + fmtY(-after.postCash) : now.cashOk ? "余额充足" : "缺口已消除", gap)}
        ${row(r.sector + "占比 <small>上限 " + r.lim + "%</small>", now.sector.postPct.toFixed(1) + "%", r.postPct.toFixed(1) + "%", r.breached ? "超出 " + (r.postPct - r.lim).toFixed(1) + " 个百分点" : "限额内")}
        ${row("超限项目", now.conflicts + " 项", after.conflicts + " 项", note)}
        </tbody>
      </table>
      <div class="duo reason-heading"><b>否决理由</b><small>写入本次复盘手记</small></div>
      <div class="reasons">${reasons(primary)}
        <button class="btn-link" aria-expanded="${S.moreReasons}" data-action="moreReasons">${S.moreReasons ? "收起" : "其他原因"}</button>
      </div>
      ${S.moreReasons ? `<div class="reasons secondary-reasons">${reasons(secondary)}</div>` : ""}
      <footer><div class="actions">
        <button class="btn btn-subtle" data-action="cancelVeto">保留${side}计划</button>
        <button class="btn btn-primary" data-confirm-veto="${picked}" ${picked ? "" : "disabled"}>否决${side}${next}</button>
      </div><small>只更新待复核计划，实盘账本保持不变。</small></footer>
    </div>`;
  }

  function renderSignals(S) {
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const sigIdx = S.selectedSignal;
    const sig = D.signals[sigIdx] || D.signals[0];
    const overrideSh = S.signalShares[sigIdx] != null ? S.signalShares[sigIdx] : sig.shares;
    const risk = D.computeSignalRisk(sig, live, overrideSh);
    const singleScen = D.computeScenario([sigIdx], live, S.signalShares);
    const batchScen = D.computeScenario(S.batchSelected, live, S.signalShares);
    const committed = S.committedSignals[sigIdx];
    const vetoed = S.vetoedSignals[sigIdx];
    const isSell = sig.side === "sell";
    const isBlocked = sig.auctionVerdict === "blocked_limit_or_halt";
    const recordExecuted = !!S.signalExecutedFact[sigIdx];

    const fromBatch = S.returnRoute === "signals" && S.returnLabel === "批量";
    const included = S.batchSelected.includes(sigIdx);
    const compare = included && S.batchSelected.length > 1;
    const pendingCnt = DECISION.pending(S);
    const doneCnt = 12 + Object.keys(S.committedSignals).length;
    const vetoCnt = 4 + Object.keys(S.vetoedSignals).length;

    const batch = S.sigLayout === "batch";
    function groupStatus() {
      const otherLimits = batchScen.sectorLimits.filter(
        (r) => r.breached && S.batchSelected.some((i) => D.signals[i].sector === r.sector),
      );
      const issues = otherLimits.map((r) => `${r.sector}超出 ${(r.postPct - r.lim).toFixed(1)} 个百分点`);
      for (const i of S.batchSelected) {
        const r = D.computeSignalRisk(D.signals[i], live, S.signalShares[i]);
        if (r.overBudget) issues.push(`${D.signals[i].name}单笔超出 ${fmtY(r.overYuan)}`);
      }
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
              <span class="sec-meta num">待复核 ${pendingCnt} · 已录 ${doneCnt} · 否决 ${vetoCnt}</span>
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
              <div><b class="c-warn">历史只读（2026-05-20 收盘）</b>：仅展示当日信号快照，禁止登记或否决。</div>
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
                  <th>标的 · 实盘 → 模型目标</th>
                  <th>建议</th>
                  <th class="r">${live ? "现价 / 跳空" : "收盘 / 涨跌"}</th>
                  ${batch && !hist ? '<th class="r">数量（股）</th><th class="r">现金变动</th>' : S.sigLayout !== "audit" ? "<th>预检</th>" : ""}
                </tr>
              </thead>
              <tbody>
                ${D.signals
                  .map((r, i) => {
                    const chk = S.batchSelected.includes(i);
                    const disabled =
                      hist ||
                      r.auctionVerdict === "blocked_limit_or_halt" ||
                      !!S.committedSignals[i] ||
                      !!S.vetoedSignals[i];
                    const qty = S.signalShares[i] ?? r.shares;
                    return `
                    <tr ${batch ? 'tabindex="-1"' : ""} class="${i === sigIdx ? "sel" : ""}" aria-current="${S.sigLayout === "batch" && i === sigIdx}" data-select-signal="${i}" style="${hist ? "opacity:0.75" : ""}">
                      <td><input type="checkbox" aria-label="勾选 ${r.name}" ${chk && !disabled ? "checked" : ""} ${disabled ? "disabled" : ""} data-batch-idx="${i}"></td>
                      <td>
                        <div style="font-weight:500">${r.name} <span class="num c-3">${r.id.slice(0, 6)}</span>
                          ${S.committedSignals[i] ? `<span class="c-ok" style="margin-left:5px;font-size:12px">● 已录</span>` : S.vetoedSignals[i] ? `<span class="c-3" style="margin-left:5px;font-size:12px">已否决</span>` : ""}
                        </div>
                        <div class="c-3 num" style="font-size:12px">${r.wManual} → ${r.wModel}</div>
                      </td>
                      <td><span class="stamp stamp-${r.actType === "neutral" ? "neutral" : "steel"}">${r.action}</span></td>
                      <td class="r num">
                        <span style="font-weight:500">${fmtP(live ? r.live : r.close)}</span>
                        <div class="${r.chg >= 0 ? "c-up" : "c-down"}" style="font-size:12px">${live ? r.gapAtr : `${r.chg >= 0 ? "+" : "−"}${Math.abs(r.chg).toFixed(2)}%`}</div>
                      </td>
                      ${
                        batch && !hist
                          ? `<td class="r num ${qty !== r.shares ? "c-steel" : "c-2"}">${disabled ? "—" : qty.toLocaleString()}${qty !== r.shares ? '<div class="c-3">已缩量</div>' : ""}</td>
                           <td class="r num">${
                             disabled
                               ? `<span class="c-3">${DECISION.done(S, i) ? "已处理" : "停牌"}</span>`
                               : chk
                                 ? `<b>${r.side === "sell" ? "+" : "−"}${fmtY(qty * (live ? r.live : r.planPrice))}</b>`
                                 : '<span class="c-3">未计入</span>'
                           }</td>`
                          : S.sigLayout === "audit"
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
          ${batch && !hist && S.batchSelected.length ? cashLedger(batchScen) : ""}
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
      const heading = `<div class="duo"><h2>${sig.name} <small>${sig.id}　${sig.action}</small></h2>
        <button class="btn-link" data-open-inst="${sig.id}" data-open-tf="15m">看图 ↗</button></div>`;
      if (hist || isBlocked) return heading + `<p>${hist ? sig.histCompliance : sig.auctionTrend}</p>`;
      if (vetoed)
        return (
          heading +
          undoVeto(S, sigIdx) +
          '<button class="btn btn-subtle" data-action="nextPendingSignal">下一笔 →</button>'
        );
      if (committed)
        return (
          heading +
          `<div class="reading"><h3>登记完成</h3>
        <p><span class="tri tri-fact">${committed.time}　${committed.sideLabel} ${committed.shares} 股 × ${fmtP(committed.price)} 元</span>　${committed.entryId}</p></div>
        <div class="duo"><button class="btn-link" data-action="undoCommitSignal" data-idx="${sigIdx}">撤销登记</button>
        <button class="btn btn-primary" data-action="nextPendingSignal">下一笔 →</button></div>`
        );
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
            const row = find(D.computeScenario(ids, live, { ...S.signalShares, [sigIdx]: qty }));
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
      if (S.vetoOpen) return heading + vetoPanel(S, sigIdx, included, fromBatch);
      const adjustable = !isSell && ((risk.overBudget && sig.resized1RShares < sig.shares) || cut);
      const originalQty = D.computeSignalRisk(sig, live, sig.shares);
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
        `<p class="c-3">${sig.source}　·　${sig.auctionTrend}</p>
        ${
          adjustable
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
          ${row(isSell ? "回笼金额（元）" : "买入金额（元）", Math.round(sig.planPrice * sig.shares), Math.round(risk.draftPx * overrideSh))}
          ${isSell ? row("卖出后持有（股）", 0, 0) : row("止损风险（元）", risk.planRisk, risk.draftRisk)}
          </tbody></table>`
        }
        <div class="duo size-decision">
          <div><small>${isSell ? "卖出后预计现金" : "单笔预算 1% · " + fmtY(risk.budgetYuan) + "　止损 " + fmtP(sig.stop)}</small>
            <strong class="${risk.overBudget ? "c-warn" : ""}">${isSell ? fmtY(singleScen.postCash) : "单笔风险 " + risk.draftPct.toFixed(2) + "%　" + (risk.overBudget ? "超出 " + fmtY(risk.overYuan) : cut ? "已回到预算内" : "预算内")}</strong></div>
          ${adjustable ? `<button class="btn ${cut ? "btn-subtle" : "btn-primary"}" data-action="resizeSignal1R" data-idx="${sigIdx}">${cut ? "恢复 " + sig.shares.toLocaleString() + " 股" : "试算缩至 " + sig.resized1RShares.toLocaleString() + " 股"}</button>` : ""}
        </div>
        <button class="acc-btn" data-toggle-acc="auction">竞价与盘口　<span class="c-3">点差 ${sig.spreadBps} bp　·　占深度 ${sig.orderToDepthPct}%</span><span>${S.sigAccAuction ? "收起" : "展开"}</span></button>
        ${S.sigAccAuction ? `<p>量比 ${sig.auctionVolRatio}　·　五档买盘深度 ¥${sig.depth5Wan} 万　·　OBI ${sig.obi5}</p>` : ""}
        <div class="duo adjust"><span>${compare ? "所选 " + S.batchSelected.length + " 笔中，调整 " + sig.name : "仅试算" + sig.name + (!included && S.batchSelected.length ? " · 未勾选" : "")}</span>
          <button class="btn-link" data-action="openRiskFromSignal">查看单笔对组合的影响 →</button></div>
        <div class="paired exposure">${
          compare
            ? exposure()
            : `<div class="duo"><span>${sector.sector}占比　${sector.basePct}% → <b>${sector.postPct}%</b>　<small>上限 ${sector.lim}%</small></span>
          <strong class="${sector.breached ? "c-warn" : ""}">${sector.breached ? "超出 " + (sector.postPct - sector.lim).toFixed(1) + " 个百分点" : "限额内"}</strong></div>`
        }</div>
        ${
          fromBatch
            ? `<div class="duo back-batch"><button class="btn btn-subtle" data-action="openVeto">否决信号 (V)</button>
          <button class="btn btn-subtle" data-action="registerSingle">去单笔登记</button>
          <button class="btn ${risk.overBudget ? "btn-subtle" : "btn-primary"} return-quantity" data-action="returnBack">${included ? "按 " + overrideSh.toLocaleString() + " 股返回批量核对" : "返回批量 · 保留原选择"} →</button></div>`
            : `
        <div class="duo fact-check"><label><input type="checkbox" data-action="toggleExecutedFact" data-idx="${sigIdx}" ${recordExecuted ? "checked" : ""}> 已实际${isSell ? "卖出" : "买入"} ${overrideSh.toLocaleString()} 股，按成交记录登记</label>
        ${recordExecuted ? `<input class="field" type="time" step="1" data-time="${sigIdx}" aria-label="成交时刻" value="${S.times[sigIdx] || sig.executedAtDefault}">` : "<small>尚未登记</small>"}</div>
        <div class="actions"><button class="btn btn-subtle" data-action="openVeto">否决信号 (V)</button>
        <button class="btn btn-primary" data-action="commitSignal" ${recordExecuted ? "" : "disabled"}>登记已成交的${isSell ? "卖出" : "买入"}</button></div>`
        }`
      );
    }
  }

  function browsePanel(S) {
    const i = S.selectedSignal,
      s = D.signals[i],
      r = D.computeSignalRisk(s, S.sessionMode === "live", S.signalShares[i]);
    const reason = DECISION.done(S, i)
      ? "已处理"
      : r.overBudget
        ? "单笔风险超出预算 " + fmtY(r.overYuan)
        : s.auctionLabel;
    return `<h2>${s.name} <small>${s.action}</small></h2><div class="reading">
      <h3 class="c-warn">${reason}</h3><p>${S.sessionMode === "hist" ? s.histCompliance : s.auctionTrend}</p>
      <div class="duo"><span>计划价 ${fmtP(s.planPrice)} → 试算价 ${fmtP(r.draftPx)}</span><b>${s.gapAtr}</b></div></div>
      <button class="btn btn-primary" data-sig-layout="audit">核对${s.name} →</button>
      <div class="reading"><h3>其他待关注信号</h3>
      ${D.signals.map((a, j) => (i === j || DECISION.done(S, j) ? "" : `<button class="duo hair-b" data-select-signal="${j}">${a.name}<span>${D.computeSignalRisk(a, S.sessionMode === "live", S.signalShares[j]).overBudget ? "单笔风险超出预算" : a.auctionLabel}　→</span></button>`)).join("")}</div>`;
  }

  function cashLedger(b) {
    const movement = b.postCash - b.baseCash;
    return `<section class="cash-ledger num">
      <div class="duo"><h3>所选信号的资金变化</h3><small>仅计入勾选项</small></div>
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
    if (!n || S.sessionMode === "hist")
      return `<h2>批量试算</h2><p>${S.sessionMode === "hist" ? "历史快照仅供查看。" : "勾选左侧信号，合并查看可用现金和行业占比。停牌和已处理的信号无法加入。"}</p>`;
    const live = S.sessionMode === "live";
    const { orders, sectors, breaches, buys, over, conflicts } = checks(S, selected, b);
    const adjusted = buys.filter(({ sig, risk }) => !risk.overBudget && risk.shares !== sig.shares);
    const passed = sectors.filter((row) => !row.breached);
    const within = buys.filter(({ sig, risk }) => !risk.overBudget && risk.shares === sig.shares);
    const total = passed.length + within.length;
    const original = D.computeScenario(selected, live, {});
    const adjustment = b.postCash - original.postCash;
    return `<div class="batch-head duo">
        <h2>已选 ${n} 笔　<span class="${conflicts ? "c-warn" : "c-steel"}">${conflicts ? conflicts + " 项超限" : "均在限额内"}</span></h2>
        <button class="btn-link" data-action="clearBatch">清空选择</button>
      </div>
      <div class="batch-body num">
        ${
          conflicts
            ? `<section class="breaches" aria-label="超限项">
          ${breaches
            .map(
              (row) => `<div class="breach">
            <div class="duo"><strong>${row.sector}超出 ${(row.postPct - row.lim).toFixed(1)} 个百分点</strong>
              <b>${row.basePct.toFixed(1)}% → ${row.postPct.toFixed(1)}%</b></div>
            ${limitBar(row)}
            <div class="duo"><small>行业上限 ${row.lim}%</small><small>${n} 笔合计</small></div>
          </div>`,
            )
            .join("")}
          ${over
            .map(
              ({ i, sig, risk }) => `<button class="check-link duo" data-audit="${i}">
            <b>${sig.name}单笔 ${risk.draftPct.toFixed(2)}%　超出 ${fmtY(risk.overYuan)}</b><span>单笔调整 →</span>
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
          <b>${sig.name}单笔 ${risk.draftPct.toFixed(2)}%　已回到预算内</b><span class="c-steel">复核数量 →</span>
        </button>`,
          )
          .join("")}
        <section class="cash-after">
          <div class="duo"><b class="tri tri-draft">预计可用现金</b><strong class="figure ${b.cashOk ? "" : "c-warn"}">${fmtY(b.postCash)}</strong></div>
          ${adjustment ? `<div class="duo change-line"><span>同价缩量前 ${fmtY(original.postCash)}</span><b>本次释放 +${fmtY(adjustment)}</b></div>` : ""}
        </section>
        ${
          total > 0
            ? `<details class="passed">
          <summary class="duo"><span>${total} 项在限额内</span><span class="c-steel">展开明细</span></summary>
          ${passed.map((row) => `<div class="duo"><span>${row.sector}行业 · 上限 ${row.lim}%</span><b>${row.basePct.toFixed(1)}% → ${row.postPct.toFixed(1)}%</b></div>`).join("")}
          ${within.map(({ i, sig, risk }) => `<button class="duo" data-audit="${i}"><span>${sig.name}单笔 · 上限 1%</span><b>${risk.draftPct.toFixed(2)}%　核对 →</b></button>`).join("")}
        </details>`
            : ""
        }
        <button class="btn-link risk-jump" data-action="openRiskFromBatch">查看所选 ${n} 笔的组合风险 →</button>
      </div>
      <div class="batch-foot">
        ${
          S.batchDraftNotice
            ? `<details class="receipt"><summary class="duo"><b>${S.batchDraftNotice}</b><span class="c-steel">查看草稿</span></summary>
          <div class="receipt-list">${orders.map(({ sig, risk }) => `<div class="duo hair-b"><span>${sig.name} · ${sig.side === "sell" ? "退出" : "买入"}</span><b>${risk.shares.toLocaleString()} 股 × ${fmtP(risk.draftPx)} 元</b></div>`).join("")}</div>
          </details>`
            : `<button class="btn btn-primary" data-action="generateBatchDrafts">生成 ${n} 笔待核对草稿</button>`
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
  function cashEquation(d) {
    const change = cashChange(d);
    if (d.side === "cash" && !change) return "请输入大于 0 的金额，最多保留两位小数。";
    if (!change) return "请填写有效的正数价格与股数";
    const result = D.CASH_LIVE + change;
    const flow =
      d.side === "cash" ? (change > 0 ? "入金" : "出金") : d.side === "buy" ? "买入支出" : "卖出回笼";
    return `<span class="cash-flow">${flow}</span> ${fmtY(D.CASH_LIVE)} ${change < 0 ? "−" : "+"} ${fmtY(Math.abs(change))} = <b class="${result < 0 ? "c-danger" : ""}">${fmtY(result)}</b>`;
  }
  function renderAccounts(S) {
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const tab = S.accTab,
      acc = D.accounts[tab] || D.accounts.manual;
    const d = S.manualDraft;
    const nextCash = D.CASH_LIVE + cashChange(d);
    const purpose =
      d.side === "buy" ? "买入" : d.side === "sell" ? "卖出" : d.direction === "out" ? "转出" : "转入";

    return `
      <div class="dyn-split" style="grid-template-columns:1fr 428px">
        <section class="hair-r" style="display:grid;grid-template-rows:auto 184px 1fr;min-height:0">
          <div class="hair-b" style="padding:14px 22px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
            <div style="display:flex;align-items:baseline;gap:14px;flex-wrap:wrap">
              <span class="figure c-1" style="font-size:28px"><span class="f-sym">¥</span>${acc.equity.toLocaleString()}<span class="f-dec">.00</span></span>
              <span class="num c-up" style="font-size:14px;font-weight:600">${acc.twrPeriod} ${acc.twr1y}</span>
              <span class="c-3" style="font-size:12px">${acc.writable && !hist ? "可登记实盘" : "只读核对"}</span>
            </div>
            <div class="seg">
              <button class="${tab === "model" ? "active" : ""}" data-acc-tab="model">Model 目标</button>
              <button class="${tab === "paper" ? "active" : ""}" data-acc-tab="paper">Paper 模拟</button>
              <button class="${tab === "manual" ? "active" : ""}" data-acc-tab="manual">Manual 实盘</button>
            </div>
          </div>

          <div class="hair-b" style="padding:10px 22px;display:flex;flex-direction:column;gap:4px">
            <div class="sec-head"><span class="sec-title">三账户近 1 年同窗 TWR</span><span class="sec-meta num">Model +21.40% · Paper +19.10% · Manual +18.42%</span></div>
            <div style="flex:1;position:relative;overflow:hidden"><canvas id="acc-twr" style="position:absolute;inset:0;width:100%;height:100%;display:block"></canvas></div>
          </div>

          <div style="display:flex;flex-direction:column;min-height:0;padding:10px 10px 4px">
            <div style="padding:0 12px 6px;display:flex;justify-content:space-between"><span class="sec-title">${acc.label} 持仓</span><span class="sec-meta num">可用现金 ${fmtY(acc.cash)}</span></div>
            <div style="flex:1;overflow-y:auto">
              <table class="dt">
                <thead><tr><th>标的</th><th class="r">股数</th><th class="r">成本 / 现价</th><th class="r">市值</th><th class="r">距止损</th></tr></thead>
                <tbody>
                  ${D.holdings
                    .slice(0, 6)
                    .map((r) => {
                      const px = hist
                        ? +(r.close * 0.91).toFixed(r.close >= 10 ? 2 : 3)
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
            <div class="sec-head"><span class="sec-title">历史账本分录（2026-05-20 只读）</span><span class="stamp stamp-warn">写入已锁</span></div>
            <div class="c-2" style="font-size:12.5px">历史模式仅查历史分录，恢复实时方可登记新交易。</div>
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
            <div style="display:flex;flex-direction:column;gap:10px;font-size:12.5px">
              ${
                d.side === "cash"
                  ? `<div class="duo"><span>资金方向</span><div role="group" aria-label="资金方向" class="seg">
                    <button data-draft-side="cash" data-direction="in" class="${d.direction !== "out" ? "active" : ""}">转入</button>
                    <button data-draft-side="cash" data-direction="out" class="${d.direction === "out" ? "active" : ""}">转出</button>
                    </div></div>
                    <label>${purpose}金额（元）<input class="field num" data-draft-field="amount" type="number" min="0.01" step="0.01" placeholder="请输入正数" value="${D.escape(d.amount || "")}"></label>`
                  : `
              <div><div class="c-3" style="margin-bottom:3px">标的</div><input class="field" data-draft-field="symbol" value="${D.escape(d.symbol)}"></div>
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
                <div><div class="c-3" style="margin-bottom:3px">成交日期</div><input class="field num" data-draft-field="date" value="${D.escape(d.date)}"></div>
                <div><div class="c-3" style="margin-bottom:3px">成交时刻</div><input class="field num" data-draft-field="time" value="${D.escape(d.time)}"></div>
              </div>
              <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px">
                <div><div class="c-3" style="margin-bottom:3px">成交价</div><input class="field num" data-draft-field="price" value="${D.escape(d.price)}"></div>
                <div><div class="c-3" style="margin-bottom:3px">股数</div><input class="field num" data-draft-field="shares" value="${D.escape(d.shares)}"></div>
                <div><div class="c-3" style="margin-bottom:3px">1R 止损</div><input class="field num" data-draft-field="stop" value="${D.escape(d.stop)}"></div>
              </div>
              `
              }
              <div class="hair-t hair-b cash-sum">
                <div class="duo"><span>可用现金</span><span class="c-3">本次登记后的预计余额</span></div>
                <div id="cash-sum" aria-live="polite">${cashEquation(d)}</div>
              </div>
              <div><div class="c-3" style="margin-bottom:3px">${purpose}手记　·　按用途分别保留</div><textarea aria-label="${purpose}手记" class="field" data-draft-field="note" style="height:74px;resize:none;line-height:1.5">${D.escape(d.note)}</textarea></div>
              <button class="btn btn-primary btn-lg" ${nextCash < 0 || !cashChange(d) ? "disabled" : ""} data-action="commitManualLedger">登记${purpose}至实盘主账本</button>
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
    const scen = D.computeScenario(indices, live, S.signalShares);

    const worst = checks(S, indices, scen).buys.sort((a, b) => b.risk.draftRisk - a.risk.draftRisk)[0];
    const scenarioName = {
      base: "当前实盘",
      smic_only: "单买中芯",
      swap_weir_smic: "退出韦尔及买入中芯",
      selected: D.signals[S.selectedSignal].name + "单笔",
      batch: "所选 " + indices.length + " 笔合计",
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
                ${hasSingle ? option("selected", "本次单笔") : ""}
                ${S.batchSelected.length ? option("batch", "所选 " + S.batchSelected.length + " 笔") : ""}</div>
              </div>
              <div role="group" aria-label="预设情景"><span>预设情景</span>
                <div class="seg">${option("smic_only", "单买中芯")}${option("swap_weir_smic", "退韦尔、买中芯")}</div>
              </div>
            </div>
          </div>

          <div class="risk-context hair-b num ${mode === "base" ? "actual" : ""}">
            <b class="${indices.length ? "tri tri-draft" : "tri tri-fact"}">${source} · ${scenarioName}</b>
            <span>${indices.map((i) => `${D.signals[i].name} ${D.signals[i].side === "sell" ? "−" : "+"}${(S.signalShares[i] ?? D.signals[i].shares).toLocaleString()} 股`).join("　") || "未计入任何拟调整信号"}</span>
          </div>
          <div class="risk-data hair-b ${mode === "base" ? "base-only" : ""}">
            <table class="dt" style="font-size:13px">
              <thead><tr><th>约束指标</th><th class="r">● 当前</th><th class="r">◇ ${scenarioName}</th><th class="r">约束</th><th class="r">结论</th></tr></thead>
              <tbody>
                <tr><td style="font-weight:500">电子行业暴露（申万一级）</td><td class="r num">28.9%</td><td class="r num ${scen.elecBreached ? "c-warn" : "c-2"}" style="font-weight:600">${scen.postElecPct.toFixed(1)}%</td><td class="r num c-3">30.0%</td><td class="r num ${scen.elecBreached ? "c-warn" : "c-2"}" style="font-weight:600">${scen.elecBreached ? `超出 ${(scen.postElecPct - 30).toFixed(1)} 个百分点` : "余量安全"}</td></tr>
                <tr class="risk-cash"><td>可用现金储备</td><td class="r num">${fmtY(D.CASH_LIVE)}</td>
                  <td class="r num ${scen.cashOk ? "" : "c-warn"}"><b>${fmtY(scen.postCash)}</b></td><td class="r num c-3">≥ ¥0</td>
                  <td class="r num"><b class="${scen.cashOk ? "c-2" : "c-warn"}">${scen.cashOk ? "余额充足" : "现金缺口 " + fmtY(-scen.postCash)}</b>
                    <small>净变化 ${scen.postCash > D.CASH_LIVE ? "+" : ""}${fmtY(scen.postCash - D.CASH_LIVE)}</small></td></tr>
                ${
                  worst
                    ? `<tr class="risk-budget">
                  <td>最高单笔风险 · ${worst.sig.name}</td><td class="r c-3">—</td>
                  <td class="r num ${worst.risk.overBudget ? "c-warn" : ""}"><b>${worst.risk.draftPct.toFixed(2)}%</b></td>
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
                <div style="display:flex;justify-content:space-between"><span>● 中际旭创 (1,200股) + 北方华创 (300股) + 韦尔股份 (700股)</span><span>¥380,170 (28.9%)</span></div>
                ${indices.some((i) => D.signals[i].sector === "电子") ? `<div class="duo hair-t c-steel" style="padding-top:6px"><b>${source} · 变动</b><b>持仓市值增减</b></div>` : ""}
                ${indices
                  .filter((i) => D.signals[i].sector === "电子")
                  .map((i) => {
                    const sig = D.signals[i],
                      q = D.computeSignalRisk(sig, live, S.signalShares[i]);
                    return `<div class="duo"><span class="tri tri-draft">${sig.side === "buy" ? "买入" : "卖出"}${sig.name}　${q.shares.toLocaleString()} 股 × ${fmtP(q.draftPx)}</span><b>${sig.side === "buy" ? "+" : "−"}${fmtY(q.shares * q.draftPx)}</b></div>`;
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
            <div class="sec-head"><span class="sec-title">实盘持仓 · 相关性最高的三组</span><span class="sec-meta">120 日相关</span></div>
            <div class="hair-t num" style="padding:8px 0;display:flex;justify-content:space-between"><span>北方华创 ↔ 韦尔股份（电子）</span><b class="c-warn">0.74</b></div>
            <div class="hair-t num" style="padding:8px 0;display:flex;justify-content:space-between"><span>中际旭创 ↔ 北方华创（电子）</span><b class="c-warn">0.72</b></div>
            <div class="hair-t num" style="padding:8px 0;display:flex;justify-content:space-between"><span>黄金ETF ↔ 电子组合（对冲）</span><b class="c-steel">−0.18</b></div>
          </div>

          <div class="hair-t" style="padding-top:14px;display:flex;flex-direction:column;gap:8px">
            <div class="sec-head"><span class="sec-title">持仓相关性矩阵</span><span class="sec-meta">对角已降噪</span></div>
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

  function renderReview(S) {
    const blindMode = S.revSubTab === "blind";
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
            <h1>本周盈利 4.14%${noComp ? "" : "，落后模型 1.62 个百分点"}</h1>
            ${noComp ? "" : `<p>两次提前止盈拖累 <b>1.60</b> 个百分点，三次主动否决贡献 <b>1.12</b> 个百分点。</p>`}
            <div class="c-3 num">12 月 9 日至 15 日　·　实盘收益 +¥52,380　·　外部净入金 +¥10,000</div>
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
                <span class="sec-meta num">18/25 笔含时刻 · 缺时刻 7 笔不计入</span>
              </div>
              <div class="band" style="grid-template-columns:repeat(4,1fr);margin:0">
                <div class="band-cell"><span class="c-3" style="font-size:12px">隔夜跳空成本</span><span class="num c-manual" style="font-size:19px;font-weight:600">+${tca.overnightGapBps} bp</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">VWAP 超额（额权）</span><span class="num c-up" style="font-size:19px;font-weight:600">+${tca.vsVwapAmountWeighted} bp</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">VWAP 超额（等权）</span><span class="num c-up" style="font-size:19px;font-weight:600">+${tca.vsVwapEqualWeighted} bp</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">T+0 锁仓 MAE</span><span class="num c-down" style="font-size:19px;font-weight:600">${tca.t0MaePct}%</span></div>
              </div>
              <table class="dt" style="font-size:13px">
                <thead><tr><th>时段桶（样本均 N&lt;20 仅个案观察）</th><th class="r">N / 额占</th><th class="r">胜率</th><th class="r">VWAP 超额</th><th class="r">期望 R</th></tr></thead>
                <tbody>
                  ${tca.buckets.map((b) => `<tr><td style="font-weight:500">${b.slot}</td><td class="r num c-2">${b.n} · ${b.amtShare}</td><td class="r num">${b.win}</td><td class="r num ${b.vwapBps >= 0 ? "c-up" : "c-down"}" style="font-weight:600">${b.vwapBps >= 0 ? "+" : "−"}${Math.abs(b.vwapBps).toFixed(1)} bp</td><td class="r num ${b.expR >= 0 ? "c-up" : "c-down"}" style="font-weight:600">${b.expR >= 0 ? "+" : "−"}${Math.abs(b.expR).toFixed(2)}R</td></tr>`).join("")}
                </tbody>
              </table>
            `
                : S.revSubTab === "tags"
                  ? `
              <div class="sec-head"><span class="sec-title">交易纪律标签 1R 期望</span><span class="sec-meta num">分母：risk_1r &gt; 0</span></div>
              <table class="dt" style="font-size:13px">
                <thead><tr><th>标签</th><th class="r">笔数</th><th class="r">胜率</th><th class="r">平均 R</th><th class="r">净影响</th></tr></thead>
                <tbody>
                  <tr><td><b>回踩 FVG + 缩量</b></td><td class="r num">9</td><td class="r num">78%</td><td class="r num c-up">+1.42R</td><td class="r num c-up">+¥41,800</td></tr>
                  <tr><td><b>主动否决高位解禁</b></td><td class="r num">3</td><td class="r num">100%</td><td class="r num c-up">+0.88R</td><td class="r num c-up">+¥14,200</td></tr>
                  <tr><td class="c-warn"><b>09:30 早盘追高</b></td><td class="r num">5</td><td class="r num">40%</td><td class="r num c-down">−0.38R</td><td class="r num c-down">−¥11,420</td></tr>
                  <tr><td class="c-warn"><b>未达目标提前止盈</b></td><td class="r num">2</td><td class="r num">100%</td><td class="r num c-down">−0.65R</td><td class="r num c-down">−¥16,800</td></tr>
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
                <span class="sec-meta">收益率用 %，贡献用百分点　·　选择柱形查看证据</span>
              </div>
              <div style="flex:1;min-height:0;position:relative;overflow:hidden"><canvas id="rev-wf" style="position:absolute;inset:0;width:100%;height:100%;display:block;cursor:pointer"></canvas></div>
              <div class="hair-t" style="padding-top:8px;display:flex;justify-content:space-between;font-size:12px;color:var(--ink-3)">
                <span>算术对平：Model 5.76% − 0.62 − 0.94 = Paper 4.20% + 1.12 − 1.60 + 0.42 = Manual 4.14%</span>
                <span>Brinson 98.4%</span>
              </div>
            `
            }
          </section>

          <aside class="pane-sub" style="padding:18px 24px;display:flex;flex-direction:column;gap:16px;overflow-y:auto">
            ${
              noComp
                ? "尚未选择比较账户。"
                : `
            <div style="display:flex;flex-direction:column;gap:6px">
              <div class="sec-head">
                <span class="sec-title">${S.revSubTab === "alpha" ? wfSel.full : "沿用周归因 · " + wfSel.full}</span>
                <span class="num ${wfSel.val >= 0 ? "c-up" : "c-down"}" style="font-size:16px;font-weight:600">${wfSel.isTotal ? `+${wfSel.val.toFixed(2)}%` : `${wfSel.val >= 0 ? "+" : "−"}${Math.abs(wfSel.val).toFixed(2)} 个百分点`}</span>
              </div>
              ${
                S.revSubTab === "alpha"
                  ? `<p class="c-2" style="font-size:13px;line-height:1.55">${wfSel.desc}</p>`
                  : '<button class="btn-link" style="text-align:left" data-rev-tab="alpha">← 返回周归因</button>'
              }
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
                <div class="hair-t" style="padding:11px 0;display:flex;flex-direction:column;gap:4px;font-size:13px">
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
              <h3>下周复查</h3>
              <p>${["模型在期初选择了哪些标的？", "哪些成本来自同一笔交易的多次拆分？", "开盘后推迟成交，依据是什么？", "模拟账户的跟跑差距来自哪几笔成交？", "否决时依据的是解禁日期，还是跳空幅度？", "两次提前退出时，价格走势支持这个决定吗？", "现金时点和取整能否解释这部分差额？", "实盘相对模拟账户的差距来自哪些决定？"][S.wfSelected]}</p>
              <small>${S.wfSelected === 5 ? "先重看当时的判断，再对照原定止盈条件。" : "复核当时的记录，再决定是否修改规则。"}</small>
            </div>
            `
            }
            <button class="btn btn-subtle" style="margin-top:auto;min-height:38px" data-rev-tab="blind">独立样本盲测 →</button>
          </aside>
        </div>
      </div>
    `;
  }

  return { cashEquation, cashChange, renderSignals, renderAccounts, renderRisk, renderReview };
})();
