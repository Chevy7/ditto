// Browser proofs for the desktop prototype. Every core frame follows a public action.
import { createRequire } from "node:module";
import { mkdir } from "node:fs/promises";
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";
const { chromium } = createRequire(import.meta.url)(
  path.resolve(import.meta.dirname, "../../../apps/web/node_modules/playwright"),
);
const file = pathToFileURL(process.env.DITTO_MOCKUP || path.join(import.meta.dirname, "index.html")).href;
const out = process.env.DITTO_PROOFS;
if (out) await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const errors = [];
const main =
  "today markets screener watchlist chart calendar factors strategies studio backtests signals accounts risk review system settings tokens".split(
    " ",
  );
try {
  for (const [width, height] of [
    [1366, 768],
    [1536, 920],
  ])
    for (const theme of ["mist", "carbon"]) {
      const prefix = width + "-" + theme;
      const p = await browser.newPage({
        viewport: { width, height },
        reducedMotion: theme === "carbon" ? "reduce" : "no-preference",
      });
      p.setDefaultTimeout(3000);
      p.on("pageerror", (e) => errors.push(e.message));
      p.on("console", (m) => {
        if (m.type() === "error") errors.push(m.text());
      });
      p.on("request", (r) => {
        if (/^https?:/.test(r.url())) errors.push(r.url());
      });
      const one = (q) => p.locator(q).first();
      const settle = () =>
        p.evaluate(
          () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true)))),
        );
      let sceneIndex = 0;
      const go = async (scene) => {
        await p.goto(file + "?verify=" + ++sceneIndex + "#" + scene + "/" + theme);
        await p.waitForSelector("#ws");
        await settle();
      };
      const click = async (q) => {
        await one(q).click();
        await settle();
      };
      const act = (name) => click("[data-action=" + name + "]");
      const key = async (k) => {
        await p.keyboard.press(k);
        await settle();
      };
      const txt = (q) => one(q).innerText();
      const bbox = (q) => one(q).boundingBox();
      const focus = async (q) =>
        assert(
          await p.evaluate((q) => document.activeElement.matches(q), q),
          "Focus on " +
            q +
            " instead of " +
            (await p.evaluate(() => document.activeElement.outerHTML.slice(0, 110))),
        );
      const has = async (q, re) => assert.match(await txt(q), re);
      const absent = async (q) => assert.equal(await p.locator(q).count(), 0, q);
      const visible = async (q) => {
        const b = await bbox(q);
        assert(
          b && b.x >= 0 && b.y >= 44 && b.x + b.width <= width + 1 && b.y + b.height <= height - 27,
          q + " outside workspace " + JSON.stringify(b),
        );
        assert(
          await one(q).evaluate((el) => {
            const r = el.getBoundingClientRect();
            return el.contains(document.elementFromPoint(r.left + r.width / 2, r.bottom - 2));
          }),
          q + " obscured",
        );
      };
      const shot = async (id, style = "", extra = false) => {
        if (!out || (extra && width !== 1366)) return;
        await p.mouse.move(3, 3);
        await settle();
        await p.screenshot({
          path: path.join(out, prefix + "-" + id + ".png"),
          animations: "disabled",
          style,
        });
      };
      const extra = (name, style) => shot(name, style, true);
      const grey = "html{filter:grayscale(1)}";
      const hideBrand = ".brand-mark,#status-theme-label{visibility:hidden!important}";
      const compare = '[data-compare-order="3"]';
      const a = async () => {
        await go("sell");
        await p.selectOption("[data-exit-qty]", "300");
        await has(".sig-panel", /已登记 0 股.*拟登记 300 股.*登记后还剩 400 股/s);
        await visible("[data-price-input]");
        await shot("A1");
        await act("comparePlan");
        await has(compare, /700 股.*缺口 ¥2,310/s);
        await extra("unconfirmed");
        await key("Escape");
        assert.equal(await p.inputValue("[data-exit-qty]"), "300");
        await act("toggleExecutedFact");
        await focus("[data-action=toggleExecutedFact]");
        await key("Tab");
        await focus("[data-time]");
        await p.fill("[data-time]", "10:13:38");
        await key("Tab");
        await focus("[data-action=commitSignal]");
        await visible("[data-action=commitSignal]");
        await shot("A2");
        await absent("[data-action=openVeto],[data-exit-qty],[data-price-input]");
        await click(".adjust [data-leg=part]");
        await has(".alternatives [aria-pressed=true]", /−300 股.*32,070.*285,108/s);
        await has(".alternatives [data-leg=whole]", /−700 股.*74,830.*327,868/s);
        await has(".risk-cash", /285,108/);
        await visible(".risk-cash");
        await shot("A3");
        await click(".alternatives [data-leg=whole]");
        await has(".risk-cash", /327,868/);
        await key("Escape");
        await focus(".adjust [data-leg=part]");
        assert.equal(await p.inputValue("[data-time]"), "10:13:38");
        await click(".adjust [data-leg=whole]");
        await has(".alternatives [aria-pressed=true]", /整笔/);
        await key("Escape");
        await act("comparePlan");
        await has(compare, /余下 400 股.*已确认 300 股固定.*42,760.*可用 ¥29,760/s);
        await visible(compare);
        await shot("A4");
        await extra("gray-cash", grey);
        await extra("blind-cash", hideBrand);
        const original = await bbox(compare);
        await click(compare);
        await absent("[data-action=openVeto]");
        await key("Escape");
        await focus(compare);
        assert.deepEqual(await bbox(compare), original);
        assert.equal(await p.locator("[data-batch-idx]:checked").count(), 4);
        await key("Escape");
        assert.equal(await p.inputValue("[data-time]"), "10:13:38");
        await act("commitSignal");
        await act("comparePlan");
        await has(".cash-ledger", /含已登记.*285,108/s);
        await has(compare, /400 股.*29,760/s);
        await extra("booked");
        await go("sell");
        await act("toggleExecutedFact");
        await act("comparePlan");
        await has(compare, /已全部确认.*无可移除余量.*查看记录/s);
        await absent('[data-compare-order="3"] .end-tick,[data-batch-idx="3"]');
        await key("j");
        await key("k");
        await key("Space");
        await has(compare, /无可移除余量/);
        await extra("all-fixed");
        await go("sell");
        await p.selectOption("[data-exit-qty]", "400");
        await act("toggleExecutedFact");
        await act("commitSignal");
        await p.selectOption("[data-exit-qty]", "200");
        await has(".sig-panel", /当前剩余 300 股.*登记后还剩 100 股/s);
        await p.fill("[data-price-input]", "0");
        assert(await one("[data-action=toggleExecutedFact]").isDisabled());
        await p.fill("[data-price-input]", "107.25");
        await act("toggleExecutedFact");
        await absent("[data-action=undoCommitSignal]");
        await p.fill("[data-time]", "10:25:00");
        await has(".registration", /107.25.*21,450/s);
        await click(".adjust [data-leg=part]");
        await has(".alternatives", /295,798.*317,248.*327,938/s);
        await key("Escape");
        await act("commitSignal");
        await has(".fill-log", /10:25:00.*200 股.*撤销第 2 笔登记.*累计 400 股.*累计已登记 600 股/s);
        await visible("[data-action=undoCommitSignal]");
        await extra("undo");
        await act("undoCommitSignal");
        await has(".fill-log", /10:15:00.*累计已登记 400 股/s);
        await absent("[data-time]");
        assert.equal(await p.inputValue("[data-price-input]"), "107.25");
        assert.equal(await p.inputValue("[data-exit-qty]"), "200");
        assert(!(await one("[data-action=toggleExecutedFact]").isChecked()));
        await extra("corrected");
        await act("toggleExecutedFact");
        assert.equal(await p.inputValue("[data-time]"), "10:25:00");
        await act("withdrawFact");
        await click(".subtabs [data-nav=accounts]");
        await has(".linked-plans", /已登记 400 \/ 700 股.*余 300 股.*10:15:00/s);
        await has("#cash-sum", /295,798/);
        await extra("ledger");
        const progress = /已登记 400 \/ 700 股.*余 300 股/s;
        await click(".nav-rail [data-nav=today]");
        await has(".priority", progress);
        await extra("progress");
        await click(".nav-rail [data-nav=markets]");
        await click(".subtabs [data-nav=calendar]");
        await has(".event-impact", progress);
        await click(".subtabs [data-nav=screener]");
        await click("[data-scr-tab=exit]");
        await has("aside", progress);
        await key("Enter");
        await has(".quote-heading", progress);
        await go("signals");
        await act("resizeSignal1R");
        await has(".paired-limits", /0.96%.*限内.*39.1%.*9.1 个百分点/s);
        await visible(".paired-limits");
        await extra("limits");
      };
      const edgeCases = async () => {
        await go("signals");
        const editor = await bbox("[data-price-input]");
        await p.fill("[data-price-input]", "94.00");
        assert.deepEqual(await bbox("[data-price-input]"), editor);
        await key("Tab");
        await has(".basis", /94\.00.*10,560/s);
        await has(".paired-limits", /0\.80%.*限内/s);
        await act("openRiskFromSignal");
        await has(".risk-context", /94\.00/);
        await has(".risk-budget", /0\.80%.*预算内/s);
        await key("Escape");
        await focus("[data-action=openRiskFromSignal]");
        await p.fill("[data-price-input]", "96.45");
        await act("resizeSignal1R");
        await p.fill("[data-price-input]", "97.00");
        await key("Tab");
        await has(".paired-limits", /1\.02%.*超出 ¥272/s);
        await extra("reprice");
        await act("openRiskFromSignal");
        await has(".risk-context", /97\.00/);
        await has(".risk-budget", /1\.02%.*超出 ¥272/s);
        await extra("reprice-risk");
        await go("filled");
        await p.fill("[data-time]", "11:10:00");
        await has("#time-error", /10:35/);
        assert(await one("[data-action=commitSignal]").isDisabled());
        await extra("future");
        await key("Tab");
        await focus("#time-error");
        await key("Enter");
        await focus("[data-time]");
        await p.fill("[data-time]", "10:35");
        assert(await one("[data-action=commitSignal]").isEnabled());
        await go("confirmed");
        await click("[data-sig-layout=batch]");
        await click('[data-batch-idx="2"]');
        await has(".sig-panel", /中芯国际已确认.*电子超出 9\.1/s);
        await act("openRiskFromBatch");
        await has(".risk-budget", /中芯国际.*0\.96%/s);
        await has(".fixed-note", /1,400 股.*135,030/s);
        await extra("fixed-buy");
        await go("fixed");
        await key("Space");
        await act("openRiskFromBatch");
        await act("toggleElecBreakdown");
        await has(".fixed-note", /韦尔股份.*300 股.*32,070/s);
        await has(".risk-cash", /29,760/);
        await has(".well", /卖出韦尔股份.*300 股.*32,070/s);
        await extra("fixed-sell");
        for (const top of [128, 10000]) {
          await one(".risk-source").evaluate((el, y) => (el.parentNode.scrollTop = y), top);
          await settle();
          const head = await bbox(".risk-context"),
            line = await bbox(".fixed-note");
          assert(head.y + head.height <= line.y + 0.5);
        }
        await extra("fixed-detail");
        await go("signals");
        await p.fill("[data-price-input]", "95.64");
        await has(".paired-limits", /1\.0012%.*超出 ¥16/s);
        await act("openRiskFromSignal");
        await has(".risk-budget", /1\.0012%.*1\.00%.*超出 ¥16/s);
        await extra("edge");
        await go("accounts");
        await p.fill("[data-draft-field=time]", "11:10:00");
        const ledger = one("[data-action=commitManualLedger]");
        await has("#ledger-issue", /10:35/);
        assert(await ledger.isDisabled());
        await extra("ledger-time");
        await p.fill("[data-draft-field=date]", "2026-12-14");
        assert(await ledger.isEnabled());
        await p.fill("[data-draft-field=date]", "2026-12-16");
        assert(await ledger.isDisabled());
        await p.fill("[data-draft-field=date]", "2026-12-15");
        await p.fill("[data-draft-field=time]", "10:35:00");
        assert(await ledger.isEnabled());
        await go("partial");
        await act("toggleExecutedFact");
        await act("commitSignal");
        await click(".nav-rail [data-nav=today]");
        await has("#ws", /已登记 700 \/ 700 股.*实盘持仓（7 只）/s);
        await absent('[data-holding-id="603501.SH"]');
        await extra("exited");
        await click(".nav-rail [data-nav=markets]");
        await click(".subtabs [data-nav=calendar]");
        await has('[data-open-inst="603501.SH"]', /已退出.*已登记 700 \/ 700 股/s);
        await extra("calendar");
      };
      const b = async () => {
        await go("screener");
        const rankPosition = await bbox(".rank-plot");
        assert.equal(await p.locator(".rank-plot circle").count(), 3);
        const rankRow = await bbox("[data-select-screener]");
        for (const tab of ["exit", "stay", "new"]) {
          await click("[data-scr-tab=" + tab + "]");
          assert.deepEqual(await bbox(".rank-plot"), rankPosition);
          assert.deepEqual(await bbox("[data-select-screener]"), rankRow);
        }
        await has(".rank-shift", /升 13 名/);
        await click('[data-select-screener="0"]');
        await has(".candidate-dates", /待 12-15 收盘确认.*12-16 开盘.*12-15 计划.*12-14 收盘/s);
        await shot("B1");
        await key("Enter");
        for (let i = 0; i < 3; i++) await key("ArrowLeft");
        const cursor = () =>
          one("#inst-main-chart").evaluate((el) => [
            el.dataset.at,
            el.dataset.bars,
            el.dataset.step,
            el.clientHeight,
            el.getBoundingClientRect().y,
          ]);
        const before = await cursor();
        await has(".work-date", /12-16 候选.*待 12-15 收盘/);
        await absent(".quote-tools [data-open-signal]");
        await visible(".quote-tools [data-action=saveWatch]");
        await shot("B2");
        await act("chooseWork");
        await has(".work-date", /12-15 计划.*12-14 收盘/);
        assert.deepEqual(await cursor(), before);
        await has(".quote-controls .btn-primary", /核对 12-15 计划/);
        await shot("B3");
        await click(".quote-controls [data-open-signal]");
        await has(".sig-panel", /中芯国际.*12-15 计划/s);
        await key("Escape");
        assert.deepEqual(await cursor(), before);
        await has(".work-date", /12-15 计划/);
        await extra("return-chart");
        await key("Escape");
        await focus('[data-select-screener="0"]');
        await has("[data-scr-tab].active", /新增/);
        await shot("B4");
        await key("Enter");
        await has(".work-date", /12-16 候选/);
        await key("j");
        await has(".quote-heading", /寒武纪/);
        await absent("[data-action=chooseWork],.quote-tools [data-open-signal]");
        await extra("single");
        await go("signals");
        await click(".sig-panel [data-open-inst]");
        await has(".work-date", /12-15 计划/);
        await click('[data-chart-tf="5m"]');
        await key("ArrowLeft");
        const five = await cursor();
        await act("chooseWork");
        assert.deepEqual(await cursor(), five);
        await key("Escape");
        await focus('[data-select-signal="0"]');
        await go("tomorrow");
        await has(".quote-heading", /94\.80.*\+2\.86%/s);
        await has(".sel-peer", /94\.80.*\+2\.86%/s);
        assert.doesNotMatch(await txt("#ws"), /待.*收盘/);
        await extra("eod");
        await go("halt");
        await click('[data-chart-tf="5m"]');
        await has(".quote-heading", /停牌/);
        await absent("[data-action=chooseWork]");
        await extra("halt");
        await go("snapshot-stock");
        await has("aside", /2026-05-20.*只读/s);
        await absent("[data-action=saveWatch]");
      };
      const c = async () => {
        await go("today");
        await click("[data-crash-pair]");
        await focus("#fac-ic");
        await has(".fac-scope", /18 个月.*高亮急跌 3 个月.*2026-03/s);
        await shot("C1");
        await key("ArrowRight");
        await has(".observation", /2026-04/);
        for (let i = 0; i < 5; i++) await key("ArrowRight");
        await has(".observation", /2026-09.*\+0.10/s);
        await shot("C2");
        await act("factorToNewDraft");
        await act("runStudioVerify");
        const positive = '[data-sample="14"]';
        await has(".scope-control", /全部急跌月 3 \/ 3/);
        await has(positive, /\+0.10.*待对照.*正例对照/s);
        const initial = await bbox(positive);
        await visible(positive);
        await shot("C3");
        await click('[data-scope="failures"]');
        assert.deepEqual(await bbox(positive), initial);
        await has(".scope-control", /仅验证失效月 2 \/ 3/);
        await has(positive, /观察.*\+0.10.*本次未纳入.*原读数为正/s);
        await has(".sample-result", /尚不能判断.*两个失效月/s);
        await shot("C4");
        await extra("gray-scope", grey);
        await click('[data-scope="all"]');
        await has(positive, /正例对照/);
        await click('[data-scope="failures"]');
        await p.reload();
        await click(".nav-rail [data-nav=factors]");
        await click(".subtabs [data-nav=strategies]");
        await has(".study-group", /3 \/ 3.*2 \/ 3/s);
        await extra("library");
        await click('.study-group tr:has-text("2 / 3") [data-open-studio]');
        await has(positive, /未纳入/);
        await key("Meta+k");
        await p.fill(".modal-card input", "2026-09");
        assert.equal(await p.locator(".study-hit:visible").count(), 2);
        await key("ArrowDown");
        await has(".default-result", /3 \/ 3/);
        await key("ArrowDown");
        await has(".default-result", /2 \/ 3/);
        await focus(".modal-card input");
        await extra("search");
        await key("Enter");
        await has(".scope-control", /2 \/ 3/);
        await key("Meta+k");
        await p.fill(".modal-card input", "2026-09");
        await key("Enter");
        await has(".scope-control", /3 \/ 3/);
        await key("Escape");
        await has(".scope-control", /2 \/ 3/);
        await has(positive, /本次未纳入/);
        await extra("search-return");
        await act("studySource");
        await has(".observation", /2026-09/);
        await click("[data-fac-regime=exp]");
        await has(".draft-intent", /2 \/ 3/);
        await act("toggleFacDrop2");
        await has(".draft-intent", /2 \/ 3.*剔除/);
        await has(".observation", /2026-09/);
        await act("toggleFacDrop2");
        await has(".draft-intent", /未剔除/);
        await go("crash");
        await focus("#fac-ic");
        await key("Meta+k");
        await has(".default-result", /中芯国际/);
        await p.fill(".modal-card input", "未匹配 0999");
        await key("Enter");
        await absent(".default-result");
        await extra("empty-search");
        await key("Escape");
        await focus("#fac-ic");
        await key("ArrowRight");
        await has(".observation", /2026-04/);
        await key("Tab");
        await key("ArrowRight");
        await has(".observation", /2026-04/);
        const frames = async () => [await bbox("#fac-ic"), await bbox("[data-action=factorToNewDraft]")];
        const etf = await frames();
        await click("[data-factor-preset=a800]");
        assert.deepEqual(await frames(), etf);
        await extra("formula");
        await click("[data-factor-preset=etf]");
        assert.deepEqual(await frames(), etf);
      };
      const continuity = async () => {
        await go("review");
        await key("Tab");
        await focus("[data-action=jumpReview]");
        await key("Enter");
        await focus("#rev-wf");
        await key("ArrowLeft");
        assert.match(await one("#rev-wf").getAttribute("aria-valuetext"), /主动否决.*\+1.12/);
        await has("aside", /主动否决.*\+1.12/s);
        await extra("attribution");
        await key("Tab");
        await focus(".evidence-row");
        await key("Shift+Tab");
        await key("ArrowRight");
        await key("Tab");
        await focus(".trade-link");
        await key("Enter");
        await key("Escape");
        await focus(".trade-link");
        await has("aside", /提前止盈/);
        await go("snapshot");
        await key("ArrowLeft");
        await key("ArrowLeft");
        await has(".nav-reading", /2026-03-02/);
        await has("#ws", /05-06，两版仍重合.*05-20 收盘/s);
        await extra("snapshot");
        await act("historyNote");
        await p.fill("#judgment", "两版仍重合，保留样本边界。");
        await click('[value="record"]');
        await has(".note-excerpt", /2026-03-02.*保留样本边界/s);
        await extra("note");
        await click(".nav-rail [data-nav=markets]");
        await has("#ws", /03-20 至 05-20.*铜金比 0.148/s);
        assert.doesNotMatch(await txt("#ws"), /10-15–11-05/);
        await extra("window");
        await go("backtests");
        await click("[data-bt-tab=cost]");
        await act("saveComparison");
        await has(".evidence-receipt", /已保存 v3.4 · 成本单 · 读数 09-18/);
        await extra("saved");
        await key("ArrowLeft");
        await act("viewComparison");
        await has("dialog", /成本单.*2026-09-18/s);
        await click("dialog [data-index]");
        await has(".nav-reading", /09-18/);
        for (const density of ["compact", "relaxed"]) {
          await go("settings");
          await click("[data-set-density=" + density + "]");
          await has("aside", /缺口 ¥2,310.*停牌/s);
          await extra(density);
          await click(".nav-rail [data-nav=signals]");
          await act("resizeSignal1R");
          await visible(".paired-limits");
          await act("toggleExecutedFact");
          await visible("[data-action=commitSignal]");
        }
      };
      const views = async () => {
        if (!out || width !== 1366) return;
        await p.evaluate(() => localStorage.removeItem("ditto.design.v15.studies"));
        for (const route of [...main, "inversion"]) {
          await go(route);
          await extra("view-" + route);
          if (["inversion", "review", "screener"].includes(route)) {
            await extra("gray-" + route, grey);
            await extra("blind-" + route, hideBrand);
          }
        }
      };
      const readability = async () => {
        const sample = [
          [
            "fixed",
            ".cash-options button small,.cash-options .option-diff,.cash-options button b",
            "[data-compare-order='3']",
          ],
          ["filled", ".registration b,.fill-balance,.registration .field", "[data-action=commitSignal]"],
          ["candidate", ".work-date,.quote-clock", ".work-date"],
          ["failures", ".sample-result b,[data-sample] td,.scope-control b", "[data-sample='14']"],
        ];
        for (const [scene, selector, goal] of sample) {
          await go(scene);
          const count = await p.locator(selector).evaluateAll((els) => {
            const sizes = els.map((el) => parseFloat(getComputedStyle(el).fontSize));
            els.forEach((el, i) => el.style.setProperty("font-size", sizes[i] * 1.2 + "px", "important"));
            return els.length;
          });
          assert(count, scene);
          await settle();
          await visible(goal);
          assert(
            await one(goal).evaluate(
              (el) => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1,
            ),
            scene + " text overflows",
          );
          await extra("larger-" + scene, "html{filter:brightness(.7)}");
        }
      };
      const baseline = async () => {
        if (!out || width !== 1366) return;
        const prev = pathToFileURL(
          path.resolve(import.meta.dirname, "../2026-12-16-ditto-workstation-v14/index.html"),
        ).href;
        const start = async (s) => {
          await p.goto(prev + "?proof=" + ++sceneIndex + "#" + s + "/" + theme);
          await p.waitForSelector("#ws");
          await settle();
        };
        await start("sell");
        await p.selectOption("[data-exit-qty]", "300");
        await extra("v14-A1");
        await act("toggleExecutedFact");
        await p.fill("[data-time]", "10:13:38");
        await key("Tab");
        await has(".fill-balance", /本笔 300 股/);
        await extra("v14-A2");
        await act("openRiskFromSignal");
        await has(".risk-context", /700 股/);
        await extra("v14-A3");
        await key("Escape");
        for (let i = 0; i < 4; i++) await click('[data-batch-idx="' + i + '"]');
        await act("compareCash");
        await has(compare, /已确认.*700 股/s);
        await extra("v14-A4");
        await start("screener");
        await click("[data-scr-tab=new]");
        await click('[data-select-screener="0"]');
        await extra("v14-B1");
        await key("Enter");
        for (let i = 0; i < 3; i++) await key("ArrowLeft");
        await has(".quote-heading", /中芯国际/);
        await extra("v14-B2");
        await start("crash");
        await one("#fac-ic").focus();
        await extra("v14-C1");
        for (let i = 0; i < 6; i++) await key("ArrowRight");
        await has(".observation", /\+0\.10/);
        await extra("v14-C2");
        await act("factorToNewDraft");
        await act("runStudioVerify");
        await extra("v14-C3");
        for (const view of main) {
          await start(view);
          await extra("v14-view-" + view);
        }
      };
      console.log(prefix, "A");
      if (!process.env.DITTO_COMPARE_ONLY) {
        await a();
        await edgeCases();
        console.log(prefix, "B");
        await b();
        console.log(prefix, "C");
        await c();
        console.log(prefix, "interruption & return");
        await continuity();
        await views();
        await readability();
      }
      await baseline();
      assert.deepEqual(errors, []);
      await p.close();
      console.log(prefix, "complete");
    }
} finally {
  await browser.close();
}
