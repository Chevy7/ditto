window.VIEWS_RESEARCH = (function () {
  const D = window.DITTO_DATA;

  // Label clearance is outside the plot. Bars and labels share one unrounded IC value.
  function decayChart() {
    const values = [
      [1, 0.084],
      [5, 0.079],
      [10, 0.068],
      [20, 0.051],
      [40, 0.032],
    ];
    const max = Math.max(...values.map(([, v]) => v));
    return `<div class="decay-plot num" role="group" aria-label="持有期与 Rank IC，共同零点">
      ${values
        .map(
          ([days, v]) => `<div class="decay-column">
        <div><i style="height:${(100 * v) / max}%;background:var(--steel)">
          <b>${v.toFixed(3)}</b></i></div>
        <span>${days} 日</span></div>`,
        )
        .join("")}
      </div>`;
  }

  function renderFactors(S) {
    const etf = S.factorPreset === "etf";
    const hlIdx = S.facHighlightMonth;
    const hlObj = hlIdx != null ? D.factorMonths[hlIdx] : null;
    const reg = S.facRegime;
    const drop2 = S.facDropBest2;
    const pair = S.facPeriod && (hlIdx == null || [6, 7].includes(hlIdx));
    const gap = DECISION.inversionGap(6);

    const id = DECISION.studyId({
      preset: S.factorPreset,
      period: S.facPeriod,
      regime: reg,
      stress: drop2,
      failures: S.facFailures,
    });
    const saved = S.strategies.find((x) => x.hash === id && !x.preview);
    const intent = !saved
      ? "转为新策略草稿"
      : hlIdx != null && !saved.source.months.includes(hlIdx)
        ? "添加观察月并打开"
        : "打开已有研究草稿";

    const selectedScope = DECISION.scopeName({ period: S.facPeriod, failures: S.facFailures });
    const regimes = [
      ["all", "全期"],
      ["exp", "扩张"],
      ["chop", "震荡"],
      ["crash", "急跌"],
      ["rec", "复苏"],
    ].map(([k, name]) => {
      const months = D.factorMonths.filter((m) => k === "all" || m.regime === k);
      const mean = months.reduce((sum, m) => sum + m.ic, 0) / months.length;
      return {
        k,
        lbl: `${name} ${months.length} 个月`,
        ic: (mean >= 0 ? "+" : "−") + Math.abs(mean).toFixed(3),
      };
    });
    const highlight =
      reg === "all" ? "全期 18 个月" : "全期 18 个月 · 高亮" + regimes.find((x) => x.k === reg).lbl;
    return `
      <div style="display:grid;grid-template-rows:auto 1fr;flex:1;min-height:0">
        <div class="hair-b lab-head">
          <button class="skip-ic btn-link" data-action="jumpIC">跳至月度 IC</button>
          <div style="display:flex;align-items:baseline;gap:14px;min-width:0;flex-wrap:wrap">
            <b class="c-steel">因子实验室</b>
            <span class="code c-1" style="font-size:13.5px;font-weight:600">${etf ? "ts_slope(etf.close, 10)" : "0.6 * z(Mom_20d) + 0.4 * z(ROE_TTM_PIT)"}</span>
            <span class="c-3 num" style="font-size:12px">2025-07 至 2026-12　·　${etf ? "20 只 ETF" : "中证 800"} · 等权基准 · 费率 10bp</span>
          </div>

          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">

            <div class="seg">
              <button class="${etf ? "active" : ""}" data-factor-preset="etf">ETF 斜率</button>
              <button class="${!etf ? "active" : ""}" data-factor-preset="a800">中证 800</button>
            </div>
            <div class="draft-intent">
              <span>${selectedScope} · ${drop2 ? "已剔除 4、7 月" : "未剔除"}</span>
              ${S.sessionMode === "hist" ? `<button class="btn btn-subtle btn-sm" data-set-session="live">回到实时再建草稿</button>` : `<button class="btn btn-primary btn-sm" data-action="factorToNewDraft">${intent} →</button>`}</div>
          </div>
        </div>

        <div class="dyn-split" style="grid-template-columns:1.38fr 1fr">
          <section class="hair-r" style="display:grid;grid-template-rows:1.38fr 0.92fr;min-height:0">
            <div class="hair-b" style="padding:14px 24px 10px;display:flex;flex-direction:column;gap:6px;min-height:0">
              <div class="sec-head">
                <div style="display:flex;align-items:baseline;gap:10px">
                  <span class="sec-title">${pair ? "Q4 与 Q5 的净值倒挂" : drop2 ? "Q5 费后超额" : "分组净值 · Q1 至 Q5"}</span>
                  <span class="num ${pair || drop2 ? "c-warn" : "c-steel"}" style="font-size:13px;font-weight:600">${pair ? `1、2 月末 Q4 均高出 ${gap}` : drop2 ? "剔除 2026 年 4 月和 7 月" : "Q5 费后超额 +19.4%"}</span>
                </div>
                <div class="fac-scope num">
                  <b class="highlight-read">${highlight}</b>
                  ${hlObj ? `<button data-fac-month="" aria-label="清除观察月份">观察 20${hlObj.m}　×</button>` : "<span>未选观察月</span>"}
                </div>
              </div>
              ${
                pair
                  ? `<div class="context-stress num">局部放大 · 2025-12 至 2026-03　${drop2 ? "全样本 +19.4%　剔除 4、7 月后 +12.8%　少 6.6 个百分点" : "全样本 Q5 费后超额 +19.4%"}</div>`
                  : drop2
                    ? `<div class="stress-read num">
                <span>全样本 <b class="c-up">+19.4%</b></span><span>剔除后 <b class="c-warn">+12.8%</b></span><span>减少 <b>6.6</b> 个百分点</span>
              </div>`
                    : ""
              }
              <div style="flex:1;min-height:0;position:relative;overflow:hidden"><canvas id="fac-q5" style="position:absolute;inset:0;width:100%;height:100%;display:block"></canvas></div>
            </div>

            <div style="display:grid;grid-template-columns:1.35fr 0.9fr;min-height:0">
              <div class="hair-r" style="padding:12px 24px;display:flex;flex-direction:column;gap:5px;min-height:0">
                <div class="sec-head"><span style="font-weight:600;font-size:13px">月度 Rank IC${pair ? '<small class="ic-zoom">主图范围 12 月至 3 月</small>' : ""}</span><span class="num c-steel" style="font-size:13px">${hlObj ? `${hlObj.m}　IC ${hlObj.ic < 0 ? "−" : "+"}${Math.abs(hlObj.ic).toFixed(2)}` : `均值 ${regimes[0].ic}`}</span></div>
                <div class="ic-keys"><span>聚焦图后用 ← → 选月</span><span>← → 选月　Home / End 首尾　Tab 离图</span></div>
                <div style="flex:1;min-height:0;position:relative;overflow:hidden"><canvas id="fac-ic" tabindex="0" role="slider" aria-label="月度 Rank IC，左右键切换观察月份"
                  aria-valuemin="0" aria-valuemax="${D.factorMonths.length}" aria-valuenow="${hlIdx == null ? 0 : hlIdx + 1}"
                  aria-valuetext="${hlObj ? DECISION.observationName(hlIdx, drop2) + "，Rank IC " + hlObj.ic.toFixed(2) : "全期，未指定月份"}" style="position:absolute;inset:0;width:100%;height:100%;display:block;cursor:pointer"></canvas></div>
              </div>
              <div style="padding:12px 20px;display:flex;flex-direction:column;gap:6px">
                <div class="sec-head"><span style="font-weight:600;font-size:13px">持有期衰减</span><span class="c-3" style="font-size:12px">半衰期 14 日</span></div>
                ${decayChart()}
              </div>
            </div>
          </section>

          <aside class="pane-sub" style="padding:16px 22px;display:flex;flex-direction:column;gap:16px;overflow-y:auto">
            <div style="display:flex;flex-direction:column;gap:8px">
              <div class="sec-head">
                <span class="sec-title">选择研究问题</span>
                <button class="btn-link" data-action="toggleFacPin">${S.facPinned ? "回到固定样本 · " + (D.factorMonths[S.facPinned.facHighlightMonth]?.m ?? regimeNames[S.facPinned.facRegime]) : "固定当前样本"}</button>
              </div>

              <div class="observation num" aria-live="polite">
                ${
                  hlObj
                    ? `<div class="duo"><b>观察 20${hlObj.m} · ${regimeNames[hlObj.regime]}${drop2 && [9, 12].includes(hlIdx) ? " · 本次已剔除" : ""}</b><b>Rank IC ${hlObj.ic >= 0 ? "+" : "−"}${Math.abs(hlObj.ic).toFixed(2)}</b></div>
                     <div>${pair ? `Q4 净值 ${hlObj.q4.toFixed(3)}　Q5 净值 ${hlObj.q5.toFixed(3)}　相差 ${DECISION.inversionGap(hlIdx)}` : hlObj.note}</div>`
                    : `<div class="duo"><b>${regimes.find((r) => r.k === reg).lbl}</b><b>平均 Rank IC ${regimes.find((r) => r.k === reg).ic}</b></div>
                     <div>${reg === "all" ? "选择一条反证，或在月度 Rank IC 图上定位样本。" : "月度 Rank IC 已标出此市场环境。选择月份查看原始样本。"}</div>`
                }
              </div>
              <div class="challenges">
                <button data-fac-month="8" aria-pressed="${!S.facPeriod}">
                  <b>急跌时失效　·　2025 年 9 月与 2026 年 3 月</b>
                  <span>Rank IC 分别为 −0.02、−0.03，宽度过滤有效吗？</span>
                </button>
                ${
                  S.crashPair && !S.facPeriod
                    ? `<div class="crash-links num">
                  <span>2 个失效月</span>${[2, 8].map((i) => `<button data-fac-month="${i}" aria-pressed="${hlIdx === i}">20${D.factorMonths[i].m}　${D.factorMonths[i].ic.toFixed(2).replace("-", "−")}</button>`).join("")}</div>`
                    : ""
                }
                <button data-fac-month="6" aria-pressed="${S.facPeriod}">
                  <b>Q4 短暂超过 Q5　·　2026 年 1 至 2 月</b>
                  <span>两个月末净值差均为 ${gap}。持有 10 至 15 日能否改善倒挂？</span>
                </button>
                <button data-action="toggleFacDrop2" aria-pressed="${drop2}">
                  <b>收益集中度　·　${drop2 ? "恢复全样本" : "剔除表现最好的两个月"}</b>
                  <span>${drop2 ? "剔除 4、7 月后，超额从 +19.4% 降至 +12.8%。" : "对照 4、7 月以外的 16 个月，超额还剩多少？"}</span>
                </button>
              </div>
            </div>

            <div class="hair-t" style="padding-top:14px;display:flex;flex-direction:column;gap:8px">
              <div class="sec-head"><span class="sec-title">环境高亮</span><span class="sec-meta">月均 IC · 高亮不改变验证范围</span></div>
              <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:6px;text-align:center;font-size:12px">
                ${regimes
                  .slice(1)
                  .map(
                    (r) => `
                  <button data-fac-regime="${reg === r.k ? "all" : r.k}" class="regime-control" aria-pressed="${reg === r.k}">
                    <div style="font-weight:600">${r.lbl}</div>
                    <div class="num">${r.ic}</div>
                  </button>
                `,
                  )
                  .join("")}
              </div>
            </div>

            <div class="hair-t" style="padding-top:14px;display:flex;flex-direction:column;gap:6px;font-size:12.5px">
              <div class="sec-head"><span class="sec-title">已证伪假设归档</span><span class="sec-meta">防重复研究</span></div>
              <div class="hair-t" style="padding-top:8px;display:flex;justify-content:space-between"><div><span class="code">ts_zscore(turnover, 5)</span><div class="c-3" style="font-size:12px">扣 18× 换手成本后净亏 −6.8%</div></div><span class="c-3">已证伪</span></div>
              <div class="hair-t" style="padding-top:8px;display:flex;justify-content:space-between"><div><span class="code">smallcap_rev_10d</span><div class="c-3" style="font-size:12px">2024-02 流动性尾部回撤 −31.4%</div></div><span class="c-3">已证伪</span></div>
            </div>
          </aside>
        </div>
      </div>
    `;
  }

  const { regimeNames } = DECISION;
  function monthLinks(st, idx, compact = false) {
    const { months, month } = st.source;
    if (months.length < 2) return "";
    const fold = compact && months.length > 5;
    const recent = [month, ...(st.recent || []), ...months.slice().reverse()].filter((i) =>
      months.includes(i),
    );
    const visible = fold && !st.expanded ? [...new Set(recent)].slice(0, 3) : months;
    return `<div class="month-links" role="group" aria-label="回到观察月份">
      ${visible
        .map((i) => {
          const { m } = D.factorMonths[i];
          const name = DECISION.observationName(i, st.source.stress);
          return `<button data-study="${idx}" data-bookmark="${i}" aria-label="${name}" title="${name}"
          aria-pressed="${month === i}">${m}</button>`;
        })
        .join(
          "",
        )}${fold ? `<button class="more-months" data-action="toggleMonths" aria-expanded="${!!st.expanded}">${st.expanded ? "收起" : "全部 " + months.length + " 个月"}</button>` : ""}</div>`;
  }
  function researchGroups(S) {
    const groups = new Map();
    S.strategies.forEach((st, idx) => {
      if (!st.source) return;
      const key = st.source.preset;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({ st, idx });
    });
    return Array.from(groups.values(), (rows) => {
      const sample = rows[0].st;
      const tested = rows.filter(({ st }) => st.source.stress).length;
      const common =
        tested === rows.length
          ? "剔除 4、7 月后少 6.6 个百分点"
          : tested
            ? "部分草稿已做压力检验"
            : "未做压力检验";
      return `<section class="study-group">
        <div class="duo study-title">
          <div><h2>${sample.name}</h2><span>${sample.universe}　·　${common}</span></div>
          <b>${rows.length} 份研究草稿</b>
        </div>
        <table class="dt num" aria-label="${sample.name}研究草稿">
          <thead><tr><th>待验证的问题</th><th>原始反证</th><th>准备改变的条件</th><th class="r">下一步</th></tr></thead>
          <tbody>${rows
            .map(({ st, idx }) => {
              const { month, regime, stress } = st.source;
              const related = rows.filter((x) => x.st.testHoldingPeriod === st.testHoldingPeriod).length > 1;
              const period = st.testHoldingPeriod;
              const observation = month === null ? "未指定月份" : "观察 " + D.factorMonths[month].m;
              const evidence = period
                ? `Q4 净值高出 Q5　${DECISION.inversionGap(6)}`
                : "急跌月 Rank IC　−0.03";
              const state = st.preview ? "预览" : st.transient ? "仅本次" : "待验证";
              return `<tr data-strategy-row="${idx}" class="${idx === S.studioIdx ? "sel" : ""}">
              <td><b>${st.question}</b><small><strong class="c-steel">${DECISION.scopeName(st.source)}</strong>${related || stress ? "　·　" + DECISION.sampleName(stress) + " · " + observation : ""}</small>${monthLinks(st, idx)}</td>
              <td><b>${evidence}</b><small>${period ? "2026 年 1 至 2 月 · 震荡" : "2026 年 3 月 · 急跌"}</small></td>
              <td><b class="c-steel">${st.condition}</b><small>${state}　·　${period ? "复查分组顺序" : st.source.failures ? "复查两个失效月" : "对照正负样本"}</small></td>
              <td class="r"><button class="btn-link" data-open-studio="${idx}">${period ? "检验持有期" : "检验宽度门槛"} →</button></td>
            </tr>`;
            })
            .join("")}</tbody>
        </table></section>`;
    }).join("");
  }

  function renderStrategies(S) {
    const stages = ["草稿", "初筛", "终验", "模拟", "归档"];
    return `
      <div style="display:flex;flex-direction:column;flex:1;min-height:0;overflow-y:auto">
        <div class="hair-b" style="padding:14px 24px;display:flex;justify-content:space-between;align-items:center">
          <div>
            <h1 class="disp" style="font-size:20px;font-weight:600">策略库</h1>
            <div class="c-3" style="font-size:12px">${S.strategies.length} 个版本　·　${S.strategies.filter((x) => x.status === "draft").length} 个待验证</div>
          </div>
          ${S.sessionMode === "hist" ? `<button class="btn btn-subtle btn-sm" data-set-session="live">回到实时再建草稿</button>` : `<button class="btn btn-primary btn-sm" data-action="factorToNewDraft">从 ETF 因子开始研究</button>`}
        </div>

        <div style="padding:4px 12px">
          <table class="dt">
            <thead>
              <tr><th>策略版本与指纹</th><th class="stages"><div>${stages.map((l) => `<span>${l}</span>`).join("")}</div></th><th>进展与下一步</th><th class="r">年化 / 夏普 / WFO</th><th class="r">操作</th></tr>
            </thead>
            <tbody>
              ${S.strategies
                .map((st, idx) =>
                  st.source
                    ? ""
                    : `
                <tr data-strategy-row="${idx}" class="${idx === S.studioIdx ? "sel" : ""}">
                  <td>
                    <div style="font-weight:600">${st.name}</div>
                    <div class="code c-3">${st.hash}</div>
                  </td>
                  <td class="stages"><div aria-label="当前阶段 · ${stages[st.stage - 1]}">
                    ${stages.map((label, i) => `<span class="${i + 1 === st.stage ? "current" : i + 1 < st.stage && st.status !== "archived" ? "past" : ""} ${st.status === "archived" ? "archived" : ""}" title="${label}"><i></i></span>`).join("")}
                  </div></td>
                  <td style="white-space:normal;max-width:300px;font-size:13px;text-wrap:pretty">
                    <b>${st.status === "archived" ? "查看证伪原因" : st.stage === 4 ? "核对模拟成交" : st.stage === 3 ? "绑定模拟账户" : st.stage === 1 ? "补齐筛选条件" : "运行写实终验"}</b>
                    <div class="c-3">${st.stage === 4 ? st.paperLastRun : st.exception}</div>
                  </td>
                  <td class="r num">
                    <span class="${st.cagr.startsWith("+") ? "c-up" : "c-down"}" style="font-weight:600">${st.cagr}</span> · ${st.sharpe}
                    <div class="c-3" style="font-size:12px">${st.wfo}</div>
                  </td>
                  <td class="r"><button class="btn-link" data-open-studio="${idx}">${st.source ? "继续研究" : st.stage === 4 ? "查看模拟记录" : st.status === "archived" ? "看归档原因" : "继续终验"} →</button></td>
                </tr>
              `,
                )
                .join("")}
            </tbody>
          </table>
          ${researchGroups(S)}
        </div>
      </div>
    `;
  }

  function researchQuestion(st, weight, idx) {
    const { month, regime, stress } = st.source;
    const sample = D.factorMonths[month];
    const choppy = st.testHoldingPeriod;
    const checked = st.checkedWeight === weight;
    const evidence = choppy ? [6, 7] : DECISION.crashMonths;
    const limited = !!st.source.failures;
    const inScope = (i) => evidence.includes(i) && (choppy || !limited || D.factorMonths[i].ic < 0);
    const selection = `<div class="scope-control num">
      <b>${DECISION.scopeName(st.source)}</b>
      <div class="seg">${[false, true].map((l) => `<button data-action="studyScope" data-scope="${l ? "failures" : "all"}" aria-pressed="${limited === l}" class="${limited === l ? "active" : ""}">${l ? "仅失效月" : "全部急跌月"}</button>`).join("")}</div></div>`;
    const crashTable = `<table class="evidence-grid scope-grid num" aria-label="急跌月验证范围">
      <thead><tr><th>月份</th><th>原始 IC</th><th>宽度 ≥ 45%</th><th>本次用途</th></tr></thead>
      <tbody>${evidence
        .map((i) => {
          const m = D.factorMonths[i];
          return `<tr class="${i === month ? "current-month" : ""}" data-sample="${i}">
          <th>20${m.m}${i === month ? " · 观察" : ""}</th><td>${DECISION.icText(m.ic)}</td>
          <td>${inScope(i) ? "待对照" : "本次未纳入"}</td>
          <td>${m.ic < 0 ? "失效月" : limited ? "原读数为正" : "正例对照"}</td></tr>`;
        })
        .join("")}</tbody></table>`;
    const comparison = !choppy
      ? crashTable
      : `<table class="evidence-grid num" aria-label="原条件与待验证条件对照">
      <thead><tr><th>${choppy ? "月末净值差　Q4 − Q5" : "急跌月　Rank IC"}</th><th>原条件</th><th>${st.condition}</th></tr></thead>
      <tbody>${evidence
        .map((i) => {
          const data = D.factorMonths[i];
          return `<tr><th>20${data.m}</th><td>${choppy ? "+" + DECISION.inversionGap(i) : data.ic.toFixed(2).replace("-", "−")}</td><td>待对照</td></tr>`;
        })
        .join("")}</tbody>
    </table>`;
    return `<section class="research-question">
      <div class="duo"><b>来自因子实验室</b><button class="btn-link" data-action="studySource">回看原始样本 ↗</button></div>
      <h2>${st.question}</h2>
      <div class="study-context duo num"><b>${!choppy && !stress ? "收益序列 · 未剔除" : DECISION.sampleName(stress)}</b><span>研究环境　${regimeNames[regime]}</span>
        <span>${DECISION.observationName(month, stress)}</span></div>
      ${monthLinks(st, idx, true)}
      ${choppy ? "" : selection}
      ${
        checked
          ? `<div class="sample-result" tabindex="-1" role="status"><b>${choppy ? "尚不能判断延长持有期能否改善倒挂" : limited ? "尚不能判断宽度过滤能否改善两次失效" : "尚不能判断宽度过滤能否改善急跌月表现"}</b>
        <p>${choppy ? "还缺持有 10 至 15 日后的 Q4、Q5 分组净值。" : limited ? "还缺宽度 ≥ 45% 时两个失效月的 IC。结论仅限这两个月。" : "还缺宽度 ≥ 45% 时全部 3 个急跌月的 IC，含 9 月正例。"}</p></div>`
          : `<div class="duo"><span>待验证条件</span><b>${st.condition}</b></div>`
      }
      ${comparison}
      <div class="study-note">
        <div class="duo"><span>原样本 · 18 个月</span><b>${D.factorMonths.filter((m) => m.ic < 0).length} 个月 Rank IC 为负</b></div>
        ${!choppy && sample && !evidence.includes(month) ? `<div class="duo"><span>观察 20${sample.m}　·　${DECISION.icText(sample.ic)}</span><b class="c-steel">${inScope(month) ? "已纳入验证" : sample.regime !== "crash" ? "非急跌月 · 仅供参考" : "本次未纳入 · 原读数为正"}</b></div>` : ""}
        ${choppy && sample ? `<div class="duo"><span>${sample.m} 原始读数</span><b>Rank IC　${sample.ic > 0 ? "+" : ""}${sample.ic.toFixed(2).replace("-", "−")}</b></div>` : ""}
        ${
          stress
            ? `<div class="sensitivity">
          <div class="duo"><span>剔除 4 月和 7 月</span><b>超额少 6.6 个百分点</b></div>
          <div class="duo"><span>全样本</span><i></i><b>+19.4%</b></div>
          <div class="duo"><span>剔除后</span><i></i><b>+12.8%</b></div>
          </div>`
            : '<div class="duo"><span>收益集中度</span><b>未做剔除检验</b></div>'
        }
      </div>
      <p>单票上限仅供本次试算。${st.preview ? "当前为预览，转为草稿后可从策略库重开。" : st.transient ? "浏览器存储不可用，研究来源仅在本次保留。" : "研究来源已保存在本机浏览器，可从策略库重新打开。"}</p>
    </section>`;
  }

  function renderStudio(S) {
    const st = S.strategies[S.studioIdx] || S.strategies[0];
    const isFreshDraft = st.status === "draft";
    const modified = S.studioDraftMaxW !== st.maxW;
    const rerunDone = S.studioRerunDiff && S.studioRerunDiff.stratHash === st.hash;

    return `
      <div class="dyn-split" style="grid-template-columns:1.12fr 1fr">
        <section class="hair-r" style="padding:16px 24px;display:flex;flex-direction:column;gap:14px;overflow-y:auto">
          <div class="hair-b" style="padding-bottom:12px;display:flex;justify-content:space-between;align-items:center;gap:10px">
            <div>
              <div style="display:flex;align-items:center;gap:10px">
                <h1 class="disp" style="font-size:20px;font-weight:600">${st.name}</h1>
                <span class="stamp ${modified || isFreshDraft ? "stamp-warn" : "stamp-ok"}">${modified ? (st.source ? "临时试算" : "◇ 草稿已改") : st.statusLabel}</span>
              </div>
              <div class="code c-3" style="margin-top:3px">指纹 ${st.hash} · ${st.source ? "本次试算" : "单票上限当前草稿"} ${S.studioDraftMaxW}%</div>
            </div>
            <div class="studio-actions">
            ${S.returnRoute ? `<button class="btn-link" data-action="returnBack">返回${S.returnLabel}</button>` : ""}
            <button class="btn btn-primary btn-sm" data-action="runStudioVerify">
              ${st.source ? "核对验证样本" : modified ? `保存 ${S.studioDraftMaxW}% 并重跑终验` : isFreshDraft ? "运行首次 Track 2 终验" : "对比回测记录"}
            </button>
            </div>
          </div>

          <div style="display:flex;flex-direction:column">
            <div class="hair-b" style="padding:12px 0"><span class="code c-3">01</span> <b style="margin-left:6px">标的范围与排除条件</b><div class="c-2" style="font-size:12.5px;margin-top:3px">${st.universe}</div></div>
            <div class="hair-b" style="padding:12px 0"><span class="code c-3">02</span> <b style="margin-left:6px">打分公式</b><div class="code c-1" style="margin-top:3px">${st.formula}</div></div>
            <div class="hair-b ${st.source ? "study-rule" : ""}" style="padding:12px 0"><span class="code c-3">03</span> <b style="margin-left:6px">${st.testHoldingPeriod ? "持有期" : "市场宽度滤网"}</b><div class="c-2" style="font-size:12.5px;margin-top:3px">${st.source ? `<b>${st.condition}</b>　${st.question}` : st.breadthRule}</div></div>
            <div class="hair-b" style="padding:12px 8px;display:flex;justify-content:space-between;align-items:center;background:${modified ? "var(--warn-soft)" : "transparent"};">
              <div><span class="code c-3">04</span> <b style="margin-left:6px">权重上限与缓冲换仓</b><div class="c-2" style="font-size:12.5px;margin-top:3px">申万行业上限 30% · 单票上限（${isFreshDraft ? "草稿初值" : "已验基线"} ${st.maxW}%）</div></div>
              <div class="trial-weight"><div class="seg">${[5, 15, 25].map((w) => `<button class="${S.studioDraftMaxW === w ? "active" : ""}" aria-pressed="${S.studioDraftMaxW === w}" data-studio-maxw="${w}">${w}%</button>`).join("")}</div>
              ${st.source ? `<small class="${modified ? "c-warn" : "c-3"}">仅本次试算，重开恢复 ${st.maxW}%</small>` : ""}</div>
            </div>
            <div style="padding:12px 0"><span class="code c-3">05</span> <b style="margin-left:6px">A 股写实撮合与成本</b><div class="c-2" style="font-size:12.5px;margin-top:3px">次日开盘撮合 · T+1 / 涨跌停不可成交 · 滑点 4bp + 印花税 5bp + 佣金 1.5bp</div></div>
          </div>
        </section>

        <aside class="pane-sub" style="padding:16px 24px;display:flex;flex-direction:column;gap:16px;overflow-y:auto">
          ${st.status === "archived" ? `<div class="memo"><h3>归档原因</h3><p>${st.exception}</p></div>` : ""}
          ${
            st.source
              ? researchQuestion(st, S.studioDraftMaxW, S.studioIdx)
              : `
          ${
            modified
              ? `
            <div style="padding:14px;background:var(--warn-soft);border-left:3px solid var(--warn);display:flex;flex-direction:column;gap:9px">
              <span class="tri tri-draft c-warn" style="font-weight:600">新草稿参数尚未验证（单票上限 ${st.maxW}% → ${S.studioDraftMaxW}%）</span>
              <div class="c-2" style="font-size:12.5px">仓位裁剪次数、年化收益和最大回撤需要重新计算。</div>
              <div class="pending-rule"><span>单票裁剪</span><span>年化收益</span><span>最大回撤</span></div>
            </div>
          `
              : rerunDone
                ? `
            <div style="padding:14px;background:var(--ok-soft);border-left:3px solid var(--ok);display:flex;flex-direction:column;gap:8px">
              <div class="sec-head"><span class="tri tri-fact c-ok" style="font-weight:600">已通过 Track 2 终验 · ${st.name}</span><span class="code c-3">${st.hash}</span></div>
              <table class="dt" style="font-size:12.5px">
                <thead><tr><th>指标对照</th><th class="r">原基线 (${S.studioRerunDiff.oldW}%)</th><th class="r">新结果 (${S.studioRerunDiff.newW}%)</th><th class="r">差额</th></tr></thead>
                <tbody>
                  <tr><td>写实年化</td><td class="r num">${S.studioRerunDiff.oldCagr}</td><td class="r num c-up" style="font-weight:600">${st.cagr}</td><td class="r num c-2">${S.studioRerunDiff.dCagr}</td></tr>
                  <tr><td>夏普比率</td><td class="r num">${S.studioRerunDiff.oldSharpe}</td><td class="r num" style="font-weight:600">${st.sharpe}</td><td class="r num c-ok">${S.studioRerunDiff.dSharpe}</td></tr>
                  <tr><td>最大回撤</td><td class="r num">${S.studioRerunDiff.oldDd}</td><td class="r num c-down" style="font-weight:600">${st.maxDd}</td><td class="r num c-ok">${S.studioRerunDiff.dDd}</td></tr>
                  <tr><td>单票上限触发</td><td class="r num">14 次</td><td class="r num" style="font-weight:600">${S.studioRerunDiff.triggers}</td><td class="r num c-steel">已生效</td></tr>
                </tbody>
              </table>
            </div>
          `
                : ""
          }

          <div style="display:flex;flex-direction:column;gap:10px;">
            <div class="sec-head"><span class="sec-title">${modified ? `已验证基线 · 单票上限 ${st.maxW}%` : isFreshDraft ? "新草稿待验清单" : `最近终验结果（${st.hash} · 单票 ${st.maxW}%）`}</span><span class="c-3 num">${st.wfo}</span></div>
            ${
              isFreshDraft
                ? `
              <div class="c-2" style="font-size:12.5px;line-height:1.6">由因子实验室继承而来（<span class="code">${st.formula}</span>），尚未运行 Track 2 写实终验与 9 折样本外检验。</div>
            `
                : `
              <div class="band" style="grid-template-columns:repeat(4,1fr);margin:0">
                <div class="band-cell ${modified ? "affected" : ""}"><span class="c-3" style="font-size:12px">写实年化</span><span class="num c-up" style="font-size:17px;font-weight:600">${st.cagr}</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">夏普</span><span class="num" style="font-size:17px;font-weight:600">${st.sharpe}</span></div>
                <div class="band-cell ${modified ? "affected" : ""}"><span class="c-3" style="font-size:12px">最大回撤</span><span class="num c-down" style="font-size:17px;font-weight:600">${st.maxDd}</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">DSR / PBO</span><span class="num" style="font-size:14px;font-weight:600">${st.dsr} / ${st.pbo}</span></div>
              </div>
              <div style="display:flex;flex-direction:column;font-size:12.5px">
                ${st.rules.map((r) => `<div class="hair-b ${modified && r.id === "maxw" ? "affected" : ""}" style="padding:7px 0;display:flex;justify-content:space-between"><b>${r.name}</b><span class="c-3">${r.triggers}</span></div>`).join("")}
              </div>
            `
            }
          </div>

          `
          }
          <div class="hair-t" style="padding-top:14px;display:flex;justify-content:space-between;align-items:center">
            <div style="font-size:12.5px"><span class="c-paper" style="font-weight:600">${st.paperAccount}</span> <span class="c-3">· ${st.paperLastRun}</span></div>
            ${st.stage === 4 ? `<button class="btn-link" data-nav="accounts" data-acc-tab="paper">查看模拟账本 →</button>` : ""}
          </div>
        </aside>
      </div>
    `;
  }

  function renderBacktests(S) {
    const tab = S.btRightTab;
    const hist = S.sessionMode === "hist";
    const { nav, selected: point, start, end } = DECISION.navWindow(S);
    const atEvent = point.date === D.divergenceDate;
    const receipt = S.comparisons[0];
    return `
      <div style="display:grid;grid-template-rows:auto 1fr;flex:1;min-height:0">
        <div class="hair-b" style="padding:12px 24px">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <h1 class="disp" style="font-size:19px;font-weight:600">${hist ? "截至 05-06，两版仍重合" : "回测记录与版本对比"}</h1>
            <div style="display:flex;gap:10px;align-items:center">
              ${
                hist
                  ? `<span class="c-3">快照内的样本 · 截至 ${nav.at(-1).date}</span>
                <button class="btn btn-primary btn-sm" data-action="historyNote" data-subject="v3.4 研究判断" data-context="净值对照 · ${point.date} · v3.4 ${point.variant.toFixed(3)} / v3.3 ${point.base.toFixed(3)}">记入历史研究手记</button>`
                  : `<div class="seg">
                <button class="${tab === "diff" ? "active" : ""}" data-bt-tab="diff">分歧日与规则差</button>
                <button class="${tab === "plateau" ? "active" : ""}" data-bt-tab="plateau">5×5 参数高原</button>
                <button class="${tab === "cost" ? "active" : ""}" data-bt-tab="cost">4 项成本单</button>
              </div>
              <button class="btn btn-primary btn-sm" data-action="saveComparison">保存比较证据</button>`
              }
            </div>
          </div>
          ${!hist && receipt ? `<div class="duo evidence-receipt" role="status"><span>已保存 v3.4 · ${receipt.label} · 读数 ${receipt.date.slice(5)}　<small>${receipt.date}　仅本页</small></span><button class="btn-link" data-action="viewComparison">查看记录 (${S.comparisons.length}) →</button></div>` : ""}
          <table class="dt" style="font-size:13px">
            <thead><tr><th>策略版本</th><th>引擎</th><th>可比区间</th>${hist ? '<th class="r">当前读数</th>' : '<th class="r">年化 / 夏普 / 回撤</th><th class="r">换手 / 成本</th>'}</tr></thead>
            <tbody>
              ${D.backtestRuns
                .slice(0, hist ? 2 : 3)
                .map(
                  (r, i) => `
                <tr class="${i < 2 ? "compared" : ""}">
                  <td><span class="run-role ${["c-manual", "c-steel", "c-3"][i]}">${["变体", "基线", "未对比"][i]}</span><b>${r.strat}</b> <span class="code c-3">${r.hash}</span></td>
                  <td><span class="${r.track.includes("Track 2") ? "c-2" : "c-warn"}">${r.track}</span></td>
                  ${
                    hist
                      ? `<td class="num c-2">${nav[0].date} — ${nav.at(-1).date}</td><td class="r num">${point.date.slice(5)}　${(i === 0 ? point.variant : point.base).toFixed(3)}</td>`
                      : `<td class="num c-2">${r.period}</td>
                  <td class="r num"><span class="c-up" style="font-weight:600">${r.cagr}</span> · ${r.sharpe} · <span class="c-down">${r.maxDd}</span></td>
                  <td class="r num c-2">${r.turnover} · ${r.costBps}</td>`
                  }
                </tr>
              `,
                )
                .join("")}
            </tbody>
          </table>
        </div>

        <div class="dyn-split" style="grid-template-columns:1.35fr 1fr">
          <section class="hair-r nav-compare num">
            <div class="sec-head"><b class="sec-title">全期净值 · 自然日等距</b><span class="sec-meta">点选取景　·　下方固定区间读数</span></div>
            <div class="nav-plot"><canvas id="strat-cmp" tabindex="0"></canvas></div>
            <div class="nav-reading duo" aria-live="polite">
              <b>当前读数　${point.date}</b>${hist ? `<b>v3.4 与 v3.3　差 0.000</b>` : `<b class="c-manual">v3.4　${point.variant.toFixed(3)}</b><b class="c-steel">v3.3　${point.base.toFixed(3)}</b>`}
              <span>基准　${point.benchmark?.toFixed(3) ?? "缺数"}</span>
            </div>
            <div class="sec-head"><b>局部净值　${D.nav[start].date} 至 ${D.nav[end].date}</b>
              ${hist ? '<span class="sec-meta">← / → 逐个样本</span>' : `<button class="btn-link" data-action="divergence">${atEvent ? "09-18 分歧　·　第 27 名 / 宽度 42%" : "回到 09-18 分歧日"}</button>`}
            </div>
            <div class="nav-plot"><canvas id="strat-window" tabindex="0"></canvas></div>
          </section>

          <aside class="pane-sub" style="padding:16px 24px;display:flex;flex-direction:column;gap:14px;overflow-y:auto">
            ${
              hist
                ? `<div class="sec-head"><h2 class="sec-title">快照内的版本对照</h2><b class="c-steel">截至 ${DECISION.snapshot} 收盘</b></div>
                <div class="history-reading num">
                  <div class="duo"><span>最近可见样本</span><b>${nav.at(-1).date}</b></div>
                  <div class="duo"><b>当前读数　${point.date.slice(5)}</b><span>两版净值相同</span></div>
                </div>
                <p class="c-2">05-06 至 05-20 无新增净值样本。快照内未观察到分歧。</p>
                ${DECISION.noteExcerpt(S, "v3.4 研究判断")}`
                : tab === "plateau"
                  ? `
              <div class="sec-head"><span class="sec-title">5×5 参数高原热图</span><span class="sec-meta">夏普 · 动量窗 × K₂</span></div>
              <table class="num" style="width:100%;flex:1;border-collapse:separate;border-spacing:4px;font-size:12.5px">
                <thead><tr class="c-3"><th>K₂\\窗</th><th>10日</th><th>15日</th><th>20日</th><th>30日</th><th>60日</th></tr></thead>
                <tbody>
                  ${[
                    ["20", ["1.31", "n3", "1.48", "0", "1.69", "p2", "1.64", "p2", "1.28", "n3"]],
                    ["25", ["1.46", "0", "1.72", "p2", "1.88", "p4", "1.79", "p2", "1.41", "0"]],
                    ["30", ["1.52", "0", "1.78", "p2", "1.92 ✓", "p4", "1.86", "p4", "1.49", "0"]],
                    ["40", ["1.39", "n3", "1.66", "p2", "1.81", "p2", "1.75", "p2", "1.44", "0"]],
                    ["50", ["1.12", "n4", "1.44", "0", "1.58", "0", "1.55", "0", "1.22", "n3"]],
                  ]
                    .map(([k, arr]) => {
                      let tds = "";
                      for (let i = 0; i < arr.length; i += 2) {
                        const v = arr[i],
                          c = arr[i + 1],
                          sel = v.includes("✓");
                        tds += `<td style="text-align:center;border-radius:2px;font-weight:500;padding:8px 2px;background:var(--st-${c});color:var(--st-${c}-fg);${sel ? "outline:2px solid var(--ink-1);outline-offset:-2px" : ""}">${v}</td>`;
                      }
                      return `<tr><th class="c-3">${k}</th>${tds}</tr>`;
                    })
                    .join("")}
                </tbody>
              </table>
            `
                  : tab === "cost"
                    ? `
              <div class="sec-head"><span class="sec-title">4 项交易成本实账（v3.4 vs v3.3）</span><span class="c-ok num">节省 ¥6,165</span></div>
              <table class="dt" style="font-size:13px">
                <thead><tr><th>成本项</th><th class="r">v3.3 (5.8×)</th><th class="r">v3.4 (4.2×)</th><th class="r">节省</th></tr></thead>
                <tbody>
                  <tr><td>券商佣金 (1.5bp)</td><td class="r num">¥5,690</td><td class="r num">¥4,120</td><td class="r num c-ok">−¥1,570</td></tr>
                  <tr><td>印花税 (5bp)</td><td class="r num">¥9,420</td><td class="r num">¥6,840</td><td class="r num c-ok">−¥2,580</td></tr>
                  <tr><td>过户规费 (0.1bp)</td><td class="r num">¥385</td><td class="r num">¥280</td><td class="r num c-ok">−¥105</td></tr>
                  <tr><td>滑点冲击 (4bp)</td><td class="r num">¥6,910</td><td class="r num">¥5,000</td><td class="r num c-ok">−¥1,910</td></tr>
                </tbody>
              </table>
            `
                    : `
              <div class="sec-head"><span class="sec-title">年化收益差　+2.80 个百分点</span><span class="c-ok" style="font-size:12px">同数据同成本</span></div>
              <div class="band" style="grid-template-columns:repeat(3,1fr);margin:0">
                <div class="band-cell"><span class="c-3" style="font-size:12px">8 至 10 月收益差</span><span class="num c-up" style="font-size:18px;font-weight:600">+2.24 个百分点</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">全期回撤收窄</span><span class="num c-ok" style="font-size:18px;font-weight:600">1.80 个百分点</span></div>
                <div class="band-cell"><span class="c-3" style="font-size:12px">换手降幅</span><span class="num c-steel" style="font-size:18px;font-weight:600">5.8× → 4.2×</span></div>
              </div>
              <div style="font-size:12.5px;display:flex;flex-direction:column;gap:5px">
                <div class="duo"><span class="c-3">退出名次 K₂　25 → <b>30</b></span><span>第 27 名从卖出变为保留</span></div>
                <div class="duo"><span class="c-3">宽度下限　40% → <b>45%</b></span><span>宽度 42% 时触发降仓</span></div>
              </div>
              <div class="hair-t" style="padding-top:12px;display:flex;flex-direction:column;gap:6px">
                <div class="sec-head"><span style="font-weight:600"><button class="btn-link" data-action="divergence">首个分歧日　2026-09-18 · 固定</button></span><span class="c-warn num">09-18 当日收益差 +1.18 个百分点</span></div>
                <table class="dt" style="font-size:12.5px">
                  <thead><tr><th>对象</th><th>v3.3 基线</th><th>v3.4 变体</th><th class="r">分歧后 5 日影响<br>不含 09-18</th></tr></thead>
                  <tbody>
                    <tr><td>中际旭创 · 退出名次</td><td class="c-3">第 27 名 · 卖出</td><td class="c-ok">前 30 名 · 保留</td><td class="r num c-up">+0.74 个百分点</td></tr>
                    <tr><td>组合仓位 · 宽度下限</td><td class="c-warn">宽度 42% 满仓</td><td class="c-ok">降仓至 50%</td><td class="r num c-up">+0.44 个百分点</td></tr>
                  </tbody>
                </table>
              </div>
            `
            }
          </aside>
        </div>
      </div>
    `;
  }

  return { renderFactors, renderStrategies, renderStudio, renderBacktests };
})();
