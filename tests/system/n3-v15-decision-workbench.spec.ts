import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { runDomVisualCraftAudit } from "./visual-craft-audit";
import routeManifest from "../../apps/web/src/config/route-manifest.json" with { type: "json" };
import { expectNoSeriousA11yBothThemes, expectReadablePlaceholdersBothThemes } from "./axe-helper";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const API_HEADERS = { "X-Ditto-API-Contract-Version": "v1" } as const;

// Computed CSS alone cannot tell which fonts supplied the Chinese and numeric glyphs.
async function recordRenderedType(page: Page, name: string, selector: string) {
	const session = await page.context().newCDPSession(page);
	try {
		await session.send("DOM.enable");
		await session.send("CSS.enable");
		const { root } = await session.send("DOM.getDocument");
		const { nodeId } = await session.send("DOM.querySelector", { nodeId: root.nodeId, selector });
		expect(nodeId, selector).toBeGreaterThan(0);
		const { fonts } = await session.send("CSS.getPlatformFontsForNode", { nodeId });
		const sample = await page.locator(selector).first().innerText();
		await test
			.info()
			.attach(`fonts-${name}`, { body: JSON.stringify({ selector, sample, fonts }), contentType: "application/json" });
		expect(fonts.some((font) => font.glyphCount > 0)).toBe(true);
	} finally {
		await session.detach();
	}
}

async function countReachableReplays(page: Page) {
	return page.locator('[data-testid^="waterfall-evidence-case-"]').evaluateAll(rows => rows.filter(row => {
		const label = [...row.querySelectorAll("span")].find(el=>el.textContent==="回放");
		if(!label)return false;
		const rect=label.getBoundingClientRect();
		return [rect.left+1,rect.right-1].every(x=>[rect.top+1,rect.bottom-1].every(y=>row.contains(document.elementFromPoint(x,y))));
	}).length);
}

async function recordDecisionState(page: Page, name: string) {
	const previous = page.viewportSize();
	const original =
		(await page.getByTestId("theme-pair-carbon").getAttribute("aria-pressed")) === "true" ? "carbon" : "mist";
	const active = await page.evaluateHandle(() => document.activeElement);
	await test.info().attach(`type-${name}-arrival`, { body: await page.screenshot(), contentType: "image/png" });
	try {
		for (const size of [
			{ width: 1366, height: 768 },
			{ width: 1536, height: 920 },
		]) {
			await page.setViewportSize(size);
			for (const theme of ["mist", "carbon"]) {
				await page.getByTestId(`theme-pair-${theme}`).click();
				await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
				await test
					.info()
					.attach(`arrival-${name}-${size.width}-${theme}`, {
						body: await page.screenshot(),
						contentType: "image/png",
					});
				await page.evaluate(async () => {
					await document.fonts.ready;
					await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
				});
				await active.evaluate((el) => {
					if (el instanceof HTMLElement && el.isConnected) el.focus({ preventScroll: true });
				});
				if (["candidate", "plan", "b2", "b3"].includes(name)) {
					for (const index of [1, 2]) {
						const row = page.getByTestId(`instrument-chart-toolbar-row${index}`);
						const excess = await row.evaluate((el) => el.scrollWidth - el.clientWidth);
						expect(excess, `${name} ${size.width} ${theme} chart toolbar ${index} overflow`).toBeLessThanOrEqual(2);
					}
				}
				if(name==="linked") expect(await countReachableReplays(page),`${size.width} ${theme}`).toBe(2);
				const audit = await page.evaluate(runDomVisualCraftAudit, size.height - 32);
				const texts = await page.locator("main").evaluate((root) =>
					[...root.querySelectorAll("h1,h2,h3,strong,span,button,th,td,p,label,input,summary,div")].flatMap((el) => {
						const text =
							el instanceof HTMLInputElement
								? el.value
								: [...el.childNodes]
										.filter((n) => n.nodeType === Node.TEXT_NODE)
										.map((n) => n.textContent)
										.join("")
										.trim();
						if (!text || !el.checkVisibility() || el.closest(".sr-only,[aria-hidden='true']")) return [];
						const css = getComputedStyle(el);
						const rect = el.getBoundingClientRect();
						if (
							!rect.width ||
							!rect.height ||
							rect.top >= innerHeight - 28 ||
							rect.bottom < 44 ||
							rect.right < 0 ||
							rect.left >= innerWidth
						)
							return [];
						return [
							{
								text,
								font: parseFloat(css.fontSize),
								x: rect.x,
								y: rect.y,
								width: rect.width,
								height: rect.height,
								clipped: el.scrollWidth > el.clientWidth + 1 && css.overflowX !== "visible",
							},
						];
					}),
				);
				const tables = await page.locator("main [data-scroll-pane^=table-]").evaluateAll((nodes) =>
					nodes.map((el) => ({
						id: el.getAttribute("data-scroll-pane"),
						width: el.clientWidth,
						content: el.scrollWidth,
					})),
				);
				const panels = await page.locator('[data-slot^="split-pane-"]').evaluateAll((nodes) =>
					nodes.map((el) => ({
						id: el.getAttribute("data-slot"),
						h: el.clientHeight,
						total: el.scrollHeight,
						y: el.getBoundingClientRect().top,
						top: el.scrollTop,
						ratio: el.scrollHeight / Math.max(1, el.clientHeight),
					})),
				);
				const key = `type-${name}-${size.width}-${theme}`;
				await test.info().attach(key, { body: await page.screenshot(), contentType: "image/png" });
				await test.info().attach(`${key}-readings`, {
					body: JSON.stringify({ typography: audit.typography, texts, tables, panels, primary: audit.scrollPanels }),
					contentType: "application/json",
				});
				expect(audit.typography.totalCount).toBeGreaterThan(0);
				expect(audit.typography.smallCount / audit.typography.totalCount).toBeLessThanOrEqual(0.45);
				if (["draft", "confirmed", "batch", "excluded", "withdrawn", "withdrawn-batch"].includes(name)) {
					const verify = ["draft", "confirmed", "withdrawn"].includes(name);
					// The batch list can scroll. The receipt and the two verification panes must fit.
					const work = panels.filter((panel) => verify || panel.id === "split-pane-right");
					expect(work).toHaveLength(verify ? 2 : 1);
					for (const panel of work) {
						expect(panel.h).toBeGreaterThan(0);
						expect(
							panel.ratio,
							`${name} ${size.width} ${theme} ${panel.id}: ${panel.total}/${panel.h}`,
						).toBeLessThanOrEqual(1.2);
					}
				}
				expect(audit.overflowPx).toBeLessThanOrEqual(1);
				if (size.width === 1366 && ["excluded", "plan", "b3", "screener", "c4", "veto"].includes(name)) {
					const mark = page.getByLabel("Ditto 首页", { exact: true });
					await expect(mark).toBeVisible();
					await test.info().attach(`unbranded-${name}-${theme}`, {
						body: await page.screenshot({
							animations: "disabled",
							style: '[aria-label="Ditto 首页"], [data-testid="status-bar-theme-badge"] { visibility:hidden!important }',
						}),
						contentType: "image/png",
					});
				}
				if (theme === "mist" && size.width === 1366) {
					const selectors: Record<string, string> = {
						confirmed: '[data-testid="signal-quantity-headline"]',
						c4: '[data-testid="study-scope-row-2026-09"] td:nth-child(3)',
						c3: '[data-testid="study-scope-row-2026-09"] td:first-child',
					};
					const selector = selectors[name];
					if (selector && test.info().project.name === "chromium") await recordRenderedType(page, name, selector);
					if (["confirmed", "excluded", "plan", "b3", "screener", "c4", "veto"].includes(name)) {
						const previousFilter = await page.evaluate(() => {
							const root = document.documentElement;
							const saved = root.style.filter;
							root.style.filter = "grayscale(1)";
							return saved;
						});
						try {
							await test.info().attach(`mono-${name}`, {
								body: await page.screenshot({ animations: "disabled" }),
								contentType: "image/png",
							});
						} finally {
							await page.evaluate((filter) => {
								document.documentElement.style.filter = filter;
							}, previousFilter);
						}
					}
				}
				if (name === "risk" || name === "factor") {
					expect(audit.maxPrimaryPanelRatio, key).toBeLessThanOrEqual(1.25);
				}
				if (["veto", "trades", "timing", "linked"].includes(name)) {
					const left = panels.find((panel) => panel.id === "split-pane-left");
					expect(left?.ratio, key).toBeLessThanOrEqual(1.3);
				}
				for (const table of tables.filter(
					(t) => t.id === "table-portfolio-signals" || t.id === "table-review-trades-table",
				)) {
					expect(table.content, table.id ?? "").toBeLessThanOrEqual(table.width + 1);
				}
			}
		}
	} finally {
		if (previous) await page.setViewportSize(previous);
		await page.getByTestId(`theme-pair-${original}`).click();
		await active.evaluate((el) => {
			if (el instanceof HTMLElement && el.isConnected) el.focus({ preventScroll: true });
		});
		await active.dispose();
	}
}

function barrier() {
	let resolve = () => {};
	const promise = new Promise<void>((done) => {
		resolve = done;
	});
	return { promise, resolve };
}

const MAOTAI_ID = 100001;
const HALT_ID = 100004;
const QDII_ETF_ID = 200001;
const PENDING_CLOSE = "观察中 · 待今日收盘确认";
const CONFIRMED_CLOSE = "观察候选 · 已收盘确认";

/** Single-source 17 authoritative V15 production routes (shared with audit-route-coverage & Vitest). */
const AUTHORITATIVE_17_ROUTES: readonly { readonly id: string; readonly path: string }[] =
	routeManifest.productRoutes.map((entry) => ({ id: entry.id, path: entry.e2ePath }));

test.describe.serial("Stage N3 V15 Decision Workbench: 17-Route Dual-Theme Axe, Multi-Fill, Calendar, Screener, Chart, Research & Anti-Peeking Blind Replay", () => {
	test("five independent cash ledgers, one common zero and a distinct focused plan", async ({ page }, testInfo) => {
		test.setTimeout(120_000);
		await page.setViewportSize({ width: 1366, height: 768 });
		const proof: unknown[] = [];
		for (const [state, qty, book, start, without] of [
			["pending300", 300, false, 253038, 29760],
			["none", 0, false, 253038, -2310],
			["pending700", 700, false, 253038, null],
			["booked300", 300, true, 285108, 29760],
			["booked700", 700, true, 327868, null],
		] as const) {
			const account = `manual-n3-zz-${state}`;
			const snap = async (kind: string) => {
				await documentReady();
				await testInfo.attach(`cash-${state}-${kind}`, { body: await page.screenshot(), contentType: "image/png" });
			};
			const documentReady = async () =>
				page.evaluate(async () => {
					await document.fonts.ready;
				});
			await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=${account}`, { waitUntil: "networkidle" });
			await expect(page.getByText(/可用现金 ¥253,038.00/).first()).toBeVisible();
			await snap("account");
			await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
			await page.getByLabel("信号日期").fill("2026-06-02");
			await page.getByLabel("对照 Manual 账户").selectOption(account);
			// Keep the experimental condition out of the participant's account label.
			await expect(page.getByLabel("对照 Manual 账户").locator("option:checked")).not.toHaveText(
				/none|pending|booked/i,
			);
			const panel = page.getByTestId("signal-plan-execution-panel");
			await page.locator('[data-row-key="cash-sell"]').first().click();
			await expect(panel.getByTestId("signal-risk-link")).toHaveAttribute("href", new RegExp(`cash-${state}-sell`));
			if (qty > 0) {
				await panel.getByLabel("本笔成交股数").fill(String(qty));
				await panel.getByTestId("plan-executed-at-input").fill("10:13:38");
				if (state === "pending300") await recordDecisionState(page, "draft");
				await panel.getByTestId("plan-confirm-checkbox").click();
				await expect(panel.getByTestId("plan-withdraw-confirm-btn")).toBeVisible();
                await page.keyboard.press("Tab");
                await expect(panel.getByTestId("plan-executed-at-input")).toBeFocused();
                await expect(panel.getByTestId("plan-executed-at-input")).toHaveValue("10:13:38");
                await page.keyboard.press("Tab");
                await expect(panel.getByTestId("plan-book-leg-btn")).toBeFocused();
                await snap("two-tabs");
				if (book) {
					const receipt = page.waitForResponse((r) => r.url().endsWith("/book"));
					await panel.getByTestId("plan-book-leg-btn").click();
					expect((await receipt).status()).toBe(200);
					await expect(panel.getByTestId("plan-undo-last-leg-btn")).toBeEnabled();
				}
			}
			await snap("verify");
			if (state === "pending300") await recordDecisionState(page, "confirmed");
			await page.getByRole("button", { name: "批量", exact: true }).click();
			await page.getByLabel("指令预估费率百分比").fill("0");
			for (const sid of ["sell", "smic", "catl", "fund"])
				await page.getByTestId(`signal-batch-check-cash-${sid}`).click();
			const simulate = page.waitForResponse(
				(r) => r.url().endsWith("/batch-simulate") && !r.request().postDataJSON().order_check,
			);
			await page.getByTestId("signals-batch-compare-btn").click();
			const response = await simulate;
			const obj = await response.json();
			proof.push({ state, request: response.request().postDataJSON(), response: obj });
			await testInfo.attach(`case-${state}`, { body: JSON.stringify(proof.at(-1)), contentType: "application/json" });
			expect(obj.data).toMatchObject({ starting_cash: start, full_batch_cash: 72520 });
			const sale = obj.data.leave_one_out_cash_options.find((o: { side: string }) => o.side === "sell");
			expect(sale.can_remove).toBe(without !== null);
			if (without !== null) expect(sale.cash_after_removing).toBe(without);
			await expect(page.getByTestId("shared-zero-cash-axis")).toBeVisible();
			if (state === "pending300") {
				const orderCheck=page.getByTestId("signals-order-check");
				await expect(orderCheck).toContainText("账户估值不完整");
				await expect(orderCheck).toContainText("本次核验未通过");
				await expect(page.getByTestId("signals-batch-panel")).toContainText(/当前范围 ¥72,520.00.*−¥42,760.00/);
				await expect(orderCheck).not.toContainText(/超行业上限|单票风险超预算/);
				await expect(page.getByTestId("signals-basket-export-csv-btn")).toBeDisabled();
				await expect(page.getByTestId("batch-headline")).toContainText("未应用预览 · 试算可用 ¥29,760");
			}
			await snap("batch");
			if (state === "pending300") await recordDecisionState(page, "batch");
			const axis = page.getByTestId("shared-zero-cash-axis");
			const batch = page.getByTestId("signals-batch-panel");
			const fmt = (n: number) =>
				Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
			const first = start - 255348;
			await expect(batch).toContainText("已勾选 4 笔");
			await expect(batch.getByTestId("batch-scope")).toContainText("中芯国际买入 · 试算 1,600 股 × 96.45 = ¥154,320.00");
			await expect(batch).toContainText(`${first < 0 ? "缺口" : "可用"} ¥${fmt(first)}`);
			await expect(batch).toContainText("可用 ¥72,520.00");
			if (without === null) await expect(batch).toContainText("无可移除余量");
			else await expect(batch).toContainText(`预览暂不计入余 ${700 - qty} 股`);
			const singleFill = page.getByTestId("batch-single-fill-strip");
			const whole = singleFill.getByTestId("batch-single-focus-whole");
			await expect(whole).toContainText("韦尔");
			await expect(whole).toContainText("327,868.00");
			await expect(axis.getByTestId("shared-zero-row-buys-first")).toContainText(fmt(first));
			await expect(axis.getByTestId("shared-zero-row-full-batch")).toContainText("72,520.00");
			if (qty === 300 && !book) {
				await expect(batch).toContainText("32,070.00");
				await expect(singleFill.getByTestId("batch-single-focus-leg")).toContainText("285,108.00");
			}
			const zero = await axis
				.locator("[data-zero-x]")
				.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().x));
			expect(zero.length).toBeGreaterThanOrEqual(6);
			expect(Math.max(...zero) - Math.min(...zero)).toBeLessThanOrEqual(1);

			await expect(panel.getByRole("heading").first()).toContainText(qty && !book ? `已成交 ${qty} 股，待登记` : "韦尔");
			await panel.getByTestId("signal-risk-link").click();
			await expect(page.getByTestId("risk-focus")).toContainText("韦尔");
			await expect(page.getByTestId("risk-starting-cash-basis")).toContainText(fmt(start));
			await snap("risk");
			if (state === "pending300") {
				await recordDecisionState(page, "risk");
				const more = page.locator("summary", { hasText: "组合明细" });
				await more.focus();
				await page.keyboard.press("Enter");
				await expect(page.getByTestId("risk-liquidity-holdings")).toBeVisible();
				await expect(page.getByText("激活因子健康（滚动 Rank IC）")).toBeVisible();
				await page.keyboard.press("Enter");
				await expect(page.getByTestId("risk-liquidity-holdings")).toBeHidden();
				await expect(page.getByTestId("risk-starting-cash-basis")).toContainText(fmt(start));
			}
			await page.keyboard.press("Escape");
			const replay = async (kind: string) => {
				await expect(page.getByTestId("signals-layout-split")).toHaveAttribute("data-signals-layout", "batch");
				await expect(panel).toContainText("韦尔");
				if (!book && qty > 0) await expect(panel.getByTestId("plan-executed-at-input")).toHaveValue("10:13:38");
				await expect(batch).toContainText("已勾选 4 笔");
				await expect(page.getByLabel("指令预估费率百分比")).toHaveValue("0");
				await page.getByTestId("signals-batch-compare-btn").click();
				await expect(batch).toContainText(`账本可用 ¥${fmt(start)}`);
				await expect(batch).toContainText("可用 ¥72,520.00");
				await expect(page.getByTestId("batch-headline")).toContainText(fmt(without ?? 72520));
				await snap(kind);
			};
			await replay("return");
			await page.reload({ waitUntil: "networkidle" });
			await replay("refresh");
			if (state === "pending300") {
				const exclude = batch.getByRole("button", { name: /暂不执行余量 · 韦尔股份/ });
				const restore = batch.getByRole("button", { name: /恢复韦尔股份未确认余量/ });
				await exclude.focus();
				await page.keyboard.press("Enter");
				await expect(restore).toBeFocused();
				await expect(batch).toContainText("已暂不计入 400 股");
				await expect(page.getByTestId("batch-headline")).toContainText("当前范围 · 试算可用 ¥29,760");
				await expect(batch).toContainText("按当前范围执行后");
				await expect(batch).not.toContainText("72,520.00");
				await expect(batch).toContainText("当前试算");
				await expect(page.getByTestId("signals-order-check")).toContainText(/本地限制.*暂不执行.*本次尚未核验/);
				await expect(page.getByTestId("signals-order-check")).not.toContainText("账户估值不完整");
				await expect(batch).toContainText("保留已确认 300 股");
				await expect(batch).toContainText("可用 ¥29,760.00");
				await expect(batch).toContainText("缺口 ¥2,310.00");
				await snap("excluded");
				await recordDecisionState(page, "excluded");
				await expect(restore).toBeFocused();
				await page.keyboard.press("Enter");
				await expect(exclude).toBeFocused();
				await expect(batch).toContainText("可用 ¥72,520.00");
				await expect(panel.getByTestId("signal-quantity-headline")).toContainText("已成交 300 股，待登记");
			}
			await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=${account}`, { waitUntil: "networkidle" });
			await expect(page.getByText(`可用现金 ¥${fmt(start)}`, { exact: false }).first()).toBeVisible();
			await snap("ledger");
		}
	});

    test("1. All 17 authoritative routes pass Mist+Carbon Axe with 0 serious/critical violations, retired routes stay 404, and grayscale preserves non-color semantics", async ({
		page,
	}) => {
		test.setTimeout(120_000);
		const browserErrors = captureBrowserErrors(page);
		const httpFailures: string[] = [];
		let measuredPlaceholders = 0;
		page.on("response", (response) => {
			if (response.status() >= 400) {
				httpFailures.push(`${response.status()} ${new URL(response.url()).pathname}`);
			}
		});
		await page.setViewportSize({ width: 1366, height: 820 });

		expect(AUTHORITATIVE_17_ROUTES).toHaveLength(17);
		for (const route of AUTHORITATIVE_17_ROUTES) {
			await page.goto(`${webOrigin}${route.path}`, { waitUntil: "networkidle" });
			await expect(page.locator("#root"), `route ${route.id} rendered`).not.toBeEmpty();
			await expect(page.getByText("Not Found"), `route ${route.id} is not 404`).toHaveCount(0);
			// Every page owns exactly one visible h1 and never skips a heading level.
			const headingAudit = await page.evaluate(() => {
				const visible = (element: Element) => {
					const box = element.getBoundingClientRect();
					return box.width > 1 && box.height > 1;
				};
				const levels = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")]
					.filter(visible)
					.map((element) => Number(element.tagName[1]));
				return {
					h1s: levels.filter((level) => level === 1).length,
					skipped: levels.some((level, index) => level > (levels[index - 1] ?? 0) + 1),
					levels,
				};
			});
			expect(headingAudit.h1s, `route ${route.id} visible h1 count`).toBe(1);
			expect(headingAudit.skipped, `route ${route.id} heading levels ${headingAudit.levels.join(",")}`).toBe(false);
			await expectNoSeriousA11yBothThemes(page);
			measuredPlaceholders += await expectReadablePlaceholdersBothThemes(page);
		}
		// A scan that measured nothing proves nothing: the 17 routes carry placeholder fields.
		expect(measuredPlaceholders, "placeholder fields measured across the 17 routes").toBeGreaterThanOrEqual(6);
		expect(httpFailures, "no HTTP response >= 400 across the 17 routes").toEqual([]);

		// Verify 17-route zero expansion: retired routes remain Not Found
		for (const retired of ["/showcase", "/markets/a-shares", "/research/factors/fx-1", "/portfolio/manual"]) {
			await page.goto(`${webOrigin}${retired}`, { waitUntil: "networkidle" });
			await expect(page.getByText("Not Found")).toBeVisible();
		}

		// Grayscale simulation (T12): tri-state decision glyphs & signed figures keep full text/symbol semantics under grayscale(1)
		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		await page.getByLabel("信号日期").fill("2026-06-05");
		await page.getByLabel("对照 Manual 账户").selectOption("manual-n3-primary");
		await expect(page.getByTestId("signal-plan-execution-panel")).toBeVisible();
		await page.evaluate(() => {
			document.documentElement.style.filter = "grayscale(1)";
		});
		await expect(page.locator("[data-slot='tri-state-decision-glyph']").first()).toBeVisible();
		await expect(page.getByTestId("signal-plan-execution-panel")).toContainText("当前剩余 700 股");
		await page.evaluate(() => {
			document.documentElement.style.filter = "";
		});

		expect(browserErrors).toEqual([]);
	});

	async function openEtfBatch(page: Page, time: "10:05" | "16:00") {
		await page.clock.setFixedTime(new Date(`2026-06-03T${time}:00+08:00`));
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		await page.getByLabel("信号日期").fill("2026-06-03");
		await page.getByLabel("对照 Manual 账户").selectOption("manual-n3-z-orders");
		await page.getByRole("button", { name: "批量", exact: true }).click();
		return page.locator("tr", { hasText: "510300.SH" });
	}

	test("shows the offline ETF reference price at tick precision after close", async ({ page }) => {
		const row = await openEtfBatch(page, "16:00");
		await expect(page.getByRole("columnheader", { name: /参考价（元）/ })).toBeVisible();
		await expect(row.getByText("6.212", { exact: true })).toBeVisible();
	});

	test("rechecks the selected portfolio before each offline ETF file and clipboard", async ({page,context},testInfo)=>{
		await context.grantPermissions(["clipboard-read","clipboard-write"],{origin:webOrigin});
		const row = await openEtfBatch(page, "10:05");
		const etf=page.getByTestId("signal-batch-check-sig-n3-etf");
		const mixed=page.getByTestId("signal-batch-check-sig-n3-over");
		const download=page.getByTestId("signals-basket-export-csv-btn");
		const copy=page.getByTestId("signals-basket-copy-btn");
		const status=page.getByTestId("signals-order-check");
		await expect(download).toBeDisabled();
		// The live quote must not replace the selected order's limit price.
		await expect(page.getByRole("columnheader", { name: /盘中参考（元）/ })).toBeVisible();
		await expect(row.getByText("102.500", { exact: true })).toBeVisible();
		await etf.click();
		await mixed.click();
		await expect(status).toContainText("超预算");
		await expect(download).toBeDisabled();
		await expect(copy).toBeDisabled();
		await testInfo.attach("mixed-rejected",{body:await page.screenshot({animations:"disabled"}),contentType:"image/png"});
        await mixed.click();
        await expect(status).toContainText("已移出");
        await page.getByLabel("指令预估费率百分比").fill("0");
		await expect(status).toContainText("55908.00");
		await expect(status).toContainText("9000 × 6.212");
		const evidence=[];
		for(const format of ["qmt","ptrade","ths","eastmoney"]){
			await page.getByTestId("signals-basket-format-select").selectOption(format);
			const recheck=()=>page.waitForResponse(r=>r.url().endsWith("/signals/batch-simulate") && r.request().postDataJSON()?.order_check);
			const [file,reply]=await Promise.all([page.waitForEvent("download"),recheck(),download.click()]);
			expect(reply.status()).toBe(200);
			const csv=await readFile(await file.path(),"utf8");
			expect(csv.startsWith("\uFEFF")).toBe(true);
			expect(file.suggestedFilename()).toContain(format);
			const cols=csv.split("\n")[1]?.split(",")??[];
			const priceColumn=format==="qmt"||format==="ptrade"?3:4;
			expect(cols[0]).toBe(priceColumn===3?"510300.SH":"510300");
			expect(cols[priceColumn]).toBe("6.212");
			expect(Number(cols[priceColumn-1])*Number(cols[priceColumn])).toBe(55908);
			const [copyReply]=await Promise.all([recheck(),copy.click()]);
			expect(copyReply.status()).toBe(200);
			await expect.poll(()=>page.evaluate(()=>navigator.clipboard.readText())).toBe(csv.slice(1));
			evidence.push({format,csv,request:reply.request().postDataJSON(),receipt:await reply.json()});
			await testInfo.attach(`order-${format}.csv`,{body:csv,contentType:"text/csv"});
		}
        const before=await page.evaluate(()=>navigator.clipboard.readText());
        const paused=barrier();
        const release=barrier();
        await page.route("**/signals/batch-simulate",async(route)=>{
            const response=await route.fetch();
            paused.resolve();
            await release.promise;
            await route.fulfill({response});
        },{times:1});
        await page.getByTestId("signals-basket-format-select").selectOption("qmt");
        const pending=page.waitForResponse(r=>r.url().endsWith("/signals/batch-simulate") && !!r.request().postDataJSON()?.order_check);
        await copy.focus();
        await page.keyboard.press("Enter");
        await paused.promise;
        await page.getByTestId("signals-basket-format-select").selectOption("ths");
        await page.getByTestId("signals-basket-format-select").selectOption("qmt");
        release.resolve();
        await pending;
        await expect(copy).toBeEnabled();
        expect(await page.evaluate(()=>navigator.clipboard.readText())).toEqual(before);
        await testInfo.attach("offline-orders",{body:JSON.stringify(evidence),contentType:"application/json"});
		await testInfo.attach("etf-qualified",{body:await page.screenshot({animations:"disabled"}),contentType:"image/png"});
	});

	test("signal receipt retains PRE_OPEN across risk requests and reload", async ({ page }, testInfo) => {
 await page.setViewportSize({width:1366,height:768});
		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		const planEndpoint = "**/api/v1/portfolio/signal-plans?**";
		await page.route(planEndpoint, async (route) => {
			const response = await route.fetch();
			const json = await response.json();
			const late = json.data.plans.find((plan: { plan_id: string }) => plan.plan_id === "plan-n3-buy-smic");
			if (late) late.updated_at = "2026-06-05T09:00:00Z";
			await route.fulfill({ response, json });
		});
		await page.getByTestId("query-clock-pill").click();
		await page.getByTestId("query-clock-date-input").fill("2026-06-05");
		await page.getByTestId("query-clock-phase-PRE_OPEN").click();
		await expect(page.getByTestId("query-clock-pill")).toContainText("历史 2026-06-05 · 盘前");
		await page.keyboard.press("Escape");
		await page.getByLabel("对照 Manual 账户").selectOption("manual-n3-primary");
		await page.locator("tr", { hasText: "688981.SH" }).first().click();
		const panel = page.getByTestId("signal-plan-execution-panel");
		const link = panel.getByRole("link", { name: /同一起点对比/ });
		await expect(page.getByText(/无法核对该时点的历史计划版本/)).toBeVisible();
		await expect(link).toHaveCount(0);
		await page.unroute(planEndpoint);
		await page.getByRole("button", { name: "重新读取账户与计划" }).click();
		await expect(link).toHaveAttribute("href", /plan_id=plan-n3-buy-smic/);
		const receipt = new URL(await link.evaluate((a: HTMLAnchorElement) => a.href));
		expect(receipt.searchParams.get("basis_close_date")).toBe("2026-06-04");
		expect(receipt.searchParams.get("phase")).toBe("PRE_OPEN");
		const generation = receipt.searchParams.get("lake_generation_id");
		expect(generation).toMatch(/^[0-9]+$/);
		for (const step of ["open", "reload"]) {
			const overview = page.waitForResponse(
				(res) => res.url().includes("/portfolio/risk/overview?") && res.url().includes("manual-n3-primary"),
			);
			const simulation = page.waitForResponse((res) => res.url().endsWith("/portfolio/signals/batch-simulate"));
			if (step === "open") await link.click();
			else await page.reload();
			const risk = await overview;
			const result = await simulation;
			const request = result.request().postDataJSON();
			const response = await result.json();
			const clock = { as_of_date: "2026-06-05", phase: "PRE_OPEN", lake_generation_id: Number(generation) };
			const matchingOrigin = (sample: typeof clock) =>
				sample.phase === receipt.searchParams.get("phase") &&
				sample.as_of_date === clock.as_of_date &&
				sample.lake_generation_id === clock.lake_generation_id;
			expect(matchingOrigin(request)).toBe(true);
			expect(new URL(risk.url()).searchParams.get("phase")).toBe("PRE_OPEN");
			expect((await risk.json()).data).toMatchObject({ ...clock, available_cash_cny: 208000 });
			expect(request).toMatchObject({ ...clock, focus_plan_id: "plan-n3-buy-smic", account_id: "manual-n3-primary" });
			expect(response.data).toMatchObject({ ...clock, starting_cash: 208000, full_batch_cash: 188872 });
			await expect(page.getByTestId("risk-scenario-this-leg")).toContainText("188,872");
            await testInfo.attach(`risk-valued-${step}`,{body:JSON.stringify(response.data),contentType:"application/json"});
            await testInfo.attach(`risk-valued-${step}`,{body:await page.screenshot(),contentType:"image/png"});
            expect(response.data.is_valuation_complete).toBe(true);
            await expect(page.getByTestId("risk-scenario-this-leg")).toContainText("电子拟占 7.7%");
            await page.evaluate(async()=>{await document.fonts.ready;});
            const heights=await page.locator('[data-slot="split-pane-left"]').evaluate(e=>[e.scrollHeight,e.clientHeight] as const);
            await testInfo.attach(`risk-valued-metrics-${step}`,{body:JSON.stringify(heights),contentType:"application/json"});
            expect(heights[0]/heights[1]).toBeLessThanOrEqual(1.25);
			await expect(page.getByTestId("risk-basis-revaluation-banner")).toContainText(
				"依据 2026-06-04 收盘 · 信号 2026-06-05 · 最早执行 2026-06-05",
			);
			await testInfo.attach(`pre-open-${step}`, {
				body: JSON.stringify({ request, response }),
				contentType: "application/json",
			});
			if (step === "reload") {
				const postRequest = { ...request, phase: "POST_CLOSE" };
				expect(matchingOrigin(postRequest), "a POST_CLOSE simulation must fail the PRE_OPEN receipt").toBe(false);
				const postResult = await page.request.post(result.url(), { data: postRequest });
				expect(postResult.ok()).toBeTruthy();
				const postResponse = await postResult.json();
				expect(postResponse.data).toMatchObject({
					...clock,
					phase: "POST_CLOSE",
					starting_cash: 208000,
					full_batch_cash: 188872,
				});
				expect(matchingOrigin(postResponse.data)).toBe(false);
				expect(matchingOrigin(response.data)).toBe(true);
				await testInfo.attach("post-close-control", {
					body: JSON.stringify({ request: postRequest, response: postResponse }),
					contentType: "application/json",
				});
			}
		}
	});

    test("Today opens the dated queue and preserves both signal returns through risk and comparison",async({page},testInfo)=>{
        test.setTimeout(100_000);
        const errors=captureBrowserErrors(page);
        await page.setViewportSize({width:1366,height:768});
        await page.clock.setFixedTime(new Date("2026-12-26T08:00:00Z"));
        await page.addInitScript(()=>localStorage.setItem("ditto-ui-prefs",JSON.stringify({state:{defaultHomeAccount:"manual-n3-primary"},version:3})));
        const traces:unknown[]=[];
        for (const entry of ["today-signal-badge","today-primary-signals"]) {
            // The simulated workstation date may differ from the server clock across midnight.
            const health=page.waitForResponse(r=>r.request().method()==="GET" && new URL(r.url()).pathname==="/api/v1/system/data-health");
            await page.goto(webOrigin,{waitUntil:"networkidle"});
            const response=await health;
            expect(response.ok()).toBe(true);
            const {as_of_date,phase}=(await response.json()).data.current_clock;
            expect(await page.evaluate(()=>new Date().toISOString().slice(0,10))).toBe("2026-12-26");
            expect(as_of_date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
            expect(["PRE_OPEN","POST_CLOSE"]).toContain(phase);
            await expect(page.getByTestId("today-signals-body")).toHaveCount(0);
            const action=page.getByTestId(entry);
            await expect(action).toBeVisible();
            const href=await action.getAttribute("href");
            expect(href).toContain("account_id=manual-n3-primary");
            expect(href).toContain("signal_date=2026-06-05");
            expect(href).toContain("queue_count=2");
            expect(href).toContain("plan_id=plan-n3-exit-700");
            expect(href).toMatch(/plan_version=[1-9]/);
            expect(href).toContain("lake_generation_id=");
            expect(href).toContain(`as_of_date=${as_of_date}`);
            expect(href).toContain(`phase=${phase}`);
            await action.focus();
            await page.keyboard.press("Enter");
            await expect(page.getByLabel("信号日期")).toHaveValue("2026-06-05");
            await expect(page.getByLabel("对照 Manual 账户")).toHaveValue("manual-n3-primary");
            for(const id of ["sig-n3-buy-smic","sig-n3-exit-700"]) await expect(page.locator(`[data-row-key="${id}"]`)).toBeVisible();
            traces.push({entry,href,as_of_date,phase,rows:await page.locator("[data-row-key]").evaluateAll(rows=>rows.map(r=>r.getAttribute("data-row-key")))});
            await page.keyboard.press("Escape");
            await expect(action).toBeFocused();
            if(entry==="today-primary-signals") await page.keyboard.press("Enter");
        }
        const panel=page.getByTestId("signal-plan-execution-panel");
        const link=page.getByTestId("signal-risk-link");
        const compare=page.getByTestId("risk-compare-basket");
        const route=async(method:string,label:string)=>{
            if(method==="esc")await page.keyboard.press("Escape");
            else if(method==="browser")await page.goBack();
            else await page.getByRole("link",{name:label}).click();
        };
        await page.getByTestId("signals-strategy-filter").selectOption("strat-n3-alpha");
        const smic=page.locator('[data-row-key="sig-n3-buy-smic"]');
        const openChart=smic.getByRole("link",{name:"看图"});
        const smicCheck=page.getByTestId("signal-batch-check-sig-n3-buy-smic");
        await smicCheck.click();
        await expect(smicCheck).toBeChecked();
        for(const back of ["esc","browser","quick"]){
          await smic.click();
          await expect(panel).toContainText("688981");
          if(back==="quick"){
              await smic.focus();
              await page.keyboard.press("Space");
              await page.getByTestId("quick-chart-expand").click();
          }else await openChart.click();
          await expect(page.getByTestId("chart-decision-rail")).toHaveAttribute("data-object-mode","today_plan");
          await expect(page.getByTestId("chart-review-plan")).toHaveAttribute("href",/sig-n3-buy-smic/);
          await route(back==="quick"?"esc":back,"");
          await expect(openChart).toBeFocused();
          await expect(smicCheck).toBeChecked();
          await expect(panel).toContainText("688981");
          await expect(page.getByTestId("signals-strategy-filter")).toHaveValue("strat-n3-alpha");
          await expect(page).toHaveURL(/signal_id=sig-n3-buy-smic/);
          traces.push({back,chartOrigin:page.url()});
        }
        await panel.getByLabel("替代止损申报价").fill("83.14");
        await panel.getByRole("button",{name:"按替代止损复算"}).click();
        await expect(panel).toContainText("替代止损 ¥83.14");
        for(const [id,code,quantity,method] of [
            ["sig-n3-buy-smic","688981","200","esc"],
            ["sig-n3-exit-700","600519","300","button"],
            ["sig-n3-buy-smic","688981","200","browser"]
        ] as const) {
            const row=page.locator(`[data-row-key="${id}"]`);
            await row.click();
            await expect(panel).toContainText(code);
            if (method === "esc") {
                const shares = panel.getByLabel("本笔成交股数");
                await shares.fill("201");
                await expect(shares).toHaveAttribute("aria-invalid", "true");
                await expect(link).toHaveCount(0);
                await expect(panel.getByTestId("plan-confirm-checkbox")).toBeDisabled();
            }
            await panel.getByLabel("本笔成交股数").fill(quantity);
            await link.focus();
            const pane=page.locator('[data-slot="split-pane-right"]');
            const top=await pane.evaluate(el=>el.scrollTop);
            await page.keyboard.press("Enter");
            await expect(compare).toBeVisible();
            const risk=page.url();
            if(method==="esc"){
                await expect(page.getByTestId("risk-scenario-this-leg")).toBeVisible();
                await page.evaluate(async()=>{await document.fonts.ready;});
                await expect(page.getByTestId("risk-focus")).toContainText(/中芯国际.*买入 200 股/);
                const metrics=await page.locator('[data-slot="split-pane-left"]').evaluate(e=>[e.scrollHeight,e.clientHeight] as const);
                await expect(page.getByTestId("risk-scenario-this-leg")).toContainText("行业权重待核");
                const limits=page.getByRole("region",{name:"组合硬约束核查表"});
                await expect(limits).toContainText("估值待核");
                await expect(limits).not.toContainText(/可控|均衡|常态/);
                await testInfo.attach("risk-plan",{body:await page.screenshot(),contentType:"image/png"});
                await testInfo.attach("risk-metrics",{body:JSON.stringify(metrics),contentType:"application/json"});
                expect(metrics[0]/metrics[1]).toBeLessThanOrEqual(1.25);
            }
            await compare.focus();
            await page.keyboard.press("Enter");
            await expect(page.getByTestId("signals-layout-split")).toHaveAttribute("data-signals-layout","batch");
            await expect(panel).toContainText(code);
            await expect(page.getByTestId("signals-strategy-filter")).toHaveValue("strat-n3-alpha");
            await expect(smicCheck).toBeChecked();
            await expect(page.getByTestId("batch-scope")).toHaveText("勾选范围 · 中芯国际买入");
            if(code==="600519"){
                await expect(panel.getByRole("heading").first()).toContainText(/贵州茅台.*卖出/);
                await testInfo.attach("focus-not-checked",{body:await page.screenshot(),contentType:"image/png"});
            }
            if(code==="688981")await expect(panel).toContainText("替代止损 ¥83.14");
            const comparison=page.waitForRequest(r=>r.method()==="POST"&&r.url().includes("/batch-simulate")&&!r.postDataJSON().order_check);
            await page.getByTestId("signals-batch-compare-btn").click();
            const calculation=(await comparison).postDataJSON();
            expect(calculation.items).toHaveLength(1);
            expect(calculation.items[0]).toMatchObject({plan_id:"plan-n3-buy-smic"});
            expect(Number(calculation.items[0].stop_price)).toBe(83.125);
            expect(Number(calculation.items[0].proposed_stop)).toBe(83.14);
            await expect(page.getByTestId("shared-zero-cash-axis")).toBeVisible();
            traces.push({id,method,calculation});
            const batch=page.url();
            if(method==="browser"){
                await page.clock.setFixedTime(new Date("2026-12-26T08:10:00Z"));
                await page.reload();
            }
            await expect(page.getByRole("link",{name:"返回组合风险"})).toBeVisible();
            await route(method,"返回组合风险");
            await expect(compare).toBeFocused();
            await route(method,"返回来源页");
            await expect(link).toBeFocused();
            await expect(panel).toContainText(code);
            await expect(panel.getByLabel("本笔成交股数")).toHaveValue(quantity);
            if(code==="688981")await expect(panel).toContainText("替代止损 ¥83.14");
            await expect(smicCheck).toBeChecked();
            await expect(page.getByTestId("signals-layout-split")).toHaveAttribute("data-signals-layout","verify");
            await expect(page.getByTestId("signals-strategy-filter")).toHaveValue("strat-n3-alpha");
            await expect.poll(()=>pane.evaluate(el=>el.scrollTop)).toBe(top);
            traces.push({id,quantity,method,risk,batch,result:page.url(),top,at:await page.evaluate(()=>new Date().toISOString())});
            await testInfo.attach(`return-${method}`,{body:await page.screenshot(),contentType:"image/png"});
        }
        await testInfo.attach("dated-returns",{body:JSON.stringify(traces),contentType:"application/json"});
        const expired=new URL(page.url());
        expired.searchParams.set("plan_version","9999");
        await page.goto(expired.href);
        await expect(page.getByTestId("signal-receipt-changed")).toContainText("版本");
        await expect(panel).toHaveCount(0);
        await expect(page.locator('[data-row-key="sig-n3-exit-700"]')).toBeVisible();
        expect(errors).toEqual([]);
    });

    test("2. Stage N3A (T01-T03 + T11): Multi-fill conservation & immutable reversal undo, 7-view sync, batch what-if leave-one-out, 3-mode veto preview, 4dp 1R 0px price input stability & Accounts 4 independent drafts", async ({
		page,
	}, testInfo) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		await page.getByLabel("信号日期").fill("2026-06-05");
		await page.getByLabel("对照 Manual 账户").selectOption("manual-n3-primary");

		const execPanel = page.getByTestId("signal-plan-execution-panel");
		await expect(execPanel).toBeVisible();
		await expect(execPanel).toContainText("当前剩余 700 股");

		const riskLink = execPanel.getByRole("link", { name: /同一起点对比/ });
		await expect(riskLink).toHaveAttribute("href", /basis_close_date=2026-06-04/);
		await expect(riskLink).toHaveAttribute("href", /earliest_executable_date=2026-06-05/);
		await expect(riskLink).toHaveAttribute("href", /lake_generation_id=[0-9]+/);

		// 3 V15 semantic task modes (verify -> browse -> batch -> verify)
		const layoutSplit = page.getByTestId("signals-layout-split");
		await expect(layoutSplit).toHaveAttribute("data-signals-layout", "verify");
		await page.getByTestId("signals-mode-browse").click();
		await expect(layoutSplit).toHaveAttribute("data-signals-layout", "browse");
		await page.getByTestId("signals-mode-batch").click();
		await expect(layoutSplit).toHaveAttribute("data-signals-layout", "batch");
		await page.getByTestId("signals-mode-verify").click();
		await expect(layoutSplit).toHaveAttribute("data-signals-layout", "verify");

		// Draft 300 shares first -> confirm -> verify confirmation isolation & Batch leave-one-out on remaining 400 ONLY!
		await execPanel.getByLabel("本笔成交股数").fill("300");
		await expect(execPanel).toContainText("若登记本笔草稿后余 400 股");
		await expect(execPanel.getByTestId("plan-whole-veto-btn")).toBeVisible();
		await expect(execPanel.getByTestId("plan-1r-resize-btn")).toBeVisible();

		await execPanel.getByTestId("plan-executed-at-input").fill("10:10:00");
		const confirmCb = execPanel.getByTestId("plan-confirm-checkbox");
		await confirmCb.click();

		// Confirmation isolation: whole-plan veto & 1R resize disappear immediately; withdraw-confirm appears
		await expect(execPanel.getByTestId("plan-whole-veto-btn")).toHaveCount(0);
		await expect(execPanel.getByTestId("plan-1r-resize-btn")).toHaveCount(0);
		await expect(execPanel.getByTestId("plan-withdraw-confirm-btn")).toContainText("撤回本笔确认");

		// Muscle-memory Tab flow: confirm checkbox -> 1x Tab executed_at -> 1x Tab primary book button
		await page.keyboard.press("Tab");
		await expect(execPanel.getByTestId("plan-executed-at-input")).toBeFocused();
		await page.keyboard.press("Tab");
		const bookBtn = execPanel.getByTestId("plan-book-leg-btn");
		await expect(bookBtn).toBeFocused();
		await expect(bookBtn).toContainText("登记贵州卖出 300 股");

		// Batch what-if with confirmed 300 fixed + leave-one-out removing ONLY remaining 400 shares on SharedZeroCashAxis
		await page.getByRole("button", { name: "批量", exact: true }).click();
		await page.getByTestId("signal-batch-check-sig-n3-exit-700").click();
		await page.getByTestId("signals-batch-compare-btn").click();
		await expect(page.getByTestId("shared-zero-cash-axis")).toBeVisible();
		const batchPanel = page.getByTestId("signals-batch-panel");
		await expect(batchPanel).toContainText("未重算");
		await expect(batchPanel).toContainText(/固定已确认|已确认 300 股/);
		await expect(batchPanel).toContainText("400 股");

		await expect(batchPanel).toContainText("226,000.00");
		// 3-mode veto preview: BUY SMIC is NOT in batch -> mode="not_in_batch" & batch cash delta = ¥0.00
		await page.getByTestId("signal-veto-btn-sig-n3-buy-smic").click();
		const vetoPreview = page.getByTestId("signal-veto-preview-box");
		await expect(vetoPreview).toHaveAttribute("data-veto-mode", "not_in_batch");
		await expect(vetoPreview).toContainText("批量现金变化 ¥0.00");
		await page.keyboard.press("Escape");

		// Hold an actual version-2 response while version 3 is committed and rendered.
		const held = barrier();
		const release = barrier();
		const drained = barrier();
		await page.route(
			"**/portfolio/signals/batch-simulate",
			async (route) => {
				const response = await route.fetch();
				expect(response.status()).toBe(200);
				held.resolve();
				await release.promise;
				await route.fulfill({ response });
				drained.resolve();
			},
			{ times: 1 },
		);
		await testInfo.attach("confirmed-300", { body: await batchPanel.screenshot(), contentType: "image/png" });
		// Switch selection back to 600519.SH (which has confirmed 300 shares pending)
		await page.locator("tr", { hasText: "600519.SH" }).first().click();

		await held.promise;
		// Withdraw confirmation (draft-only, zero ledger writes) -> whole-veto returns -> verify in_batch veto & unveto restore
		await execPanel.getByTestId("plan-withdraw-confirm-btn").click();
		await expect(execPanel.getByTestId("plan-whole-veto-btn")).toBeVisible();

		await expect(batchPanel).toContainText("208,000.00");
		await testInfo.attach("withdrawn", { body: await batchPanel.screenshot(), contentType: "image/png" });
		release.resolve();
		await drained.promise;
		await recordDecisionState(page, "withdrawn-batch");
		const capital = page.getByLabel("总资金", { exact: true });
		await expect(capital).toBeHidden();
		await execPanel.getByTestId("plan-1r-resize-btn").click();
		const resize = page.locator("summary", { hasText: "展开 1R 头寸试算器" });
		await expect(resize).toBeFocused();
		await page.keyboard.press("Tab");
		await expect(capital).toBeFocused();
		await expect(capital).toBeInViewport();
		await resize.click();
		await expect(capital).toBeHidden();
		await testInfo.attach("late-confirmation", { body: await batchPanel.screenshot(), contentType: "image/png" });
		await expect(batchPanel).toContainText("208,000.00");
		await expect(batchPanel).not.toContainText("226,000.00");
		await expect(batchPanel).toContainText("250,000.00");
		await expect(batchPanel).toContainText("700 股");
		await page.getByRole("button", { name: "核对", exact: true }).click();
		await expect(execPanel.getByTestId("plan-whole-veto-btn")).toBeVisible();
		await recordDecisionState(page, "withdrawn");
		await page.getByRole("button", { name: "批量", exact: true }).click();
		await expect(page.getByTestId("signal-batch-check-sig-n3-exit-700")).toBeChecked();
		await page.getByTestId("signals-batch-compare-btn").click();
		await expect(batchPanel).toContainText("208,000.00");
		await page.getByTestId("signal-veto-btn-sig-n3-exit-700").click();
		await expect(page.getByTestId("signal-veto-preview-box")).toHaveAttribute("data-veto-mode", "in_batch");
		await page.getByTestId("signal-veto-submit").click();
		await expect(page.getByTestId("signal-unveto-btn-sig-n3-exit-700")).toBeVisible();
		await expect(page.getByTestId("signal-batch-check-sig-n3-exit-700")).not.toBeChecked();
		await page.getByTestId("signal-unveto-btn-sig-n3-exit-700").click();
		await expect(page.getByTestId("signal-batch-check-sig-n3-exit-700")).toBeChecked();

		// Multi-fill leg #1 (400 @ 10:15:00) -> book -> leg #2 (200 @ 10:40:00) -> undo leg #2 via immutable reversal!
		await execPanel.getByLabel("本笔成交股数").fill("400");
		await execPanel.getByTestId("plan-executed-at-input").fill("10:10:00");
		await execPanel.getByTestId("plan-confirm-checkbox").click();
		await expect(bookBtn).toBeEnabled();
		await execPanel.getByTestId("plan-executed-at-input").fill("10:15:00");
		const booked = page.waitForResponse((res) => res.url().endsWith("/book"));
		await bookBtn.click();
		const bookedResponse = await booked;
		expect(bookedResponse.request().postDataJSON()).toMatchObject({ executed_at: "10:15:00" });
		expect((await bookedResponse.json()).data.plan.legs[0]).toMatchObject({ shares: 400, executed_at: "10:15:00" });
		await expect(execPanel).toContainText("当前剩余 300 股");
		await expect(execPanel).toContainText("已登记 400 / 700 股 · 余 300 股");
		await expect(execPanel).toContainText("10:15:00");

		await execPanel.getByLabel("本笔成交股数").fill("200");
		await expect(execPanel).toContainText("若登记本笔草稿后余 100 股");
		await execPanel.getByTestId("plan-executed-at-input").fill("10:40:00");
		await execPanel.getByTestId("plan-confirm-checkbox").click();
		// Locked while confirmed_pending exists
		await expect(execPanel.getByTestId("plan-undo-last-leg-btn")).toBeDisabled();
		await bookBtn.click();
		await expect(execPanel).toContainText("当前剩余 100 股");

		const undoBtn = execPanel.getByTestId("plan-undo-last-leg-btn");
		await expect(undoBtn).toContainText("撤销第 2 笔登记");
		await expect(undoBtn).toBeEnabled();
		await undoBtn.click();

		// Restored draft = 200 shares @ 10:40:00, back to 400 booked / 300 remaining, leg #1 10:15:00 preserved
		await expect(execPanel).toContainText("当前剩余 300 股");
		await expect(execPanel.getByLabel("本笔成交股数")).toHaveValue("200");
		await expect(execPanel).toContainText("10:15:00");
		await expect(execPanel).toContainText("已冲正");

		// Verify real immutable reversal event appended in Manual SQLite ledger
		const ledgerRes = await page.request.get(
			`${apiOrigin}/api/v1/portfolio/accounts/manual-n3-primary/ledger?as_of_date=2026-06-05`,
			{ headers: API_HEADERS },
		);
		expect(ledgerRes.status()).toBe(200);
		const ledgerEvents = (await ledgerRes.json()).data.events as Array<{ reverses_event_id: string | null }>;
		expect(ledgerEvents.some((e) => Boolean(e.reverses_event_id))).toBe(true);

		// 4dp 1R ratio (1.0012% -> 0.9980%) + EXACT 0px Chromium bounding-box stability on price input!
		await page.getByTestId("ditto-table-row").nth(1).click();
        const riskReadout = page.getByTestId("plan-1r-ratio-4dp");
        // December is beyond the fixture's last quote. An unmarked cost
        // ledger can still record fills, but supplies no 1R denominator.
        await expect(riskReadout).toContainText("单票 1R：—");
        await expect(page.getByText(/账户估值不全/)).toBeAttached();
        const executionClock=await page.request.post(`${apiOrigin}/__fixture__/execution-session?current=true`);
        expect(await executionClock.json()).toEqual({session:"2026-06-05"});
        const valued=page.waitForResponse(r=>r.url().includes("/manual-n3-primary/ledger") && r.url().includes("mark_to_market=true") && r.url().includes("as_of_date=2026-06-05"),{timeout:15000});
        await page.goto(`${webOrigin}/portfolio/signals`, {waitUntil:"networkidle"});
        await page.getByLabel("信号日期").fill("2026-06-05");
        await page.getByLabel("对照 Manual 账户").selectOption("manual-n3-primary");
        const equity=(await (await valued).json()).data.snapshot;
        expect(equity.valuation_complete).toBe(true);
        expect(Number(equity.total_value)).toBe(250000);
        await page.getByTestId("ditto-table-row").nth(1).click();
		await expect(riskReadout).toContainText("1.0012%");
		await expect(riskReadout).toContainText("超预算");

		const priceInput = page.getByTestId("plan-draft-price-input");
		await priceInput.scrollIntoViewIfNeeded();
		const boxBefore = await priceInput.boundingBox();
		expect(boxBefore).not.toBeNull();
		await priceInput.fill("95.60");
		await expect(riskReadout).toContainText("0.9980%");
		await expect(riskReadout).not.toContainText("超预算");
		const boxAfter = await priceInput.boundingBox();
		expect(boxAfter).not.toBeNull();
		expect(Math.abs(boxAfter!.x - boxBefore!.x)).toBeLessThanOrEqual(0.5);
		expect(Math.abs(boxAfter!.y - boxBefore!.y)).toBeLessThanOrEqual(0.5);

		// Verify Risk same-origin comparison (含已登记 + 互斥 本笔 vs 整笔 + 未重算)
		await page.goto(
			`${webOrigin}/portfolio/risk?account_id=manual-n3-primary&plan_id=plan-n3-exit-700&shares=200&price=60.5`,
			{ waitUntil: "networkidle" },
		);
		const sameOrigin = page.getByTestId("risk-same-origin-section");
		await expect(sameOrigin).toContainText("已登记 400 / 700 股 · 余 300 股");
		await expect(page.getByTestId("risk-starting-cash-basis")).toContainText("含已登记");
		await expect(page.getByTestId("risk-mutually-exclusive-compare")).toContainText("互斥");
		await expect(page.getByTestId("risk-uncomputed-honesty-badges")).toContainText("VaR：未重算");

		// Accounts 4 independent directional drafts + cross-page overwrite guard + 7-view position progress sync
		await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=manual-n3-primary`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByTestId(`manual-position-plan-progress-${MAOTAI_ID}`)).toContainText(
			"已登记 400 / 700 股 · 余 300 股",
		);

		await page.getByLabel("数量").fill("500");
		await page.getByLabel("价格").fill("60.50");
		await page.getByLabel("备注").fill("买单草稿-茅台");

		await page.getByTestId("manual-draft-tab-sell").click();
		await expect(page.getByLabel("数量")).toHaveValue("");
		await page.getByLabel("数量").fill("300");
		await page.getByLabel("备注").fill("卖单草稿-减仓");

		await page.getByTestId("manual-draft-tab-deposit").click();
		await page.getByLabel("总额").fill("50000");
		await page.getByLabel("备注").fill("银证转入草稿");

		await page.getByTestId("manual-draft-tab-withdraw").click();
		await page.getByLabel("总额").fill("12000");
		await page.getByLabel("备注").fill("银证转出草稿");

		// Cycle back across all 4 tabs -> 100% preserved
		await page.getByTestId("manual-draft-tab-buy").click();
		await expect(page.getByLabel("数量")).toHaveValue("500");
		await expect(page.getByLabel("备注")).toHaveValue("买单草稿-茅台");
		await page.getByTestId("manual-draft-tab-sell").click();
		await expect(page.getByLabel("数量")).toHaveValue("300");
		await expect(page.getByLabel("备注")).toHaveValue("卖单草稿-减仓");
		await page.getByTestId("manual-draft-tab-deposit").click();
		await expect(page.getByLabel("总额")).toHaveValue("50000");
		await page.getByTestId("manual-draft-tab-withdraw").click();
		await expect(page.getByLabel("总额")).toHaveValue("12000");

		// Real SPA cross-page incoming plan draft (Accounts -> Command Palette -> Instrument Chart -> existing-plan Manual draft)
		// arriving onto populated BUY draft -> overwrite guard asks "替换为新标的" / "保留原稿" without losing draft
		await page.getByTestId("manual-draft-tab-buy").click();
		await page.getByRole("button", { name: "打开全局命令" }).click();
		const paletteDialog = page.getByRole("dialog");
		await expect(paletteDialog).toBeVisible();
		await paletteDialog.locator("input").first().fill("688981");
		await paletteDialog.getByText("中芯国际").first().click();
		await expect(page).toHaveURL(/\/instruments\/100002/);
		await expect(page.getByTestId("query-clock-pill")).toContainText("2026-06-05");
		const draftLink = page.getByTestId("chart-transfer-manual-draft");
		await expect(draftLink).toBeVisible();
		await draftLink.click();
		await expect(page).toHaveURL(/\/portfolio\/accounts/);
		const openPrimaryAccountBtn = page.getByRole("button", { name: "打开 主实盘账户" });
		if (await openPrimaryAccountBtn.isVisible({ timeout: 2_000 }).catch(() => false)) {
			await openPrimaryAccountBtn.click();
		}
		const guard = page.getByTestId("manual-draft-overwrite-guard");
		await expect(guard).toBeVisible();
		await expect(guard).toContainText("替换为新标的");
		await expect(guard).toContainText("保留原稿");
		await guard.getByTestId("manual-draft-keep-btn").click();
		await expect(guard).toHaveCount(0);
		await expect(page.getByLabel("备注")).toHaveValue("买单草稿-茅台");
        const restoredClock=await page.request.post(`${apiOrigin}/__fixture__/execution-session?current=false`);
        expect(await restoredClock.json()).toEqual({session:"2026-12-27"});

        expect(browserErrors).toEqual([]);
	});

	test("a stale withdrawal never clears the other tab's replacement", async ({ page, context }, testInfo) => {
		const second = await context.newPage();
		const panel = page.getByTestId("signal-plan-execution-panel");
		const replacement = second.getByTestId("signal-plan-execution-panel");
		for (const tab of [page, second]) {
			await tab.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
			await tab.getByLabel("信号日期").fill("2026-06-05");
			await tab.getByLabel("对照 Manual 账户").selectOption("manual-n3-primary");
			const editor = tab.getByTestId("signal-plan-execution-panel");
			await expect(editor).toContainText("已登记 400 / 700 股");
			if (tab === page) {
				await editor.getByLabel("本笔成交股数").fill("300");
				await editor.getByTestId("plan-executed-at-input").fill("10:10:00");
				await editor.getByTestId("plan-confirm-checkbox").click();
			}
			await expect(editor.getByTestId("plan-book-leg-btn")).toContainText("300 股");
		}
		await replacement.getByTestId("plan-withdraw-confirm-btn").click();
		await replacement.getByLabel("本笔成交股数").fill("200");
		await replacement.getByTestId("plan-confirm-checkbox").click();
		await expect(replacement.getByTestId("plan-book-leg-btn")).toContainText("200 股");
		const conflict = page.waitForResponse((res) => res.url().endsWith("/withdraw-confirm"));
		await panel.getByTestId("plan-withdraw-confirm-btn").click();
		expect((await conflict).status()).toBe(409);
		await expect(panel).toContainText("计划已冲突");
		await expect(panel.getByRole("alert")).toContainText("300 股");
		await testInfo.attach("old-tab-conflict", { body: await panel.screenshot(), contentType: "image/png" });
		await panel.getByText("重新核对计划").click();
		await expect(panel.getByTestId("plan-book-leg-btn")).toContainText("200 股");
		await second.reload();
		await second.getByLabel("信号日期").fill("2026-06-05");
		await second.getByLabel("对照 Manual 账户").selectOption("manual-n3-primary");
		await expect(replacement.getByTestId("plan-book-leg-btn")).toContainText("200 股");
		await expect(replacement).toContainText("已登记 400 / 700 股");
		await testInfo.attach("new-tab-reopened", { body: await replacement.screenshot(), contentType: "image/png" });
        const finalWithdrawal = second.waitForResponse(response => response.url().endsWith("/withdraw-confirm"));
        await replacement.getByTestId("plan-withdraw-confirm-btn").click();
        expect((await finalWithdrawal).status()).toBe(200);
        await expect(replacement.getByTestId("plan-withdraw-confirm-btn")).toHaveCount(0);
        await expect(replacement.getByTestId("plan-stop-remaining-btn")).toBeEnabled();
        await expect(replacement).toContainText("已登记 400 / 700 股");
        await expect(replacement.getByLabel("本笔成交股数")).toHaveValue("200");
        await expect(replacement.getByTestId("plan-whole-veto-btn")).toHaveCount(0);
        await expect(second.getByTestId("signal-veto-btn-sig-n3-exit-700")).toHaveCount(0);
		await second.close();
	});

	test("3. Stage N3B (T04-T05 + T11): /markets/calendar 3-source & personal CRUD reload, SQLite Watchlist persistence, Screener RankCrossingPlot locked K1/K2 bounding-box, Chart dual-object switch & Focus Mode F + Esc unwind", async ({
		page,
	},testInfo) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		// 1. /markets/calendar: 3-source events + active vs exited holding + synced 400/700 exit progress + personal event CRUD across reload
		await page.goto(`${webOrigin}/markets/calendar?month=2026-06&account_id=manual-n3-primary`, {
			waitUntil: "networkidle",
		});
		const eventList = page.getByRole("region", { name: "即将到来事件倒计时清单" });
		await expect(eventList).toContainText("贵州茅台");
		await expect(eventList).toContainText("已登记 400 / 700 股 · 余 300 股");
		await expect(eventList).toContainText("宁德时代");
		await expect(eventList).toContainText("已退出 · 警示已解除");

		// N3-3: category filters ("解禁" / "宏观") map to real backend categories (never return 0 on valid data)
		const categoryGroup = page.getByRole("group", { name: "事件类别筛选" });
		await categoryGroup.getByRole("button", { name: "解禁", exact: true }).click();
		await expect(eventList).toContainText("宁德时代");
		await expect(eventList).toContainText("解禁占比");
		await categoryGroup.getByRole("button", { name: "宏观", exact: true }).click();
		await expect(eventList).toContainText(/LPR|CPI|PMI|FOMC|休市|宏观/);
		await categoryGroup.getByRole("button", { name: "全部", exact: true }).click();

		// Personal event Create -> Reload -> Edit -> Reload -> Delete -> Reload (via V15 drawer)
		await page.getByTestId("calendar-open-personal-drawer").click();
		await page.getByLabel("个人事件日期").fill("2026-06-25");
		await page.getByLabel("事件标题").fill("N3B 调仓复查日");
		await page.getByLabel("事件备注").fill("核对半导体止损位");
		await page.getByTestId("calendar-personal-submit").click();
		await expect(eventList).toContainText("N3B 调仓复查日");

		await page.reload({ waitUntil: "networkidle" });
		await expect(eventList).toContainText("N3B 调仓复查日");

		const editableCard = eventList.locator("[data-event-editable='true']", { hasText: "N3B 调仓复查日" }).first();
		await editableCard.getByRole("button", { name: "编辑" }).click();
		await page.getByLabel("事件标题").fill("N3B 调仓复查日（已修订）");
		await page.getByTestId("calendar-personal-submit").click();
		await expect(eventList).toContainText("N3B 调仓复查日（已修订）");

		await page.reload({ waitUntil: "networkidle" });
		await expect(eventList).toContainText("N3B 调仓复查日（已修订）");

		const updatedCard = eventList
			.locator("[data-event-editable='true']", { hasText: "N3B 调仓复查日（已修订）" })
			.first();
		await updatedCard.getByRole("button", { name: "删除" }).click();
		await updatedCard.getByRole("button", { name: "确认删除" }).click();
		await expect(eventList).not.toContainText("N3B 调仓复查日（已修订）");
		await page.reload({ waitUntil: "networkidle" });
		await expect(eventList).not.toContainText("N3B 调仓复查日（已修订）");

		// 2. SQLite Watchlist persistence + QDII T+1 + synced plan progress + reload persistence
		const seedWl = await page.request.put(`${apiOrigin}/api/v1/markets/watchlist/items`, {
			headers: API_HEADERS,
			data: {
				items: [
					{ instrument_id: MAOTAI_ID, sort_order: 0 },
					{ instrument_id: QDII_ETF_ID, sort_order: 1 },
				],
			},
		});
		expect(seedWl.status()).toBe(200);
		await page.goto(`${webOrigin}/markets/watchlist`, { waitUntil: "networkidle" });
		await expect(page.getByTestId(`watchlist-plan-progress-${MAOTAI_ID}`)).toContainText(
			"已登记 400 / 700 股 · 余 300 股",
		);
		await expect(page.getByTestId(`watchlist-qdii-lag-${QDII_ETF_ID}`)).toContainText("QDII T+1");
		await page.reload({ waitUntil: "networkidle" });
		await expect(page.getByTestId(`watchlist-plan-progress-${MAOTAI_ID}`)).toBeVisible();

		// 3. Screener RankCrossingPlot: dual-temporal banner, PF-4 legend, and locked K1/K2 Chromium pixel coords across filter switches
		// A completed observation strictly before the live boundary stays confirmed.
		await page.goto(`${webOrigin}/markets/screener`, { waitUntil: "networkidle" });
		await page.getByLabel("选股观察日").fill("2026-06-05");
		await page.getByLabel("选股观察日").blur();

		const dualBanner = page.getByTestId("screener-dual-temporal-banner");
		await expect(dualBanner).toContainText(CONFIRMED_CLOSE);
		await expect(dualBanner).toContainText("今日计划 · 依据前一交易日收盘");
		await expect(page.getByTestId("rank-crossing-legend")).toContainText("○ 前次 → ● 本次 · 右移升名");
		await expect(dualBanner).toContainText(/最早(?:可执行 \d{4}-\d{2}-\d{2} |下一交易日)开盘/);
		await expect(page.getByTestId(`screener-today-plan-progress-${MAOTAI_ID}`)).toContainText(
			"已登记 400 / 700 股 · 余 300 股",
		);

		const firstPlot = page.getByTestId("rank-crossing-plot").first();
		await expect(firstPlot).toBeVisible();
		await recordDecisionState(page, "screener");
		const k1AttrBefore = await firstPlot.getAttribute("data-k1-x");
		const k2AttrBefore = await firstPlot.getAttribute("data-k2-x");
		const k2LineBefore = await firstPlot.locator("line").nth(1).boundingBox();
		const k1LineBefore = await firstPlot.locator("line").nth(2).boundingBox();
		const plotBoxBefore = await firstPlot.boundingBox();
		expect(k1LineBefore).not.toBeNull();
		expect(k2LineBefore).not.toBeNull();
		expect(plotBoxBefore).not.toBeNull();

		// Filter to 新增进入 -> K1/K2 SVG attributes AND actual Chromium pixel X coords + plot height stay 0px locked!
		await page.getByTestId("screener-filter-added").click();
		const addedPlot = page.getByTestId("rank-crossing-plot").first();
		await expect(addedPlot).toHaveAttribute("data-k1-x", k1AttrBefore ?? "");
		await expect(addedPlot).toHaveAttribute("data-k2-x", k2AttrBefore ?? "");
		const k2LineAfter = await addedPlot.locator("line").nth(1).boundingBox();
		const k1LineAfter = await addedPlot.locator("line").nth(2).boundingBox();
		const plotBoxAfter = await addedPlot.boundingBox();
		expect(Math.abs(k1LineAfter!.x - k1LineBefore!.x)).toBeLessThanOrEqual(0.5);
		expect(Math.abs(k2LineAfter!.x - k2LineBefore!.x)).toBeLessThanOrEqual(0.5);
		expect(Math.abs(plotBoxAfter!.height - plotBoxBefore!.height)).toBeLessThanOrEqual(0.5);

		// 4. Chart dual-object in-place switching from Screener -> preserves weekly timeframe + saves SQLite observation
		const firstRow=page.locator('[data-table-id="screener-changes"] [data-row-key="100001"]');
        await firstRow.focus();
        await page.keyboard.press("Enter");
        await expect(page.getByTestId("screener-expanded-100001")).toBeVisible();
        await page.getByTestId(`screener-open-chart-${MAOTAI_ID}`).click();
		await expect(page).toHaveURL(new RegExp(`/instruments/${MAOTAI_ID}.*source=screener`));
		await expect(page.getByTestId("instrument-meta-plan-progress")).toHaveCount(0);
		await expect(page.getByTestId("chart-active-object-header")).toContainText("明日候选");

		const rail = page.getByTestId("chart-decision-rail");
		await expect(rail).toHaveAttribute("data-object-mode", "tomorrow_candidate");
		await expect(rail).toContainText("排名 #4");
		await page.getByTestId("chart-observation-note-input").fill("突破 K1 关注明日开盘量能");
		await page.getByTestId("chart-save-observation-btn").click();
		await expect(rail).toContainText("突破 K1 关注明日开盘量能");
		await recordDecisionState(page, "candidate");

		// Switch to weekly period BEFORE dual-object switch -> weekly MUST stay locked in-place
		await page.getByRole("button", { name: "周" }).click();
		const weeklyBtn = page.getByRole("button", { name: "周" });
		await expect(weeklyBtn).toHaveAttribute("aria-pressed", "true");

		const switchBtn = page.getByTestId("chart-dual-object-switch-btn");
		await expect(switchBtn).toContainText(/查看 .*已有计划/);
		await switchBtn.click();
		await expect(rail).toHaveAttribute("data-object-mode", "today_plan");
		await expect(page.getByTestId("instrument-meta-plan-progress")).toContainText("已登记 400 / 700 股 · 余 300 股");
		await expect(rail).toContainText("已登记 400 / 700 股 · 余 300 股");
		await expect(weeklyBtn).toHaveAttribute("aria-pressed", "true");
		await expect(switchBtn).toContainText("切回明日候选");
		await recordDecisionState(page, "plan");

        const chartId=`instrument-candles-${MAOTAI_ID}`;
        const chart=page.locator(`[data-chart-interaction-contract="${chartId}"]`);
        for (const [period, mode] of [["5m","tomorrow_candidate"],["15m","today_plan"]] as const){
            const bar=page.getByRole("button",{name:period,exact:true});
            const response=page.waitForResponse(r=>r.url().includes(`/instruments/${MAOTAI_ID}/intraday/bars`)&&r.url().includes(`period=${period}`));
            await bar.click();
            expect((await response).ok()).toBeTruthy();
            await expect(chart).toHaveAttribute("data-chart-visible-range",/.+/);
            await expect(page.getByRole("main")).toContainText(/06-05 \d\d:\d\d/);
            const before=await chart.getAttribute("data-chart-visible-range");
            await chart.press("+");
            await expect.poll(()=>chart.getAttribute("data-chart-visible-range")).not.toBe(before);
            const toolsTrigger=page.getByTestId(`chart-tools-export-trigger-${chartId}`);
            const setToolsOpen=async(wantOpen:boolean)=>{
                const isOpen=(await toolsTrigger.getAttribute("aria-expanded"))==="true";
                if(isOpen!==wantOpen){
                    await toolsTrigger.click();
                    await expect(toolsTrigger).toHaveAttribute("aria-expanded",String(wantOpen));
                }
            };
            const tool=page.getByTestId(`chart-draw-horizontal-${chartId}`);
            await setToolsOpen(true);
            await tool.click();
            await chart.click({position:{x:135,y:90}});
            const clear=page.getByTestId(`chart-draw-clear-${chartId}`);
            await setToolsOpen(true);
            await expect(clear).toContainText("清除(1)");
            if(await tool.getAttribute("aria-pressed")==="true")await tool.click();
            await setToolsOpen(false);
            await chart.press("Enter");
            await expect(chart).toHaveAttribute("data-chart-pinned-time",/.+/);
            const pinned=await chart.getAttribute("data-chart-pinned-time");
            const bands = page.getByRole("button", { name: "带线 4 条" });
            await bands.focus();
            await page.keyboard.press("Enter");
            const legend = page.locator("[popover]:popover-open");
            await expect(legend).toBeInViewport({ratio: 1});
            await expect(legend).toContainText("VWAP +2σ");
            await expect(legend).toContainText("VWAP -2σ");
            await page.keyboard.press("Escape");
            await expect(legend).toHaveCount(0);
            await expect(bands).toBeFocused();
            await bands.press("Enter");
            await chart.focus();
            await expect(legend).toBeVisible();
            await page.keyboard.press("Escape");
            await expect(legend).toHaveCount(0);
            await expect(chart).toHaveAttribute("data-chart-pinned-time", pinned ?? "");
            const zoom=await chart.getAttribute("data-chart-visible-range");
            const drawing=()=>page.evaluate(id=>localStorage.getItem(`ditto.chart-drawings.v1.${id}`),MAOTAI_ID);
            const line=await drawing();
            expect(line).toContain("horizontal");
            await switchBtn.click();
            await expect(rail).toHaveAttribute("data-object-mode",mode);
            await expect(bar).toHaveAttribute("aria-pressed","true");
            await expect(chart).toHaveAttribute("data-chart-visible-range",zoom??"");
            await expect(chart).toHaveAttribute("data-chart-pinned-time",pinned??"");
            await setToolsOpen(true);
            await expect(clear).toContainText("清除(1)");
            expect(await drawing()).toBe(line);
            await setToolsOpen(false);
            await testInfo.attach(`dual-${period}`,{body:JSON.stringify({mode,period,pinned,zoom,line}),contentType:"application/json"});
            await chart.press("Escape");
            await expect(chart).not.toHaveAttribute("data-chart-pinned-time",/.+/);
            await setToolsOpen(true);
            await clear.click();
            await setToolsOpen(false);
        }

		const reviewLink = page.getByTestId("chart-review-plan");
		await expect(reviewLink).toHaveAttribute("href", /sig-n3-exit-700/);
		const verification = new URL((await reviewLink.getAttribute("href")) ?? "", page.url());
		await reviewLink.click();
		await expect(page.locator('[data-row-key="sig-n3-exit-700"]')).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(rail).toHaveAttribute("data-object-mode", "today_plan");
		await expect(rail).toContainText("已登记 400 / 700 股 · 余 300 股");
		await expect(page.getByRole("button", { name: "15m", exact: true })).toHaveAttribute("aria-pressed", "true");
		const returnedReviewHref = new URL((await reviewLink.getAttribute("href")) ?? "", page.url());
		for (const key of ["plan_id", "plan_version", "account_id"]) {
			expect(verification.searchParams.get(key)).toBeTruthy();
			expect(returnedReviewHref.searchParams.get(key)).toBe(verification.searchParams.get(key));
		}
		await expect(reviewLink).toBeFocused();

        // A single Escape unwinds only the active layer, and preserves the original screen and filter.
        await page.getByRole("button",{name:"打开全局命令"}).click();
        await expect(page.getByRole("dialog")).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(page.getByRole("dialog")).not.toBeVisible();
        await expect(page).toHaveURL(/instruments\/100001/);
        await page.evaluate(()=>window.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",isComposing:true,bubbles:true})));
        await expect(page).toHaveURL(/instruments\/100001/);
        await page.keyboard.press("Escape");
        // B4 layered Esc unwind: B3 (today_plan) -> B2 (tomorrow_candidate) -> B1 (Screener).
        await expect(page).toHaveURL(/instruments\/100001/);
        await expect(rail).toHaveAttribute("data-object-mode", "tomorrow_candidate");
        await page.keyboard.press("Escape");
        const originalRow=page.locator('[data-row-key="100001"]').first();
        await expect(originalRow).toBeFocused();
		await recordDecisionState(page, "returned");
		await expect(originalRow).toBeFocused();
        expect(new URL(page.url()).searchParams.get("detail")).toBe("true");
        await expect(page.getByTestId("screener-expanded-100001")).toBeVisible();
        expect(new URL(page.url()).searchParams.get("filter")).toBe("added");
        await page.keyboard.press("Enter");
        await expect(page).toHaveURL(/instruments\/100001/);
        await page.goBack();
        await expect(originalRow).toBeFocused();
        // Test actual movement rather than clamping J/K at the sole filtered match.
        await page.getByTestId("screener-filter-all").click();
        const rows=page.locator('[data-table-id="screener-changes"] tr[data-row-key]');
        await expect(rows.nth(1)).toBeVisible();
        const start=rows.first();
        const startId=await start.getAttribute("data-row-key");
        await start.focus();
        if(await start.getAttribute("data-expanded")!=="true")await page.keyboard.press("Enter");
        await expect(start).toHaveAttribute("data-expanded","true");
        await page.keyboard.press("Enter");
        await expect(page).toHaveURL(new RegExp(`/instruments/${startId}`));
        await page.keyboard.press("Escape");
        await expect(start).toBeFocused();
        await page.keyboard.press("j");
        await expect(rows.nth(1)).toBeFocused();
        const nextId=await rows.nth(1).getAttribute("data-row-key");
        expect(nextId).not.toBe(startId);
        await page.keyboard.press("k");
        await expect(start).toBeFocused();
        await page.keyboard.press("Space");
        await expect(page).toHaveURL(/markets\/screener/);
        const quick=page.locator('[data-testid^="quick-chart-period-"]').first();
        await expect(quick).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(quick).toBeHidden();
        await expect(page).toHaveURL(/markets\/screener/);
        await start.focus();
        await page.keyboard.press("Space");
        await page.getByTestId("quick-chart-expand").click();
        await expect(page).toHaveURL(/source=screener/);
        await expect(page.getByTestId("chart-decision-rail")).toHaveAttribute("data-object-mode","tomorrow_candidate");
        await page.keyboard.press("Escape");
        await expect(start).toBeFocused();
        await testInfo.attach("screener-keys",{body:JSON.stringify({startId,nextId,keys:["Enter","Escape","j","k","Space","Escape"],url:page.url()}),contentType:"application/json"});
        // 5. Direct URL without a return receipt. Esc exits focus, then stays on this chart.
		await page.goto(`${webOrigin}/markets/screener`, { waitUntil: "networkidle" });
		await page.goto(`${webOrigin}/instruments/${HALT_ID}?source=screener&observeDate=2026-06-05`, {
			waitUntil: "networkidle",
		});
		const layout = page.getByTestId("chart-workspace-layout");
		await expect(layout).toHaveAttribute("data-focus-mode", "false");
		await expect(page.getByTestId("chart-decision-rail")).toBeVisible();
		await expect(page.getByTestId("chart-persistent-halt-indicator")).toContainText("停牌");

		// Blur any focused input, press F -> Focus Mode ON, right rail collapses, halt indicator stays visible
		await page.locator("body").click({ position: { x: 80, y: 80 } });
		await page.keyboard.press("f");
		await expect(layout).toHaveAttribute("data-focus-mode", "true");
		await expect(page.getByTestId("chart-decision-rail")).toHaveCount(0);
		await expect(page.getByTestId("chart-persistent-halt-indicator")).toBeVisible();

		// 1st Esc exits Focus Mode ONLY (remains on /instruments/100004!)
		await page.keyboard.press("Escape");
		await expect(layout).toHaveAttribute("data-focus-mode", "false");
		await expect(page.getByTestId("chart-decision-rail")).toBeVisible();
		await expect(page).toHaveURL(new RegExp(`/instruments/${HALT_ID}`));

		await page.keyboard.press("Escape");
        await expect(page).toHaveURL(new RegExp(`/instruments/${HALT_ID}`));
        await expect(rail).toContainText("停牌中");
        expect(browserErrors).toEqual([]);
	});

	test("empty price coverage never becomes a successful zero-candidate run", async ({ page }) => {
		await page.goto(`${webOrigin}/markets/screener`, { waitUntil: "networkidle" });
		await expect(page.getByLabel("选股观察日")).toHaveValue("2026-12-27");
		await page.getByTestId("screener-run-button").click();
		await expect(page.getByTestId("screener-feedback")).toContainText("筛选依据不足");
		await page.getByRole("button", { name: "即时运行 (—)" }).click();
		await expect(page.getByTestId("screener-dual-temporal-banner")).toContainText("最早执行日待核");
	});

	test("Screener distinguishes both phases of one observation day regardless of the live clock", async ({ page }) => {
		await page.goto(`${webOrigin}/markets/screener`, { waitUntil: "networkidle" });
		const clock = page.getByTestId("query-clock-pill");
		const banner = page.getByTestId("screener-dual-temporal-banner");
		await clock.click();
		await page.getByTestId("query-clock-date-input").fill("2026-06-05");
		await page.getByTestId("query-clock-phase-PRE_OPEN").click();
		await expect(clock).toContainText("历史 2026-06-05 · 盘前");
		await expect(banner).toContainText(PENDING_CLOSE);
		await page.getByTestId("query-clock-phase-POST_CLOSE").click();
		await expect(clock).toContainText("历史 2026-06-05 · 盘后");
		await expect(banner).toContainText(CONFIRMED_CLOSE);
		await expect(banner).toContainText("最早可执行 2026-06-08 开盘");
	});

	test("separates cash NAV, per-unit exports, missing benchmark closes and independent historical notes", async ({
		page,
	}) => {
		test.setTimeout(75000);
		const reports = [
			["n3-bt-base", "按初始资金逐日复算", "本运行未配置基准"],
			["n3-bt-matched", "按初始资金逐日复算", "2.60% · 40 点可复算"],
			["n3-bt-gap", "按初始资金逐日复算", "000300.SH"],
			["n3-bt-units", "末值或净值单位不一致", "未找到冻结基准轨迹"],
		] as const;
		for (const [id, verdict, benchmark] of reports) {
			const results = new Map<string, import("@playwright/test").Response>();
			const record = (response: import("@playwright/test").Response) => {
				const path = new URL(response.url()).pathname;
				if (path.startsWith(`/api/v1/backtests/runs/${id}`)) results.set(path, response);
			};
			page.on("response", record);
			await page.goto(`${webOrigin}/research/backtests/${id}`, { waitUntil: "networkidle" });
			page.off("response", record);
			const evidence = page.getByTestId("drawdown-evidence");
			await expect(evidence).toContainText(verdict);
			const readout = page.locator('[data-info-unit="nav-summary"]');
			await expect(readout).toContainText("−0.08%");
			await expect(page.getByText(benchmark, { exact: false }).first()).toBeVisible();
			if (id === "n3-bt-matched") await expect(readout).toContainText("1.0260");
			else await expect(readout).not.toContainText("0.00% · 复算");
			await readout.getByText("运行、成本与冻结来源").click();
			await expect(readout).toContainText("n3-audit-fixture");
			await expect(readout).toContainText(id);
			await test
				.info()
				.attach(id, { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
			const exchanged = Object.fromEntries(
				await Promise.all([...results].map(async ([path, res]) => [path, await res.json()])),
			);
			const prefix = `/api/v1/backtests/runs/${id}`;
			expect(exchanged[`${prefix}/nav`].data).toHaveLength(40);
			if (id === "n3-bt-base") {
				expect(exchanged[`${prefix}/report`].data.benchmark_status).toBe("not_configured");
				expect(results.has(`${prefix}/benchmark`)).toBe(false);
			} else if (id === "n3-bt-units") {
				expect(exchanged[`${prefix}/report`].data.benchmark_status).toBe("unavailable");
				expect(exchanged[`${prefix}/benchmark`].data).toMatchObject({ navs: [], dates: [], benchmark_return: null });
			}
			await test
				.info()
				.attach(`${id}-sources`, {
					body: JSON.stringify({ exchanged, text: await readout.innerText() }),
					contentType: "application/json",
				});
		}
		const saved = "独立报告研究手记 · 样本截至五月六日";
		await page.goto(`${webOrigin}/research/backtests/n3-bt-history?pinnedDate=2026-03-02`, {
			waitUntil: "networkidle",
		});
		const snapshot = async () => {
			await page.getByTestId("query-clock-pill").click();
			await page.getByTestId("query-clock-date-input").fill("2026-05-20");
			await page.getByTestId("query-clock-phase-POST_CLOSE").click();
			await page.keyboard.press("Escape");
		};
		await snapshot();
		const strip = page.getByTestId("backtest-temporal-layers-strip");
		for (const date of ["2026-05-20", "2026-05-06", "2026-03-02"]) await expect(strip).toContainText(date);
		await expect(strip).toContainText("独立报告");
		const notes = page.getByTestId("private-notes-panel");
		await expect(notes).toContainText("n3-bt-history");
		await page.getByTestId("private-note-input").fill(saved);
		await page.getByTestId("private-note-save").click();
		await expect(notes).toContainText(saved);
		await page.reload({ waitUntil: "networkidle" });
		if (!(await page.getByTestId("independent-backtest-report").isVisible())) await snapshot();
		await expect(notes).toContainText(saved);
		await expect(notes).toContainText("n3-bt-history");
		await test
			.info()
			.attach("historical-report-notes", {
				body: await page.screenshot({ animations: "disabled" }),
				contentType: "image/png",
			});
		await page.getByTestId("query-clock-banner-return-live").click();
		await expect(page.getByTestId("independent-backtest-report")).toHaveCount(0);
	});

	test("4. Stage N3C (T06-T11): Factor Lab 3-axis/ablation/Cmd+K month search/Esc focus return, Strategy 3/3 vs 2/3, Backtest first-divergence & evidence reopen, Review waterfall & full-canvas anti-peeking Blind Replay 0px radio stability, Historical 3-layer & writable Private Notes", async ({
		page,
	}) => {
		test.setTimeout(120_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		// 1. Factor Lab: real evaluation -> 3-axis decoupling, Top-2 ablation, short/long formula stability, single-stop keyboard IC, Cmd+K -> Esc focus return
		await page.goto(`${webOrigin}/research/factors`, { waitUntil: "networkidle" });
		await page.getByLabel("评估起始日").fill("2025-11-03");
		await page.getByLabel("评估截止日").fill("2026-06-05");
		const dslInput = page.getByLabel(/Polars 跨表 DSL 表达式/u);
		await dslInput.fill("ts_pct_change(eq.close, 5)");

		// Verify eval button Y stability across short vs long formula input
		const runBtn = page.getByTestId("factor-eval-run");
		const runBoxShort = await runBtn.boundingBox();
		expect(runBoxShort).not.toBeNull();
		await dslInput.fill(
			"cs_rank(ts_pct_change(eq.close, 5)) + cs_rank(ts_pct_change(eq.close, 10)) - cs_rank(ts_std(eq.close, 10))",
		);
		const runBoxLong = await runBtn.boundingBox();
		expect(Math.abs(runBoxLong!.y - runBoxShort!.y)).toBeLessThanOrEqual(1);
		await dslInput.fill("ts_pct_change(eq.close, 5)");

		const evaluated = page.waitForResponse(
			(r) => r.url().endsWith("/research/factors/evaluate") && r.request().method() === "POST",
		);
		await runBtn.click();
		const original = await evaluated;
		expect(original.ok()).toBe(true);
		expect(original.request().postDataJSON()).toMatchObject({ top_k: 20, cost_bps_one_way: 15 });
		const monthly = (await original.json()).data.monthly_ic;
		expect(monthly.length).toBeGreaterThan(2);
		const icSlider = page.getByTestId("factor-monthly-ic-slider");
		await expect(icSlider).toBeVisible({ timeout: 25_000 });

		const size = page.viewportSize();
		const originalTheme = await page.getByTestId("theme-pair-mist").getAttribute("aria-pressed") === "true" ? "mist" : "carbon";
		for (const [width, height] of [[1366, 768], [1536, 864]] as const) {
			await page.setViewportSize({ width, height });
			for (const theme of ["mist", "carbon"]) {
				await page.getByTestId(`theme-pair-${theme}`).click();
				await expect(page.getByTestId(`theme-pair-${theme}`)).toHaveAttribute("aria-pressed", "true");
				await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
				await expect(page.getByTestId("factor-collapsed-summary-bar")).toHaveCSS("height", "56px");
				await expect(page.getByTestId("factor-save-study-draft")).toBeInViewport({ ratio: 1 });
				await expect(page.getByTestId("factor-horizon-decay-zero-bars")).toBeInViewport({ ratio: 1 });
				const tickHeights = await icSlider.locator("svg text").evaluateAll((nodes) =>
					nodes.map((node) => node.getBoundingClientRect().height),
				);
				expect(tickHeights.length).toBeGreaterThan(1);
				expect(Math.min(...tickHeights)).toBeGreaterThanOrEqual(11);
				await test.info().attach(`lab-${width}-${theme}`, {
					body: await page.screenshot({ animations: "disabled" }),
					contentType: "image/png",
				});
			}
		}
		await page.getByTestId(`theme-pair-${originalTheme}`).click();
		if (size) await page.setViewportSize(size);

		// Decouple Axis 1 (Regime Highlight), Axis 2 (Observation Month), Axis 3 (Validation Scope)
		const lastMonth = monthly.at(-1);
		const lastKey = `${lastMonth.year}-${String(lastMonth.month).padStart(2, "0")}`;
		await expect(page.getByTestId("factor-monthly-ic-readout")).toContainText(`预览 ${lastKey}`);
		await expect(page.getByTestId("factor-research-questions")).toContainText(`预览 ${lastKey}`);
		const initialMonthText = (await icSlider.getAttribute("aria-valuetext")) ?? "";
		const regimeBtn = page.locator("[data-testid^='factor-axis-regime-']").nth(1);
		await regimeBtn.click();
		await expect(regimeBtn).toHaveAttribute("aria-pressed", "true");
		await expect(icSlider).toHaveAttribute("aria-valuetext", initialMonthText);

		await page.getByTestId("factor-axis-scope-failed_only").click();
		await expect(page.getByTestId("factor-axis-scope-failed_only")).toHaveAttribute("aria-pressed", "true");
		await expect(regimeBtn).toHaveAttribute("aria-pressed", "true");
		await expect(icSlider).toHaveAttribute("aria-valuetext", initialMonthText);

		// Single-stop keyboard navigation: Home -> ArrowRight -> Cmd+K month search -> Esc focus return -> ArrowRight continues!
		await icSlider.focus();
		await page.keyboard.press("Home");
		const firstMonthVal = (await icSlider.getAttribute("aria-valuetext")) ?? "";
		await page.keyboard.press("ArrowRight");
		const secondMonthVal = (await icSlider.getAttribute("aria-valuetext")) ?? "";
		expect(secondMonthVal).not.toBe(firstMonthVal);

		await page.keyboard.press("ControlOrMeta+k");
		const paletteInput = page.getByTestId("command-palette-input");
		await expect(paletteInput).toBeVisible();
		await paletteInput.fill("2026-06");
		await expect(page.getByTestId("command-item-study-study-n3-crash-3of3-2026-06")).toBeVisible();

		// Press Esc -> closes palette AND returns focus directly to icSlider -> next ArrowRight advances month seamlessly!
		await page.keyboard.press("Escape");
		await expect(paletteInput).toHaveCount(0);
		await expect(icSlider).toBeFocused();
		await page.keyboard.press("ArrowRight");
		const thirdMonthVal = (await icSlider.getAttribute("aria-valuetext")) ?? "";
		expect(thirdMonthVal).not.toBe(secondMonthVal);

		// Top-2 concentration ablation toggle
		const ablationBtn = page.getByTestId("factor-top2-ablation-toggle");
		await expect(ablationBtn).toContainText("剔除表现最好的两个月");
		await recordDecisionState(page, "factor");
		const verifyPressure = async (source: typeof original) => {
			const evaluation = (await source.json()).data;
			const monthly = evaluation.monthly_ic;
			expect(evaluation.holding_period).toBe(source.request().postDataJSON().holding_period);
			expect(evaluation.expression).toBe(source.request().postDataJSON().expression);
			const computed = page.waitForResponse(
				(r) => r.url().endsWith("/research/factors/concentration-ablation") && r.request().method() === "POST",
			);
			await ablationBtn.click();
			const pressure = await computed;
			const payload = pressure.request().postDataJSON();
			expect(payload.top_k).toBe(2);
			expect(payload.expression).toBeUndefined();
			expect(payload.monthly_points).toHaveLength(monthly.length);
			const result = (await pressure.json()).data.ablation;
            expect(monthly).toHaveLength(7);
            expect([...result.ablated_months].sort()).toEqual(evaluation.holding_period===5 ? ["2025-12","2026-04"] : ["2025-12","2026-01"]);
            expect(result.curve_points).toHaveLength(monthly.length);
			let full = 1;
			let stressed = 1;
			for (const [index, point] of monthly.entries()) {
				const month = `${point.year}-${String(point.month).padStart(2, "0")}`;
				expect(payload.monthly_points[index]).toMatchObject({ month, q5_return: point.q5_return });
				expect(point.q5_return).not.toBeNull();
				const row = result.curve_points[index];
				expect(row.month).toEqual(month);
				full *= 1 + point.q5_return;
				if (!result.ablated_months.includes(month)) stressed *= 1 + point.q5_return;
				expect(row.full_q5_nav).toBeCloseTo(full, 7);
				expect(row.ablated_q5_nav).toBeCloseTo(stressed, 7);
			}
			await test
				.info()
				.attach(`evaluated-months-${evaluation.holding_period}`, {
					body: JSON.stringify({ input: source.request().postDataJSON(), monthly, payload, result }),
					contentType: "application/json",
				});
			await expect(ablationBtn).toContainText("恢复全样本");
			await expect(page.getByTestId("factor-ablation-summary")).toContainText("pp");
			await test.info().attach(`pressure-${evaluation.holding_period}`, {
				body: await page.screenshot(), contentType: "image/png",
			});
			return { monthly, result, payload, period: evaluation.holding_period };
		};
		const shorter = await verifyPressure(original);
		await ablationBtn.click();
		await expect(ablationBtn).toContainText("剔除表现最好的两个月");
		const nextEvaluation = page.waitForResponse(
			(r) => r.url().endsWith("/research/factors/evaluate") && r.request().method() === "POST",
		);
		await page.getByTestId("factor-horizon-btn-20").click();
		const changed = await nextEvaluation;
		expect(changed.request().postDataJSON()).toEqual({ ...original.request().postDataJSON(), holding_period: 20 });
		await expect(page.getByTestId("factor-collapsed-summary-bar")).toContainText("H=20d");
		await expect(page.getByTestId("factor-stale-inputs-badge")).toHaveCount(0);
		const longer = await verifyPressure(changed);
		// Keep the H=20 input fixed. Replay the exact H=5 pressure request against
		// the observed monthly points, then put back the correct request.
		const differsFromSelected = (series: readonly { month: string; q5_return: number }[]) =>
			series
				.filter(
					(row, index) =>
						row.month !== longer.result.curve_points[index]?.month ||
						row.q5_return !== longer.monthly[index]?.q5_return,
				)
				.map((row) => row.month);
		const mismatch = differsFromSelected(shorter.payload.monthly_points);
		expect(shorter.period).toBe(5);
		expect(longer.period).toBe(20);
		expect(mismatch.length, "H=5 data cannot certify H=20").toBeGreaterThan(0);
		expect(differsFromSelected(longer.payload.monthly_points)).toEqual([]);
		await test
			.info()
			.attach("holding-period-control", {
				body: JSON.stringify({ wrong: shorter.period, selected: longer.period, mismatch }),
				contentType: "application/json",
			});
		await page.getByTestId("factor-axis-regime-上行").click();
		await page.getByTestId("factor-axis-scope-full").click();
		await icSlider.press("End");
		await page.getByRole("button", { name: "固定 2026-05" }).click();
		await icSlider.press("Home");
		await page.getByRole("button", { name: "排除 2025-11 验证" }).click();

		// Save study draft & archive falsified hypothesis
		const study = page.waitForResponse(
			(r) => r.url().endsWith("/research/study-drafts") && r.request().method() === "POST",
		);
		await page.getByTestId("factor-save-study-draft").click();
		const saved = (await (await study).json()).data;
		expect(saved.origin_snapshot.target_regime).toBe("急跌");
        expect(saved.origin_snapshot.pinned_month).toBe("2026-05");
        expect(saved.origin_snapshot.validation_excluded_months).toEqual(["2025-11"]);
        expect(saved.regime_highlight).toBe("上行");
        expect(saved.validation_scope).toBe("full");
        expect(saved.cost_bps).toBe(15);
		expect(saved.origin_snapshot.holding_period).toBe(20);
		expect(saved.ablated_months).toEqual(longer.result.ablated_months);
		expect(saved.origin_snapshot.monthly_observations).toHaveLength(longer.monthly.length);
		await expect(page.getByTestId("factor-study-draft-receipt")).toBeVisible();

		await page.getByTestId("factor-falsified-archive-trigger").click();
		await expect(page.getByTestId("factor-falsified-archive-panel")).toBeVisible();
		await page.getByTestId("falsified-evidence-input").fill("剔除极值月后年化显著缩水");
		await page.getByTestId("falsified-archive-submit").click();
		await expect(page.getByTestId("factor-falsified-archive-panel")).toContainText("剔除极值月后年化显著缩水");
		await page.keyboard.press("Escape");

		const repeat = page.waitForResponse(
			(r) => r.url().endsWith("/research/factors/concentration-ablation") && r.request().method() === "POST",
		);
		await page.goto(`${webOrigin}/research/factors?studyId=${encodeURIComponent(saved.study_id)}`);
		const reopened = (await (await repeat).json()).data.ablation;
		expect(reopened.curve_points).toEqual(longer.result.curve_points);
		await expect(page.getByRole("region", { name: "保存的研究月表" })).toContainText("收益置零");

        const verifySavedStudy = async (via: string) => {
            const table=page.getByRole("region",{name:"保存的研究月表"});
            await expect(table.getByTestId("study-saved-month-badge")).toHaveText("保存时 2025-11");
            await expect(table.getByTestId("study-preview-month-badge")).toHaveText("预览 2026-03");
            await expect(table).toContainText("原固定 2026-05");
            await expect(table).toContainText("高亮 上行");
            await expect(table.locator("tbody tr")).toHaveCount(7);
            await expect(page.getByTestId("saved-observation-2026-03").getByRole("button")).toBeFocused();
            for(const [i,point] of longer.monthly.entries()) {
                const curve=longer.result.curve_points[i];
                const cells=table.getByTestId(`saved-observation-${curve.month}`).getByRole("cell");
                await expect(cells.nth(1)).toContainText(point.regime_reason??"");
                await expect(cells.nth(2)).toHaveText(`${point.mean_ic>0?"+":""}${point.mean_ic.toFixed(3)}`);
                await expect(cells.nth(3)).toHaveText("待对照");
                await expect(cells.nth(4)).toContainText(i===0?"已手动排除":"已纳入");
                await expect(cells.nth(5)).toHaveText(longer.result.ablated_months.includes(curve.month)?"收益置零":"保留");
                await expect(cells.nth(6)).toHaveText(`${curve.full_q5_nav.toFixed(8)} / ${curve.ablated_q5_nav.toFixed(8)}`);
            }
            await test.info().attach(`study-from-${via}`,{body:await page.screenshot(),contentType:"image/png"});
            await test.info().attach(`study-from-${via}-rows`,{body:JSON.stringify({study:saved,rows:await table.locator("tbody tr").allTextContents()}),contentType:"application/json"});
        };
        await page.keyboard.press("ControlOrMeta+k");
        await page.getByTestId("command-palette-input").fill("26-03");
        await page.getByTestId(`command-item-study-${saved.study_id}-2026-03`).click();
        await verifySavedStudy("search");
        await page.goto(`${webOrigin}/research/strategies`);
        await page.getByTestId(`study-bookmark-${saved.study_id}-2026-03`).click();
        await verifySavedStudy("library");

        // Cmd+K shorthand month search ("26-03") -> click result navigates directly to Factor Lab at 2026-03
		await page.keyboard.press("ControlOrMeta+k");
		await page.getByTestId("command-palette-input").fill("26-03");
		await page.getByTestId("command-item-study-study-n3-crash-3of3-2026-03").click();
		await expect(page).toHaveURL(/\/research\/factors\?.*month=2026-03/);

		const savedMarch = page.getByTestId("saved-observation-2026-03");
		await expect(savedMarch).toContainText("-0.062");
		await expect(savedMarch.getByRole("button")).toBeFocused();
		await recordDecisionState(page, "located");
		await test.info().attach("example-study-from-search", { body: await page.screenshot(), contentType: "image/png" });
		await page.keyboard.press("ArrowRight");
		await expect(page.getByTestId("saved-observation-2026-05")).toContainText("待对照");

		// 2. Strategy Studio 3/3 vs 2/3 (本次未纳入 · 原读数为正 & 待对照) + Strategy Library topic grouping
		await page.goto(`${webOrigin}/research/strategies/strat-n3-alpha?studyId=study-n3-crash-3of3`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByTestId("strategy-study-draft-panel")).toBeVisible();
		await expect(page.getByTestId("study-scope-row-2026-05")).toContainText("待对照");
		await expect(page.getByTestId("study-scope-row-2026-05")).not.toContainText("0.000");

		await expect(page.getByTestId("study-scope-ratio-badge")).toContainText("3 / 3");
		await recordDecisionState(page, "all");
		await page.getByTestId("study-scope-toggle-failed_only").click();
		await expect(page.getByTestId("study-scope-row-2026-06")).toContainText("本次未纳入 · 方向校正后读数为正");
		await expect(page.getByTestId("study-scope-row-2026-06")).toContainText("+0.100");
		await expect(page.getByTestId("study-scope-ratio-badge")).toContainText("2 / 3");
		await recordDecisionState(page, "failed");
		await expectNoSeriousA11yBothThemes(page);

		await page.goto(`${webOrigin}/research/strategies`, { waitUntil: "networkidle" });
		const topicGroup = page.getByTestId("strategy-library-topic-small-cap-quality-rev");
		await expect(topicGroup).toBeVisible();
		await expect(topicGroup).toContainText("2 / 3");
		await expect(topicGroup).toContainText("仅纳入方向校正后失效月");
		await expect(page.getByTestId("study-bookmark-study-n3-crash-3of3-2026-06")).toHaveAttribute(
			"href",
			"/research/factors?month=2026-06&studyId=study-n3-crash-3of3",
		);

		await page.getByTestId("study-bookmark-study-n3-crash-3of3-2026-06").click();
		const savedJune = page.getByTestId("saved-observation-2026-06");
		await expect(savedJune).toContainText("+0.100");
		await expect(savedJune).toContainText("本次未纳入");
		await expect(savedJune.getByRole("button")).toBeFocused();
		await recordDecisionState(page, "positive");
		await test.info().attach("example-study-from-library", { body: await page.screenshot(), contentType: "image/png" });

		// Isolated substitute for the index. Only the fixture's 11 named stocks have tradable data.
		const pools = `${apiOrigin}/api/v1/markets/universes`;
		const pool = { universe_id: "csi800", name: "中证 800 · 隔离样本" };
		const ids = Array.from({length: 12}, (_, i) => 100001 + i).filter(id => id !== HALT_ID);
		const create = await page.request.post(pools, { headers: API_HEADERS, data: pool });
		expect(create.ok(), await create.text()).toBe(true);
		const add = await page.request.put(`${pools}/${pool.universe_id}`, { headers: API_HEADERS,
			data: { name: pool.name, effective_date: "2025-11-03", members: ids.map(String) } });
		expect(add.ok(), await add.text()).toBe(true);
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/research/factors`, {waitUntil:"networkidle"});
		await page.getByTestId("factor-asset-etf").click();
		await page.getByTestId("factor-asset-stock").click();
		await page.getByLabel("评估起始日").fill("2025-11-03");
		await page.getByLabel("评估截止日").fill("2026-06-05");
		await dslInput.fill("ts_pct_change(eq.close, 5)");
		await page.getByTestId("factor-open-universe-drawer").click();
		await page.getByRole("row").filter({hasText:pool.name}).getByRole("button",{name:"选用"}).click();
		await expect(page.getByTestId("factor-open-universe-drawer")).toContainText(`${pool.name} (11)`);
		const poolResponse = page.waitForResponse(r => r.url().endsWith("/research/factors/evaluate") && r.request().method()==="POST");
		await runBtn.click();
		const poolResult=await poolResponse;
		expect(poolResult.ok()).toBe(true);
		expect(poolResult.request().postDataJSON().instrument_ids.sort()).toEqual(ids);
		await expect(page.getByTestId("factor-collapsed-summary-bar")).toContainText(pool.name);
		await expect(page.getByTestId("factor-collapsed-summary-bar")).toHaveCSS("height", "56px");
		await expect(page.getByTestId("factor-monthly-ic-readout")).toContainText("预览");
		await expect(page.getByTestId("factor-horizon-decay-zero-bars")).toBeInViewport({ ratio: 1 });
		await expect(page.getByTestId("factor-save-study-draft")).toBeInViewport({ ratio: 1 });
		await test.info().attach("isolated-csi800-selection", { body: await page.screenshot({animations:"disabled"}), contentType:"image/png" });
		if (size) await page.setViewportSize(size);

		// 3. Backtest First-Divergence-Day Separation + 4-item Cost Breakdown + Saved Comparison Evidence Reopen
		await page.goto(`${webOrigin}/research/backtests`, { waitUntil: "networkidle" });
		await page.getByRole("checkbox", { name: "加入对比 n3-bt-base" }).check();
		await page.getByRole("checkbox", { name: "加入对比 n3-bt-var" }).check();
		await page.getByRole("button", { name: "回测对比" }).click();
		const cmpDialog = page.getByRole("dialog", { name: "回测对比" });
		await expect(cmpDialog.getByTestId("backtest-divergence-panel")).toBeVisible();
		const decision = cmpDialog.getByTestId("full-period-decision");
		await expect(decision).toContainText("05-11 首次达到");
		await expect(decision).toContainText("当日 +0.6500 pp");
		await expect(decision).toContainText("后续 5 日复合收益差 +1.2583 pp");
		await expect(decision).toBeInViewport();
		await expect(cmpDialog.getByTestId("divergence-same-day-diff")).toContainText("分歧当日收益差");
		await expect(cmpDialog.getByTestId("divergence-post-5d-impact")).toContainText("分歧后 5 日复合收益差");
		const costTable = cmpDialog.getByTestId("divergence-cost-breakdown-table");
		await expect(costTable).toContainText("佣金");
		await expect(costTable).toContainText("印花税");
		await expect(costTable).toContainText("过户费");
		await expect(costTable).toContainText("滑点");

		for (const [label, ext, mime] of [
			["导出对比 CSV", "csv", "text/csv"],
			["导出 Markdown", "md", "text/markdown"],
		] as const) {
			const [download] = await Promise.all([
				page.waitForEvent("download"),
				cmpDialog.getByRole("button", { name: label }).click(),
			]);
			const body = await readFile(await download.path(), "utf8");
			expect(body).toContain("first_divergence=divergent");
			expect(body).toContain("n3-bt-var − n3-bt-base");
			expect(body).toContain("observed=5/5");
            expect(body).toContain("3.3");
            expect(body).toContain("3.4");
            expect(body).not.toContain("n3-bt-history");
            await test.info().attach(`comparison.${ext}`, { body, contentType: mime });
		}
		// Save comparison evidence -> reload -> reopen!
		await cmpDialog.getByRole("button", { name: "定位首分歧日 2026-05-11" }).click();
		await cmpDialog.getByRole("button", { name: "看 2026-05-11 逐笔成交" }).click();
		const fills = cmpDialog.getByTestId("pinned-day-trades-panel");
		await expect(fills).toBeFocused();
		await expect(fills).toBeInViewport();
		await expect(fills.getByTestId("pinned-day-fee-summary")).toContainText("基线 7.80 元（1 笔） vs 变体 7.72 元（1 笔）");
		await expect(fills.getByTestId("pinned-day-security-diff-table")).toContainText("600519.SH");
		await expect(fills).toContainText("费用差 −0.08 元");
		await fills.getByTestId("collapse-pinned-day-trades").click();
		await expect(cmpDialog.getByTestId("toggle-pinned-day-trades")).toBeFocused();
		await cmpDialog.getByTestId("evidence-judgment-input").fill("首个分歧日 05-11，两份账单滑点均为零");
		await cmpDialog.getByTestId("evidence-save-btn").click();
		const receipt = cmpDialog.getByTestId("saved-evidence-receipt");
        await expect(receipt).toBeVisible();
        await expect(receipt).toContainText("n3-bt-base 动量质量 v3.3");
        await expect(receipt).toContainText("n3-bt-var 动量质量 v3.4");
        await expect(receipt).not.toContainText("v2.1");
        await expect(receipt).toContainText("2026-06-05");
        await test.info().attach("comparison-receipt",{body:await receipt.innerText(),contentType:"text/plain"});
        const reopenBtn = cmpDialog.locator("[data-testid^='evidence-reopen-']").first();
		await expect(reopenBtn).toBeVisible();
		await reopenBtn.click();
		await expectNoSeriousA11yBothThemes(page);
		await page.keyboard.press("Escape");

		const reviewSize = page.viewportSize();
		await page.setViewportSize({ width: 1366, height: 768 });
		// 4. Review Single-Stop Keyboard Waterfall + Full-Canvas Anti-Peeking Blind Replay (0px Radio Stability + Zero Future Leakage!)
		await page.goto(
			`${webOrigin}/portfolio/review?account_id=manual-n3-primary&account_kind=manual&start_date=2026-06-01&end_date=2026-06-05`,
			{ waitUntil: "networkidle" },
		);
		await page.getByLabel("对照 Paper 账户", { exact: true }).selectOption("paper-n3-review");
		await page.getByLabel("对照 Model 策略", { exact: true }).selectOption("strat-n3-alpha");
		const wfSlider = page.getByTestId("execution-alpha-waterfall-kbd-track");
		await expect(wfSlider).toBeVisible();
		// The veto filter has no filled trades. Measure populated rows first.
		await expect(page.locator('[data-testid^="review-replay-btn-"]').first()).toBeVisible();
		await recordDecisionState(page, "trades");
		await wfSlider.focus();
		await page.keyboard.press("ArrowRight");
		await page.keyboard.press("ArrowRight");
		await page.keyboard.press("ArrowRight");
		const rail = page.getByTestId("review-waterfall-evidence-rail");
		await expect(rail).toBeVisible();
		await expect(wfSlider).toHaveAttribute("aria-valuetext", /第 4 .*择时价差/);
		await expect(page.getByRole("button", { name: /当前按「择时价差」筛选/ })).toBeVisible();
		await recordDecisionState(page, "timing");
		await page.keyboard.press("ArrowRight");
		await expect(wfSlider).toHaveAttribute("aria-valuenow", "4");
		await expect(wfSlider).toHaveAttribute("aria-valuetext", /主动否决.*\+1\.12 个百分点/);
		await expect(rail).toContainText("+1.12 个百分点");
		await expect(page.getByRole("button", { name: /当前按「主动否决」筛选/ })).toBeVisible();
		const activeCase = rail.getByRole("button", { name: /招商银行.*前高受阻/ });
		await expect(activeCase).toBeVisible();
		await expect(rail.locator('[data-testid^="waterfall-evidence-case-"]')).toHaveCount(0);
		await page.keyboard.press("Tab");
		await expect(activeCase).toBeFocused();
		await expect(page.getByTestId("status-bar-shortcut-hint")).toHaveText("展开否决依据 · 个案中 Esc 返回当前步骤");
		await page.keyboard.press("Enter");
		await expect(rail).toContainText("sig-n3-archived-cmb");
		await expect(activeCase).toBeFocused();
		await expect(activeCase).toHaveCSS("outline-style", "solid");
		await expect(activeCase).toHaveCSS("outline-width", "2px");
		const focusClearance = await activeCase.evaluate((button) => {
			const detail = button.nextElementSibling;
			if (!detail) throw new Error("展开后缺少逐笔否决依据");
			const style = getComputedStyle(button);
			const edge = button.getBoundingClientRect().bottom + parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset);
			return detail.getBoundingClientRect().top - edge;
		});
		expect(focusClearance).toBeGreaterThanOrEqual(0);
		await page.keyboard.press("Escape");
		await expect(wfSlider).toBeFocused();
		await expect(wfSlider).toHaveAttribute("aria-valuenow", "4");
		await page.evaluate(() => document.fonts.ready);
		const reviewBounds = await page
			.locator('[data-slot="split-pane-left"]')
			.filter({ has: wfSlider })
			.evaluate((el) => ({
				h: el.clientHeight,
				total: el.scrollHeight,
				ratio: el.scrollHeight / el.clientHeight,
				top: el.scrollTop,
			}));
		await recordDecisionState(page, "veto");
		await test
			.info()
			.attach("review-veto-4", { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
		await test
			.info()
			.attach("review-veto-4-row", {
				body: JSON.stringify({
					reviewBounds,
					rail: await rail.innerText(),
					step: await wfSlider.getAttribute("aria-valuetext"),
				}),
				contentType: "application/json",
			});
		expect(reviewBounds.ratio, JSON.stringify(reviewBounds)).toBeLessThanOrEqual(1.3);
		// Fifth step is a veto. Sixth step has actual executions to open and return to.
		await page.keyboard.press("ArrowRight");
		await expect(wfSlider).toHaveAttribute("aria-valuenow", "5");
		const executions = rail.locator('[data-testid^="waterfall-evidence-case-"]');
		await expect(executions).toHaveCount(2);
		for (const execution of await executions.all()) {
			await expect(execution).toContainText(/\d+ 股 · 买价 ¥[\d.,]+ · (卖价 (¥[\d.,]+|待核)|持仓未平).*回放/);
			await expect(execution).toBeInViewport({ ratio: 1 });
		}
		// A visible replay button alone can hide the bottom of the second trade behind the status bar.
		const density = await page.locator("html").getAttribute("data-density");
		await page.evaluate(() => document.documentElement.setAttribute("data-density", "relaxed"));
		try {
			const trades = page.getByRole("table", { name: "周期逐笔交易复盘表" }).locator("tbody tr");
			await expect(trades.nth(1)).toBeInViewport({ ratio: 1 });
		} finally {
			await page.evaluate((value) => {
				if (value === null) document.documentElement.removeAttribute("data-density");
				else document.documentElement.setAttribute("data-density", value);
			}, density);
		}
		await recordDecisionState(page, "linked");
		const curtain=await page.addStyleTag({content:'body::after{content:"";position:fixed;inset:0;z-index:2147483647;pointer-events:auto}'});
		expect(await countReachableReplays(page)).toBe(0);
		await curtain.evaluate(el=>el.parentNode?.removeChild(el));
		expect(await countReachableReplays(page)).toBe(2);
		for(const index of [0,1]){
			const execution=executions.nth(index);
			const id=(await execution.getAttribute("data-testid"))?.replace("waterfall-evidence-case-","");
			for(let i=0;i<=index;i++)await page.keyboard.press("Tab");
			await expect(execution).toBeFocused();
			await expect(page.getByTestId("status-bar-shortcut-hint")).toContainText("回放成交 K 线");
			await page.keyboard.press("Enter");
			const replayFromRow=page.getByTestId("review-trade-replay-drawer");
			await expect(replayFromRow).toBeFocused();
			await expect(replayFromRow).toHaveAttribute("data-trade-id",String(id));
			await page.keyboard.press("Escape");
			await expect(replayFromRow).toHaveCount(0);
			await expect(execution).toBeFocused();
			await page.keyboard.press("Escape");
			await expect(wfSlider).toBeFocused();
			await expect(wfSlider).toHaveAttribute("aria-valuenow","5");
		}
		if (reviewSize) await page.setViewportSize(reviewSize);

        // Return to the exact tagged trade rather than inferring the first item.
        await page.getByTestId("review-tab-tags").click();
        const jumpTag = page.getByTestId("review-tag-jump-tca-ICT_FVG");
        await jumpTag.click();
        const taggedRow = page.locator("[data-testid^='tca-trade-row-']").last();
        await expect(taggedRow).toBeVisible();
        const taggedTrade = (await taggedRow.getAttribute("data-testid"))?.slice("tca-trade-row-".length);
        if(!taggedTrade)throw new Error("tagged execution lacks an identity");
        await taggedRow.getByRole("button",{name:"#ICT_FVG"}).click();
        await expect(jumpTag).toBeFocused();
        await expect(page.getByTestId("review-last-read-tag-badge")).toContainText(taggedTrade);
        await jumpTag.click();
        await expect(page.getByTestId(`tca-trade-row-${taggedTrade}`)).toHaveAttribute("data-highlighted","true");
        await page.getByTestId("tca-return-to-discipline-tag").click();
        await expect(jumpTag).toBeFocused();
        await test.info().attach("tca-tag-return",{body:await page.screenshot(),contentType:"image/png"});

        // Enter Full-Canvas Anti-Peeking Blind Replay and inspect real HTTP payload to prove ZERO future bar leakage!
		const createBlindRespPromise = page.waitForResponse(
			(res) =>
				res.url().includes("/api/v1/portfolio/reviews/blind-replay/sessions") && res.request().method() === "POST",
		);
		await page.getByTestId("review-open-blind-replay").click();
		const createBlindResp = await createBlindRespPromise;
		expect(createBlindResp.status()).toBe(201);
		const blindInitData = (await createBlindResp.json()).data as {
			step_view: {
				current_step: number;
				visible_bars: Array<{ bar_index: number }>;
				revealed_outcome: unknown;
			};
		};
		expect(blindInitData.step_view.revealed_outcome).toBeNull();
		expect(
			blindInitData.step_view.visible_bars.every((b) => b.bar_index <= blindInitData.step_view.current_step),
		).toBe(true);

		// Global shell QueryClock pill & Review future calendar MUST be hidden in full-canvas mode!
		await expect(page.getByTestId("blind-replay-workspace")).toBeVisible();
		await expect(page.getByTestId("query-clock-pill")).toHaveCount(0);
		await expect(page.getByTestId("review-cash-identity")).toHaveCount(0);
		await expect(page.getByTestId("blind-replay-caliber-badge")).toContainText("首次盲测");
		const barsBox = page.getByTestId("blind-replay-visible-bars");
		const initCount = Number((await barsBox.getAttribute("data-visible-count")) ?? "0");
		expect(initCount).toBeGreaterThanOrEqual(1);

		// Draft on initial bar -> step forward with ']' -> N3-7: target step MUST NOT inherit outgoing step's draft!
		await page.getByTestId("blind-replay-action-trim_half").click();
		await page.getByTestId("blind-replay-draft-note").fill("初始柱减仓推演草稿");
		await page.locator("body").click({ position: { x: 40, y: 40 } });
		await page.keyboard.press("]");
		await expect(barsBox).toHaveAttribute("data-visible-count", String(initCount + 1));
		await expect(page.getByTestId("blind-replay-draft-note")).toHaveValue("");

		const trimRadio = page.getByTestId("blind-replay-action-trim_half");
		const radioBoxBefore = await trimRadio.boundingBox();
		expect(radioBoxBefore).not.toBeNull();

		// Press '[' to rewind -> caliber switches to 回看, prior draft restored, AND decision radio moves 0px!
		await page.keyboard.press("[");
		await expect(page.getByTestId("blind-replay-caliber-badge")).toContainText("回看");
		await expect(page.getByTestId("blind-replay-draft-note")).toHaveValue("初始柱减仓推演草稿");
		const radioBoxAfter = await trimRadio.boundingBox();
		expect(radioBoxAfter).not.toBeNull();
		expect(Math.abs(radioBoxAfter!.x - radioBoxBefore!.x)).toBeLessThanOrEqual(0.5);
		expect(Math.abs(radioBoxAfter!.y - radioBoxBefore!.y)).toBeLessThanOrEqual(0.5);

		// Lock & reveal -> honest 回看 caliber + revealed outcome -> Retry -> 再次练习 -> Exit restores global shell
		await page.getByTestId("blind-replay-lock-btn").click();
		await expect(page.getByTestId("blind-replay-outcome-panel")).toBeVisible();
		await expect(page.getByTestId("blind-replay-caliber-badge")).toContainText("回看");
		await expectNoSeriousA11yBothThemes(page);

		await page.getByTestId("blind-replay-retry-btn").click();
		await expect(page.getByTestId("blind-replay-caliber-badge")).toContainText("再次练习");
		await expect(page.getByTestId("blind-replay-outcome-panel")).toHaveCount(0);

		await page.getByTestId("blind-replay-exit-btn").click();
		await expect(page.getByTestId("query-clock-pill")).toBeVisible();

		// 5. Historical QueryClock 3-Layer Rules & Writable Private Research Notes persisting in SQLite
		await page.goto(`${webOrigin}/research/backtests/n3-bt-base`, { waitUntil: "networkidle" });
		await page.getByTestId("query-clock-pill").click();
		await page.getByTestId("query-clock-date-input").fill("2026-06-03");
		await page.getByTestId("query-clock-phase-POST_CLOSE").click();
		await page.keyboard.press("Escape");

		const strip = page.getByTestId("backtest-temporal-layers-strip");
		await expect(strip).toContainText("快照日");
		await expect(strip).toContainText("2026-06-03");
		await expect(strip).toContainText("2026-06-05");
		await expect(strip).toContainText("独立报告 · 不属于 2026-06-03 当时可知信息");
		await expect(strip).toContainText("末样本日");
		await expect(strip).toContainText("游标读数日");

		// Private notes remain WRITABLE in historical snapshot mode & persist across reload!
		const noteInput = page.getByTestId("private-note-input");
		await expect(noteInput).toBeEnabled();
		await noteInput.fill("历史快照 2026-06-03 下的独立私人研究手记");
		await page.getByTestId("private-note-save").click();
		await expect(page.getByTestId("private-notes-panel")).toContainText("历史快照 2026-06-03 下的独立私人研究手记");

		// Independent-period pages preserve historical QueryClock via SPA navigation & show "独立时段 · 账本与计划只读"
		await page.getByRole("link", { name: "因子实验室" }).click();
		await expect(page).toHaveURL(/\/research\/factors/);
		await expect(page.getByTestId("historical-independent-banner")).toContainText("独立时段 · 账本与计划只读");
		await page.getByRole("link", { name: "市场" }).click();
		await page.getByRole("link", { name: "事件日历" }).click();
		await expect(page).toHaveURL(/\/markets\/calendar/);
		await expect(page.getByTestId("calendar-historical-notice")).toContainText("独立时段 · 账本与计划只读");
		await expect(page.getByTestId("calendar-open-personal-drawer")).toBeDisabled();

		await page.getByTestId("query-clock-banner-return-live").click();
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});
	// Design archive data.js factorMonths. Only the matched September 2025
	// counterfactual is supplied by the task. Missing months stay missing.
	test("eighteen original months keep the observed September positive in the three-row comparison", async ({
		page,
	}) => {
		test.setTimeout(75_000);
		const monthly = [
			["2025-07", "recovery", 0.06],
			["2025-08", "uptrend", 0.09],
			["2025-09", "crash", -0.02],
			["2025-10", "oscillation", 0.07],
			["2025-11", "recovery", 0.08],
			["2025-12", "uptrend", 0.05],
			["2026-01", "oscillation", 0.09],
			["2026-02", "oscillation", 0.11],
			["2026-03", "crash", -0.03],
			["2026-04", "uptrend", 0.07],
			["2026-05", "oscillation", 0.05],
			["2026-06", "recovery", 0.08],
			["2026-07", "uptrend", 0.06],
			["2026-08", "uptrend", 0.04],
			["2026-09", "crash", 0.1],
			["2026-10", "oscillation", 0.07],
			["2026-11", "recovery", 0.08],
			["2026-12", "uptrend", 0.09],
		] as const;
		const response = await page.request.post(`${apiOrigin}/api/v1/research/study-drafts`, {
			headers: API_HEADERS,
			data: {
				preset_key: "small-cap-quality-rev",
				formula: "ts_pct_change(eq.close, 5)",
				universe_scope: "csi800",
				start_date: "2025-07-01",
				end_date: "2026-12-15",
				cost_bps: 15,
				question_type: "crash_breadth",
				regime_highlight: "急跌",
				validation_scope: "all_target_regime",
				observation_months: ["2025-09", "2026-03", "2026-09"],
				active_month: "2026-09",
				origin_snapshot: {
					rule_version: "regime_rule_v1",
					target_regime: "crash",
					monthly_observations: monthly.map(([month, regime, raw_ic]) => ({
						month,
						regime,
						raw_ic,
						post_filter_ic: month === "2025-09" ? 0.01 : null,
					})),
				},
			},
		});
		expect(response.status(), await response.text()).toBe(201);
		const save = await response.json();
		const study = save.data.study_id;
		expect(study).toBeTruthy();
		await test.info().attach("original-months", { body: JSON.stringify(save), contentType: "application/json" });
		await page.goto(`${webOrigin}/research/factors?month=2026-03&studyId=${study}`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("saved-observation-2026-03")).toContainText("0.030");
		await expect(page.getByTestId("saved-observation-2026-03").getByRole("button")).toBeFocused();
		await expect(page.getByTestId(/^saved-observation-\d{4}-\d\d$/)).toHaveCount(18);
		await recordDecisionState(page, "c1");
		const savedTable = page.getByRole("region", { name: "保存的研究月表" });
		await expect(savedTable).toContainText(/保存时.*观察 2026-09.*定位配对月 2025-09.*-0.020 → \+0.010.*预览 2026-03/);
		await savedTable.getByRole("button",{name:"定位配对月 2025-09"}).click();
		await expect(page.getByTestId("saved-observation-2025-09")).toBeFocused();
		await expect(page.getByTestId("saved-observation-2026-03")).toHaveAttribute("aria-selected","true");
		await page.goto(`${webOrigin}/research/factors?month=2026-09&studyId=${study}`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("saved-observation-2026-09")).toContainText("+0.100");
		await expect(page.getByTestId("saved-observation-2026-09").getByRole("button")).toBeFocused();
		await recordDecisionState(page, "c2");
		await page.goto(`${webOrigin}/research/strategies/strat-n3-alpha?studyId=${study}`, { waitUntil: "networkidle" });
		const panel = page.getByTestId("strategy-study-draft-panel");
		const badge = panel.getByTestId("study-scope-ratio-badge");
		const row = panel.getByTestId("study-scope-row-2026-09");
		const fullTimeline = panel.getByTestId("study-full-timeline-disclosure");
		const ensureFullTimelineOpen = async () => {
			if ((await fullTimeline.count()) > 0 && (await fullTimeline.getAttribute("open")) === null) {
				await fullTimeline.locator("summary").click();
			}
		};
		await expect(panel.getByTestId("study-scope-coverage-badge")).toContainText("3 / 18");
		await expect(badge).toContainText("3 / 3");
		await expect(panel.getByTestId("study-target-month-2026-09")).toBeVisible();
		await expect(panel.getByTestId("study-target-month-2026-09")).toContainText("+0.100");
		await expect(panel.getByTestId("study-target-month-2026-09")).toBeInViewport({ ratio: 1 });
		await ensureFullTimelineOpen();
		await expect(panel.getByTestId(/^study-scope-row-/)).toHaveCount(18);
		await row.scrollIntoViewIfNeeded();
		await expect(row).toHaveAttribute("data-included", "true");
		await expect(row).toHaveAttribute("aria-selected", "true");
		await expect(row).toContainText("+0.100");
		await expect(row).toBeInViewport({ ratio: 1 });
		await page.emulateMedia({ reducedMotion: "reduce" });
		const first = await row.boundingBox();
		await recordDecisionState(page, "c3");
		await expect(panel).toContainText("保存时 2026-09");
		await panel.getByTestId("study-scope-toggle-failed_only").click();
		await expect(badge).toContainText("2 / 3");
		await expect(panel.getByTestId("study-scope-paired-badge")).toContainText("1 / 2");
		await expect(panel).toContainText("同月配对 IC 变化 +0.030");
		await expect(panel).toContainText("缺同月对照 2026-03");
		await expect(row).toHaveAttribute("data-included", "false");
		await expect(row).toContainText("+0.100");
		await expect(row).toContainText("本次未纳入");
		await expect(row).toBeInViewport({ ratio: 1 });
		const second = await row.boundingBox();
		expect(first && second && Math.abs(first.y - second.y)).toBeLessThanOrEqual(1);
		await recordDecisionState(page, "c4");
		await page.reload({ waitUntil: "networkidle" });
		await expect(badge).toContainText("2 / 3");
		await ensureFullTimelineOpen();
		await expect(row).toHaveAttribute("aria-selected", "true");
		await panel.getByTestId("study-scope-toggle-all_target_regime").click();
		await expect(badge).toContainText("3 / 3");
		await expect(row).toHaveAttribute("data-included", "true");
		await expect(panel.getByTestId(/^study-scope-row-/)).toHaveCount(18);
	});
});
