// Compare the actual painted geometry and the results of the same user gestures.
import { createRequire } from "node:module";
import assert from "node:assert/strict";
import path from "node:path";
import { mkdir } from "node:fs/promises";
import { pathToFileURL } from "node:url";
const { chromium } = createRequire(import.meta.url)(
  path.resolve(import.meta.dirname, "../../../apps/web/node_modules/playwright"),
);
const baseline = process.env.DITTO_BASELINE === "1";
const output = process.env.DITTO_PROOFS;
const target =
  process.env.DITTO_MOCKUP ||
  path.resolve(
    import.meta.dirname,
    baseline ? "../2026-12-16-ditto-workstation-v12/index.html" : "index.html",
  );
if (output) await mkdir(output, { recursive: true });
const b = await chromium.launch();
const errors = [];
try {
  for (const [width, height] of [
    [1366, 768],
    [1536, 920],
  ])
    for (const theme of ["mist", "carbon"]) {
      const p = await b.newPage({ viewport: { width, height } });
      p.setDefaultTimeout(3100);
      p.on("pageerror", (e) => errors.push(e.message));
      p.on("request", (req) => {
        if (/^https?:/.test(req.url())) errors.push(req.url());
      });
      await p.addInitScript(() => {
        const c = CanvasRenderingContext2D.prototype;
        const rect = c.fillRect,
          text = c.fillText;
        c.fillRect = function (x, y, w, h) {
          if (x === 0 && y === 0 && h >= this.canvas.clientHeight - 1) this.canvas.paint = [];
          return rect.apply(this, arguments);
        };
        c.fillText = function (label, x, y) {
          const m = this.measureText(label);
          this.canvas.paint?.push({
            label,
            x,
            y,
            left: x - m.actualBoundingBoxLeft,
            right: x + m.actualBoundingBoxRight,
            color: this.fillStyle,
          });
          return text.apply(this, arguments);
        };
      });
      const one = (s) => p.locator(s).first();
      const txt = (s) => one(s).innerText();
      const settle = () =>
        p.evaluate(
          () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))),
        );
      let seq = 0;
      const go = async (scene) => {
        await p.goto(pathToFileURL(target).href + "?qa=" + ++seq + "#" + scene + "/" + theme);
        await p.waitForSelector("#ws");
        await settle();
      };
      const click = async (s) => {
        await one(s).click();
        await settle();
      };
      const key = async (k, n = 1) => {
        for (let i = 0; i < n; i++) await p.keyboard.press(k);
        await settle();
      };
      const act = (name) => click("[data-action=" + name + "]");
      // Use path geometry. Playwright's SVG hit box includes stroke padding.
      const box = (s) => one(s).evaluate((el) => el.getBoundingClientRect().toJSON());
      const assertInView = async (s) =>
        assert(
          await one(s).evaluate((el) => {
            const r = el.getBoundingClientRect();
            return [r.top + 1, r.bottom - 1].every((y) =>
              el.contains(document.elementFromPoint(r.left + r.width / 2, y)),
            );
          }),
          s + " not visible",
        );
      const paint = async (s) => one(s).evaluate((el) => el.paint);
      const capture = async (name, gray = false) => {
        if (!output || width !== 1366 || baseline) return;
        if (gray) await p.evaluate(() => (document.documentElement.style.filter = "grayscale(1)"));
        await p.screenshot({ path: path.join(output, theme + "-" + name + ".png") });
        if (gray) await p.evaluate(() => (document.documentElement.style.filter = ""));
      };
      const results = { version: baseline ? "V12" : "V14", width, theme };
      // R1–3. Return twice and change only the object, keeping all four selected.
      const changes = [154320, 45120, 55908, -74830];
      const amounts = ["¥226,840", "¥117,640", "¥128,428", "¥2,310"];
      const geometry = [];
      await go("four");
      for (let i = 0; i < 4; i++) {
        if (i) await key("j");
        await key("Enter");
        await key("v");
        assert.equal(await txt(".veto-result strong"), amounts[i]);
        const bar = await box(".cash-delta rect");
        const diff = await box(".cash-delta path:last-of-type");
        const zero = await box(".cash-delta path:first-of-type");
        geometry.push([zero.x, bar.x, bar.width, diff.width]);
        if (!baseline) {
          const limits = await txt(".veto-limits");
          assert.match(
            limits,
            [
              /原 2 项均解除/,
              /2 项超限\s+电子超 4.9 个百分点.*中芯国际超 ¥1,312/,
              /2 项超限\s+电子超 8.3 个百分点.*中芯国际超 ¥1,312/,
              /3 项超限\s+电子超 14.0.*中芯国际超 ¥1,312.*现金不足/,
            ][i],
          );
          await assertInView(".veto-limits");
          await assertInView("[data-confirm-veto]");
          assert(Math.abs((bar.width * Math.abs(changes[i])) / 72520 - diff.width) < 0.01);
          if (i === 2) await capture("gold");
          if (i === 3) await capture("keep");
        }
        await key("Escape", 2);
      }
      results.current = geometry.map((r) => +r[2].toFixed(2));
      results.changes = geometry.map((r) => +r[3].toFixed(2));
      if (baseline) assert(geometry[0][3] < geometry[3][3]);
      else for (const r of geometry) assert.deepEqual(r.slice(0, 3), geometry[0].slice(0, 3));
      await key("Space");
      await key("Enter");
      await key("v");
      assert.match(await txt(".group-status"), /−¥2,310/);
      results.outside = await txt(".veto-result strong");
      assert.equal(results.outside, baseline ? "¥253,038" : "¥2,310");
      if (!baseline) {
        assert.match(await txt(".veto-result"), /所选 3 笔.*缺口不变[\s\S]*仍有 3 项超限/);
        assert.match(await txt(".solo"), /¥253,038/);
        await click("[data-reason]");
        await capture("outside");
        await click("[data-confirm-veto]");
        assert.match(await txt(".batch-body"), /现金缺口 ¥2,310/);
        await act("undoVetoSignal");
        assert.equal(await p.locator("[data-batch-idx]:checked").count(), 3);
        await go("four");
        await act("compareCash");
        await capture("compare");
        await capture("compare-gray", true);
        let pixelsPerYuan;
        for (let i = 0; i < 4; i++) {
          const row = `[data-compare-order="${i}"]`;
          const line = await box(row + " .difference");
          pixelsPerYuan ??= line.width / changes[0];
          assert(Math.abs(line.width - pixelsPerYuan * Math.abs(changes[i])) < 0.01);
          const tick = await box(row + " .balance-axis .end-tick");
          const zeroLine = await box(row + " .origin");
          assert(tick.width <= 2 && tick.height >= 12);
          assert(Math.abs(tick.x + tick.width / 2 - zeroLine.x) > tick.width / 2 + zeroLine.width / 2);
          assert(
            Math.abs(tick.x + tick.width / 2 - zeroLine.x - pixelsPerYuan * (72520 + changes[i])) < 0.04,
          );
          await assertInView(row);
          assert((await txt(row)).includes(amounts[i]));
          await click(row);
          assert.equal(await txt(".veto-result strong"), amounts[i]);
          await act("cancelVeto");
        }
        await act("compareCash");
        await click(".check-link");
        await act("resizeSignal1R");
        await click(".return-quantity");
        await act("compareCash");
        assert.match(await txt(".cash-options"), /91,810/);
        assert.match(await txt('[data-compare-order="3"]'), /16,980/);
        await capture("compare-cut");
        await go("sell");
        await key("v");
        assert.match(await txt(".veto-context"), /仅对照单笔/);
        assert.equal(await txt(".veto-result strong"), "¥253,038");
      }
      // R4. Pixels from the actual canvas paint calls, independent of the app's date helper.
      await go("backtests");
      const ticks = await paint("#strat-cmp");
      const axis = [
        "24-01",
        "24-10",
        baseline ? "26-08" : "08月",
        baseline ? "26-10" : "10月",
        baseline ? "26-12" : "12月",
      ].map((t) => ticks.find((d) => d.label === t));
      const spans = axis.slice(1).map((d, i) => d.x - axis[i].x);
      results.time = spans.map((x) => +x.toFixed(2));
      if (baseline) assert(Math.abs(spans[2] - spans[1]) < 0.1);
      else {
        const days = [274, 669, 61, 61];
        for (const [i, d] of days.entries()) assert(Math.abs(spans[i] / d - spans[0] / days[0]) < 0.00001);
        const labels = ticks.filter((d) => d.y === axis[0].y);
        for (let i = 1; i < labels.length; i++)
          assert(labels[i].left > labels[i - 1].right + 2, JSON.stringify(labels));
        const checkDate = async (date) => {
          for (const id of ["#strat-cmp", "#strat-window"])
            assert.equal(await one(id).getAttribute("data-date"), date);
          assert((await txt(".nav-reading")).includes(date));
        };
        await checkDate("2026-09-18");
        await capture("backtests");
        await key("ArrowLeft");
        await checkDate("2026-09-17");
        await key("ArrowRight");
        await checkDate("2026-09-18");
        const local = await box("#strat-window");
        await p.mouse.click(local.x + 44, local.y + 38);
        await settle();
        await checkDate("2026-08-03");
        const chart = await box("#strat-cmp");
        await p.mouse.click(chart.x + axis[0].x + (spans[0] * 427) / 274, chart.y + 48);
        await settle();
        await checkDate("2025-03-03");
        assert.match(await txt(".nav-reading"), /基准\s*缺数/);
        await capture("missing");
        await act("divergence");
        await checkDate("2026-09-18");
      }
      // R5. Switch from sell to halted in focus, then restore after a round trip to the original plan.
      for (const cm of baseline ? ["cn"] : ["cn", "intl"]) {
        await go("settings");
        await click("[data-set-cm=" + cm + "]");
        await click(".nav-rail [data-nav=signals]");
        await click('[data-select-signal="3"] td:nth-child(2)');
        await click(".sig-panel [data-open-inst]");
        await key("f");
        await key("j");
        const title = await txt(".quote-heading");
        if (baseline) {
          assert.match(title, /\+0.00%/);
          continue;
        }
        assert.match(title, /海光信息[\s\S]*停牌 · 无报价[\s\S]*昨收\s*132.40/);
        assert.doesNotMatch(await txt(".quote-tools"), /0.00%|核对 1R|信号买入/);
        assert.match(await txt(".quote-tools"), /原计划 132.40/);
        assert.equal(await one("#inst-main-chart").getAttribute("data-last"), "12-14 15:00");
        assert.equal(await one(".quote-heading .c-up,.quote-heading .c-down").count(), 0);
        if (cm === "cn") await capture("halt");
        await click(".quote-controls [data-open-signal]");
        assert.match(await txt(".blocked-plan"), /原买入计划[\s\S]*可执行 0 股/);
        await key("Escape");
        await key("f");
        assert.match(await txt(".quote-heading"), /停牌/);
        await key("k");
        assert.equal(await txt("[data-chart-layer=decision]"), "信号退出 107.40");
        assert.doesNotMatch(await txt(".quote-heading"), /停牌/);
      }
      console.log(JSON.stringify(results));
      if (baseline) {
        await p.close();
        continue;
      }
      // R6–9. One question, four intentional saves, and an actual sample change.
      await go("factors");
      const series = async () =>
        (await paint("#fac-q5"))
          .filter((item) => /^Q[45]/.test(item.label))
          .map((item) => [item.label.slice(0, 2), item.color])
          .sort();
      const full = await series();
      assert.equal(full.length, 2);
      await capture("quintiles");
      await capture("full-gray", true);
      await click('[data-fac-month="6"]');
      assert.deepEqual(await series(), full);
      await capture("inversion");
      await capture("inversion-gray", true);
      await act("toggleFacDrop2");
      for (const i of [6, 7, 9, 12, 6]) {
        const ic = await box("#fac-ic");
        if (
          await one(".observation b")
            .innerText()
            .then((s) => !s.includes("26-" + String(i - 5).padStart(2, "0")))
        ) {
          await p.mouse.click(ic.x + 38 + ((ic.width - 56) * (i + 0.5)) / 18, ic.y + ic.height * 0.5);
          await settle();
        }
        if ([7, 9, 12].includes(i)) assert.match(await txt("[data-action=factorToNewDraft]"), /添加观察月/);
        await act("factorToNewDraft");
        await key("Escape");
      }
      await p.reload();
      await settle();
      await click(".subtabs [data-nav=strategies]");
      assert.equal(await p.locator(".study-group tbody tr").count(), 1);
      assert.deepEqual(
        await p
          .locator(".month-links button")
          .allTextContents()
          .then((a) => a.map((x) => x.trim())),
        ["26-01", "26-02", "26-04", "26-07"],
      );
      await capture("months");
      await key("Meta+k");
      await p.fill(".modal-card input", "延长持有期");
      assert.equal(await p.locator(".study-hit:visible").count(), 1);
      await key("Escape");
      for (const [idx, month] of [
        [6, "01"],
        [7, "02"],
        [12, "07"],
        [9, "04"],
      ]) {
        await click(`[data-bookmark="${idx}"]`);
        assert((await txt(".study-context")).includes("2026-" + month));
      }
      assert.match(await txt(".study-context"), /扩张 · 本次已剔除/);
      await click('[data-studio-maxw="5"]');
      await act("runStudioVerify");
      assert.match(await txt(".trial-weight"), /仅本次试算，重开恢复 15%/);
      await capture("trial");
      await click(".nav-rail [data-nav=today]");
      await p.reload();
      await settle();
      await click(".nav-rail [data-nav=today]");
      await click("aside [data-open-studio]");
      assert.match(await txt(".study-context"), /2026-04/);
      assert.equal(await txt(".trial-weight .active"), "15%");
      await act("studySource");
      await act("toggleFacDrop2");
      await act("factorToNewDraft");
      await click(".subtabs [data-nav=strategies]");
      assert.equal(await p.locator(".study-group tbody tr").count(), 2);
      await capture("samples");
      await go("observe");
      await act("toggleFacDrop2");
      await act("factorToNewDraft");
      assert.match(await txt(".study-context"), /研究环境\s+急跌\s+观察月 2026-04 · 扩张 · 本次已剔除/);
      await act("runStudioVerify");
      await capture("context");
      // R10–12. Cash, memo, and amount are restored as a unit. Check every drill-down.
      await go("legs");
      for (const dir of ["in", "out", "in", "out"]) {
        await click("[data-direction=" + dir + "]");
        const title = dir === "out" ? "转出" : "转入",
          amt = dir === "out" ? "20,000" : "10,000";
        assert.equal(await p.inputValue("[data-draft-field=note]"), title + " " + amt + " 元");
        assert((await txt("[data-action=commitManualLedger]")).includes(title + " ¥" + amt));
        assert((await txt("#cash-sum")).includes(dir === "out" ? "233,038" : "263,038"));
      }
      await capture("legs");
      await p.fill("[data-draft-field=amount]", "253038.01");
      assert.match(await txt("#cash-sum"), /还差 ¥0.01/);
      assert(await one("[data-action=commitManualLedger]").isDisabled());
      await go("exit");
      await capture("exit");
      assert.match(await txt("aside .btn-primary"), /核对韦尔股份退出计划/);
      await click("aside .btn-primary");
      assert.match(await txt(".sig-panel h2"), /韦尔股份/);
      await key("v");
      await click("[data-reason]");
      await click("[data-confirm-veto]");
      await key("Escape");
      assert.equal(await txt("aside .btn-primary"), "保存观察计划");
      await go("tca");
      await capture("tca");
      for (const [idx, n] of [3, 5, 4, 3, 3].entries()) {
        await click(`button[data-review-slot="${idx}"]`);
        assert.equal(await p.locator(".review-list button").count(), n);
        for (let i = 0; i < n; i++) {
          const row = p.locator(".review-list button").nth(i);
          const stamp = await row.locator("span").innerText();
          await row.click();
          await settle();
          assert((await txt(".review-detail")).split(stamp).length === 3);
          const vals = (await p.locator(".fill-cost b").allTextContents()).map((v) =>
            parseFloat(v.replace("−", "-")),
          );
          assert(Math.abs(vals[0] + vals[1] - vals[2]) < 0.001);
        }
      }
      await click("[data-rev-tab=tags]");
      await capture("tags");
      for (const [idx, n] of [9, 3, 5, 2].entries()) {
        await click(`button[data-review-tag="${idx}"]`);
        assert.equal(await p.locator(".tag-list > *").count(), n + 1);
      }
      await click(".tag-list button");
      assert.match(await txt(".review-detail"), /中际旭创/);
      await click(".review-detail [data-review-tag]");
      assert.match(await txt(".review-detail h2"), /未达目标/);
      await click("aside [data-rev-tab=alpha]");
      assert(await one("#rev-wf").isVisible());
      await go("precision");
      await capture("precision");
      await p.close();
      console.log(width, theme, "R1-R12 passed");
    }
  assert.deepEqual(errors, []);
} finally {
  await b.close();
}
