// Optional desktop checks. Uses the existing Ditto Web Playwright install.
import { createRequire } from "node:module";
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
const { chromium } = createRequire(import.meta.url)(
  path.resolve(import.meta.dirname, "../../../apps/web/node_modules/playwright"),
);
const shots = process.env.DITTO_SCREENSHOTS;
if (shots) await mkdir(shots, { recursive: true });
const browser = await chromium.launch();
const errors = [];
const routes =
  "today markets screener watchlist chart calendar factors strategies studio backtests signals accounts risk review system settings tokens".split(
    " ",
  );
const extra =
  "calm split batch browse sell resize veto stress neg rule focus blind choice model paper cmd expanded tca tags evidence adjusted returned second nas weir moutai csi draft".split(
    " ",
  );
const file = pathToFileURL(process.env.DITTO_MOCKUP || path.join(import.meta.dirname, "index.html")).href;
try {
  for (const [width, height] of [
    [1536, 920],
    [1366, 768],
  ]) {
    const p = await browser.newPage({ viewport: { width, height } });
    p.setDefaultTimeout(3500);
    // Capture the actual text rectangles painted by Canvas, in CSS coordinates.
    await p.addInitScript(() => {
      const proto = CanvasRenderingContext2D.prototype;
      const fillText = proto.fillText;
      const fillRect = proto.fillRect;
      proto.fillRect = function (x, y, w, h) {
        if (x === 0 && y === 0 && h >= this.canvas.clientHeight - 1) this.canvas.labels = [];
        return fillRect.apply(this, arguments);
      };
      proto.fillText = function (text, x, y) {
        const m = this.measureText(text);
        this.canvas.labels?.push({
          text,
          x: x - m.actualBoundingBoxLeft,
          right: x + m.actualBoundingBoxRight,
          top: y - m.actualBoundingBoxAscent,
          bottom: y + m.actualBoundingBoxDescent,
        });
        return fillText.apply(this, arguments);
      };
    });
    p.on("pageerror", (err) => errors.push(String(err)));
    p.on("console", (m) => {
      if (m.type() === "error") errors.push(m.text());
    });
    p.on("request", (r) => {
      if (/^https?:/.test(r.url())) errors.push("external " + r.url());
    });
    const settle = () =>
      p.evaluate(
        () => new Promise((res) => requestAnimationFrame(() => requestAnimationFrame(() => res(true)))),
      );
    const go = async (key, theme = "mist") => {
      await p.goto(file + "?" + key + "-" + theme + "#" + key + "/" + theme);
      await p.waitForSelector("#ws");
      await settle();
    };
    const key = async (name) => {
      await p.keyboard.press(name);
      await settle();
    };
    const click = async (q) => {
      await p.locator(q).first().click();
      await settle();
    };
    const content = async (q = "#ws") => p.locator(q).first().innerText();
    const bbox = async (q) => p.locator(q).first().boundingBox();
    const snap = async (name) => {
      if (shots) await p.screenshot({ path: path.join(shots, name + ".png") });
    };
    const verify = (cond, msg) => assert.ok(cond, width + " " + msg);
    const row = "#today-holdings-scroll tr.sel";
    const chart = () =>
      p
        .locator("#inst-main-chart,#today-split-chart")
        .evaluate((el) => ({ ...el.dataset, description: el.getAttribute("aria-label") }));
    for (const theme of ["mist", "carbon"])
      for (const scene of [...routes, ...extra]) {
        await go(scene, theme);
        verify((await content()).length > 25, scene + " empty " + errors.join(","));
        const bad = await p.evaluate(() =>
          [...document.querySelectorAll(".app,.workspace,.workspace *")]
            .filter(
              (el) =>
                el.clientWidth > 0 &&
                (el.scrollWidth > el.clientWidth + 4 ||
                  (el.scrollHeight > el.clientHeight + 4 &&
                    ["hidden", "clip"].includes(getComputedStyle(el).overflowY))) &&
                !el.matches("canvas,.rule-axis"),
            )
            .map((el) => [el.tagName, el.className, el.textContent.trim().slice(0, 20)]),
        );
        verify(!bad.length, scene + " " + JSON.stringify(bad));
        verify(!/62\/38|68\/32|48\/52|徕卡|undefined|NaN/.test(await content()), scene + " invalid copy");
        if (
          width === 1536 ||
          (["today", "split", "markets", "review", "chart", "batch", "browse", "factors", "signals"].includes(
            scene,
          ) &&
            theme === "mist")
        )
          await snap((width === 1536 ? "" : "small-") + scene + (theme === "mist" ? "" : "-carbon"));
      }
    console.log(width, 2 * (routes.length + extra.length), "rendered states");
    const checkPriceChart = async () => {
      const issues = await p.locator("#inst-main-chart").evaluate((el) => {
        const edge = 16 + Number(el.dataset.bars) * Number(el.dataset.step);
        const labels = el.labels;
        const tags = el.getAttribute("aria-description").split("，").filter(Boolean);
        const issues = tags.filter(
          (text) => !labels.some((b) => b.text === text && b.x >= edge && b.right <= el.clientWidth - 76),
        );
        for (const [i, a] of labels.entries()) {
          if (a.x < 0 || a.top < 0 || a.right > el.clientWidth || a.bottom > el.clientHeight)
            issues.push(a.text + " clipped");
          for (const b of labels.slice(i + 1)) {
            if (a.x < b.right && b.x < a.right && a.top < b.bottom && b.top < a.bottom)
              issues.push(a.text + " / " + b.text);
          }
        }
        return { name: el.getAttribute("aria-label"), issues };
      });
      assert.deepEqual(issues.issues, [], issues.name);
    };
    const cta = "[data-action=generateBatchDrafts]";
    for (const theme of ["mist", "carbon"]) {
      const prefix = width + " " + theme;
      const shot = (key) =>
        snap((width === 1536 ? "" : "small-") + key + (theme === "carbon" ? "-carbon" : ""));
      await go("batch", theme);
      const start = (await bbox(cta)).y;
      await click(".check-link");
      await shot("adjust");
      const sizes = () => p.locator(".scopes tbody .current-size").allTextContents();
      assert.deepEqual(await sizes(), ["40.6%", "34.9%"]);
      const adjustY = (await bbox(".return-quantity")).y;
      await click("[data-action=resizeSignal1R]");
      assert.deepEqual(await sizes(), ["39.1%", "33.4%"]);
      assert.equal((await bbox(".return-quantity")).y, adjustY);
      await shot("adjusted");
      await click(".return-quantity");
      assert.equal((await bbox(cta)).y, start);
      const returned = await content(".sig-panel");
      verify(
        ["0.96%", "已回到预算内", "33.4%", "超出 3.4 个百分点"].every((s) => returned.includes(s)),
        returned,
      );
      await click("[data-action=openRiskFromBatch]");
      verify((await content()).includes("192,838") && (await content()).includes("33.4%"), "batch risk");
      await key("Escape");
      await click(cta);
      assert.equal(await p.locator(cta).count(), 0);
      assert.equal((await bbox(".receipt summary")).y, start);
      await shot("receipt");
      await click(".receipt summary");
      verify(
        (await content(".receipt")).includes("1,400 股") && (await content(".receipt")).includes("700 股"),
        "draft details",
      );
      console.log(prefix, "batch / resized / receipt y", start);
      await go("nas", theme);
      assert.equal(await p.locator(".priority .btn-primary").count(), 0);
      verify((await content(".statusbar")).includes("纳指ETF"), "selected symbol");
      await key("Enter");
      verify((await chart()).description.includes("纳指ETF"), "focused chart");
      await go("chart", theme);
      const peerCount = await p.locator("#chart-peer-scroll button").count();
      for (let i = 0; i < peerCount; i++) {
        await checkPriceChart();
        await key("f");
        await checkPriceChart();
        await key("Escape");
        await key("j");
      }
      for (const [scene, label] of [
        ["weir", "止损 104.00"],
        ["csi", "昨收 4.062"],
        ["moutai", "计划 1485.00"],
        ["evidence", "30.80 元/股"],
        ["second", "实盘成本 388.50"],
      ]) {
        await go(scene, theme);
        verify((await p.locator("#inst-main-chart").getAttribute("aria-description")).includes(label), label);
        await checkPriceChart();
        await shot(scene);
        await key("f");
        await checkPriceChart();
      }
      console.log(prefix, peerCount, "securities and 5 regression scenes in both chart sizes");
      await go("stress", theme);
      const checkMonths = async (obs) => {
        for (const id of ["#fac-q5", "#fac-ic"]) {
          const labels = await p.locator(id).evaluate((el) => el.labels.map((a) => a.text));
          for (const name of ["观察 " + obs + "月", "4月剔除", "7月剔除"])
            verify(labels.includes(name), name);
        }
      };
      await checkMonths(3);
      const ic = await bbox("#fac-ic");
      await p.mouse.click(ic.x + 38 + ((ic.width - 56) * 9.5) / 18, ic.y + ic.height / 2);
      await settle();
      await checkMonths(4);
      await click("[data-action=toggleFacDrop2]");
      verify(
        !(await p.locator("#fac-ic").evaluate((el) => el.labels.some((l) => l.text.includes("剔除")))),
        "end stress",
      );
    }
    await go("today");
    const first = (await bbox(row)).y;
    for (let i = 0; i < 8; i++) {
      const identity = await content(row);
      const y = (await bbox(row)).y;
      await key("Space");
      assert.equal((await bbox(row)).y, y);
      if (!i) {
        const x = await p
          .locator(".mark")
          .evaluateAll((items) => items.map((el) => el.getBoundingClientRect().x));
        verify(Math.abs((x[2] - x[0]) / (x[1] - x[0]) - 2.9 / 22) < 0.0001, "quoted price");
        verify(Math.abs((x[3] - x[0]) / (x[1] - x[0]) - 9.8 / 22) < 0.0001, "cost");
      }
      await key("ArrowLeft");
      const origin = await chart();
      await key("Enter");
      const regular = await chart();
      assert.equal(regular.description, origin.description);
      await key("f");
      const full = await chart();
      assert.equal(full.description, origin.description);
      verify(
        +regular.bars === 24 && +full.bars === 36 && +full.future <= 0.2 && +full.future >= 0.15,
        "history and right margin",
      );
      await key("Escape");
      await key("Escape");
      assert.equal(await content(row), identity);
      assert.equal((await bbox(row)).y, y);
      assert.equal((await chart()).at, origin.at);
      await key("Space");
      assert.equal((await bbox(row)).y, y);
      await key("j");
    }
    console.log(width, "8 holdings, y", first, "24 → 36 bars, no row drift");
    await click("[data-today-sort=pnl]");
    verify((await content(row)).includes("韦尔股份"), "retain after sort");
    await click("[data-today-sort=risk]");
    await click(".priority [data-open-signal]");
    verify((await content(".sig-panel h2")).includes("韦尔股份"), "priority object");
    await key("v");
    await click("[data-reason]");
    verify(!(await p.locator("[data-action=commitSignal]").count()), "veto action separation");
    await key("Escape");
    verify((await content(".sig-panel h2")).includes("韦尔股份"), "cancel keeps selection");
    await key("v");
    await click("[data-reason]");
    await click("[data-confirm-veto]");
    await key("Escape");
    assert.equal((await bbox(row)).y, first);
    verify((await content(".priority")).includes("已处理"), "resolved");
    await go("signals");
    await click('[data-batch-idx="0"]');
    await click('[data-batch-idx="3"]');
    const batch = await content(".sig-panel");
    verify(
      ["已选 2 笔", "173,548", "34.9%", "4.9 个百分点"].every((s) => batch.includes(s)),
      batch,
    );
    await click('[data-audit="0"]');
    await click("[data-action=resizeSignal1R]");
    const paired = await content(".sig-panel");
    verify(
      [
        "0.96%",
        "预算内",
        "仅买入中芯国际",
        "含韦尔股份退出 700 股",
        "40.6%",
        "39.1%",
        "34.9%",
        "33.4%",
        "超出 3.4 个百分点",
      ].every((s) => paired.includes(s)),
      paired,
    );
    await click("[data-action=openRiskFromSignal]");
    verify((await content()).includes("118,008"), "single cash");
    await key("Escape");
    await key("Escape");
    verify((await content(".sig-panel")).includes("192,838"), "resized batch");
    await click("[data-action=generateBatchDrafts]");
    verify((await content(".sig-panel")).includes("已生成 2 笔"), "draft receipt");
    await key("Space");
    assert.equal(await p.locator("[data-batch-idx]:checked").count(), 1);
    await key("Space");
    await click("[data-action=clearBatch]");
    verify(!(await content(".sig-panel")).includes("预计可用现金"), "empty batch");
    await click("[data-sig-layout=audit]");
    await click("[data-action=toggleExecutedFact]");
    await click("[data-action=commitSignal]");
    verify((await content(".sig-panel")).includes("登记完成"), "fact recorded");
    await click("[data-action=undoCommitSignal]");
    await click("[data-action=toggleClock]");
    await click("[data-set-session=hist]");
    await key("v");
    verify(
      !(await p.locator("[data-confirm-veto],[data-action=commitSignal]").count()),
      "historical read-only",
    );
    await go("watchlist");
    await key("j");
    const focus = await content("tr.sel");
    await key("Enter");
    await key("j");
    await key("Escape");
    assert.equal(await content("tr.sel"), focus);
    await go("factors");
    await click('[data-fac-month="8"]');
    await click("[data-action=toggleFacDrop2]");
    const stress = await content();
    verify(
      ["26-03", "+19.4%", "+12.8%", "6.6"].every((s) => stress.includes(s)),
      "stress",
    );
    await click("[data-action=factorToNewDraft]");
    const question = await content(".research-question");
    verify(
      ["急跌月", "−0.03", "6.6", "45%", "本机浏览器"].every((s) => question.includes(s)),
      question,
    );
    if (width === 1536) await snap("study");
    await key("Escape");
    verify((await content()).includes("6.6"), "restored stress");
    await p.reload();
    await click(".subtabs [data-nav=strategies]");
    await click('[data-open-studio="3"]');
    assert.equal(await content(".research-question"), question);
    await click("[data-action=studySource]");
    verify((await content()).includes("观察 26-03") && (await content()).includes("6.6"), "restored source");
    await key("Escape");
    assert.equal(await content(".research-question"), question);
    await go("strategies");
    await key("Enter");
    await click('[data-studio-maxw="5"]');
    assert.equal(await p.locator(".affected").count(), 3);
    await click("[data-action=runStudioVerify]");
    verify((await content()).includes("21.9%"), "rerun");
    await go("review");
    await click('[data-open-inst="300308.SZ"]');
    assert.equal((await chart()).at, "12-10");
    const evidence = await content();
    verify(
      ["当时的决定", "172.00", "141.20", "未记录原因", "事后复盘", "30.80 元/股", "−0.96 个百分点"].every(
        (s) => evidence.includes(s),
      ),
      evidence,
    );
    verify(!/五档盘口|150.40/.test(evidence), "today mixed into review");
    await click("[data-action=todayQuote]");
    verify((await content()).includes("五档盘口"), "today quote");
    await key("Escape");
    assert.equal((await chart()).at, "12-10");
    await key("j");
    assert.equal((await chart()).at, "12-11");
    await key("Escape");
    const wf = await bbox("#rev-wf");
    await p.mouse.click(wf.x + 42 + ((wf.width - 58) * 4.5) / 8, wf.y + wf.height * 0.4);
    await settle();
    verify((await content(".memo")).includes("解禁"), "memo follows selected bar");
    for (const id of ["tca", "tags"]) {
      await click("[data-rev-tab=" + id + "]");
      verify(
        (await content()).includes("沿用周归因 · 主动否决") &&
          !(await content(".statusbar")).includes("瀑布"),
        id,
      );
      await click("aside [data-rev-tab=alpha]");
    }
    await click("[data-rev-tab=blind]");
    await click("[data-blind-choice]");
    await p.fill("[data-blind-note]", "观察 <量价>");
    await click("[data-action=revealBlind]");
    verify((await content()).includes("观察 <量价>"), "reason retained");
    await go("accounts");
    await p.fill("[data-draft-field=shares]", "1000");
    verify((await content("#cash-sum")).includes("156,588"), "live account equation");
    await click("[data-set-theme=carbon]");
    assert.equal(await p.inputValue("[data-draft-field=shares]"), "1000");
    const draftSymbol = '中芯国际 "模拟" <688981>';
    await p.fill("[data-draft-field=symbol]", draftSymbol);
    await click("[data-acc-tab=paper]");
    await click("[data-acc-tab=manual]");
    assert.equal(await p.inputValue("[data-draft-field=symbol]"), draftSymbol);
    await go("settings");
    await click("[data-set-density=relaxed]");
    verify((await content("aside")).includes("舒展"), "density sample");
    for (const [mode, count] of [
      ["compact", 6],
      ["standard", 5],
      ["relaxed", 4],
    ]) {
      await click("[data-set-density=" + mode + "]");
      assert.equal(await p.locator(".density-sample tbody tr").count(), count);
    }
    await go("cmd");
    await p.fill(".modal-card input", "北方华创");
    await key("Enter");
    verify((await chart()).description.includes("北方华创"), "command palette");
    await go("tokens");
    await click("[data-action=gray]");
    verify((await content()).includes("恢复颜色"), "grayscale");
    await go("settings");
    await click("[data-set-density=relaxed]");
    await click(".nav-rail .rail-btn[data-nav=today]");
    await p.setViewportSize({ width, height: 610 });
    await settle();
    await key("k");
    const last = await bbox(row);
    const scroll = () => p.locator("#today-holdings-scroll").evaluate((el) => el.scrollTop);
    const top = await scroll();
    verify(top > 0, "scrolled to last holding");
    await key("Space");
    await key("Enter");
    await key("Escape");
    assert.equal(await scroll(), top);
    assert.equal((await bbox(row)).y, last.y);
    console.log(width, "interaction paths passed, scrollTop", top);
    await p.close();
  }
  assert.deepEqual(errors, []);
  console.log("No page errors or remote requests");
} finally {
  await browser.close();
}
