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
  "calm split batch browse sell resize veto stress neg rule focus blind choice model paper cmd expanded tca tags evidence".split(
    " ",
  );
const file = pathToFileURL(process.env.DITTO_MOCKUP || path.join(import.meta.dirname, "index.html")).href;
try {
  for (const [width, height] of [
    [1536, 920],
    [1366, 768],
  ]) {
    const p = await browser.newPage({ viewport: { width, height } });
    p.setDefaultTimeout(2800);
    p.on("pageerror", (err) => errors.push(String(err)));
    p.on("console", (m) => {
      if (m.type() === "error") errors.push(m.text());
    });
    p.on("request", (r) => {
      if (/^https?:/.test(r.url())) errors.push("external " + r.url());
    });
    const settle = () =>
      p.evaluate(() => new Promise((res) => requestAnimationFrame(() => requestAnimationFrame(() => res(true)))));
    const go = async (key, theme = "mist") => {
      await p.goto(file + "?" + key + "-" + theme + "#" + key + "/" + theme);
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
    await go("today");
    const first = (await bbox(row)).y;
    for (let i = 0; i < 8; i++) {
      const identity = await content(row);
      const y = (await bbox(row)).y;
      await key("Space");
      assert.equal((await bbox(row)).y, y);
      if (!i) {
        const x = await p.locator(".mark").evaluateAll((items) => items.map((el) => el.getBoundingClientRect().x));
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
    const paired = await content(".paired");
    verify(paired.includes("预算内") && paired.includes("超出"), paired);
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
    verify(!(await p.locator("[data-confirm-veto],[data-action=commitSignal]").count()), "historical read-only");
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
    await key("Escape");
    verify((await content()).includes("6.6"), "restored stress");
    await go("strategies");
    await key("Enter");
    await click('[data-studio-maxw="5"]');
    assert.equal(await p.locator(".affected").count(), 3);
    await click("[data-action=runStudioVerify]");
    verify((await content()).includes("21.9%"), "rerun");
    await go("review");
    await click('[data-open-inst="300308.SZ"]');
    assert.equal((await chart()).at, "12-10");
    if (width === 1536) await snap("evidence");
    await key("j");
    assert.equal((await chart()).at, "12-11");
    await key("Escape");
    const wf = await bbox("#rev-wf");
    await p.mouse.click(wf.x + 42 + ((wf.width - 58) * 4.5) / 8, wf.y + wf.height * 0.4);
    await settle();
    verify((await content(".memo")).includes("解禁"), "memo follows selected bar");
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
