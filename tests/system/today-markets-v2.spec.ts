import { expect, type Page, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

const expectNoSeriousA11y = expectNoSeriousA11yBothThemes;

test.describe.serial("Batch 1B-2: Today v2, Markets v2 (Macro / 5000-stock Heatmap / ETF), Instrument Hub v2", () => {
	test("P1 Today v2: continuous canvas, dual 24px readouts, directional bars, +390 vs +1,390 reconciliation, responsive rail, and SPA macro jump", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		// Pre-seed recent research preview & watchlist for real UI verification
		await page.addInitScript(() => {
			window.localStorage.setItem("ditto.market-watchlist.v1", JSON.stringify([100001, 100003]));
			window.localStorage.setItem(
				"ditto.recent-research.v1",
				JSON.stringify({
					title: "ETF 动量 20D vs 60D 对比",
					kind: "backtest",
					href: "/research/backtests",
					dateRange: "2026-01-02 → 2026-06-02",
					pinnedDate: "2026-05-15",
					baselineLabel: "沪深300",
					variantLabel: "动量 20D",
					dates: ["2026-04-01", "2026-05-15", "2026-06-02"],
					baselineValues: [1.0, 1.03, 1.06],
					variantValues: [1.0, 1.09, 1.16],
				}),
			);
		});

		await page.goto(`${webOrigin}/`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("today-canvas")).toBeVisible();
		await expect(page.getByTestId("today-canvas")).toHaveClass(/day-sheet/);

		// Dual 24px primary readouts: market breadth + home default account daily holding P&L (+390.00 元)
		await expect(page.getByTestId("today-breadth-primary")).toBeVisible();
		const pnlPrimary = page.getByTestId("today-account-pnl-primary");
		await expect(pnlPrimary).toContainText("+390.00");
		await expect(pnlPrimary).toContainText("元");

		// Directional positive (right Market Up) & negative (left Market Down) ContributionBars
		await expect(page.locator('[data-testid="contribution-bar-fill"][data-direction="positive"]').first()).toBeVisible();
		await expect(page.locator('[data-testid="contribution-bar-fill"][data-direction="negative"]').first()).toBeVisible();

		// Expand inline reconciliation separating +390 holding P&L from +1,390 equity change
		await page.getByTestId("today-reconciliation-toggle").click();
		const reconcile = page.getByTestId("today-reconciliation-detail");
		await expect(reconcile).toBeVisible();
		await expect(reconcile).toContainText("+390.00");
		await expect(reconcile).toContainText("+1,000.00");
		await expect(reconcile).toContainText("+1,390.00");
		await expect(reconcile).toContainText("恒等式核对一致");

		// Right-rail continue-last-research visible on desktop and collapses to top strip on <900px
		await expect(page.getByTestId("today-continue-rail")).toContainText("ETF 动量 20D vs 60D 对比");
		await page.setViewportSize({ width: 768, height: 844 });
		const railBox = await page.getByTestId("today-continue-rail").boundingBox();
		const canvasBox = await page.getByTestId("today-canvas").boundingBox();
		expect(railBox).not.toBeNull();
		expect(canvasBox).not.toBeNull();
		expect(railBox!.y).toBeLessThan(canvasBox!.y);

		// Restore desktop viewport, check a11y, then click macro pulse strip -> /markets?view=macro
		await page.setViewportSize({ width: 1366, height: 768 });
		await expectNoSeriousA11y(page);
		await page.getByTestId("today-macro-pulse-strip").click();
		await expect(page).toHaveURL(/\/markets\?view=macro/);
		await expect(page.getByTestId("macro-quadrant-erp")).toBeVisible();
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});

	test("P2 & P3 Markets v2: Macro 4Q + ALFRED QueryClock time-travel, 5,000-stock 60Hz Industry Heatmap, ETF Rotation + DittoTable presets, and retired routes absent", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		// 0. /markets Overview renders Tier 2 6-group live global macro/crypto matrix (local-224 G8C)
		await page.goto(`${webOrigin}/markets`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("markets-live-global-board")).toBeVisible();
		for (const groupKey of [
			"crypto",
			"us_treasury_yield",
			"precious_metal",
			"fx_and_dxy",
			"global_index",
			"us_index_futures",
		]) {
			await expect(page.getByTestId(`live-market-group-${groupKey}`)).toBeVisible();
		}
		await expect(page.getByTestId("live-spread-US10Y")).toContainText("10Y-2Y");
		await expect(page.getByTestId("live-spread-GC")).toContainText("期现");

		// 1. Macro 4-Quadrants + ALFRED vintage revision + QueryClock historical time-travel
		await page.goto(`${webOrigin}/markets?view=macro`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("macro-quadrant-erp")).toBeVisible();
		await expect(page.getByTestId("macro-quadrant-spread")).toContainText("7.220");
		await expect(page.getByTestId("macro-quadrant-liquidity")).toContainText("6,500");
		// Normalized gold/nasdaq chart (base=100) formats actual normalized values (never raw spot 2350/17050 on Y-axis),
		// prints raw spot prices separately, and renders explicit circle dots for single-point observations
		const riskAssetSvg = page.getByRole("img", { name: "黄金与纳指归一化相对走势图" });
		await expect(riskAssetSvg).toBeVisible();
		await expect(riskAssetSvg).not.toContainText("2350");
		await expect(riskAssetSvg).not.toContainText("17050");
		await expect(riskAssetSvg).toContainText("100.0");
		await expect(riskAssetSvg.locator('[data-testid="macro-mini-chart-dot-gold"]')).toBeVisible();
		await expect(riskAssetSvg.locator('[data-testid="macro-mini-chart-dot-nasdaq"]')).toBeVisible();
		await expect(page.getByTestId("macro-mini-chart-single-point-gold")).toContainText("单点");
		await expect(page.getByTestId("macro-risk-assets-spot")).toContainText("2350");
		await expect(page.getByTestId("macro-risk-assets-spot")).toContainText("17050");
		await expect(page.getByTestId("macro-quadrant-sentiment")).toContainText("IM");
		await expect(page.getByTestId("macro-alfred-vintages")).toContainText("PAYEMS");
		await expect(page.getByTestId("macro-alfred-vintages")).toContainText("+250");

		// Retired /markets/a-shares and /markets/industries are absent from sub-navigation
		await expect(page.locator('a[href="/markets/a-shares"]')).toHaveCount(0);
		await expect(page.locator('a[href="/markets/industries"]')).toHaveCount(0);

		// Dial global QueryClock back to 2026-05-20 POST_CLOSE -> June 2 revision disappears (no future leakage!)
		await page.getByTestId("query-clock-pill").click();
		await page.getByTestId("query-clock-date-input").fill("2026-05-20");
		await page.getByTestId("query-clock-phase-POST_CLOSE").click();
		await expect(page.getByTestId("query-clock-time-travel-banner")).toContainText("2026-05-20");
		await expect(page.getByTestId("macro-alfred-vintages")).toContainText("暂无新增 ALFRED 宏观修订记录");
		await page.keyboard.press("Escape");
		await page.getByTestId("query-clock-banner-return-live").click();
		await expect(page.getByTestId("macro-alfred-vintages")).toContainText("+250");

		// 2. SW L1 Industry Heatmap: dual mode toggle, 5,000-stock 60Hz Chromium frame delta p95 <= 33ms, drilldown + back state preservation
		await page.getByTestId("markets-view-tab-industry").click();
		await expect(page).toHaveURL(/view=industry/);
		await expect(page.getByTestId("industry-treemap-canvas")).toBeVisible();

		// Drill into 银行 first to verify all 4 explicit non-active statuses in equivalent DittoTable
		await page.getByTestId("industry-drill-801780.SI").click();
		await expect(page.getByTestId("industry-drilldown-header")).toContainText("银行");
		const bankTable = page.getByRole("table", { name: /银行 成分股/ });
		await expect(bankTable).toContainText("0.00% 平盘");
		await expect(bankTable).toContainText("停牌");
		await expect(bankTable).toContainText("缺值");
		await page.getByTestId("industry-drilldown-back").click();
		await expect(page.getByTestId("industry-selected-badge")).toContainText("银行");

		// Switch area mode to circ_mv & color mode to industry_net_flow, then drill into 5,000-stock 电子 industry
		await page.getByTestId("industry-area-circ_mv").click();
		await page.getByTestId("industry-color-industry_net_flow").click();
		await page.getByTestId("industry-drill-801080.SI").click();

		const canvas = page.getByTestId("industry-treemap-canvas");
		await expect(canvas).toHaveAttribute("data-node-count", "5000");

		// Measure real requestAnimationFrame frame deltas during continuous 60Hz pointer hover across 5,000 tiles.
		// Phase 1 completes warmup hover + 6 warmup frames completely BEFORE Phase 2 begins, then Phase 2 drives
		// continuous pointer movement across the canvas for the entire 24-frame measurement window and asserts
		// real hover events occurred during measurement. Strict <= 33ms thresholds remain unchanged.
		const box = await canvas.boundingBox();
		expect(box).not.toBeNull();
		const WARMUP_FRAMES = 6;
		const MEASURED_FRAMES = 24;
		const clampPoint = (step: number) => {
			const padX = Math.min(24, box!.width * 0.1);
			const padY = Math.min(24, box!.height * 0.1);
			const spanX = Math.max(1, box!.width - padX * 2);
			const spanY = Math.max(1, box!.height - padY * 2);
			const x = box!.x + padX + ((step * 73) % 97) / 97 * spanX;
			const y = box!.y + padY + ((step * 41) % 61) / 61 * spanY;
			return { x, y };
		};
		// Phase 1: warmup hover + 6 completed rAF frames (awaited before starting steady-state measurement).
		for (let i = 0; i < 3; i++) {
			const pt = clampPoint(i);
			await page.mouse.move(pt.x, pt.y);
		}
		const warmupDeltas = await page.evaluate((warmup) => {
			return new Promise<number[]>((resolve) => {
				const deltas: number[] = [];
				let prev = performance.now();
				function tick(now: number) {
					deltas.push(now - prev);
					prev = now;
					if (deltas.length >= warmup + 1) {
						resolve(deltas.slice(1));
					} else {
						requestAnimationFrame(tick);
					}
				}
				requestAnimationFrame(tick);
			});
		}, WARMUP_FRAMES);

		const MIN_HOVER_MOVES = 12;
		const MAX_MEASURED_FRAMES = MEASURED_FRAMES * 2;
		// Phase 2: steady-state >=24-frame rAF measurement overlapped with continuous mousemove on the canvas.
		let measuring = true;
		const measurePromise = page
			.evaluate(
				({ measured, minMoves, maxFrames }) => {
					return new Promise<{ measuredDeltas: number[]; pointerMoves: number }>((resolve) => {
						const el = document.querySelector('[data-testid="industry-treemap-canvas"]');
						let pointerMoves = 0;
						const onMove = () => {
							pointerMoves++;
						};
						el?.addEventListener("mousemove", onMove, { passive: true });
						const deltas: number[] = [];
						let prev = performance.now();
						function tick(now: number) {
							deltas.push(now - prev);
							prev = now;
							const sampleCount = deltas.length - 1;
							if (sampleCount >= measured && (pointerMoves >= minMoves || sampleCount >= maxFrames)) {
								el?.removeEventListener("mousemove", onMove);
								resolve({ measuredDeltas: deltas.slice(1), pointerMoves });
							} else {
								requestAnimationFrame(tick);
							}
						}
						requestAnimationFrame(tick);
					});
				},
				{ measured: MEASURED_FRAMES, minMoves: MIN_HOVER_MOVES, maxFrames: MAX_MEASURED_FRAMES },
			)
			.finally(() => {
				measuring = false;
			});
		for (let step = 3; measuring && step < 240; step++) {
			const pt = clampPoint(step);
			await page.mouse.move(pt.x, pt.y);
		}
		const { measuredDeltas, pointerMoves } = await measurePromise;
		const sorted = [...measuredDeltas].sort((a, b) => a - b);
		const minMs = sorted[0] ?? 0;
		const p50 = sorted[Math.floor(sorted.length * 0.5)] ?? 0;
		const p95 = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))] ?? 0;
		const maxMs = sorted[sorted.length - 1] ?? 0;
		const warmupMax = warmupDeltas.length ? Math.max(...warmupDeltas) : 0;
		const renderMs = Number((await canvas.getAttribute("data-render-ms")) ?? "999");
		const perfSummary = `renderMs=${renderMs.toFixed(2)}ms samples=${sorted.length} pointerMoves=${pointerMoves} min=${minMs.toFixed(2)}ms p50=${p50.toFixed(2)}ms p95=${p95.toFixed(2)}ms max=${maxMs.toFixed(2)}ms warmupMax=${warmupMax.toFixed(2)}ms`;
		test.info().annotations.push({
			type: "treemap-5000-perf",
			description: perfSummary,
		});
		console.log(`[treemap-5000-perf] ${perfSummary}`);
		expect(pointerMoves).toBeGreaterThanOrEqual(12);
		expect(renderMs).toBeLessThanOrEqual(33);
		expect(p95).toBeLessThanOrEqual(33);

		// Return back preserves circ_mv + industry_net_flow + selected industry highlight
		await page.getByTestId("industry-drilldown-back").click();
		await expect(page.getByTestId("industry-area-circ_mv")).toHaveAttribute("aria-pressed", "true");
		await expect(page.getByTestId("industry-color-industry_net_flow")).toHaveAttribute("aria-pressed", "true");
		await expect(page.getByTestId("industry-selected-badge")).toContainText("电子");

		// 3. ETF Rotation Matrix + DittoTable 4 task presets + localStorage persistence + J/K/Space quick chart split
		await page.getByTestId("markets-view-tab-etf").click();
		await expect(page).toHaveURL(/view=etf/);
		await expect(page.getByTestId("etf-bucket-cross_border_qdii")).toContainText("跨境 QDII");
		await expect(page.getByTestId("etf-qdii-lag-200002")).toContainText("T-2");

		// Switch preset & persist across reload
		await page.getByTestId("ditto-table-preset-pa_volume_price").click();
		await expect(page.getByTestId("ditto-table-preset-pa_volume_price")).toHaveAttribute("aria-pressed", "true");
		await page.reload({ waitUntil: "networkidle" });
		await expect(page.getByTestId("ditto-table-preset-pa_volume_price")).toHaveAttribute("aria-pressed", "true");

		// Switch back to ETF preset and open linked quick-chart split with Space + advance with J (updates split!) + close with Esc
		await page.getByTestId("ditto-table-preset-etf_momentum_flow").click();
		const firstRow = page.getByTestId("ditto-table-row").first();
		await firstRow.focus();
		await page.keyboard.press("Space");
		const split = page.getByTestId("linked-quick-chart-pane");
		await expect(split).toBeVisible();
		const firstSplitText = await split.textContent();
		await page.keyboard.press("j");
		await expect(split).not.toHaveText(firstSplitText ?? "");
		await page.keyboard.press("Escape");
		await expect(split).toHaveCount(0);

		await expectNoSeriousA11y(page);
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});

	test("P4 Instrument Hub v2: controlled ?tab= sync, naked K-line primary first, 30d risk-minefield pills, quarantine banner -> /system, and QDII lag badge", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		// 1. Stock A: /instruments/$id highlights '市场' domain with Markets sub-nav + naked K-line primary first
		await page.goto(`${webOrigin}/instruments/100001`, { waitUntil: "networkidle" });
		await expect(page.getByRole("navigation", { name: "主导航" }).getByRole("link", { name: "市场" })).toHaveAttribute(
			"aria-current",
			"page",
		);
		await expect(page.getByRole("navigation", { name: "市场子导航" })).toBeVisible();
		await expect(page.getByRole("tab", { name: "行情" })).toHaveAttribute("aria-selected", "true");
		await expect(page.getByRole("tab", { name: "概览" })).toHaveCount(0);
		await expect(page.getByTestId("query-clock-pill")).toContainText("06-04");
		await expect(page.getByTestId("risk-pill-share-float")).toContainText("3.20%");
		await expect(page.getByTestId("risk-pill-holder-trade")).toBeVisible();
		await expect(page.getByTestId("risk-pill-earnings")).toBeVisible();

		await page.getByTestId("risk-pill-share-float").click();
		await expect(page.getByTestId("risk-minefield-detail")).toContainText("首发股东甲");

		await page.getByRole("tab", { name: "财务与事件" }).click();
		await expect(page).toHaveURL(/\/instruments\/100001\?tab=fundamentals/);
		const fundamentals = page.getByTestId("instrument-fundamentals-ttm");
		await expect(fundamentals).toContainText("2026-03-31");
		await expect(fundamentals).toContainText("14.80");
		await expect(fundamentals).toContainText("+18.0%~+28.0%");

		// Back button restores ?tab=chart via controlled bidirectional sync
		await page.goBack();
		await expect(page).toHaveURL(/\/instruments\/100001(?:\?tab=chart)?$/);
		await expect(page.getByRole("tab", { name: "行情" })).toHaveAttribute("aria-selected", "true");

		// 2. Stock C: non-blocking adj_status='SUSPECT_JUMP' quarantine disclosure banner linking to /system
		await page.goto(`${webOrigin}/instruments/100003?tab=chart`, { waitUntil: "networkidle" });
		const quarantineBanner = page.getByTestId("instrument-quarantine-banner");
		await expect(quarantineBanner).toBeVisible();
		await expect(quarantineBanner).toContainText("ADJ_SUSPECT_JUMP");
		await expect(quarantineBanner).toContainText("BSE anchor reset to 1.0");
		await page.getByRole("link", { name: /查看系统隔离表/ }).click();
		await expect(page).toHaveURL(/\/system/);
		await expect(page.getByRole("heading", { name: "数据与调度" })).toBeVisible();
		await page.waitForLoadState("networkidle");

		// 3. QDII ETF: cross-border T-2 NAV lag & premium badge
		await page.goto(`${webOrigin}/instruments/200002?tab=chart`, { waitUntil: "networkidle" });
		const qdiiBadge = page.getByTestId("instrument-qdii-lag-badge");
		await expect(qdiiBadge).toBeVisible();
		await expect(qdiiBadge).toContainText("QDII 滞后 T-2");
		await expectNoSeriousA11y(page);

		expect(browserErrors).toEqual([]);
	});

	test("Stage N2D: Live pulse & 5s quotes active in session -> ZERO live network calls when QueryClock switches to historical, plus Esc trail unwind", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		// Fix Date.now() inside A-share continuous trading session (10:15 Asia/Shanghai) without freezing React/Query timers
		await page.clock.setFixedTime(new Date("2026-06-04T10:15:00+08:00"));

		let pulseCalls = 0;
		let quoteCalls = 0;
		page.on("request", (req) => {
			const url = req.url();
			if (url.includes("/api/v1/today/live-pulse")) pulseCalls += 1;
			if (url.includes("/api/v1/markets/live/quotes")) quoteCalls += 1;
		});

		await page.goto(`${webOrigin}/`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("live-market-pulse-bar")).toBeVisible();
		expect(pulseCalls).toBeGreaterThanOrEqual(1);

		// Switch QueryClock to historical -> LiveMarketPulseBar vanishes and ZERO live calls occur!
		await page.getByTestId("query-clock-pill").click();
		await page.getByTestId("query-clock-step-prev").click();
		await expect(page.getByTestId("query-clock-time-travel-banner")).toBeVisible();
		await expect(page.getByTestId("live-market-pulse-bar")).toHaveCount(0);

		const pulseCountAtSwitch = pulseCalls;
		const quoteCountAtSwitch = quoteCalls;
		await page.waitForTimeout(5500);
		expect(pulseCalls).toBe(pulseCountAtSwitch);
		expect(quoteCalls).toBe(quoteCountAtSwitch);

		// Return to live cleanly
		await page.getByTestId("query-clock-banner-return-live").click();
		await expect(page.getByTestId("query-clock-time-travel-banner")).toHaveCount(0);

		// Esc trail unwind: /markets?view=etf -> Space quick-chart -> 进入标的详情 -> Esc pops trail back to /markets!
		await page.goto(`${webOrigin}/markets?view=etf`, { waitUntil: "networkidle" });
		const firstRow = page.getByTestId("ditto-table-row").first();
		await firstRow.focus();
		await page.keyboard.press("Space");
		const split = page.getByTestId("linked-quick-chart-pane");
		await expect(split).toBeVisible();
		await split.getByTestId("quick-chart-expand").click();
		await expect(page).toHaveURL(/\/instruments\//);
		await expect(page.getByRole("tab", { name: "行情" })).toBeVisible();
		await expect(page.getByTestId("shell-trail-back")).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(page).toHaveURL(/\/markets/);

		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});
});
