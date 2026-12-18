window.VIEWS_TODAY_MARKETS = (function () {
  const D = window.DITTO_DATA;
  const fmtP = (v) => (v >= 10 ? v.toFixed(2) : v.toFixed(3));
  const fmtY = (v) => `¥${Math.round(v).toLocaleString()}`;

  function renderToday(S) {
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const sorted = DECISION.holdings(S);
    const current = DECISION.scenario(S.sessionMode === "hist" ? { ...S, fillsByPlan: {} } : S, []);
    const stops =
      62482 + sorted.reduce((n, h) => n + h.risk1r, 0) - D.holdings.reduce((n, h) => n + h.risk1r, 0);
    const smic = DECISION.scenario(S, [0], { audit: 0 });
    const smicRisk = smic.orders[0].risk;
    const lastStudy = S.strategies.findIndex((st) => st.source && st.hash === S.lastStudy);
    const study = S.strategies[lastStudy];
    const selIdx = Math.min(S.selectedHolding, sorted.length - 1);
    const sel = sorted[selIdx] || sorted[0];
    const urgent = DECISION.urgent(S),
      count = DECISION.pending(S);
    const elsewhere = urgent && sel.id !== "603501.SH";
    const quote = hist ? +(sel.close * 0.89).toFixed(sel.close < 10 ? 3 : 2) : live ? sel.live : sel.close;
    const maxAbsPnl = Math.max(...sorted.map((h) => Math.abs(h.dayPnl)), 1);

    return `
      <div class="dyn-split cockpit ${urgent ? "urgent" : "quiet"}" style="grid-template-columns:${S.splitOpen ? "minmax(730px,1.18fr) minmax(0,0.92fr)" : "1fr 312px"}">
        <section class="hair-r" style="display:flex;flex-direction:column;min-height:0">
          <div class="band" style="grid-template-columns:${S.splitOpen ? "1.35fr 1fr auto" : "1.45fr 1.05fr 0.85fr auto"}">
            <div class="band-cell">
              <div style="display:flex;align-items:center;gap:10px">
                <span class="c-3" style="font-size:12px">${hist ? "2026-05-20 收盘盈亏（只读）" : live ? "今日估算浮动盈亏 · 10:35" : "今日已收盘净盈亏"}</span>
                <span class="c-3" style="font-size:12px">实盘主账本</span>
              </div>
              <div style="display:flex;align-items:baseline;gap:10px;margin-top:2px">
                <span class="figure c-up" style="font-size:${urgent ? "27px" : "34px"}"><span class="f-sym">+¥</span>8,530<span class="f-dec">.00</span></span>
                <span class="num c-up" style="font-size:14.5px;font-weight:600">+0.65%</span>
                ${S.splitOpen ? "" : `<span class="c-3 num" style="font-size:12px">沪深300 +0.30%</span>`}
              </div>
            </div>

            <div class="band-cell">
              <span class="c-3" style="font-size:12px">账户总权益</span>
              <span class="figure c-1" style="font-size:${S.splitOpen ? "20px" : "22px"};margin-top:4px"><span class="f-sym">¥</span>1,316,840<span class="f-dec">.00</span></span>
              <span class="c-3 num" style="font-size:12px">可用现金 ${fmtY(current.baseCash)}（${((current.baseCash * 100) / D.EQUITY_LIVE).toFixed(1)}%）</span>
            </div>

            ${
              S.splitOpen
                ? ""
                : `
              <div class="band-cell">
                <span class="c-3" style="font-size:12px">组合 1R 止损敞口</span>
                <span class="num c-1" style="font-size:20px;font-weight:600;margin-top:4px">${fmtY(stops)}</span>
                <span class="c-3 num" style="font-size:12px">占净资产 ${((stops * 100) / D.EQUITY_LIVE).toFixed(1)}% · 电子 ${current.baseElecPct.toFixed(1)}%</span>
              </div>
            `
            }

            <div class="band-cell" style="justify-content:center;align-items:flex-end;gap:7px">
              ${
                hist
                  ? `<button class="btn btn-subtle" data-nav="accounts">核对历史账本</button>
                <button class="btn-link" data-set-session="live">切回实时</button>`
                  : `<button class="${urgent ? "btn-link" : "btn btn-primary"}" data-action="browseQueue">${urgent ? "查看" : "处理"} ${count} 条待办</button>
              <button class="btn-link" data-action="toggleRecon">${S.todayRecon ? "收起核对" : "资金核对"}</button>`
              }
            </div>
          </div>

          ${
            S.todayRecon && !hist
              ? `
            <div class="pane-sub hair-b" style="padding:10px 20px;display:grid;grid-template-columns:1fr 1fr;gap:24px;font-size:12.5px">
              <div style="display:flex;justify-content:space-between"><span class="c-3">● 截至 12-14 收盘已对平结余</span><span class="num">权益 ¥1,308,310 · 现金 ¥253,038</span></div>
              <div style="display:flex;justify-content:space-between"><span class="c-3">◇ 12-15 10:35 实时估算校验</span><span class="num c-ok">市值 ${fmtY(D.EQUITY_LIVE - current.baseCash)} + 现金 = ¥1,316,840（对平）</span></div>
            </div>
          `
              : ""
          }

          <div class="priority hair-b">
            ${
              urgent && DECISION.planState(S, 3)
                ? `<div><h1>韦尔股份 · ${DECISION.progress(S, 3)}</h1>
              <span>12-15 计划退出 700 股　·　${S.signalExecutedFact[3] ? "已登记 " + DECISION.recorded(S, 3) + " 股" : "下一笔需单独核对量价与时刻"}</span></div>
              <button class="btn btn-primary" data-open-signal="3" data-from-label="今日持仓">继续核对韦尔成交 →</button>`
                : urgent
                  ? `<div><h1>韦尔股份跌出缓冲带，距止损 <em>2.7%</em></h1>
              <span>603501.SH　持有 700 股　·　12 月 28 日解禁　<button class="btn-link" data-focus-holding="603501.SH">定位持仓</button></span></div>
              <button class="btn ${elsewhere ? "btn-subtle" : "btn-primary"}" data-open-signal="3" data-from-label="今日持仓">核对韦尔退出信号 →</button>`
                  : `<div><b>${hist ? "历史持仓快照" : DECISION.done(S, 3) ? "韦尔股份 · " + DECISION.progress(S, 3) : "暂无优先退出信号"}</b>
              <span>　${hist ? "仅可查看" : "下次检查　12 月 18 日 · 沪深 300 ETF 成分调整"}</span></div>
              ${hist ? `<button class="btn-link" data-nav="screener">查看当日候选 →</button>` : `<button class="btn-link" data-nav="calendar">查看持仓日历 →</button>`}`
            }
          </div>

          <div style="padding:12px 20px 6px;display:flex;justify-content:space-between;align-items:center">
            <div style="display:flex;align-items:baseline;gap:12px">
              <span class="sec-title">实盘持仓（${sorted.length} 只）</span>
              <span class="sec-meta">J/K 移动 · Space 快览 · Enter 看大图</span>
            </div>
            <div style="display:flex;align-items:center;gap:10px">
              <div class="seg">
                <button class="${S.todaySort === "risk" ? "active" : ""}" data-today-sort="risk">按风险优先</button>
                <button class="${S.todaySort === "pnl" ? "active" : ""}" data-today-sort="pnl">按盈亏贡献</button>
              </div>
              <button class="t-chip ${S.splitOpen ? "active" : ""}" data-action="toggleSplit">${S.splitOpen ? "收起快览 (Space)" : "快览 (Space)"}</button>
            </div>
          </div>

          <div style="flex:1;overflow-y:auto;padding:0 8px 8px" id="today-holdings-scroll">
            <table class="dt">
              <thead>
                <tr>
                  <th>标的</th>
                  <th class="r">${live ? "现价 / 涨跌" : "收盘 / 涨跌"}</th>
                  <th class="r">今日盈亏贡献</th>
                  <th class="r">市值 / 仓位</th>
                  <th class="r">距止损</th>
                </tr>
              </thead>
              <tbody>
                ${sorted
                  .map((row, i) => {
                    const h = DECISION.marketQuote(S, row);
                    const px = hist
                      ? +(h.close * 0.89).toFixed(h.close >= 10 ? 2 : 3)
                      : live
                        ? h.live
                        : h.close;
                    const pct = Math.min(100, (Math.abs(h.dayPnl) / maxAbsPnl) * 100);
                    const buf = +(((px - h.stop) / px) * 100).toFixed(1);
                    const wt = ((h.val / D.EQUITY_LIVE) * 100).toFixed(1);
                    return `
                    <tr class="${i === selIdx ? "sel" : ""}" data-select-holding="${i}" data-holding-id="${h.id}">
                      <td>
                        <div style="display:flex;align-items:center;gap:7px">
                          <span style="font-weight:500">${h.name}</span>
                          <span class="num c-3" style="font-size:12px">${h.id}</span>
                          ${h.riskLevel === "danger" && urgent ? `<span class="stamp stamp-warn">3 项冲突</span>` : h.riskLevel === "warn" ? `<span class="c-warn" style="font-size:12px">· 溢价 1.42%</span>` : ""}
                        </div>
                      </td>
                      <td class="r num">
                        <span style="font-weight:500">${fmtP(px)}</span>
                        <span class="${h.chg >= 0 ? "c-up" : "c-down"}" style="margin-left:6px;font-weight:500">${h.chg >= 0 ? "+" : "−"}${Math.abs(h.chg).toFixed(2)}%</span>
                      </td>
                      <td class="r num">
                        <div style="display:inline-flex;align-items:center;gap:9px;justify-content:flex-end">
                          <span class="${h.dayPnl >= 0 ? "c-up" : "c-down"}" style="font-weight:600;min-width:62px;text-align:right">${h.dayPnl >= 0 ? "+" : "−"}¥${Math.abs(h.dayPnl).toLocaleString()}</span>
                          <div style="width:88px;height:8px;display:grid;grid-template-columns:1fr 1px 1fr;align-items:center;background:var(--bg-well)">
                            <div style="display:flex;justify-content:flex-end;height:100%">${h.dayPnl < 0 ? `<div style="width:${pct}%;height:100%;background:var(--down)"></div>` : ""}</div>
                            <div style="height:12px;background:var(--bd-strong)"></div>
                            <div style="display:flex;justify-content:flex-start;height:100%">${h.dayPnl >= 0 ? `<div style="width:${pct}%;height:100%;background:var(--up)"></div>` : ""}</div>
                          </div>
                        </div>
                      </td>
                      <td class="r num">${fmtY(h.val)} <span class="c-3">${wt}%</span></td>
                      <td class="r num ${buf < 3.5 ? "c-warn" : "c-2"}" style="font-weight:${buf < 3.5 ? 600 : 400}">${DECISION.distance(buf)}</td>
                    </tr>
                  `;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>
        </section>

        <aside class="pane-sub" style="display:flex;flex-direction:column;min-height:0;overflow-y:auto">
          ${
            S.splitOpen
              ? `
            <div class="hair-b" style="padding:14px 18px;display:flex;justify-content:space-between;align-items:center">
              <div>
                <span class="disp" style="font-size:18px;font-weight:600">${sel.name}</span>
                <span class="num c-3" style="font-size:12px;margin-left:7px">${sel.id} · ${sel.shares.toLocaleString()} 股</span>
              </div>
              <div style="display:flex;gap:10px;align-items:center">
                <button class="${elsewhere ? "btn btn-primary btn-sm" : "btn-link"}" data-open-inst="${sel.id}" data-open-tf="15m">完整看图 (Enter)</button>
                <button class="c-3" style="font-size:12px" data-action="toggleSplit">Esc</button>
              </div>
            </div>

            <div style="height:268px;position:relative;overflow:hidden" class="hair-b">
              <canvas id="today-split-chart" style="position:absolute;inset:0;width:100%;height:100%;display:block"></canvas>
            </div>

            <div style="padding:14px 18px;display:flex;flex-direction:column;gap:12px">
              ${DECISION.ruler(sel, quote)}
              <div style="display:flex;justify-content:space-between;font-size:12.5px;padding-top:8px" class="hair-t">
                <span class="c-3">剩余 1R 止损风险额</span>
                <span class="num c-1" style="font-weight:600">${fmtY(sel.risk1r)}</span>
              </div>
              ${sel.alert && (urgent || sel.id !== "603501.SH") ? `<div style="padding:8px 10px;background:var(--warn-soft);border-left:2.5px solid var(--warn);font-size:12.5px"><b class="c-warn">当前冲突：</b>${sel.alert}</div>` : ""}
              <div class="hair-t" style="padding-top:12px;font-size:13px;line-height:1.7">
                <b class="c-steel">研究手记</b><p style="margin-top:4px">${D.getInstrument(sel.id).notePin}</p>
              </div>
            </div>
          `
              : hist
                ? `<section class="history-home">
              <h2 class="sec-title">回看 05-20 收盘</h2>
              <p>账本与观察计划只读。可以在选股、看图和回测时记下私人判断。</p>
              <button class="btn btn-primary" data-nav="backtests">对照快照内的净值</button>
              <button class="btn btn-subtle" data-nav="screener">查看候选与手记</button>
              <b>历史研究手记　${S.historyNotes.length} 条</b>
              ${S.historyNotes.length ? `<button class="btn-link" data-action="historyNote">查看本次回看的全部手记 →</button>` : ""}
              <small>手记只在本页保留，刷新即清空。</small>
            </section>`
                : `
            ${
              live && urgent && !DECISION.done(S, 0)
                ? `<div class="hair-b" style="padding:16px 18px;display:flex;flex-direction:column;gap:8px">
              <div class="sec-head"><span class="sec-title">中芯国际 · ${DECISION.planState(S, 0) || (smicRisk.overBudget ? "单笔风险超出预算" : "行业仓位超限")}</span><button class="btn-link" data-open-signal="0" data-from-label="今日持仓">核对 →</button></div>
              <div class="c-2" style="font-size:12.5px;line-height:1.5">${S.signalExecutedFact[0] ? "已确认" : "试算"} ${smicRisk.shares.toLocaleString()} 股 × ${fmtP(smicRisk.draftPx)} 元，单笔${smicRisk.overBudget ? "超出预算 " + fmtY(smicRisk.overYuan) : "在预算内"}，电子行业占比 ${smic.postElecPct.toFixed(1)}%。</div>
            </div>`
                : ""
            }
            <div class="hair-b" style="padding:16px 18px;display:flex;flex-direction:column;gap:8px">
              ${
                study
                  ? `<div class="sec-head"><span class="sec-title">继续上次研究</span><button class="btn-link" data-open-studio="${lastStudy}">打开草稿 →</button></div>
              <b>${study.question}</b>
              <div class="c-2" style="font-size:12.5px">${study.name}　·　${study.condition}</div>
              <div class="resume-sample num"><b>${DECISION.sampleName(study.source.stress)}</b><span>${DECISION.studyContext(study.source)}</span></div>
              <div class="duo"><span class="c-3">${study.preview ? "预览" : study.transient ? "仅本次" : "尚未验证"}</span><button class="btn-link" data-nav="strategies">全部研究草稿 →</button></div>`
                  : `<div class="sec-head"><span class="sec-title">待复查的研究</span><button class="btn-link" data-nav="factors" data-crash-pair>查看反证月份 →</button></div>
              <b>急跌月的动量信号为何失效？</b>
              <div class="c-2" style="font-size:12.5px;line-height:1.5">ETF 10 日斜率动量　·　18 个月内，2025 年 9 月和 2026 年 3 月急跌，Rank IC 为负。</div>`
              }
            </div>

            <div class="hair-b" style="padding:16px 18px;display:flex;flex-direction:column;gap:9px">
              <div class="sec-head"><span class="sec-title">近期持仓事件</span><button class="btn-link" data-nav="calendar">日历 →</button></div>
              ${D.calendarUpcoming
                .filter((e) => e.held && sorted.some((h) => h.id === e.id))
                .map(
                  (e) => `
                <div style="display:flex;justify-content:space-between;align-items:baseline;font-size:12.5px;cursor:pointer" data-open-inst="${e.id}">
                  <span><b>${e.target.split(" ")[0]}</b> <span class="c-3">· ${e.type}</span></span>
                  <span class="num ${e.severity === "danger" ? "c-warn" : "c-3"}" style="font-weight:${e.severity === "danger" ? 600 : 400}">${e.date.slice(5)} (${e.daysLeft}天)</span>
                </div>
              `,
                )
                .join("")}
            </div>

            <div style="padding:14px 18px;margin-top:auto;display:flex;justify-content:space-between;align-items:center;font-size:12px">
              <span class="tag-quiet"><span class="dot dot-ok"></span>${live ? "Wave 1 已完 · Wave 2 17:30" : "4 波次数据就绪"}</span>
              <button class="btn-link" data-nav="system">运维</button>
            </div>
          `
          }
        </aside>
      </div>
    `;
  }

  function renderMarkets(S) {
    const hist = S.sessionMode === "hist";
    const hmCls = (v) =>
      v >= 2.2
        ? "p3"
        : v >= 1.1
          ? "p2"
          : v > 0.15
            ? "p1"
            : v >= -0.15
              ? "0"
              : v >= -1.0
                ? "n1"
                : v >= -1.6
                  ? "n2"
                  : "n3";
    const dates = hist
      ? ["05-07", "05-08", "05-11", "05-12", "05-13", "05-14", "05-15", "05-18", "05-19", "05-20"]
      : ["12-02", "12-03", "12-04", "12-05", "12-06", "12-09", "12-10", "12-11", "12-12", "12-15"];

    return `
      <div style="display:flex;flex-direction:column;flex:1;min-height:0;overflow-y:auto">
        <div class="band" style="grid-template-columns:1.45fr 1fr">
          <div class="band-cell" style="padding:18px 24px;gap:6px">
            <div style="display:flex;align-items:center;gap:10px">
              <span class="c-steel">动量质量 v3.4　·　MA20 宽度门槛 45%</span>
              <span class="c-3" style="font-size:12px">截至 ${hist ? "2026-05-20 收盘" : "2026-12-15 10:35"}</span>
            </div>
            <h1 class="disp" style="font-size:22px;font-weight:600;color:var(--ink-1)">市场宽度 68.4%，高于策略门槛 23.4 个百分点</h1>
            <p class="c-2" style="font-size:13px">电子与黄金合计占持仓 40.2%。FRED 净流动性数据滞后 1 日。</p>
          </div>
          <div style="display:grid;grid-template-columns:repeat(3,1fr)">
            <div class="band-cell" style="justify-content:center;padding:14px 16px">
              <span class="c-3" style="font-size:12px">CSI300 股债 ERP</span>
              <span class="num" style="font-size:21px;font-weight:600">6.18%</span>
              <span class="c-3" style="font-size:12px">历史分位 82%</span>
            </div>
            <div class="band-cell" style="justify-content:center;padding:14px 16px">
              <span class="c-3" style="font-size:12px">中美 10Y 利差</span>
              <span class="num" style="font-size:21px;font-weight:600">−2.34%</span>
              <span class="c-3 num" style="font-size:12px">USDCNH 7.214</span>
            </div>
            <div class="band-cell" style="justify-content:center;padding:14px 16px">
              <span class="c-3" style="font-size:12px">策略环境匹配度</span>
              <span class="num c-2" style="font-size:16px;font-weight:500">92 / 100</span>
              <span class="c-3" style="font-size:12px">近 20 日</span>
            </div>
          </div>
        </div>

        <div class="hair-b" style="display:grid;grid-template-columns:1.38fr 1fr;min-height:288px;flex-shrink:0">
          <div class="hair-r" style="padding:14px 24px;display:flex;flex-direction:column;gap:8px">
            <div class="sec-head">
              <span class="sec-title">跨资产归一走势（基期 = 100 · ${hist ? "03-20 至 05-20" : "10-15 至 12-15"}）</span>
              <span class="sec-meta num">黄金 \$2,684　·　纳指 19,840</span>
            </div>
            <div style="flex:1;min-height:152px;position:relative;overflow:hidden"><canvas id="mkt-norm" style="position:absolute;inset:0;width:100%;height:100%;display:block"></canvas></div>
            <div class="duo market-raw num"><span>原始读数 · ${hist ? "05-20" : "12-15"} 单点</span><b>铜金比 0.148</b></div>
            ${
              hist
                ? ""
                : `<div style="display:grid;grid-template-columns:auto 1fr 1fr 1.15fr;gap:6px;align-items:center;font-size:12px">
              <span class="c-3">同窗演进</span>
              <div class="well" style="padding:3px 8px;text-align:center">10-15–11-05 震荡整固</div>
              <div class="well" style="padding:3px 8px;text-align:center;border-left:2px solid var(--steel)">11-06–11-24 政策催化</div>
              <div class="well" style="padding:3px 8px;text-align:center;border-left:2px solid var(--manual);font-weight:600">11-25–12-15 动量扩张</div>
            </div>`
            }
          </div>

          <div style="padding:14px 20px;display:flex;flex-direction:column;gap:8px">
            <div class="sec-head">
              <span class="sec-title">核心 ETF 轮动</span>
              <button class="btn-link" data-nav="watchlist">混合自选 →</button>
            </div>
            <table class="dt" style="font-size:12.5px">
              <thead><tr><th>ETF 标的</th><th class="r">20日斜率 R²</th><th class="r">份额净流</th><th class="r">折溢价</th></tr></thead>
              <tbody>
                ${D.etfRotation
                  .map(
                    (e) => `
                  <tr data-open-inst="${e.id}" data-open-tf="15m">
                    <td><b>${e.name}</b> <span class="num c-3">${e.id.slice(0, 6)}</span> ${e.tag ? `<span class="c-warn" style="margin-left:4px;font-size:12px">${e.tag}</span>` : ""}</td>
                    <td class="r num" style="font-weight:500">${e.r2}</td>
                    <td class="r num ${e.flow.startsWith("+") ? "c-up" : "c-down"}">${e.flow}</td>
                    <td class="r num ${e.prem.includes("1.42") ? "c-warn" : "c-2"}">${e.prem}</td>
                  </tr>
                `,
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>

        <div style="padding:14px 24px 16px;display:flex;flex-direction:column;gap:8px">
          <div class="sec-head">
            <span class="sec-title">申万一级行业 10 日动量扩散（日涨跌幅 % · 绝对收益）</span>
            <span class="sec-meta">点击任意行业带筛选条件跳转选股器</span>
          </div>
          <table class="num" style="width:100%;border-collapse:separate;border-spacing:3px;font-size:12px">
            <thead>
              <tr class="c-3">
                <th style="text-align:left;width:90px">申万一级</th>
                ${dates.map((d) => `<th>${d}</th>`).join("")}
                <th style="text-align:right;width:118px">领涨成分</th>
                <th style="text-align:right;width:136px">我的持仓关联</th>
              </tr>
            </thead>
            <tbody>
              ${D.sectors
                .map(
                  (s) => `
                <tr class="${s.held !== "—" ? "sector-held" : "sector-rest"}" style="cursor:pointer" data-filter-sector="${s.name}">
                  <td style="font-weight:600;color:var(--ink-1)">${s.name}${s.held !== "—" ? '<span class="held-mark">持</span>' : ""}</td>
                  ${s.vals
                    .map((v) => {
                      const k = hmCls(v);
                      return `<td class="sector-cell" style="text-align:center;border-radius:2px;padding:5px 2px;font-weight:500;background:var(--hm-${k});color:var(--hm-${k}-fg)">${v > 0 ? "+" : ""}${v.toFixed(1)}%</td>`;
                    })
                    .join("")}
                  <td style="text-align:right;color:var(--ink-2)">${s.lead}</td>
                  <td style="text-align:right;color:${s.held !== "—" ? "var(--ink-1)" : "var(--ink-3)"};font-weight:${s.held !== "—" ? 600 : 400}">${s.held}</td>
                </tr>
              `,
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function observeButton(S, id, secondary = false) {
    return `<button class="btn ${secondary ? "btn-subtle" : "btn-primary"}" data-action="saveWatch" data-sym="${id}">${S.observations[id] ? "已保存观察" : "保存观察"}</button>`;
  }
  // Rank 1 is on the right. The thresholds stay aligned when filtering or switching rows.
  const rankX = (n) => 4 + (40 - n) * 3.5;
  function rankPlot(row) {
    const start = rankX(+row.prevRank.slice(1)),
      end = rankX(+row.rank.slice(1));
    const crossing = row.status !== "stay";
    return `<svg class="rank-plot ${row.status}" viewBox="0 0 145 24" aria-hidden="true">
      <path d="M4 12H140.5" stroke="var(--bd-strong)"/>
      ${[30, 10].map((t) => `<path d="M${rankX(t)} 3V21" stroke="var(--ink-3)" stroke-dasharray="2 2" opacity=".7"/>`).join("")}
      ${
        crossing
          ? `<path d="M${start} 12H${end}" stroke="currentColor" stroke-width="2"/>
      <circle cx="${start}" cy="12" r="3.2" fill="var(--bg-panel)" stroke="currentColor" stroke-width="1.5"/>`
          : ""
      }
      <path d="M${end} ${crossing ? 5 : 8}V${crossing ? 19 : 16}" stroke="currentColor" stroke-width="${crossing ? 2.5 : 2}"/>
    </svg>`;
  }
  function renderScreener(S) {
    const hist = S.sessionMode === "hist";
    const rows = D.screenerRows.filter(
      (r) =>
        (!S.screenerSector || r.sector === S.screenerSector) &&
        (S.screenerTab === "all" || r.status === S.screenerTab),
    );
    const sel = rows[S.selectedScreener] || rows[0] || D.screenerRows[0];
    const { dual, live } = DECISION.work(S, sel.id);
    const rankMove = +sel.prevRank.slice(1) - Number(sel.rank.slice(1));
    const exitIdx = D.signals.findIndex((s) => s.id === sel.id && s.side === "sell");
    const hasExit =
      sel.status === "exit" && exitIdx >= 0 && S.sessionMode !== "hist" && !DECISION.done(S, exitIdx);

    return `
      <div class="dyn-split" style="grid-template-columns:1fr 348px">
        <section class="hair-r" style="display:flex;flex-direction:column;min-height:0">
          <div class="hair-b" style="padding:14px 22px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
            <div style="display:flex;align-items:center;gap:10px">
              <h1 class="disp" style="font-size:20px;font-weight:600">选股器</h1>
              ${S.screenerSector ? `<button class="stamp stamp-steel" data-filter-sector="">行业：${S.screenerSector} ×</button>` : ""}
            </div>
            <div class="seg">
              <button class="${S.screenerTab === "all" ? "active" : ""}" data-scr-tab="all">全部 (${D.screenerRows.length})</button>
              <button class="${S.screenerTab === "new" ? "active" : ""}" data-scr-tab="new">新增 (2)</button>
              <button class="${S.screenerTab === "stay" ? "active" : ""}" data-scr-tab="stay">在榜 (4)</button>
              <button class="${S.screenerTab === "exit" ? "active" : ""}" data-scr-tab="exit">退出 (1)</button>
            </div>
          </div>

          <div style="flex:1;overflow-y:auto;padding:4px 10px">
            <table class="dt rank-table">
              <colgroup><col style="width:23.5%"><col style="width:10.5%"><col style="width:10.75%"><col style="width:155px"><col style="width:8.75%"><col></colgroup>
              <thead><tr><th>标的与行业</th><th>变化</th><th class="r">排名变化</th>
                <th class="rank-cell"><div class="rank-key"><span style="left:${rankX(30)}px">退出线 30</span><span style="left:${rankX(10)}px">买入线 10</span></div></th>
                <th class="r">20日动量</th><th>决定性条件</th></tr></thead>
              <tbody>
                ${rows
                  .map(
                    (r, i) => `
                  <tr tabindex="-1" class="${r.id === sel.id ? "sel" : ""}" data-select-screener="${i}">
                    <td><b>${r.name}</b> <span class="num c-3">${r.id}</span> <span class="c-3">· ${r.sector}</span></td>
                    <td><span class="stamp ${r.status === "new" ? "stamp-steel" : r.status === "exit" ? "stamp-warn" : "stamp-neutral"}">${hist ? r.statusLabel.replace("今日", "当日") : r.statusLabel}</span></td>
                    <td class="r num">${r.prevRank} → <b>${r.rank}</b></td><td class="rank-cell">${rankPlot(r)}</td>
                    <td class="r num ${r.mom20.startsWith("+") ? "c-up" : "c-down"}" style="font-weight:600">${r.mom20}</td>
                    <td class="c-2" style="font-size:12.5px">${r.hitReason}</td>
                  </tr>
                `,
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </section>

        ${
          !rows.length
            ? `<aside class="pane-sub" style="padding:24px"><p>没有符合当前条件的标的。</p><button class="btn-link" data-filter-sector="">清除筛选</button></aside>`
            : `        <aside class="pane-sub" style="padding:18px 20px;display:flex;flex-direction:column;gap:14px;overflow:auto">
          <div class="hair-b" style="padding-bottom:12px;display:flex;justify-content:space-between;align-items:baseline">
            <div><span class="disp" style="font-size:19px;font-weight:600">${sel.name}</span> <span class="num c-3">${sel.id}</span></div>
            <span class="c-3" style="font-size:12px">${sel.sector}</span>
          </div>
          <div style="display:flex;flex-direction:column;gap:8px;font-size:12.5px">
            <div class="rank-change"><div class="duo"><b>${sel.status === "new" ? "进入买入区 · 前 10 名" : sel.status === "exit" ? "跌出缓冲带 · 前 30 名" : sel.statusLabel}</b><strong class="rank-shift">${rankMove > 0 ? "升 " + rankMove + " 名" : rankMove < 0 ? "降 " + -rankMove + " 名" : "名次不变"}</strong></div>
              <div class="rank-path num"><span>上次<b>${sel.prevRank}</b></span>
                ${sel.status === "stay" ? "" : `<span>${sel.status === "new" ? "买入线" : "退出线"}<b>${sel.status === "new" ? "#10" : "#30"}</b></span>`}
                <span>本次<b>${sel.rank}</b></span>
              </div>
              <div class="rank-reason">
                <div><span>主条件</span><b>${sel.hitReason.split(/ \+ |，| 且 /)[0]}</b></div>
                <div><span>佐证</span>${
                  sel.hitReason
                    .split(/ \+ |，| 且 /)
                    .slice(1)
                    .join("　·　") || "20 日动量 " + sel.mom20
                }</div>
              </div></div>
          <div style="display:flex;justify-content:space-between"><span class="c-3">综合得分</span><b class="num">${sel.score}</b></div>
            ${
              hist
                ? `<div class="duo"><b>${DECISION.snapshot} 收盘</b><span>历史候选 · 计划只读</span></div>`
                : `
            ${
              sel.status === "new"
                ? `<div class="candidate-dates num">
              <div class="duo"><b>观察中</b><span>${live ? "12-15 盘中 10:35" : "12-15 盘后"}</span></div>
              <div class="duo"><b class="${live ? "c-warn" : "c-steel"}">${live ? "待 12-15 收盘确认" : "依据 12-15 收盘"}</b><b>最早 12-16 开盘</b></div>
              ${dual ? `<div class="duo"><span>另有 12-15 计划</span><span>依据 12-14 收盘</span></div>` : ""}
            </div>`
                : sel.status === "exit"
                  ? `<div class="candidate-dates"><div class="duo"><b>12-15 退出计划</b><span>依据 12-14 收盘</span></div>
            <b>${DECISION.progress(S, exitIdx) || "清仓 · 排名跌出前 30"}</b></div>`
                  : `<div class="duo"><span>观察截点</span><span>${live ? "12-15 10:35" : "12-15 收盘"}</span></div>`
            }
            <div class="duo"><span class="c-3">排雷核验</span><span class="${sel.mine.includes("解禁") ? "c-warn" : "c-ok"}">${sel.mine}</span></div>`
            }
          </div>
          <div style="display:flex;flex-direction:column;gap:8px;padding-top:6px">
            ${hasExit ? `<button class="btn btn-primary" data-open-signal="${exitIdx}" data-from-label="选股器">核对${sel.name}退出计划</button>` : ""}
            ${
              hist
                ? `<button class="btn btn-primary" data-action="historyNote" data-subject="${sel.name}观察判断" data-context="${sel.id} · 选股器 · 排名 ${sel.rank}">记入历史研究手记</button>`
                : observeButton(S, sel.id, hasExit)
            }
            <button class="btn btn-subtle" data-open-inst="${sel.id}" data-open-tf="15m">打开图表 (Enter)</button>
            ${hist ? DECISION.noteExcerpt(S, sel.name + "观察判断") : ""}
          </div>
        </aside>`
        }
      </div>
    `;
  }

  function renderWatchlist(S) {
    const common = S.watchCommonDay;
    const sel = D.watchlist[S.selectedWatch] || D.watchlist[0];
    const linked = D.signals.findIndex((sig) => sig.id === sel.id);

    return `
      <div class="dyn-split" style="grid-template-columns:1fr 348px">
        <section class="hair-r" style="display:flex;flex-direction:column;min-height:0">
          <div class="hair-b" style="padding:14px 22px;display:flex;justify-content:space-between;align-items:center">
            <h1 class="disp" style="font-size:20px;font-weight:600">混合自选与计划越线</h1>
            <div style="display:flex;gap:12px;align-items:center">
              <span class="tag-quiet"><span class="dot dot-ok"></span>5s 更新</span>
              <div class="seg">
                <button class="${!common ? "active" : ""}" data-watch-common="0">各看最新日</button>
                <button class="${common ? "active" : ""}" data-watch-common="1">共同交易日</button>
              </div>
            </div>
          </div>

          <div style="flex:1;overflow-y:auto;padding:4px 10px">
            <table class="dt">
              <thead><tr><th>标的</th><th>行情日 / 净值日</th><th class="r">现价 / 涨跌</th><th class="r">○ 入场 / 止损</th><th class="r">距止损</th><th>计划越线</th></tr></thead>
              <tbody>
                ${D.watchlist
                  .map(
                    (w, i) => `
                  <tr class="${i === S.selectedWatch ? "sel" : ""}" data-select-watch="${i}">
                    <td><div style="font-weight:500">${w.name} <span class="num c-3">${w.id}</span></div><div class="c-3" style="font-size:12px">${w.cat}</div></td>
                    <td class="num" style="font-size:12px"><div>${common ? "12-14 (共同)" : w.date}</div><div class="${w.navDate.includes("T+1") ? "c-warn" : "c-3"}">${w.navDate === "—" ? "股票" : `净值 ${w.navDate}`}</div></td>
                    <td class="r num"><span style="font-weight:500">${fmtP(w.px)}</span> <span class="${w.chg >= 0 ? "c-up" : "c-down"}">${w.chg >= 0 ? "+" : "−"}${Math.abs(w.chg).toFixed(2)}%</span></td>
                    <td class="r num">${fmtP(w.entry)} / <span class="c-2">${fmtP(w.stop)}</span></td>
                    <td class="r num ${(w.px - w.stop) / w.px < 0.035 ? "c-warn" : ""}"><b>${(((w.px - w.stop) * 100) / w.px).toFixed(1)}%</b></td>
                    <td><span class="stamp stamp-${w.alertType}">${w.alert.replace(/^距止损 .*? · /, "")}</span></td>
                  </tr>
                `,
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </section>

        <aside class="pane-sub" style="padding:18px 20px;display:flex;flex-direction:column;gap:14px;overflow:auto">
          <div class="hair-b" style="padding-bottom:12px;display:flex;justify-content:space-between;align-items:baseline">
            <div><span class="disp" style="font-size:19px;font-weight:600">${sel.name}</span> <span class="num c-3">${sel.id}</span></div>
            <span class="c-3" style="font-size:12px">${sel.cat}</span>
          </div>

          ${DECISION.ruler(sel)}

          <div class="hair-t" style="padding-top:12px;display:flex;flex-direction:column;gap:10px;font-size:12.5px">
            <div class="${(sel.px - sel.stop) / sel.px < 0.035 ? "c-warn" : "c-2"}"><b>失效条件</b><div style="margin-top:4px">${sel.invalid}</div></div>
            <div><div class="c-3" style="font-size:12px;margin-bottom:2px">关注依据</div><div>${sel.reason}</div></div>
          </div>

          <div style="display:grid;grid-template-columns:1fr 1.25fr;gap:8px;padding-top:4px">
            ${
              linked >= 0 && S.sessionMode !== "hist"
                ? `<div class="duo hair-t" style="grid-column:1/-1;padding:10px 0"><span>12-15 计划</span><b>${DECISION.progress(S, linked) || "依据 12-14 收盘"}</b></div>
            <button class="btn btn-subtle" data-action="openSignalForSymbol" data-sym="${sel.id}">${DECISION.done(S, linked) ? "查看记录" : "核对计划"}</button>`
                : ""
            }
            ${S.observations[sel.id] ? `<span style="grid-column:1/-1" class="c-steel">已保存观察 · ${S.observations[sel.id]}</span>` : ""}
            <button class="btn btn-primary" data-open-inst="${sel.id}" data-open-tf="5m">${S.sessionMode === "hist" ? "看历史行情" : S.chartDegraded ? "看最新日线" : "看最新 5 分钟图"}</button>
          </div>
        </aside>
      </div>
    `;
  }

  function decisionPanel(inst) {
    const trade = inst.event;
    const trades = D.waterfallSteps[5].trades;
    const other = trades.find((t) => t !== trade);
    const gap = inst.target - trade.price;
    return `<aside class="pane-sub decision-panel">
      <div class="duo"><h2>当时的决定</h2><span class="c-3">${trade.date} · ${inst.id}</span></div>
      <div class="execution">
        <div class="duo"><span class="tri tri-plan">原计划</span><span>持有至目标价 <b>${fmtP(inst.target)}</b></span></div>
        <div class="duo"><span class="tri tri-fact">实际成交</span><span>${trade.action} <b>${fmtP(trade.price)}</b></span></div>
        <div class="duo distance"><span>成交${gap > 0 ? "低于" : "高于"}原目标</span><b>${fmtP(Math.abs(gap))} 元/股</b></div>
      </div>
      <div class="duo journal"><b>当时手记</b><span class="c-3">${trade.reason || "未记录原因"}</span></div>
      <div class="reflection"><b>事后复盘</b><p>${trade.reflection || "未记录"}</p></div>
      <div class="contribution"><span>本周收益差贡献</span><strong class="c-down">${trade.impact}</strong>
        <span class="c-3">12 月 9 日至 15 日　·　提前止盈</span></div>
      <p class="prompt">卖出时，有哪些证据支持提前止盈？</p>
      <button class="duo next-trade" data-open-inst="${other.id}" data-keep-tf="1">
        <span>${trade === trades[0] ? "下一笔" : "上一笔"}</span><b>${D.getInstrument(other.id).name}　${other.date} →</b></button>
      <button class="btn-link quote-today" data-action="todayQuote">查看${inst.name}今日行情 ↗</button>
    </aside>`;
  }

  function renderChart(S) {
    const inst = DECISION.chartModel(S);
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const degraded = S.chartDegraded;
    const requestedTf = S.chartTf;
    const activeTf = DECISION.actualTf(S);
    const event = inst.event;
    const { dual, observe } = DECISION.work(S, inst.id);
    const lineSource = observe
      ? "观察线"
      : inst.halted || inst.state
        ? "原计划"
        : event
          ? "原目标"
          : (S.returnRoute === "signals" || S.chartWork === "plan") && inst.planLabel
            ? "信号" + inst.planLabel
            : S.returnRoute === "watchlist"
              ? "自选入场"
              : DECISION.holdings(S).some((h) => h.id === inst.id)
                ? "持仓计划"
                : "参考计划";
    const ob = event || hist ? { halted: true } : D.buildOrderBook(inst);
    const maxVol = ob.halted ? 1 : Math.max(...ob.asks.map((a) => a.vol), ...ob.bids.map((b) => b.vol), 1);
    const matchSigIdx = D.signals.findIndex((x) => x.id === inst.id);
    const focus = S.chartFocus;
    const fact = !observe && !hist && !inst.event && S.committedSignals[matchSigIdx],
      veto = !observe && !hist && !inst.event && S.vetoedSignals[matchSigIdx];
    const timeline = !event && !hist && !inst.halted && (observe || matchSigIdx >= 0);
    const context = observe
      ? live
        ? "12-16 候选 · 待 12-15 收盘"
        : "12-16 候选 · 依据 12-15 收盘"
      : "12-15 计划 · 依据 12-14 收盘";
    const note = hist
      ? "历史快照"
      : fact
        ? S.fillsByPlan[matchSigIdx].length > 1
          ? `已登记 ${S.fillsByPlan[matchSigIdx].length} 笔 · 累计${fact.sideLabel} ${fact.shares} 股`
          : `${fact.time}　已${fact.sideLabel} ${fact.shares} 股 × ${fmtP(fact.price)} 元`
        : veto
          ? "已否决 · " + veto.reason
          : inst.notePin;

    return `
      <div class="dyn-split" style="grid-template-columns:${focus ? "1fr 0px" : event ? "1fr 320px" : "1fr 276px"}">
        <section class="${focus ? "" : "hair-r"}" style="display:flex;flex-direction:column;min-height:0;background:var(--chart-bg)">
          <div class="hair-b quote-tools ${timeline ? "timed" : ""} ${event ? "review-tools" : ""} ${degraded ? "fallback" : ""}">
            <div class="quote-heading">
              ${S.returnRoute && !inst.event ? `<button class="btn-link" style="margin-right:4px" data-action="returnBack">← 返回${S.returnLabel === "成交日" ? "成交日" : ""}</button>` : ""}
              <span class="instrument-title"><span class="disp">${inst.name}</span>${event ? "" : `<span class="num c-3">${inst.id}</span>`}</span>
              ${inst.state ? `<b class="plan-state">${inst.state}</b>` : ""}
              ${
                event
                  ? `<b class="trade-day">12 月 ${Number(event.date.slice(-2))} 日</b>
                <span class="c-steel">回看成交　${D.waterfallSteps[5].trades.indexOf(event) + 1} / ${D.waterfallSteps[5].trades.length}</span>`
                  : inst.halted
                    ? `<b class="halt-sign">停牌 · 无报价</b>
                      <span class="num prior-close">昨收 <b>${fmtP(inst.prevClose)}</b></span>`
                    : `
              <span class="num ${inst.chg >= 0 ? "c-up" : "c-down"}" style="font-size:18px;font-weight:600">${fmtP(hist ? +(inst.close * 0.89).toFixed(inst.close >= 10 ? 2 : 3) : live ? inst.live : inst.close)}</span>
              <span class="num ${inst.chg >= 0 ? "c-up" : "c-down"}" style="font-size:12.5px;font-weight:600">${inst.chg >= 0 ? "+" : "−"}${Math.abs(inst.chg).toFixed(2)}%</span>`
              }
              ${
                timeline
                  ? `<span class="quote-clock">${live ? "盘口 10:35" : "12-15 收盘"}</span>
              <b class="work-date num">${context}</b>
              ${dual ? `<button class="btn-link" data-action="chooseWork">${observe ? "查看 12-15 已有计划" : "返回 12-16 候选"} →</button>` : ""}`
                  : ""
              }
            </div>

            <div class="quote-controls">
              ${
                event
                  ? '<span class="c-3">日线 · 含后续走势</span>'
                  : `<div class="seg timeframes" role="group" aria-label="当前周期 ${activeTf}">
                ${["周线", "日线", "60m", "15m", "5m"]
                  .map(
                    (tf) => `
                  <button class="${activeTf === tf ? "active" : degraded && requestedTf === tf ? "paused" : ""}" data-chart-tf="${tf}" ${degraded && tf !== activeTf ? "disabled" : ""}>${tf}${degraded && tf === requestedTf && tf !== activeTf ? " 暂停" : ""}</button>
                `,
                  )
                  .join("")}
              </div>`
              }

              <div style="width:1px;height:16px;background:var(--bd-hairline)"></div>

              <button class="t-layer ${!hist && S.chartLayers.decision ? "active" : ""}" data-chart-layer="decision" ${hist ? "disabled" : ""}>${hist ? "计划线不可用" : lineSource + " " + fmtP(inst.planEntry)}</button>
              <button class="t-layer ${S.chartLayers.vwap ? "active" : ""}" data-chart-layer="vwap">VWAP</button>
              <button class="t-layer ${S.chartLayers.vpoc ? "active" : ""}" data-chart-layer="vpoc">VPOC</button>
              <button class="t-layer ${focus ? "active" : ""}" data-action="toggleChartFocus" title="按 F 切换沉浸专注看图">${focus ? "退出专注 (F)" : "专注 (F)"}</button>

              ${degraded && !event ? `<button class="btn-link resume" data-action="toggleChartDegraded" title="模拟主源恢复">恢复${requestedTf === "日线" ? "盘口" : " " + requestedTf}</button>` : ""}

              ${
                inst.event
                  ? `<button class="btn btn-primary btn-sm" data-action="returnBack">返回复盘</button>`
                  : hist
                    ? `<button class="btn btn-primary btn-sm" data-action="historyNote" data-subject="${inst.name}看图判断" data-context="${inst.id} · ${activeTf}">记入历史研究手记</button>`
                    : observe
                      ? observeButton(S, inst.id)
                      : matchSigIdx >= 0
                        ? `<button class="btn btn-primary btn-sm" data-open-signal="${matchSigIdx}" data-from-label="${inst.name} 看图">${inst.halted ? "查看原计划" : fact || veto ? "查看处理记录" : inst.state ? "继续登记" : D.signals[matchSigIdx].side === "sell" ? `处置 ${inst.name}` : `核对 12-15 计划`}</button>`
                        : `<button class="btn btn-primary btn-sm" data-create-draft-for="${inst.id}">建计划草稿</button>`
              }
            </div>
          </div>

          <div style="flex:1;min-height:0;position:relative;overflow:hidden">
            <canvas id="inst-main-chart" style="position:absolute;inset:0;width:100%;height:100%;display:block;cursor:crosshair"></canvas>
          </div>

          <div class="hair-t" style="padding:7px 18px;display:flex;justify-content:space-between;align-items:center;font-size:12px;background:var(--bg-panel)">
            <div style="display:flex;align-items:center;gap:10px;min-width:0">
              ${hist ? "" : inst.halted ? `<b class="c-warn">重大事项停牌</b>` : `<button class="btn-link" data-action="locateNote">定位手记 ↗</button>`}
              <span class="c-2">${note}</span>
            </div>
            <span class="c-3 num" style="white-space:nowrap">${hist ? "快照收盘 · " + DECISION.snapshot : event ? "周收益差贡献 " + event.impact : inst.halted ? "行情截至 12-14 收盘" : inst.mineNote + " · 昨收 " + fmtP(inst.prevClose)}</span>
          </div>
        </section>

        ${
          event
            ? focus
              ? ""
              : decisionPanel(inst)
            : `<aside class="pane-sub" style="display:${focus ? "none" : "flex"};flex-direction:column;min-height:0;overflow:hidden">
          ${
            timeline
              ? `<div class="task-summary num hair-b">
            <div class="duo"><b>${observe ? "观察候选" : "已有计划"}</b><span>${observe ? "最早 12-16 开盘" : "适用 12-15"}</span></div>
            <div>${observe ? (live ? "待 12-15 收盘确认" : "已按 12-15 收盘观察") : "依据 12-14 收盘"}</div>
            <div>${observe ? `排名 ${D.screenerRows.find((x) => x.id === inst.id).prevRank} → ${D.screenerRows.find((x) => x.id === inst.id).rank}　·　买入线 #10` : inst.state || D.signals[matchSigIdx].source}</div>
          </div>`
              : ""
          }
          <div class="hair-b" style="padding:12px 14px;display:flex;flex-direction:column;gap:6px">
            <div class="sec-head">
              <span style="font-weight:600;font-size:12.5px">五档盘口 · ${inst.id.slice(0, 6)}</span>
              <span class="num ${degraded ? "c-warn" : "c-3"}" style="font-size:12px">${inst.halted ? "停牌" : degraded ? "降级暂停" : hist ? "历史归档" : live ? "10:35 · 5s" : "收盘"}</span>
            </div>
            ${
              degraded
                ? `
              <div class="c-warn" style="padding:10px 0;font-size:12px">${requestedTf === "日线" ? "日线可用" : requestedTf + " 行情暂停，已切至日线"}。盘口暂不可用。</div>
            `
                : ob.halted
                  ? `
              <div class="c-warn" style="padding:10px 0;font-size:12px">${hist ? "快照未提供盘口" : "重大事项停牌 · 无报价"}</div>
            `
                  : `
              <div class="num" style="display:flex;flex-direction:column;gap:2px;font-size:12px">
                ${ob.asks
                  .map(
                    (a) => `
                  <div style="display:grid;grid-template-columns:24px 54px 1fr 44px;align-items:center;gap:5px">
                    <span class="c-3">${a.lv}</span>
                    <span class="c-down">${fmtP(a.px)}</span>
                    <div style="height:6px;position:relative"><div style="position:absolute;right:0;top:0;bottom:0;width:${(a.vol / maxVol) * 100}%;border-left:2px solid var(--down);background:var(--chart-ob-ask)"></div></div>
                    <span class="c-3" style="text-align:right">${a.vol}</span>
                  </div>
                `,
                  )
                  .join("")}
                <div style="height:1px;background:var(--bd-hairline);margin:3px 0"></div>
                ${ob.bids
                  .map(
                    (b) => `
                  <div style="display:grid;grid-template-columns:24px 54px 1fr 44px;align-items:center;gap:5px">
                    <span class="c-3">${b.lv}</span>
                    <span class="c-up">${fmtP(b.px)}</span>
                    <div style="height:6px;position:relative"><div style="position:absolute;left:0;top:0;bottom:0;width:${(b.vol / maxVol) * 100}%;border-right:2px solid var(--up);background:var(--chart-ob-bid)"></div></div>
                    <span class="c-3" style="text-align:right">${b.vol}</span>
                  </div>
                `,
                  )
                  .join("")}
              </div>
              <div class="num c-3" style="display:flex;justify-content:space-between;font-size:12px;padding-top:4px">
                <span>点差 <b class="c-1">${inst.spreadBps}bp</b></span>
                <span>OBI <b class="${inst.obi5.startsWith("+") ? "c-up" : "c-down"}">${inst.obi5}</b></span>
                <span>¥${inst.depth5Wan}万</span>
              </div>
            `
            }
          </div>

          <div style="padding:10px 14px 4px;display:flex;justify-content:space-between;align-items:center">
            <span style="font-weight:600;font-size:12.5px">标的速切</span>
            <span class="c-3" style="font-size:12px">J/K</span>
          </div>
          <div style="flex:1;overflow-y:auto" id="chart-peer-scroll">
            ${S.peers
              .map((peer) => {
                const p = DECISION.marketQuote(S, peer);
                const active = p.id === inst.id;
                const state =
                  !event &&
                  DECISION.progress(
                    S,
                    D.signals.findIndex((x) => x.id === p.id),
                  );
                const mark =
                  p.badge === "held" ? "●" : p.badge === "plan" ? "○" : p.badge === "warn" ? "!" : "";
                const mCol = p.badge === "warn" ? "c-warn" : p.badge === "plan" ? "c-steel" : "c-3";
                return `
                <button data-open-inst="${p.id}" data-keep-tf="1" class="${active ? "sel-peer" : ""}" style="width:100%;text-align:left;padding:8px 14px;border-bottom:1px solid var(--bd-hairline);background:${active ? "var(--bg-selected)" : "transparent"};box-shadow:${active ? "inset 3px 0 0 var(--steel)" : "none"};display:grid;grid-template-columns:1fr auto;align-items:center;gap:8px">
                  <div style="min-width:0">
                    <div style="font-size:12.5px;font-weight:${active ? 600 : 500};display:flex;align-items:center;gap:5px">
                      <span class="${mCol}">${state ? "" : mark}</span><span>${p.name}</span>
                    </div>
                    <div class="c-3 num" style="font-size:12px">${p.id.slice(0, 6)} · ${hist ? "历史快照" : active && observe ? "12-16 观察候选" : state || p.status}</div>
                  </div>
                  <div class="num" style="text-align:right">
                    ${
                      hist
                        ? fmtP(p.close * 0.89)
                        : p.badge === "halt"
                          ? `<b class="c-warn">停牌</b><div class="c-3">昨收 ${fmtP(p.prevClose)}</div>`
                          : `
                    <div style="font-size:12.5px;font-weight:600">${fmtP(p.live)}</div>
                    <div class="${p.chg >= 0 ? "c-up" : "c-down"}" style="font-size:12px">${p.chg >= 0 ? "+" : "−"}${Math.abs(p.chg).toFixed(2)}%</div>`
                    }
                  </div>
                </button>
              `;
              })
              .join("")}
          </div>
        </aside>`
        }
      </div>
    `;
  }

  function renderCalendar(S) {
    const days = Array.from({ length: 31 }, (_, i) => i + 1);
    const evMap = { 6: "已发生", 11: "已发生", 18: "FOMC", 20: "LPR", 24: "茅台分红", 28: "韦尔解禁" };
    const selDay = S.calDay;
    const selected = D.calendarUpcoming.find((e) => e.day === selDay && e.date.startsWith("2026-12-"));
    const positions = DECISION.holdings(S);
    const holding = selected?.held && positions.find((h) => h.id === selected.id);
    const signal = D.signals.findIndex((s) => s.id === selected?.id && s.side === "sell");

    return `
      <div class="dyn-split" style="grid-template-columns:1.35fr 0.95fr">
        <section class="hair-r" style="padding:18px 24px;display:flex;flex-direction:column;gap:18px;overflow-y:auto">
          <div class="sec-head">
            <h1 class="disp" style="font-size:20px;font-weight:600">事件日历与持仓影响</h1>
            <span class="sec-meta num">基准日 2026-12-15 · 点击右侧日期联动高亮</span>
          </div>

          <div style="display:flex;flex-direction:column">
            <div class="sec-meta" style="padding-bottom:8px;font-weight:600;color:var(--ink-1)">即将发生（按剩余天数升序）</div>
            ${D.calendarUpcoming
              .map((e) => {
                const hl = selected === e;
                return `
                <div class="hair-t" style="padding:12px 10px;display:flex;justify-content:space-between;align-items:flex-start;gap:14px;background:${hl ? "var(--bg-selected)" : "transparent"};border-left:${hl ? "3px solid var(--steel)" : "3px solid transparent"};cursor:pointer" data-open-inst="${e.id}">
                  <div style="display:flex;flex-direction:column;gap:3px">
                    <div style="display:flex;align-items:center;gap:8px">
                      <b>${e.target}</b>
                      <span class="stamp stamp-${e.severity === "danger" ? "warn" : e.severity}">${e.type}</span>
                      ${e.held ? (positions.some((h) => h.id === e.id) ? `<span class="c-manual">持仓受影响</span>` : `<span class="c-3">已退出</span>`) : ""}
                    </div>
                    <div class="c-2" style="font-size:13px">${e.id === "603501.SH" && DECISION.progress(S, 3) ? DECISION.progress(S, 3) : e.detail}</div>
                  </div>
                  <div class="num" style="text-align:right;white-space:nowrap">
                    <div style="font-weight:600">${e.date}</div>
                    <div class="${e.severity === "danger" ? "c-warn" : "c-3"}" style="font-size:12px;font-weight:600">${e.daysLeft} 天后</div>
                  </div>
                </div>
              `;
              })
              .join("")}
          </div>

          <div style="display:flex;flex-direction:column">
            <div class="sec-meta" style="padding-bottom:8px">近期已发生事件（归档参考）</div>
            ${D.calendarPast
              .map(
                (e) => `
              <div class="hair-t" style="padding:9px 10px;display:flex;justify-content:space-between;font-size:12.5px">
                <div><b>${e.target}</b> · ${e.type} <span class="c-3" style="margin-left:6px">${e.detail}</span></div>
                <span class="num c-3" style="white-space:nowrap">${e.date} (${e.daysAgo}天前)</span>
              </div>
            `,
              )
              .join("")}
          </div>
        </section>

        <aside class="pane-sub" style="padding:18px 20px;display:flex;flex-direction:column;gap:12px">
          <div class="sec-head"><span class="sec-title">2026 年 12 月</span><span class="sec-meta num">${selDay ? `已选 12-${selDay}` : "今日 12-15"}</span></div>
          <div style="display:grid;grid-template-columns:repeat(7,1fr);gap:4px;text-align:center;font-size:12px">
            ${["一", "二", "三", "四", "五", "六", "日"].map((w) => `<div class="c-3" style="padding:4px 0;font-weight:600">${w}</div>`).join("")}
            <div></div>
            ${days
              .map((d) => {
                const isToday = d === 15,
                  isPast = d < 15,
                  ev = evMap[d],
                  active = selDay === d;
                return `
                <button aria-pressed="${active}" data-cal-day="${d}" style="min-height:60px;padding:6px 5px;border-radius:2px;border:1px solid ${active ? "var(--steel)" : "var(--bd-hairline)"};background:${active ? "var(--bg-selected)" : isPast ? "transparent" : "var(--bg-panel)"};display:flex;flex-direction:column;align-items:flex-start;justify-content:space-between;text-align:left">
                  <span class="num" style="font-size:12px;font-weight:${active ? 700 : 500};color:${isPast ? "var(--ink-3)" : "var(--ink-1)"}">${d}${isToday ? " 今天" : ""}</span>
                  ${ev ? `<span style="font-size:12px;color:${active ? "var(--steel)" : "var(--ink-3)"};font-weight:500">${ev}</span>` : ""}
                </button>
              `;
              })
              .join("")}
          </div>
          ${
            selected
              ? `<section class="event-impact num hair-t">
            <div class="duo"><b>${holding ? holding.name + " · " + selected.type : selected.type}</b><span>${selected.date}</span></div>
            <div class="duo">
              ${holding ? `<b>实盘持有 ${holding.shares.toLocaleString()} ${holding.name.includes("ETF") ? "份" : "股"}</b><span>占权益 ${((100 * holding.val) / D.EQUITY_LIVE).toFixed(1)}%</span>` : `<b>${selected.target}</b>`}
            </div>
            <p class="c-2">${signal >= 0 ? "解禁临近，排名已跌出前 30。" + (DECISION.progress(S, signal) || "12-15 退出计划待核对") + "。" : selected.detail}</p>
            ${signal >= 0 ? `<button class="btn-link" data-open-signal="${signal}" data-from-label="事件日历">${DECISION.done(S, signal) ? "查看处理记录" : "核对" + D.signals[signal].name + "信号"} →</button>` : holding ? `<button class="btn-link" data-open-inst="${holding.id}">查看${holding.name}行情 →</button>` : ""}
          </section>`
              : `<section class="event-impact num hair-t"><div class="duo"><b>2026-12-${String(selDay || 15).padStart(2, "0")}</b><span>无关联持仓</span></div><div class="duo"><b>${evMap[selDay] ? "参考左侧归档事件。" : "这一天没有列入日历的事件。"}</b></div></section>`
          }
        </aside>
      </div>
    `;
  }

  return { renderToday, renderMarkets, renderScreener, renderWatchlist, renderChart, renderCalendar };
})();
