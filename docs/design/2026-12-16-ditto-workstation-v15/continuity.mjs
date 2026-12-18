// Replay the same gestures against the two offline design candidates.
// Set DITTO_BASELINE=1 to require the V11 failure, or DITTO_FRAMES to retain screenshots.
import { createRequire } from "node:module";
import assert from "node:assert/strict";
import path from "node:path";
import { mkdir } from "node:fs/promises";
import { pathToFileURL } from "node:url";
const { chromium } = createRequire(import.meta.url)(
  path.resolve(import.meta.dirname, "../../../apps/web/node_modules/playwright"),
);
const old = process.env.DITTO_BASELINE === "1";
const output = process.env.DITTO_FRAMES;
if (output) await mkdir(output, { recursive: true });
const version = old ? "v11" : "v15";
const target =
  process.env.DITTO_MOCKUP ||
  path.join(import.meta.dirname, old ? "../2026-12-16-ditto-workstation-v11/index.html" : "index.html");
const url = pathToFileURL(target).href;
const errors = [];
const browser = await chromium.launch();
try {
  for (const [width, height] of [
    [1366, 768],
    [1536, 920],
  ]) {
    for (const theme of ["mist", "carbon"]) {
      const p = await browser.newPage({ viewport: { width, height } });
      p.setDefaultTimeout(3000);
      p.on("pageerror", (e) => errors.push(e.message));
      p.on("request", (r) => {
        if (/^https?:/.test(r.url())) errors.push(r.url());
      });
      const one = (q) => p.locator(q).first();
      const content = (q = "#ws") => one(q).innerText();
      const box = (q) => one(q).boundingBox();
      const settle = () =>
        p.evaluate(
          () =>
            new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true)))),
        );
      let n = 0;
      const go = async (key) => {
        await p.goto(url + "?review" + ++n + "#" + key + "/" + theme);
        await p.waitForSelector("#ws");
        await settle();
      };
      const click = async (q) => {
        await one(q).click();
        await settle();
      };
      const act = (name) => click("[data-action=" + name + "]");
      const key = async (k, n = 1) => {
        for (let i = 0; i < n; i++) await p.keyboard.press(k);
        await settle();
      };
      const capture = async (id) => {
        if (!old) {
          const clipped = await p.evaluate(() =>
            Array.from(document.querySelectorAll("#ws *"))
              .filter(
                (e) =>
                  e.clientWidth &&
                  !e.matches("canvas,.rule-axis") &&
                  (e.scrollWidth > e.clientWidth + 4 ||
                    (["hidden", "clip"].includes(getComputedStyle(e).overflowY) &&
                      e.scrollHeight > e.clientHeight + 4)),
              )
              .map((e) => [e.className, e.innerText?.slice(0, 24)]),
          );
          assert.deepEqual(clipped, [], id);
          assert.doesNotMatch(await content(), /undefined|¥-|NaN/);
        }
        if (output && width === 1366) {
          await p.mouse.move(16, 70);
          await p.waitForTimeout(200);
          await p.screenshot({ path: path.join(output, [version, theme, id].join("-") + ".png") });
        }
      };
      const checked = async (ids) =>
        assert.deepEqual(
          await p.locator("[data-batch-idx]:checked").evaluateAll((xs) => xs.map((x) => +x.dataset.batchIdx)),
          ids,
        );
      const hit = async (q) =>
        assert(
          await one(q).evaluate((b) => {
            const r = b.getBoundingClientRect();
            return [r.top + 2, r.bottom - 2].every((y) =>
              b.contains(document.elementFromPoint(r.left + r.width / 2, y)),
            );
          }),
          "not entirely clickable " + q,
        );
      const veto = async (reduced) => {
        await go("four");
        if (reduced) {
          await click(".check-link");
          await act("resizeSignal1R");
          await click(".return-quantity");
        }
        await key("j", 3);
        await key("Enter");
        await key("v");
        if (!old) {
          assert.equal(await content("[data-reason]"), "流动性偏紧");
          assert(await one("[data-confirm-veto]").isDisabled());
          const first = await box("[data-confirm-veto]");
          await act("moreReasons");
          await hit("[data-confirm-veto]");
          assert.deepEqual(await box("[data-confirm-veto]"), first);
          await act("moreReasons");
        }
        await click("[data-reason=流动性偏紧]");
        await hit("[data-confirm-veto]");
      };
      for (const reduced of [false, true]) {
        const tag = reduced ? "cut" : "keep";
        await veto(reduced);
        const text = await content(".sig-panel");
        if (old) assert.doesNotMatch(text, /否决后 3 笔/);
        else {
          assert.match(text, /保留韦尔股份 700 股/);
          assert.match(text, /否决后 3 笔/);
          assert.match(text, /74,830/);
          assert.match(text, reduced ? /16,980/ : /新增现金缺口/);
          assert.match(text, reduced ? /42.6%/ : /44.0%/);
          assert.match(text, reduced ? /91,810/ : /−¥2,310/);
          assert.match(await content("[data-confirm-veto]"), /返回 3 笔核对/);
        }
        await capture(tag);
        await click("[data-confirm-veto]");
        await checked([0, 1, 2]);
        if (!old) {
          assert.match(await content(".batch-head"), reduced ? /1 项超限/ : /3 项超限/);
          assert.match(await content(".batch-body"), reduced ? /16,980/ : /现金缺口 ¥2,310/);
          assert.match(await content(".undo-veto"), /恢复原 4 笔/);
          await hit("[data-action=undoVetoSignal]");
        }
        await capture(tag + "-done");
        await act("undoVetoSignal");
        if (old) await key("Escape");
        await checked(old ? [0, 1, 2] : [0, 1, 2, 3]);
        if (!old) assert.match(await content(".batch-body"), reduced ? /91,810/ : /72,520/);
        await capture(tag + "-undo");
      }
      await veto(false);
      await click("[data-confirm-veto]");
      if (old) await key("Escape");
      await act("openRiskFromBatch");
      if (!old) {
        assert.match(await content(".risk-cash"), /−¥2,310/);
        assert.match(await content(".risk-cash"), /现金缺口 ¥2,310\s+净变化 −¥255,348/);
        assert.match(await content(".risk-context"), /本次核对/);
        assert.match(await content(".risk-budget"), /超出 ¥1,312/);
      }
      await capture("gap");
      if (!old) {
        await key("Escape");
        await click(".check-link");
        await act("resizeSignal1R");
        await click(".return-quantity");
        assert.match(await content(".undo-veto"), /不勾选/);
        await capture("changed");
        await act("undoVetoSignal");
        await checked([0, 1, 2]);
        assert.match(await content(".batch-body"), /16,980/);
        await veto(false);
        await click("[data-confirm-veto]");
        await click('[data-batch-idx="1"]');
        await act("undoVetoSignal");
        await checked([0, 2]);
        await go("batch");
        await key("j");
        await key("Enter");
        await key("v");
        assert.match(await content(".veto-context"), /本笔未勾选/);
        await click("[data-reason]");
        await click("[data-confirm-veto]");
        await act("undoVetoSignal");
        await checked([0, 3]);
        await go("batch");
        await click('[data-batch-idx="0"]');
        await click('[data-select-signal="3"] td:nth-child(2)');
        await key("v");
        await click("[data-reason]");
        await click("[data-confirm-veto]");
        await checked([]);
        await act("undoVetoSignal");
        await checked([3]);
      }
      if (!old) {
        await go("keep");
        await click(".sig-panel [data-open-inst]");
        await key("Escape");
        assert.equal(await one("[data-confirm-veto]").getAttribute("data-confirm-veto"), "流动性偏紧");
        await one("[data-confirm-veto]").dblclick();
        await settle();
        await checked([0, 1, 2]);
        assert.equal(await p.locator(".receipt").count(), 0);
        await go("choice");
        await one("[data-action=revealBlind]").dblclick();
        await settle();
        assert.equal(await p.locator(".locked-choice").count(), 1);
      }
      await go("both");
      await act("openRiskFromSignal");
      if (!old) {
        const q = "[data-risk-scen=selected]";
        assert.equal(await p.locator("[data-risk-scen].active").count(), 1);
        assert.equal(await one(q).getAttribute("aria-pressed"), "true");
        const unchanged = await content();
        await click(q);
        assert.equal(await content(), unchanged);
        assert.match(unchanged, /未重算/);
      }
      await capture("single");
      await click("[data-risk-scen=smic_only]");
      if (!old) {
        assert.match(await content(".risk-context"), /预设情景/);
        assert.match(await content(), /−2.54%/);
        assert.match(await content(), /118,008/);
      }
      await capture("preset");
      await go("gold");
      if (!old) assert.match(await content(".scopes"), /商品黄金在限额内\s*另有电子超限/);
      await capture("gold");
      const positions = () =>
        p.locator("[data-blind-choice],[data-action=revealBlind]").evaluateAll((xs) =>
          xs.map((x) => {
            const { x: left, y, width, height } = x.getBoundingClientRect();
            return [left + width / 2, y + height / 2];
          }),
        );
      const actions = ["按计划继续持有", "减仓一半", "全部退出"];
      for (const index of [1, 0, 2]) {
        if (old && index !== 1) continue;
        await go("blind");
        await key("]", 5);
        const start = await positions();
        if (index === 1) await capture("forward");
        const [x, y] = start[index];
        await p.mouse.move(x, y);
        await key("[");
        const after = await positions();
        if (!old) assert.deepEqual(after, start);
        else assert.ok(after[1][1] - start[1][1] > 31);
        if (index === 1)
          console.log(version, width, theme, "centers", start, "drift", after[1][1] - start[1][1]);
        // Neither capture nor a locator action may move the mouse before the fixed-position click.
        if (index === 1 && output && width === 1366)
          await p.screenshot({ path: path.join(output, version + "-" + theme + "-back.png") });
        await p.mouse.click(x, y);
        await settle();
        assert.equal(await content("[data-blind-choice][aria-pressed=true]"), actions[old ? 0 : index]);
        if (index === 1) await capture("click");
        if (!old) {
          await key("]");
          assert.deepEqual(await positions(), start);
          assert(await one("[data-action=revealBlind]").isDisabled());
          await key("[");
          assert.deepEqual(await positions(), start);
          assert.equal(await content("[data-blind-choice][aria-pressed=true]"), actions[index]);
          await hit("[data-action=revealBlind]");
        }
      }
      await go("blind");
      await key("]", 10);
      await key("[", 8);
      assert.match(await content(".seen-line,.replay-judgment p"), /11:30/);
      await click('[data-blind-choice="减仓一半"]');
      await p.fill("[data-blind-note]", "量能回落，先核对原来的风险预算。");
      await capture("rewind");
      await act("revealBlind");
      if (!old) {
        assert.match(
          await one("#rev-replay").getAttribute("aria-label"),
          /10:50.*11:30.*已看 8 根.*首次揭示 4 根/,
        );
        assert.match(await content(".seen-line"), /8 根已看.*4 根首次揭示/);
      }
      await capture("seen");
      await act("resetBlind");
      if (!old) assert.match(await content(".seen-line"), /再次练习 · 已看至 13:20/);
      await capture("retry");
      if (!old) {
        await click("[data-blind-choice]");
        await act("revealBlind");
        assert.match(await content(".seen-line"), /均已看过/);
        // A 10:55 sentinel must not affect the 10:50 readout, autoscale, pixels or alt text.
        await go("blind");
        await key("]", 2);
        const visible = async () =>
          p.evaluate(() => {
            const el = document.querySelector("#rev-replay");
            return [
              el.toDataURL(),
              el.getAttribute("aria-label"),
              document.querySelector(".observe-close").innerText,
            ];
          });
        const original = await visible();
        await p.evaluate(() => {
          const bars = DITTO_CHARTS.replayBars();
          bars[16] = { ...bars[16], h: 199.99, c: 199.99 };
          DITTO_CHARTS.replayBars = () => bars;
          dispatchEvent(new Event("resize"));
        });
        await settle();
        assert.ok(
          JSON.stringify(await visible()) === JSON.stringify(original),
          "future candle leaked into chart",
        );
        await key("]");
        assert.match(await content(".observe-close"), /199.99/);
        assert.match((await visible())[1], /10:55.*199.99/);
        await key("[");
        assert.equal((await visible())[2], original[2]);
        assert.doesNotMatch((await visible())[1], /199.99/);
      }
      await go("inversion");
      await capture("ic");
      await act("toggleFacDrop2");
      await act("factorToNewDraft");
      await key("Escape");
      await act("toggleFacDrop2");
      await act("factorToNewDraft");
      await p.reload();
      await settle();
      await click(".subtabs [data-nav=strategies]");
      assert.equal(await p.locator(".study-group tbody tr").count(), 2);
      await capture("twins");
      await key("Meta+k");
      await p.fill(".modal-card input", "延长持有期");
      await capture("find");
      await key("Escape");
      const homes = [];
      for (const [i, name] of [
        [0, "full"],
        [1, "excluded"],
      ]) {
        await p.locator(".study-group tbody button").nth(i).click();
        await settle();
        await click(".nav-rail [data-nav=today]");
        homes.push(await content("aside"));
        await capture(name);
        await click("aside [data-open-studio]");
        await act("runStudioVerify");
        if (!old) {
          assert.match(await content(".sample-result b"), /尚不能判断延长持有期/);
          assert.equal(await p.locator(".evidence-grid tbody td:last-child").count(), 2);
          assert.match(await content(".study-context"), i ? /剔除 4、7 月/ : /全样本 · 未做剔除/);
        }
        if (i) await capture("answer");
        await click(".subtabs [data-nav=strategies]");
      }
      if (old) assert.equal(...homes);
      else {
        assert.match(homes[0], /未做剔除/);
        assert.match(homes[1], /剔除 4、7 月/);
        await key("Meta+k");
        const results = p.locator(".study-hit:visible");
        assert.equal(await results.count(), 0);
        await p.fill(".modal-card input", "延长持有期");
        assert.equal(await results.count(), 2);
        assert.match(await results.nth(0).innerText(), /未做剔除/);
        assert.match(await results.nth(1).innerText(), /剔除 4、7 月/);
        await key("ArrowDown");
        assert.match(await content(".study-hit.default-result"), /未做剔除/);
        assert.equal(await p.locator(".modal-card input:focus").count(), 1);
        await key("ArrowDown");
        assert.match(await content(".study-hit.default-result"), /剔除 4、7 月/);
        assert(await results.evaluateAll((rows) => rows.every((el) => el.scrollWidth <= el.clientWidth)));
        await key("Enter");
        assert.match(await content(".study-context"), /剔除 4、7 月/);
        await key("Escape");
        await key("Meta+k");
        await p.fill(".modal-card input", "未做剔除");
        assert.equal(await results.count(), 1);
        await key("Enter");
        assert.match(await content(".study-context"), /未做剔除/);
      }
      await go("factors");
      await click("[data-fac-regime=crash]");
      await click('[data-fac-month="6"]');
      const ic = await box("#fac-ic");
      await p.mouse.click(ic.x + 38 + ((ic.width - 56) * 9.5) / 18, ic.y + ic.height / 2);
      await settle();
      await capture("observe");
      await act("factorToNewDraft");
      if (!old) {
        assert.match(await content(".study-context"), /研究环境\s+急跌\s+观察月 2026-04 · 扩张/);
        assert.match(await content(".study-rule"), /持有 10 至 15 日/);
        await act("studySource");
        assert.match(await content(".fac-scope"), /急跌.*2026-04/s);
        await click('[data-fac-month="8"]');
        await act("factorToNewDraft");
        await act("runStudioVerify");
        assert.match(await content(".sample-result b"), /尚不能判断宽度过滤/);
        assert.match(await content(".evidence-grid"), /−0.03/);
      }
      for (const [route, source] of [
        ["today", "持仓计划 112.00"],
        ["watchlist", "自选入场 112.00"],
        ["sell", "信号退出 107.40"],
      ]) {
        await go(route);
        if (route === "today") {
          await key("Space");
          await key("Enter");
        } else if (route === "watchlist") {
          await click('[data-watch-common="1"]');
          await click('[data-select-watch="5"]');
          await click('[data-open-tf="5m"]');
          await click('[data-chart-tf="15m"]');
        } else await click(".sig-panel [data-open-inst]");
        if (!old) assert.equal(await content("[data-chart-layer=decision]"), source);
        await key("f");
        if (!old) assert.equal(await content("[data-chart-layer=decision]"), source);
        await capture("chart-" + route);
      }
      await go("accounts");
      await click("[data-draft-side=cash]");
      if (!old) await click("[data-direction=out]");
      const amount = "[data-draft-field=amount]";
      await p.fill(amount, old ? "-20000" : "20000");
      assert.match(await content("#cash-sum"), /233,038/);
      await capture("transfer");
      if (!old) {
        await p.fill("[data-draft-field=note]", "资金转出");
        await click("[data-direction=in]");
        assert.equal(await p.inputValue(amount), "");
        assert.equal(await p.inputValue("[data-draft-field=note]"), "");
        assert(await one("[data-action=commitManualLedger]").isDisabled());
        await act("carryAmount");
        assert.match(await content("#cash-sum"), /273,038/);
        await p.fill(amount, "10000");
        await p.fill("[data-draft-field=note]", "转入一万");
        assert.match(await content("[data-action=commitManualLedger]"), /转入 ¥10,000/);
        await click("[data-direction=out]");
        assert.match(await content("#cash-sum"), /233,038/);
        assert.match(await content("[data-action=commitManualLedger]"), /转出 ¥20,000/);
        await click("[data-direction=in]");
        assert.equal(await p.inputValue(amount), "10000");
        assert.equal(await p.inputValue("[data-draft-field=note]"), "转入一万");
        await click("[data-direction=out]");
        assert.equal(await p.inputValue("[data-draft-field=note]"), "资金转出");
        await p.fill(amount, "20000.15");
        assert.match(await content("#cash-sum"), /233,037.85/);
        for (const invalid of ["0", "-3", "300000", "2.123"]) {
          await p.fill(amount, invalid);
          assert(await one("[data-action=commitManualLedger]").isDisabled());
        }
      }
      await go("system");
      await capture("system");
      if (!old) {
        await click('.wave-clock [data-wave="2"]');
        assert.match(await content(".wave-reading"), /复查因子/);
        await go("outage");
        assert.match(await content(".system-review h1"), /暂停/);
      }
      for (const name of ["markets", "screener", "calendar", "backtests", "settings"]) {
        await go(name);
        await capture(name);
      }
      await go(old ? "edges" : "frames");
      await act("gray");
      await capture("frames");
      if (!old) {
        const centers = await p
          .locator(".spec-step .target i")
          .evaluateAll((xs) => xs.map((x) => x.getBoundingClientRect().y));
        assert.equal(centers.length, 2);
        assert.equal(centers[0], centers[1]);
      }
      console.log(version, width, theme, "review gestures passed");
      await p.close();
    }
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
