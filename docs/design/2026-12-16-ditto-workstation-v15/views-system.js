window.VIEWS_SYSTEM = (function () {
  const D = window.DITTO_DATA;

  function renderSystem(S) {
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const waves = D.getWaves(S.sessionMode);
    const fallback = live && S.chartDegraded;
    const purposes = [
      "开盘前核对事件与持仓",
      "生成收盘后的次日信号",
      "复查因子与 ETF 样本",
      "复核完整性与恢复条件",
    ];

    const chosen = S.waveIndex ?? (live ? 1 : 3);
    const current = waves[chosen];
    const time = (hour) => {
      const [h, m] = hour.split(":").map(Number);
      return (((h * 60 + m - 480) / 900) * 100).toFixed(2) + "%";
    };
    const state = fallback
      ? "日内行情暂停，仍可看日线"
      : hist
        ? "历史快照可查，账本只读"
        : live
          ? "可看盘，也可核对信号"
          : "收盘数据已齐，可复盘";
    const detail = fallback
      ? "5 分钟行情与五档盘口已暂停。看图时仍保留原周期。"
      : hist
        ? "当前仅显示 2026-05-20 收盘时的历史样本。"
        : live
          ? "盘口更新至 10:35。12-15 计划依据 12-14 收盘，12-16 候选待收盘确认。"
          : "12 月 15 日的 4 次更新已完成，质量检查和热备均通过。";
    return `
      <div class="dyn-split system-review" style="grid-template-columns:1.38fr 1fr">
          <section class="hair-r">
            <div class="duo"><h1 class="disp ${fallback ? "c-warn" : ""}">${state}</h1>
              <button class="btn-link" data-nav="${live || hist ? "chart" : "review"}">${fallback ? "查看日线" : live || hist ? "打开行情" : "打开复盘"} →</button>
            </div>
            <p class="c-2">${detail}</p>
            <div class="duo hair-t schedule-header"><b>${live ? "下一次更新　17:30 · 收盘价、复权与信号" : "当日更新记录"}</b>
              <span class="sec-meta">${live ? "1 / 4 已完成" : "4 / 4 已完成"}</span></div>
            <div class="wave-clock num" aria-label="更新计划，8 时至 23 时">
              <div class="wave-axis"></div>
              ${waves.map((w, i) => `<button data-action="inspectWave" data-wave="${i}" aria-pressed="${chosen === i}" style="left:${time(w.sched)}" class="${w.ok ? "done" : ""}"><i></i>${w.sched}</button>`).join("")}
              ${live ? `<span style="left:${time("10:35")}">现在 10:35</span>` : ""}
            </div>
            <table class="dt schedule-table">
              <thead><tr><th>用途</th><th>计划</th><th>上次完成</th><th class="r">状态</th></tr></thead>
              <tbody>
                ${waves
                  .map(
                    (w, i) => `
                  <tr class="${i === chosen ? "sel" : ""}" data-action="inspectWave" data-wave="${i}">
                    <td class="wave-purpose"><button aria-pressed="${i === chosen}" data-action="inspectWave" data-wave="${i}">${purposes[i]}</button><small>${w.wave}</small></td>
                    <td class="num c-2">${w.sched}</td>
                    <td class="num c-3">${w.lastDone}</td>
                    <td class="r ${w.ok ? "c-ok" : "c-2"}">${w.ok ? "已完成" : i === 1 ? "下一次" : "待运行"}</td>
                  </tr>`,
                  )
                  .join("")}
              </tbody>
            </table>
          </section>
          <aside class="pane-sub">
            <div class="wave-reading" aria-live="polite">
              <div class="duo"><b>${current.wave}</b><span class="c-3 num">${current.sched}</span></div>
              <h2>${purposes[chosen]}</h2>
              <p>${current.ok ? "本次更新已完成。" : "本次更新尚未开始。"}${
                [
                  "事件日历与持仓提醒共用本次排雷结果。",
                  current.ok
                    ? "当日收盘价与复权数据已纳入信号。"
                    : "可以核对依据 12-14 收盘的 12-15 计划。等待今日收盘价与复权数据更新。",
                  current.ok ? "ETF 与财务样本已更新。" : "研究时仍使用上一批 ETF 与财务样本。",
                  current.ok ? "当日质量检查和备份均已完成。" : "今日核验与热备仍待执行。",
                ][chosen]
              }</p>
              <div class="duo"><span class="c-3 num">上次完成　${current.lastDone}</span>
                ${chosen === 3 ? "" : `<button class="btn-link" data-nav="${["calendar", "signals", "factors"][chosen]}">${["查看日历", hist ? "查看历史计划" : "核对 12-15 计划", "查看研究样本"][chosen]} →</button>`}
              </div>
            </div>
            <div class="duo hair-t" style="padding-top:18px"><b>收盘数据可用至</b><b class="num">${hist ? "2026-05-20" : live ? "2026-12-14" : "2026-12-15"}</b></div>
            <div class="sec-head"><span class="sec-title">${hist ? "历史快照与本地缓存" : "行情源与本地缓存"}</span><span class="tag-quiet"><span class="dot dot-ok"></span>隔离存储</span></div>
            <div style="display:flex;flex-direction:column;gap:8px;font-size:12.5px">
              <div style="display:flex;justify-content:space-between"><span class="c-3">主日内源</span><b class="${fallback ? "c-warn" : "c-ok"} num">${hist ? "历史模式 · 关闭" : fallback ? "已暂停" : "正常 · 44.7ms"}</b></div>
              <div style="display:flex;justify-content:space-between"><span class="c-3">降级兜底源</span><span class="c-2">${hist ? "不启用" : fallback ? "正在提供日线" : "待命（60s 自动切换）"}</span></div>
              <div style="display:flex;justify-content:space-between"><span class="c-3">本地行情缓存</span><span class="num">142 / 512 MiB (28%)</span></div>
              <div style="display:flex;justify-content:space-between"><span class="c-3">质量隔离区与热备</span><span class="c-ok">0 异常 · 昨夜热备通过</span></div>
            </div>
            <div style="display:flex;gap:10px;padding-top:10px" class="hair-t">
              <button class="btn btn-subtle btn-sm" data-nav="settings">偏好设置</button>
              <button class="btn btn-ghost btn-sm" data-toast="已清理 14 天前过期缓存 38 MiB">清理过期缓存</button>
            </div>
          </aside>
      </div>
    `;
  }

  function renderSettings(S) {
    const rowHeight = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--row-h"), 10);
    const count = Math.floor(220 / rowHeight);
    return `
      <div class="dyn-split" style="grid-template-columns:1fr 1.15fr">
        <section class="hair-r" style="padding:20px 26px;display:flex;flex-direction:column;gap:18px">
          <div>
            <h1 class="disp" style="font-size:20px;font-weight:600">外观与工作站偏好</h1>
            <div class="c-3" style="font-size:12.5px;margin-top:2px">设置立即生效，保留本次填写的草稿。</div>
          </div>

          <div class="hair-t" style="padding-top:16px;display:flex;justify-content:space-between;align-items:center">
            <div><div style="font-weight:500">工作站主题</div><div class="c-3" style="font-size:12px">按 T 随时切换银雾与纯炭</div></div>
            <div class="seg">
              <button class="${S.theme === "mist" ? "active" : ""}" data-set-theme="mist">冰川银雾 (默认)</button>
              <button class="${S.theme === "carbon" ? "active" : ""}" data-set-theme="carbon">纯炭</button>
            </div>
          </div>

          <div class="hair-t" style="padding-top:16px;display:flex;justify-content:space-between;align-items:center">
            <div><div style="font-weight:500">表格密度</div><div class="c-3" style="font-size:12px">调节行距，预览同一屏能显示几行</div></div>
            <div class="seg">
              <button class="${S.density === "compact" ? "active" : ""}" data-set-density="compact">紧凑</button>
              <button class="${S.density === "standard" ? "active" : ""}" data-set-density="standard">标准</button>
              <button class="${S.density === "relaxed" ? "active" : ""}" data-set-density="relaxed">舒展</button>
            </div>
          </div>

          <div class="hair-t" style="padding-top:16px;display:flex;justify-content:space-between;align-items:center">
            <div><div style="font-weight:500">涨跌色彩习惯</div><div class="c-3" style="font-size:12px">红绿仅用于价格涨跌与盈亏，与风控警示隔离</div></div>
            <div class="seg">
              <button class="${S.colorMode === "cn" ? "active" : ""}" data-set-cm="cn">红涨绿跌</button>
              <button class="${S.colorMode === "intl" ? "active" : ""}" data-set-cm="intl">绿涨红跌</button>
            </div>
          </div>
        </section>

        <aside class="pane-sub" style="padding:18px 26px;display:flex;flex-direction:column;gap:12px;overflow:auto">
          <div class="sec-head"><span class="sec-title">效果预览</span><span class="sec-meta">${S.theme === "mist" ? "冰川银雾" : "纯炭"} · ${{ standard: "标准", compact: "紧凑", relaxed: "舒展" }[S.density]}</span></div>

          <div class="hair-b" style="padding-bottom:14px">
            <div class="c-3" style="font-size:12px">今日盈亏与持仓贡献</div>
            <div style="display:flex;align-items:baseline;gap:14px;margin-top:4px">
              <span class="figure c-up" style="font-size:32px"><span class="f-sym">+¥</span>8,530<span class="f-dec">.00</span></span>
              <span class="num c-up" style="font-size:15px;font-weight:600">+0.65%</span>
              <span class="num c-down" style="font-size:15px;font-weight:600">−¥1,890</span>
            </div>
          </div>

          <table class="audit-table num" style="margin-top:0">
            <thead><tr><th>核对项目</th><th><span class="tri tri-plan">原计划</span></th><th><span class="tri tri-draft">当前试算</span></th><th>较原计划</th></tr></thead>
            <tbody><tr><th>价格（元）</th><td>94.80</td><td>96.45</td><td>+1.65</td></tr></tbody>
          </table>
          <div class="duo"><b>持仓行预览</b><span class="c-3">220 像素内可见 ${count} 行</span></div>
          <div class="density-sample">
            <table class="dt">
              <thead><tr><th>持仓</th><th class="r">现价 / 涨跌</th><th class="r">今日贡献</th><th class="r">距止损</th></tr></thead>
              <tbody>${[D.holdings[0], ...DECISION.holdings(S).filter((r) => r !== D.holdings[0])]
                .slice(0, count)
                .map((r, i) => {
                  const buf = ((r.live - r.stop) / r.live) * 100;
                  return `<tr class="${i ? "" : "sel"}"><td><b>${r.name === "纳指ETF" ? "纳斯达克 100 ETF" : r.name}</b> <span class="num c-3">${r.id.slice(0, 6)}</span></td>
                <td class="r num">${r.live.toFixed(r.live < 10 ? 3 : 2)} <span class="${r.chg > 0 ? "c-up" : "c-down"}">${r.chg > 0 ? "+" : "−"}${Math.abs(r.chg).toFixed(2)}%</span></td>
                <td class="r num ${r.dayPnl > 0 ? "c-up" : "c-down"}">${r.dayPnl > 0 ? "+" : "−"}¥${Math.abs(r.dayPnl).toLocaleString()}</td>
                <td class="r num ${buf < 3.5 ? "c-warn" : ""}">${DECISION.distance(buf)}</td></tr>`;
                })
                .join("")}</tbody>
            </table>
          </div>
          <div class="long-instrument duo"><div><b>纳斯达克 100 ETF</b><small>513100.SH</small></div>
            <span>窄列优先保留全名，代码换至第二行。</span></div>
          <div class="prefs-example duo"><b>资金不足</b><b class="c-warn num">缺口 ¥2,310 · 3 项超限</b>
            <a class="btn-link" href="#compare/${S.theme}" target="_blank" rel="noopener">逐笔比较 ↗</a></div>
          <div class="prefs-example duo"><b>已确认 300 股</b><b class="num">移除余下 400 股后可用 ¥29,760</b>
            <a class="btn-link" href="#fixed/${S.theme}" target="_blank" rel="noopener">比较余量 ↗</a></div>
          <div class="prefs-example duo"><b>海光信息</b><b class="c-warn">停牌 · 无报价</b>
            <a class="btn-link" href="#halt/${S.theme}" target="_blank" rel="noopener">查看原计划 ↗</a></div>
        </aside>
      </div>
    `;
  }

  function edgeExamples(S) {
    const link = (scene, title) =>
      `<a class="btn-link" target="_blank" rel="noopener" href="#${scene}/${S.theme}">${title} ↗</a>`;
    const pair = (good, bad) => `<div class="sample-pair">
      <div><small>推荐</small><div class="sample-frame">${good}</div></div>
      <div><small>不推荐</small><div class="sample-frame">${bad}</div></div>
    </div>`;
    const row = (name, active, focused) =>
      `<div class="sample-row ${active ? "at" : ""}"><i class="${focused ? "ring" : ""}"></i>${name}</div>`;
    const prices = (wrong) => `<div class="sample-tags">
      ${(wrong ? ["止损 266.00", "计划 266.50"] : ["计划 266.50", "止损 266.00"])
        .map((p) => `<b class="${p.startsWith("计划") ? "c-steel" : "c-warn"}">↓ ${p}</b>`)
        .join("")}</div>`;
    return `<div class="edge-examples num">
      <section><div class="duo"><b>焦点交接</b>${link("batch", "批量核对")}</div>
        ${pair(row("中际旭创", false, false) + row("黄金ETF", true, true), row("中际旭创", true, false) + row("黄金ETF", false, true))}
        <p>按 Tab 后，整行高亮与接收空格的方框一起移动。</p>
      </section>
      <section><div class="duo"><b>画外价签</b>${link("byd", "比亚迪 15m")}</div>
        ${pair(prices(false), prices(true))}
        <p>重要性决定保留哪一枚。上下顺序始终按价格排列。</p>
      </section>
      <section><div class="duo"><b>四笔与长明细</b>${link("four", "四笔试算")}</div>
        ${pair(
          '<div class="sample-order"><b>2 项超限　·　3 项合规</b><strong>生成 4 笔待核对草稿</strong></div>',
          '<div class="sample-order"><b>电子超限</b><span>黄金合规、单笔明细…</span><b>中芯超限　·　操作在屏外</b></div>',
        )}
        <p>超限相邻，合规项可展开。操作和用途说明固定在底部。</p>
      </section>
      <div class="duo">${link("degraded", "实际周期")}${link("locked", "判断时刻")}${link("inversion", "分组倒挂")}${link("studies", "研究草稿")}</div>
    </div>`;
  }

  function frames(S) {
    const view = (key, name) =>
      `<a class="btn-link" href="#${key}/${S.theme}" target="_blank" rel="noopener">${name} ↗</a>`;
    const sample = (past) => `<div class="spec-step">
      <div class="duo"><b>${past ? "11:00" : "11:05"}</b><span>${past ? "回看 · 已看至 11:05" : "待判断"}</span></div>
      <div>按计划继续持有</div>
      <div class="target"><b>减仓一半</b><i></i></div>
      <div>全部退出</div>
      <strong>锁定 ${past ? "11:00" : "11:05"}</strong>
    </div>`;
    const outcome = (after) => `<div class="spec-change">
      <div class="duo"><b>${after ? "确认后 · 3 笔" : "确认前 · 4 笔"}</b><span>${after ? "保留 700 股" : "退出 700 股"}</span></div>
      <div class="duo"><span>预计现金</span><b class="${after ? "c-warn" : ""}">${after ? "−¥2,310" : "¥72,520"}</b></div>
    </div>`;
    return `<div class="frame-guide num">
      <div class="duo"><h2>回退一根，点击目标留在原位</h2>${view("decision", "试用盲测")}</div>
      <p>将指针停在第二项，按左方括号键回退，再原地单击。</p>
      <div class="spec-pair">${sample(false)}${sample(true)}</div>
      <p>圆点是同一落点。状态文字只在预留行内替换。</p>
      <div class="duo hair-t"><h2>否决前，读到否决后的现金</h2>${view("keep", "试用否决")}</div>
      <div class="spec-pair">${outcome(false)}${outcome(true)}</div>
      <div class="duo hair-t"><h2>相同数量，身份仍然可辨</h2>${view("single", "切换来源")}</div>
      <div class="spec-pair">
        <div class="spec-change"><b>本次核对 · 中芯国际单笔</b><div class="duo">1,400 股<span>VaR 未重算</span></div></div>
        <div class="spec-change"><b>预设情景 · 单买中芯</b><div class="duo">1,400 股<span>VaR −2.54%</span></div></div>
      </div>
    </div>`;
  }

  function precision(S) {
    const sample = (id, name) =>
      `<a class="btn-link" href="#${id}/${S.theme}" target="_blank" rel="noopener">${name} ↗</a>`;
    return `<div class="precision-guide num">
      <div class="duo"><h2>确认量固定，只比较余量</h2>${sample("fixed", "检查 300 股")}</div>
      <div class="duo num"><span>未确认 · 可移除 700 股</span><b class="c-warn">缺口 ¥2,310</b></div>
      <div class="duo num"><span>已确认 300 股 · 余 400 股</span><b>可用 ¥29,760</b></div>
      <div class="duo num"><span>全部确认 · 无可移除余量</span>${sample("all-fixed", "查看记录")}</div>
      <div class="duo hair-t"><h2>同一标的，两次收盘</h2>${sample("candidate", "切换任务")}</div>
      <p>12-15 计划依据 12-14 收盘。12-16 候选仍待 12-15 收盘。切换保留周期与十字线。</p>
      <div class="duo hair-t"><h2>高亮、观察与验证</h2>${sample("failures", "检查 2 / 3")}</div>
      <p>急跌 3 个月。仅核对 2 个失效月时，9 月 +0.10 留作参考，缺失值标「待对照」。</p>
      <div class="duo"><b>Esc 恢复图表与月份</b>${sample("positive", "试用 ⌘K 再按 →")}</div>
      <div class="duo hair-t"><h2>柱高与数值同一比例</h2>${sample("crash", "检验衰减")}</div>
      <p>标签独立占位。1 日为 0.084，10 日为 0.068，柱高应为首柱的 81%。月度 IC 只占一个焦点，左右键逐月移动。</p>
      <div class="duo hair-t"><h2>确认成交后，下一步是核对时间</h2>${sample("confirmed", "试用登记")}</div>
      <p>复选框 → 成交时刻 → 登记。撤回确认后才能否决。已登记一部分的计划保留每笔数量与时刻。</p>
      <div class="duo hair-t"><h2>快照关联私人判断</h2>${sample("snapshot", "历史手记")}</div>
      <p>账本和计划只读。手记属于本次回看，回执写明快照日期和记录对象。</p>
      <div class="duo hair-t"><h2>主金额跟随确认后返回的对象</h2>${sample("outside", "先取消勾选")}</div>
      <p>韦尔未勾选，否决后仍核对原三笔。单笔假设只出现在下方明细。</p>
      <div class="duo"><b>原 3 笔 · 缺口不变</b><b class="c-warn">¥2,310</b></div>
      <div class="duo"><span>单笔假设 · 维持原持仓</span><span>¥253,038</span></div>
      <div class="duo hair-t"><h2>同一批次共用零点与比例</h2>${sample("compare", "逐笔比较")}</div>
      <p>长刻线标出当前 ¥72,520，短刻线是余款。负余额写明缺口，超限数加粗。</p>
      <div class="duo hair-t"><h2>全期与局部共用日期和标记</h2>${sample("backtests", "回测联动")}</div>
      <p>全期图改变取景。局部图只选日期，方向键越过边缘才平移。缺数处断线。</p>
      <div class="duo">${["Q5", "Q4"].map((q, i) => `<span class="series-key"><svg width="64" height="16" aria-hidden="true" stroke="${i ? "var(--ink-1)" : "var(--steel)"}" stroke-width="2" fill="none"><path d="M1 8H53" stroke-dasharray="${i ? "6 4" : "none"}"/>${i ? '<rect x="53" y="4" width="8" height="8"/>' : '<circle cx="57" cy="8" r="4"/>'}</svg>${q}</span>`).join("")}${sample("inversion", "局部倒挂")}</div>
      <div class="duo hair-t"><h2>无报价时保留原计划</h2>${sample("halt", "专注模式")}</div>
      <div class="duo"><strong>海光信息　<b class="halt-sign">停牌 · 无报价</b></strong><span>昨收 132.40　·　仅供回看</span></div>
      <div class="duo hair-t"><h2>研究问题与观察位置分开</h2>${sample("months", "回到观察月")}</div>
      <p>研究问题、剔除条件和验证范围决定草稿。高亮只改变读图位置。主动添加的月份保留在同一行，单票上限只用于本次试算。</p>
    </div>`;
  }

  function renderTokens(S) {
    const isMist = S.theme === "mist";
    return `
      <div class="dyn-split spec-states" style="grid-template-columns:1fr 1fr;filter:${S.gray ? "grayscale(1)" : "none"}">
        <section class="hair-r" style="padding:24px 26px;display:flex;flex-direction:column;gap:19px;overflow:auto">
          <div class="sec-head"><span class="sec-title">${isMist ? "冰川银雾" : "纯炭"} · 色阶与文字</span><span class="sec-meta">T 切换主题</span></div>
          <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;font-size:12px">
            <div style="padding:12px;border:1px solid var(--bd-hairline);background:var(--bg-chrome)"><div class="code">chrome</div><div class="c-3">${isMist ? "#EAECEF" : "#0D0D0F"}</div></div>
            <div style="padding:12px;border:1px solid var(--bd-hairline);background:var(--bg-canvas)"><div class="code">canvas</div><div class="c-3">${isMist ? "#F5F6F8" : "#121214"}</div></div>
            <div style="padding:12px;border:1px solid var(--bd-hairline);background:var(--bg-panel)"><div class="code">panel</div><div class="c-3">${isMist ? "#FCFCFD" : "#17171A"}</div></div>
            <div style="padding:12px;border:1px solid var(--bd-hairline);background:var(--bg-selected)"><div class="code">selected</div><div class="c-3">${isMist ? "#E8EEF5" : "#23232A"}</div></div>
          </div>
          <div style="display:grid;grid-template-columns:64px repeat(7,1fr);gap:3px;align-items:center;font-size:12px">
            <span class="c-3">行情热图</span>
            ${[
              ["n3", "−3%"],
              ["n2", "−2%"],
              ["n1", "−1%"],
              ["0", "0%"],
              ["p1", "+1%"],
              ["p2", "+2%"],
              ["p3", "+3%"],
            ]
              .map(
                ([k, l]) =>
                  `<div class="num" style="text-align:center;padding:5px 2px;border-radius:2px;background:var(--hm-${k});color:var(--hm-${k}-fg);font-weight:500">${l}</div>`,
              )
              .join("")}
          </div>
          <div class="scale"><span>统计强度</span>${["n3", "n2", "n1", "0", "p1", "p2", "p3"].map((k, i) => `<b style="color:var(--st-${k}-fg);background:var(--st-${k})">${i > 3 ? "+" : ""}${i - 3}</b>`).join("")}</div>
          <table class="dt"><thead><tr><th>标的与状态</th><th>拟操作</th><th class="r">偏离</th></tr></thead>
            <tbody><tr class="sel"><td><input type="checkbox" aria-label="中芯国际已选且当前聚焦" checked aria-current="true" tabindex="-1" inert>　<b>中芯国际</b>　<span class="c-3">688981.SH</span></td><td><span class="stamp stamp-steel">调入 · 买入</span></td><td class="r">+1.65</td></tr>
              <tr><td><input type="checkbox" aria-label="韦尔股份已选" checked tabindex="-1" inert>　韦尔股份　<span class="c-3">603501.SH</span></td><td><span class="stamp stamp-warn">退出核对</span></td><td class="r">−0.50</td></tr>
              <tr><td><input type="checkbox" aria-label="海光信息停牌" disabled>　海光信息　<span class="c-3">688041.SH</span></td><td>停牌 · 不可选</td><td class="r">—</td></tr>
            </tbody></table>
          <div class="label-samples"><b>银雾　<span>VPOC</span>　计划价 94.80</b><b>纯炭　<span>VPOC</span>　计划价 94.80</b></div>
          <div class="duo"><b>韦尔股份 · 密集行情中的止损价签</b><button class="btn-link" data-open-inst="603501.SH" data-open-tf="15m">查看完整图 →</button></div>
          <canvas id="spec-chart" style="width:100%;height:212px;flex-shrink:0"></canvas>
          <p class="c-3">价格线与成交点固定。文字优先放在右侧，拥挤时用短引线错开。</p>
        </section>
        <aside class="pane-sub grammar">
          <div class="duo"><div class="seg">
            <button class="${!S.examples ? "active" : ""}" data-action="examples" data-panel="grammar">计划、试算与事实</button>
            <button class="${S.examples === true ? "active" : ""}" data-action="examples" data-panel="examples">异常状态对照</button>
            <button class="${S.examples === "frames" ? "active" : ""}" data-action="examples" data-panel="frames">操作前后</button>
            <button class="${S.examples === "precision" ? "active" : ""}" data-action="examples" data-panel="precision">连续切换</button>
          </div><button class="btn btn-subtle" data-action="gray">${S.gray ? "恢复颜色" : "去色检查"}</button></div>
          ${
            S.examples === "precision"
              ? precision(S)
              : S.examples === "frames"
                ? frames(S)
                : S.examples
                  ? edgeExamples(S)
                  : `<div>
            <div class="spec-three"><span class="tri tri-plan">原计划　94.80</span><span class="tri tri-draft">试算　96.45</span><span class="tri tri-fact">成交　96.40</span></div>
            <p>原计划用空心圆，试算用空心菱形，已发生的事实用实心圆。现价只画刻度。</p>
            ${DECISION.ruler(D.holdings.at(-1))}
            <div class="duo hair-t"><b>计划差额</b><span>94.80 → 96.45　　+1.65 元</span></div>
            <div class="duo hair-t"><b>资金变化</b><span>¥253,038 − ¥135,030 = ¥118,008</span></div>
            <div class="duo hair-t"><b>决策顺序</b><span class="tri tri-plan">09:10 拟买</span><span class="tri tri-fact">09:35 成交</span></div>
          </div>
          <p class="hair-t">钢蓝标记当前焦点，勾选表示整组。黄铜细括号量价差，实色只填越界部分。普通止损距离用中性线，临近时强调现价刻度。</p>`
          }
        </aside>
      </div>
    `;
  }

  return { renderSystem, renderSettings, renderTokens };
})();
