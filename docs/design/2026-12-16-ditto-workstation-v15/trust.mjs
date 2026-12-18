// Reproduce the review through the public interactions, including the actual painted geometry.
import { createRequire } from "node:module";
import assert from "node:assert/strict";
import path from "node:path";
import { mkdir } from "node:fs/promises";
import { pathToFileURL } from "node:url";
const { chromium } = createRequire(import.meta.url)(
  path.resolve(import.meta.dirname, "../../../apps/web/node_modules/playwright"),
);
const old = process.env.DITTO_BASELINE === "1";
const output = process.env.DITTO_PROOFS;
const file =
  process.env.DITTO_MOCKUP ||
  path.resolve(import.meta.dirname, old ? "../2026-12-16-ditto-workstation-v13/index.html" : "index.html");
if (output) await mkdir(output, { recursive: true });
const browser = await chromium.launch();
const errors = [];
try {
  for (const [width, height] of [
    [1366, 768],
    [1536, 920],
  ])
    for (const theme of ["mist", "carbon"]) {
      const p = await browser.newPage({ viewport: { width, height } });
      p.setDefaultTimeout(3500);
      p.on("pageerror", (e) => errors.push(e.message));
      p.on("request", (r) => {
        if (/^https?:/.test(r.url())) errors.push(r.url());
      });
      await p.addInitScript(() => {
        const proto = CanvasRenderingContext2D.prototype;
        const paint = proto.fillRect;
        proto.fillRect = function (x, y, w, h) {
          if (["fac-ic", "rev-wf"].includes(this.canvas.id)) {
            if (x === 0 && y === 0) this.canvas.bars = [];
            else this.canvas.bars.push({ x, y, w, h });
          }
          return paint.apply(this, arguments);
        };
      });
      const checkBars = async (selector, values) => {
        const rects = await one(selector).evaluate((el) => el.bars);
        assert.equal(rects.length, values.length);
        const unit = rects[0].h / values[0];
        for (const [i, v] of values.entries()) {
          assert(Math.abs(rects[i].h - Math.abs(v) * unit) < 0.001);
          if (selector === "#fac-ic")
            assert(Math.abs(rects[i].y + (v > 0 ? rects[i].h : 0) - rects[0].y - rects[0].h) < 0.001);
        }
      };
      const settle = () =>
        p.evaluate(
          () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
        );
      const go = async (scene) => {
        await p.goto("about:blank");
        await p.goto(pathToFileURL(file).href + "#" + scene + "/" + theme);
        await settle();
      };
      const one = (s) => p.locator(s).first();
      const click = async (s) => {
        await one(s).click();
        await settle();
      };
      const act = (a) => click("[data-action=" + a + "]");
      const key = async (k) => {
        await p.keyboard.press(k);
        await settle();
      };
      const txt = (s) => one(s).innerText();
      const count = (s) => p.locator(s).count();
      const focused = (s) => p.evaluate((sel) => document.activeElement.matches(sel), s);
      const box = (s) => one(s).boundingBox();
      const visible = async (s) => {
        const b = await box(s);
        assert(
          b && b.y >= 0 && b.y + b.height <= height - 27 && b.x >= 0 && b.x + b.width <= width,
          s + " " + JSON.stringify(b),
        );
      };
      const shot = async (name, gray = false) => {
        if (!output || width !== 1366) return;
        const st = gray ? await p.addStyleTag({ content: "html{filter:grayscale(1)}" }) : null;
        await p.screenshot({ path: path.join(output, theme + "-" + name + ".png") });
        if (st) await st.evaluate((el) => el.remove());
      };
      const log = { version: old ? 13 : 15, width, theme };
      await go("factors");
      const bars = await p
        .locator(
          old
            ? 'div[style*="grid-template-columns:repeat(5,1fr)"] > div > div[style*="background:var(--steel)"]'
            : ".decay-column i",
        )
        .evaluateAll((els) =>
          els.map((e) => {
            const { height, bottom } = e.getBoundingClientRect();
            return { height, bottom };
          }),
        );
      assert.equal(bars.length, 5);
      log.decay = bars.map((b) => +b.height.toFixed(2));
      if (old) assert(bars[2].height / bars[0].height > 0.95);
      else {
        for (const [i, v] of [84, 79, 68, 51, 32].entries()) {
          assert(Math.abs(bars[i].height - (bars[0].height * v) / 84) < 0.03);
          assert(Math.abs(bars[i].bottom - bars[0].bottom) < 0.02);
        }
      }
      await shot("decay");
      if (!old) {
        await checkBars("#fac-ic", [6, 9, -2, 7, 8, 5, 9, 11, -3, 7, 5, 8, 6, 4, 10, 7, 8, 9]);
        await go("review");
        await checkBars("#rev-wf", [5.76, -0.62, -0.94, 4.2, 1.12, -1.6, 0.42, 4.14]);
      }
      await go("missing");
      await shot("missing");
      const windowText = () => txt(".nav-reading + .sec-head b");
      const initial = await windowText();
      const win = await box("#strat-window");
      log.dates = [];
      for (let i = 0; i < 3; i++) {
        await p.mouse.click(win.x + 44 + ((win.width - 122) * 89) / 124, win.y + 40);
        await settle();
        if (!old) assert.equal(await windowText(), initial);
        await shot("click" + (i + 1));
        log.dates.push(await one("#strat-window").getAttribute("data-date"));
      }
      assert.deepEqual(
        log.dates,
        old ? ["2025-04-01", "2025-05-06", "2025-06-03"] : Array(3).fill("2025-04-01"),
      );
      if (!old) {
        assert.equal(initial.replace(/\s/g, ""), "局部净值2025-01-02至2025-05-06");
        await key("ArrowRight");
        assert.equal(await windowText(), initial);
        await key("ArrowRight");
        assert.match(await windowText(), /2025-02-05 至 2025-06-03/);
        await key("ArrowLeft");
        assert.match(await windowText(), /2025-02-05 至 2025-06-03/);
        await act("divergence");
        assert.match(await txt(".nav-reading"), /2026-09-18/);
        assert.match(await windowText(), /2026-08-03 至 2026-10-30/);
        assert.deepEqual(await p.locator(".run-role").allTextContents(), ["变体", "基线", "未对比"]);
        assert.match(await txt("#ws .btn-primary"), /保存比较证据/);
        assert.match(await txt("#ws .compared"), /v3.4/);
        assert.match(await txt("aside"), /首个分歧日.*固定/);
      }
      await go("backtests");
      await shot("versions");
      await go("today");
      await click("aside [data-nav=factors]");
      await shot("arrival");
      if (!old) {
        assert.match(await txt(".fac-scope"), /18 个月.*急跌 3 个月.*2026-03/s);
        assert(await focused("#fac-ic"));
        assert.equal(await count(".crash-links button"), 2);
        assert.match(await txt(".observation"), /−0.03/);
        await click('.crash-links [data-fac-month="2"]');
        assert.match(await txt(".observation"), /−0.02/);
        await click('.crash-links [data-fac-month="8"]');
        await one("#fac-ic").focus();
        await key("ArrowRight");
        assert(await focused("#fac-ic"));
        assert.match(await one("#fac-ic").getAttribute("aria-valuetext"), /2026-04.*0.07/);
        assert.match(await txt(".observation"), /26-04.*\+0.07/s);
        await shot("keyboard");
        await key("Home");
        assert.match(await txt(".observation"), /25-07/);
        await key("End");
        assert.match(await txt(".observation"), /26-12/);
        await key("ArrowLeft");
        assert.match(await txt(".observation"), /26-11/);
        await key("Tab");
        assert(!(await focused("#fac-ic")));
      }
      await go("today");
      await click('aside [data-open-signal="0"]');
      await act("resizeSignal1R");
      await act("toggleExecutedFact");
      await shot("confirmed");
      await key("v");
      log.veto = await count(".veto-preview");
      assert.equal(log.veto, +old);
      await shot("after-v");
      if (!old) {
        assert.equal(await count("[data-action=openVeto],[data-action=resizeSignal1R]"), 0);
        assert.equal(await txt("[data-action=commitSignal]"), "登记中芯国际买入 1,400 股");
        await visible("[data-action=commitSignal]");
        await act("withdrawFact");
        assert(await focused("[data-action=toggleExecutedFact]"));
        await key("v");
        assert.equal(await count(".veto-preview"), 1);
        await key("Escape");
        await one("[data-action=toggleExecutedFact]").focus();
        await key("Space");
        assert.equal(await count(".registration"), 1);
        await key("Tab");
        assert(await focused("[data-time]"));
        await p.fill("[data-time]", "10:02:33");
        await key("Tab");
        assert(await focused("[data-action=commitSignal]"));
        await key("v");
        assert.equal(await count(".veto-preview"), 0);
        await click(".sig-panel [data-open-inst]");
        await key("j");
        await key("k");
        assert.match(await txt(".quote-heading"), /待登记/);
        await key("Escape");
        assert.equal(await p.inputValue("[data-time]"), "10:02:33");
        await act("commitSignal");
        assert.match(await txt(".sig-panel"), /登记完成.*10:02:33.*1,400 股/s);
        await click(".sig-panel [data-open-inst]");
        assert.match(await txt(".quote-heading"), /已登记/);
        await key("Escape");
        await act("undoCommitSignal");
      }
      await go("resize");
      await key("v");
      await click('[data-reason="行业仓位超限"]');
      await click("[data-confirm-veto]");
      await click(".sig-panel [data-open-inst]");
      await key("j");
      await key("k");
      await shot("handled");
      if (!old) {
        assert(!/待买计划/.test(await txt("#ws")));
        for (const selector of [".quote-heading", "#chart-peer-scroll .sel-peer"])
          assert.match(await txt(selector), /已否决/);
        assert.match(await txt("[data-chart-layer=decision]"), /原计划/);
        await key("f");
        await click('[data-chart-tf="5m"]');
        await visible("[data-open-signal]");
        await click("[data-open-signal]");
        assert.match(await txt(".undo-veto"), /行业仓位超限/);
        await act("undoVetoSignal");
        assert(await count("[data-action=openVeto]"));
      }
      await go("sell");
      await shot("sell");
      await act("toggleExecutedFact");
      if (!(await focused("[data-time]"))) await key("Tab");
      log.timeFocus = await focused("[data-time]");
      assert.equal(log.timeFocus, !old);
      await shot("focus");
      if (!old) {
        await key("Tab");
        assert(await focused("[data-action=commitSignal]"));
        await act("withdrawFact");
        await p.selectOption("[data-exit-qty]", "400");
        await act("toggleExecutedFact");
        assert.match(await txt(".fill-balance"), /已登记 0.*本笔 400.*42,760.*余 300 股待核/);
        await visible("[data-action=commitSignal]");
        await shot("part1");
        await act("commitSignal");
        assert.match(await txt(".fill-log"), /累计已登记 400 股/);
        assert.equal(await count("[data-action=openVeto]"), 0);
        await key("v");
        assert.equal(await count(".veto-preview"), 0);
        await click('[data-select-signal="0"]');
        await click('[data-select-signal="3"]');
        assert.equal(await p.inputValue("[data-exit-qty]"), "300");
        await act("toggleExecutedFact");
        assert(await one("[data-action=commitSignal]").isDisabled());
        await p.fill("[data-time]", "29:80:00");
        assert(await one("[data-action=commitSignal]").isDisabled());
        await p.fill("[data-time]", "10:25:00");
        await shot("part2");
        await act("commitSignal");
        assert.match(await txt(".fill-log"), /10:15:00.*400 股.*10:25:00.*300 股.*累计已登记 700 股/s);
        await shot("registered");
        await act("undoCommitSignal");
        assert.match(await txt(".fill-log"), /累计已登记 400 股/);
        assert.equal(await count("[data-action=openVeto]"), 0);
      }
      await go("accounts");
      const fillDraft = async (draft) => {
        for (const [field, value] of Object.entries(draft))
          await p.fill('[data-draft-field="' + field + '"]', value);
      };
      const buy = {
        symbol: "中芯国际 688981.SH",
        shares: "100",
        price: "96.45",
        date: "2026-12-14",
        time: "09:35:00",
        stop: "87.40",
        note: "中芯国际 买入 100 股",
      };
      const sell = {
        symbol: "中际旭创 300308.SZ",
        shares: "300",
        price: "150.40",
        date: "2026-12-15",
        time: "10:15:00",
        stop: "132.30",
        note: "中际旭创 卖出 300 股",
      };
      await fillDraft(buy);
      await click("[data-draft-side=sell]");
      await fillDraft(sell);
      await click("[data-draft-side=buy]");
      log.symbol = await p.inputValue("[data-draft-field=symbol]");
      assert.equal(log.symbol, old ? sell.symbol : buy.symbol);
      await shot("tickets");
      if (!old) {
        for (const [side, fields, label, cash] of [
          ["buy", buy, "中芯国际买入 100 股", "9,645"],
          ["sell", sell, "中际旭创卖出 300 股", "45,120"],
        ]) {
          await click("[data-draft-side=cash]");
          await click("[data-direction=out]");
          await click("[data-draft-side=" + side + "]");
          assert.match(await txt(".draft-feedback"), /已恢复/);
          for (const [f, val] of Object.entries(fields))
            assert.equal(await p.inputValue("[data-draft-field=" + f + "]"), val);
          assert.equal(await txt("[data-action=commitManualLedger]"), "登记" + label);
          assert((await txt("#cash-sum")).includes(cash));
          await visible("[data-action=commitManualLedger]");
        }
        await shot("sale");
        await p.fill("[data-draft-field=symbol]", "<i>未确认</i>");
        await click("[data-draft-side=buy]");
        await click("[data-draft-side=sell]");
        assert.equal(await count("[data-action=commitManualLedger] i"), 0);
      }
      await go("compare");
      await shot("compare");
      if (!old) {
        assert.match(await txt(".money-axis"), /¥0.*当前 ¥72,520/s);
        assert.match(await txt('[data-compare-order="3"]'), /缺口 ¥2,310.*3 项超限/s);
        await visible(".cash-legend");
        await shot("compare-gray", true);
        const line = await box('[data-compare-order="3"] .origin');
        const end = await box('[data-compare-order="3"] .end-tick');
        log.zeroClearance = +(line.x - end.x - end.width).toFixed(2);
        assert(log.zeroClearance > 0);
      }
      await click('[data-compare-order="3"]');
      await key("Escape");
      log.compare = await count(".cash-options");
      assert.equal(log.compare, old ? 0 : 1);
      await shot("back");
      if (!old) {
        assert(await focused('[data-compare-order="3"]'));
        assert.equal(await count("[data-batch-idx]:checked"), 4);
        await click('[data-compare-order="1"]');
        await act("cancelVeto");
        assert(await focused('[data-compare-order="1"]'));
        await key("Escape");
        await key("Enter");
        await key("v");
        await key("Escape");
        assert.equal(await count(".cash-options"), 0);
        assert(await count("[data-action=openVeto]"));
      }
      await go("four");
      await click('[data-batch-idx="3"]');
      await click(".nav-rail [data-nav=markets]");
      await click(".subtabs [data-nav=screener]");
      await click("[data-scr-tab=exit]");
      await click('aside [data-open-signal="3"]');
      await key("v");
      await shot("solo-gap");
      if (!old) {
        assert.match(await txt(".other-batch"), /3 笔勾选不变，仍缺 ¥2,310/);
        assert.equal(await txt(".veto-result strong"), "¥253,038");
        await visible("[data-confirm-veto]");
      }
      await go("tags");
      await click('button[data-review-tag="0"]');
      const read = p.locator(".tag-list button").nth(4);
      const id = await read.getAttribute("data-review-fill");
      await read.click();
      await settle();
      await click(".review-detail [data-review-tag]");
      await shot("tag-return");
      if (!old) {
        const selector = '.tag-list [aria-current=true][data-review-fill="' + id + '"]';
        assert(await focused(selector));
        await visible(selector);
        await key("Enter");
        await key("Escape");
        assert(await focused(selector));
        await click('button[data-review-tag="1"]');
        assert.equal(await count(".tag-list button"), 0);
      }
      await go("samples");
      await act("openCmd");
      await p.fill(".modal-card input", "26-04");
      await settle();
      await shot("search");
      if (!old) {
        assert.equal(await count(".study-hit:visible"), 2);
        await click('.study-hit:has-text("已剔除")');
        assert.match(await txt(".study-context"), /2026-04.*已剔除/);
        await go("archive");
        for (const term of ["26-04", "2026-04", "2026年4月", "持有期", "26-04"]) {
          await p.fill(".modal-card input", term);
          assert.equal(await count(".study-hit:visible"), 1);
        }
        assert.match(await txt(".study-hit:visible"), /18 个观察月.*命中 2026-04.*已剔除/s);
        await shot("archive");
        await key("Enter");
        assert.match(await txt(".study-context"), /2026-04/);
        assert.equal(await count(".month-links [data-bookmark]"), 3);
        await act("toggleMonths");
        assert.equal(await count(".month-links [data-bookmark]"), 18);
        await click('[data-bookmark="2"]');
        await act("toggleMonths");
        assert.match(await txt(".study-context"), /2025-09/);
      }
      if (!old) {
        await go("today");
        await act("toggleClock");
        await click("[data-set-session=hist]");
        for (const loc of [
          ".nav-rail [data-nav=markets]",
          ".subtabs [data-nav=chart]",
          ".nav-rail [data-nav=signals]",
          ".subtabs [data-nav=accounts]",
          ".nav-rail [data-nav=factors]",
          ".subtabs [data-nav=backtests]",
        ]) {
          await click(loc);
          assert.equal(
            await count(
              "[data-action=commitSignal],[data-action=openVeto],[data-action=commitManualLedger],[data-create-draft-for]",
            ),
            0,
          );
          assert(!/NaN|undefined/.test(await txt("#ws")));
          assert.match(await txt("#status-context"), /账本与计划只读/);
        }
      }
      await go("screener");
      await act("toggleClock");
      await click("[data-set-session=hist]");
      const note = async (subject, body) => {
        assert.match(await txt(".top-right"), /历史快照.*账本只读/s);
        assert.match(await txt("#status-context"), /账本与计划只读.*私人研究手记/);
        await act("historyNote");
        assert(await focused("#judgment"));
        assert(await one("button[value=record]").isDisabled());
        await p.fill("#judgment", body);
        await shot(subject.startsWith("v") ? "edit" : "stock-edit");
        await click("button[value=record]");
        await p.waitForSelector("#toast-box");
        assert((await txt("#toast-box")).includes(subject));
        assert.match(await txt("#toast-box"), /关联 2026-05-20 快照/);
        assert((await txt(".note-excerpt")).includes(body));
      };
      if (!old) {
        assert(!/保存观察/.test(await txt("#ws")));
        await note("中芯国际", "先复核同一观察期的成交量，保留中芯作为对照。");
      } else await click("aside [data-toast]");
      await shot("stock");
      await click(".nav-rail [data-nav=factors]");
      await click(".subtabs [data-nav=backtests]");
      if (!old) {
        assert(!/2026-09-18|2026-12|全期回撤/.test(await txt("#ws")));
        for (let n = 0; n < 3; n++) await key("ArrowRight");
        assert.match(await txt(".nav-reading"), /2026-05-06/);
        await note("v3.4", "截至当前样本，两版净值仍重合。下次复查退出名次的影响。");
      } else await click("[data-toast]");
      await shot("snapshot");
      if (!old) {
        await act("toggleClock");
        await click(".pop-panel [data-action=historyNote]");
        assert.equal(await count("dialog article"), 2);
        await key("Escape");
        await key("Escape");
        await click(".nav-rail [data-nav=signals]");
        await key("v");
        assert.equal(await count("[data-confirm-veto],[data-action=commitSignal]"), 0);
        await click(".subtabs [data-nav=accounts]");
        assert.equal(await count("[data-action=commitManualLedger]"), 0);
        await click(".nav-rail [data-nav=factors]");
        await click(".subtabs [data-nav=backtests]");
        assert.match(await txt(".note-excerpt"), /两版净值/);
        await act("toggleClock");
        await click("[data-set-session=live]");
        assert.match(await txt("#ws"), /2026-09-18/);
        assert.equal(await count(".note-excerpt"), 0);
      }
      for (const scene of ["calendar", "settings", "precision"]) {
        await go(scene);
        await shot(scene);
      }
      console.log(JSON.stringify(log));
      await p.close();
    }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
