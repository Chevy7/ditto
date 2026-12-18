window.VIEWS_SYSTEM = (function () {
  const D = window.DITTO_DATA;

  function renderSystem(S) {
    const live = S.sessionMode === "live",
      hist = S.sessionMode === "hist";
    const waves = D.getWaves(S.sessionMode);

    return `
      <div style="display:flex;flex-direction:column;flex:1;min-height:0;overflow-y:auto">
        <div class="alert-ribbon" style="${!live ? "background:var(--ok-soft);border-left-color:var(--ok)" : ""}">
          <div>
            ${
              live
                ? `<b class="c-warn">盘中 10:35</b>　看图、5 分钟行情与信号核对可用。`
                : hist
                  ? `<b class="c-warn">历史模式（2026-05-20 收盘 · 只读）</b>：全部 26 历史数据集可用；实盘记账与实时盘口已锁定。`
                  : `<b class="c-ok">系统全量就绪</b>：今日 4 波次数据湖更新、策略信号与 SQLite 热备已全部完成，0 异常。`
            }
          </div>
          <span class="num c-2" style="white-space:nowrap">最后可用主湖日：${hist ? "2026-05-20" : live ? "2026-12-14 收盘" : "2026-12-15 收盘"}</span>
        </div>

        <div class="dyn-split" style="grid-template-columns:1.38fr 1fr">
          <section class="hair-r" style="padding:18px 24px;display:flex;flex-direction:column;gap:14px">
            <div class="sec-head"><span class="sec-title">${live ? "下一次更新　17:30 · 收盘价、复权与信号" : "每日数据调度"}</span><span class="sec-meta num">${live ? "当前 10:35" : "全部完成"}</span></div>
            <table class="dt" style="font-size:13px">
              <thead><tr><th>波次与受影响用途</th><th>计划时刻</th><th>上次完成</th><th>当前状态</th><th class="r">维护</th></tr></thead>
              <tbody>
                ${waves
                  .map(
                    (w, i) => `
                  <tr class="${i === 1 && live ? "sel" : ""}">
                    <td style="font-weight:500">${w.wave}</td>
                    <td class="num c-2">${w.sched}</td>
                    <td class="num c-3">${w.lastDone}</td>
                    <td><span class="tag-quiet"><span class="dot ${w.ok ? "dot-ok" : "dot-warn"}"></span>${w.status}</span></td>
                    <td class="r"><button class="btn-link" data-toast="已检查「${w.wave.slice(0, 6)}」状态">检查</button></td>
                  </tr>
                `,
                  )
                  .join("")}
              </tbody>
            </table>
          </section>

          <aside class="pane-sub" style="padding:18px 24px;display:flex;flex-direction:column;gap:14px">
            <div class="sec-head"><span class="sec-title">实时行情源与本地缓存</span><span class="tag-quiet"><span class="dot dot-ok"></span>隔离存储</span></div>
            <div style="display:flex;flex-direction:column;gap:8px;font-size:12.5px">
              <div style="display:flex;justify-content:space-between"><span class="c-3">主日内源</span><b class="c-ok num">正常 · 44.7ms</b></div>
              <div style="display:flex;justify-content:space-between"><span class="c-3">降级兜底源</span><span class="c-2">待命（60s 自动切换）</span></div>
              <div style="display:flex;justify-content:space-between"><span class="c-3">微观磁盘缓存</span><span class="num">142 / 512 MiB (28%)</span></div>
              <div style="display:flex;justify-content:space-between"><span class="c-3">质量隔离区与热备</span><span class="c-ok">0 异常 · 昨夜热备通过</span></div>
            </div>
            <div style="display:flex;gap:10px;padding-top:10px" class="hair-t">
              <button class="btn btn-subtle btn-sm" data-nav="settings">偏好设置</button>
              <button class="btn btn-ghost btn-sm" data-toast="已清理 14 天前过期缓存 38 MiB">清理过期缓存</button>
            </div>
          </aside>
        </div>
      </div>
    `;
  }

  function renderSettings(S) {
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

        <aside class="pane-sub" style="padding:20px 26px;display:flex;flex-direction:column;gap:16px">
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
            <thead><tr><th>核对项目</th><th><span class="tri tri-plan">原计划</span></th><th><span class="tri tri-draft">当前试算</span></th><th>差额</th></tr></thead>
            <tbody><tr><th>价格（元）</th><td>94.80</td><td>96.45</td><td>+1.65</td></tr></tbody>
          </table>
          <table class="dt">
            <thead><tr><th>实时持仓行预览</th><th class="r">现价 / 涨跌</th><th class="r">今日贡献</th><th class="r">距止损</th></tr></thead>
            <tbody>
              <tr class="sel"><td><b>中际旭创</b> <span class="num c-3">300308</span></td><td class="r num">150.40 <span class="c-up">+3.18%</span></td><td class="r num c-up" style="font-weight:600">+¥5,568</td><td class="r num c-2">+8.2%</td></tr>
              <tr><td><b>韦尔股份</b> <span class="num c-3">603501</span></td><td class="r num">106.90 <span class="c-down">−2.46%</span></td><td class="r num c-down" style="font-weight:600">−¥1,890</td><td class="r num c-warn" style="font-weight:600">+2.7%</td></tr>
              <tr><td>纳斯达克 100 ETF</td><td class="r num">1.578 <span class="c-up">+0.51%</span></td><td class="r c-up">+¥448</td><td class="r">5.6%</td></tr>
            </tbody>
          </table>
        </aside>
      </div>
    `;
  }

  function renderTokens(S) {
    const isMist = S.theme === "mist";
    return `
      <div class="dyn-split" style="grid-template-columns:1fr 1fr">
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
            <tbody><tr class="sel"><td><b>中芯国际</b>　<span class="c-3">688981.SH</span></td><td><span class="stamp stamp-steel">调入买入</span></td><td class="r">+1.65</td></tr>
              <tr><td>韦尔股份　<span class="c-3">603501.SH</span></td><td><span class="stamp stamp-warn">退出核对</span></td><td class="r">−0.50</td></tr></tbody></table>
          <div class="label-samples"><b>银雾　<span>VPOC</span>　计划价 94.80</b><b>纯炭　<span>VPOC</span>　计划价 94.80</b></div>
          <p class="c-3">右轴小字在银雾中用白字，在纯炭中用深字。选中行同时保留侧边定位线。</p>
        </section>
        <aside class="pane-sub grammar">
          <div class="duo"><h2>计划、试算与事实</h2><button class="btn btn-subtle" data-action="gray">${S.gray ? "恢复颜色" : "去色检查"}</button></div>
          <div style="filter:${S.gray ? "grayscale(1)" : "none"}">
            <div class="spec-three"><span class="tri tri-plan">原计划　94.80</span><span class="tri tri-draft">试算　96.45</span><span class="tri tri-fact">成交　96.40</span></div>
            <p>原计划用空心圆，试算用空心菱形，已发生的事实用实心圆。现价只画刻度。</p>
            ${DECISION.ruler(D.holdings.at(-1))}
            <div class="duo hair-t"><b>计划差额</b><span>94.80 → 96.45　　+1.65 元</span></div>
            <div class="duo hair-t"><b>资金变化</b><span>¥253,038 − ¥135,030 = ¥118,008</span></div>
            <div class="duo hair-t"><b>决策顺序</b><span class="tri tri-plan">09:10 拟买</span><span class="tri tri-fact">09:35 成交</span></div>
          </div>
          <p class="hair-t">策略阶段用列位置，账户身份用名称。不要把试算标成成交，也不要用价尺表示时间或资金流向。</p>
        </aside>
      </div>
    `;
  }

  return { renderSystem, renderSettings, renderTokens };
})();
