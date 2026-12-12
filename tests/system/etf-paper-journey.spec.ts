import { expect, test } from "@playwright/test";

const apiOrigin = process.env["DITTO_SYSTEM_API_ORIGIN"];
if (!apiOrigin) throw new Error("DITTO_SYSTEM_API_ORIGIN is required");

test.use({ timezoneId: "Asia/Shanghai" });

test("approved ETF target fills once through the real Paper ledger", async ({
	page,
	request,
}) => {
	const fixtureResponse = await request.get(
		`${apiOrigin}/system-fixture/etf-paper`,
	);
	expect(fixtureResponse.ok()).toBe(true);
	const fixture = (await fixtureResponse.json()) as {
		signal_reference: string;
		signal_version: string;
		execution_version: string;
		review_date: string;
		review_version: string;
		account_id: string;
	};
	await page.goto("/markets");
	const workspace = page.locator('[data-info-unit="etf-candidates"]');
	await workspace.getByLabel("研究日期").fill("2026-09-01");
	await workspace.getByLabel("知识截止").fill("2026-09-01T17:00");
	await workspace.getByLabel("来源快照").selectOption(fixture.signal_reference);
	await workspace.getByLabel("指数暴露").fill("000300.SH");
	await expect(
		workspace.getByRole("checkbox", { name: /沪深300ETF-Paper验收/ }),
	).toBeVisible();
	// 用户故事 15：暴露、成本与价格/NAV 各自日期口径清楚，缺失如实说明。
	const candidate = workspace.locator("details", { hasText: "沪深300ETF-Paper验收" });
	await candidate.locator("summary").click();
	await expect(candidate.getByText("跟踪指数")).toBeVisible();
	await expect(
		candidate.getByText(/2026-09-01 · 披露 2026-09-01T08:00:00Z/).first(),
	).toBeVisible();
	await expect(candidate.getByText("原始收盘价")).toBeVisible();
	await expect(candidate.getByText(/缺失（/).first()).toBeVisible();
	await candidate.locator("summary").click();
	await workspace
		.getByRole("checkbox", { name: /沪深300ETF-Paper验收/ })
		.check();
	await workspace.getByLabel("现金比例").fill("0.5");
	await workspace.getByLabel("配置理由").fill("recorded acceptance target");
	await workspace.getByLabel("权重模式").selectOption("manual");
	await workspace.getByLabel("ETF 510300 权重").fill("0.8");
	await workspace.getByRole("button", { name: "保存候选版本" }).click();
	await expect(workspace.getByRole("alert")).toContainText("保存失败");
	await expect(workspace.getByLabel("ETF 510300 权重")).toHaveValue("0.8");
	await workspace.getByLabel("权重模式").selectOption("equal");
	await workspace.getByRole("button", { name: "保存候选版本" }).click();
	await expect(workspace.getByText(/已保存 etf-allocation-/)).toBeVisible();
	const allocationId = new URL(page.url()).searchParams.get("etfAllocation");
	const versionId = new URL(page.url()).searchParams.get("etfVersion");
	expect(allocationId).toBeTruthy();
	expect(versionId).toBeTruthy();
	await workspace.getByLabel("审查人").fill("browser reviewer");
	await workspace.getByLabel("审查理由").fill("approved recorded target");
	await workspace.getByRole("button", { name: "提交审查" }).click();
	await workspace.getByRole("button", { name: "研究审查通过" }).click();
	// 限定已保存段落的状态行：失效刷新后的「已保存配置」option 也含该状态。
	await expect(workspace.getByText(/· review_approved ·/)).toBeVisible();
	await workspace.getByLabel("Paper 账户").selectOption(fixture.account_id);
	await workspace.getByLabel("下一交易日").fill("2026-09-02");
	await workspace.getByLabel("信号日数据版本").fill(fixture.signal_version);
	await workspace.getByLabel("交接证据截止时间").fill("2026-09-01T17:00");
	await workspace.getByLabel("Paper 授权人").fill("browser operator");
	await workspace
		.getByLabel("Paper 授权理由")
		.fill("controlled recorded execution");
	await workspace.getByRole("button", { name: "授权此版本进入 Paper" }).click();
	await workspace.getByRole("button", { name: "创建 Paper 会话" }).click();
	await expect(workspace.getByText(/Paper 会话 .+ 已创建/)).toBeVisible();
	const sessionId = new URL(page.url()).searchParams.get("paperSession");
	expect(sessionId).toBeTruthy();
	await page.reload();
	await expect(workspace.getByText(/Paper 会话 .+ 已创建/)).toBeVisible();
	await workspace.getByLabel("执行日证据截止时间").fill("2026-09-03T16:00");
	await workspace.getByLabel("执行日数据版本").fill(fixture.execution_version);
	await workspace.getByLabel("执行日证据截止时间").fill("2026-09-02T14:00");
	await workspace.getByRole("button", { name: "按已批准意图模拟成交" }).click();
	await expect(workspace.getByRole("alert")).toContainText("Paper 执行失败");
	await workspace.getByLabel("执行日证据截止时间").fill("2026-09-03T16:00");
	await workspace.getByRole("button", { name: "按已批准意图模拟成交" }).click();
	await expect(workspace.getByText(/工具 510300：filled/)).toBeVisible();
	const ledger = await request.get(
		`${apiOrigin}/api/v1/paper/accounts/${fixture.account_id}/ledger?as_of=2026-09-02`,
	);
	expect(ledger.status()).toBe(200);
	const firstEvents = ((await ledger.json()) as { data: { events: unknown[] } })
		.data.events;
	expect(firstEvents).toHaveLength(2);
	await workspace.getByRole("button", { name: "按已批准意图模拟成交" }).click();
	const replay = await request.get(
		`${apiOrigin}/api/v1/paper/accounts/${fixture.account_id}/ledger?as_of=2026-09-02`,
	);
	expect(
		((await replay.json()) as { data: { events: unknown[] } }).data.events,
	).toEqual(firstEvents);
	await workspace.getByLabel("配置理由").fill("recorded acceptance revision");
	await workspace.getByRole("button", { name: "保存候选版本" }).click();
	await expect
		.poll(() => new URL(page.url()).searchParams.get("etfVersion"))
		.not.toBe(versionId);
	const originalUrl = new URL(page.url());
	originalUrl.searchParams.set("etfVersion", versionId ?? "");
	await page.goto(originalUrl.toString());
	await expect(workspace.getByLabel("配置理由")).toHaveValue(
		"recorded acceptance target",
	);
	await workspace.getByLabel("复盘账户").selectOption(`paper:${fixture.account_id}`);
	await workspace.getByRole("link", { name: "查看配置与账户复盘" }).click();
	const review = page.getByRole("region", { name: "ETF 配置复盘" });
	await expect(review.getByLabel("复盘配置版本")).toHaveValue(versionId ?? "");
	await review.getByLabel("复盘账本日期").fill("2026-09-02");
	await expect(review.getByText(/Paper 模拟成交账本/)).toBeVisible();
	await expect(review.getByText(/510300：实际/)).toBeVisible();
	await expect(review.getByText(/缺少同日价格证据，无法计算实际权重/)).toBeVisible();
	const reviewDay = fixture.review_date;
	await review.getByLabel("复盘账本日期").fill(reviewDay);
	await review.getByLabel("复盘规范数据版本").fill(fixture.review_version);
	await review.getByLabel("复盘知识截止").fill("2026-09-03T14:00");
	// The pre-evidence cutoff hides target details and fails the valuation.
	await expect(review.getByText(/所选知识截止早于该版本/)).toBeVisible();
	await expect(review.getByText(/估值失败：/)).toBeVisible();
	await review.getByLabel("复盘知识截止").fill(`${reviewDay}T17:00`);
	const valuationResponse = await request.get(
		`${apiOrigin}/api/v1/portfolio/etf-allocations/${allocationId}/versions/${versionId}/review`,
		{ params: { account_kind: "paper", account_id: fixture.account_id, as_of: reviewDay, knowledge_cutoff: `${reviewDay}T09:00:00Z`, data_version_ids: fixture.review_version } },
	);
	expect(valuationResponse.status(), await valuationResponse.text()).toBe(200);
	const valuationData = (await valuationResponse.json()) as {
		data: {
			target: { positions: { weight: string }[]; cash_weight: string };
			actual: { positions: { weight: string }[]; cash_weight: string };
			actual_exposure: Record<string, string>;
			unknown_exposure_instrument_ids: number[];
		};
	};
	expect(Number(valuationData.data.target.positions[0]?.weight)).toBeCloseTo(0.5, 6);
	expect(Number(valuationData.data.actual.positions[0]?.weight)).toBeGreaterThan(0.5);
	expect(valuationData.data.actual_exposure).toEqual({});
	expect(valuationData.data.unknown_exposure_instrument_ids).toContain(2000101);
	const valued = review.getByRole("region", { name: "ETF 目标与实际估值" });
	await expect(valued.getByText(/ETF 510300：目标/)).toBeVisible();
	await expect(valued.getByText(/已知同指数实际暴露：未知/)).toBeVisible();
	await expect(valued.getByText(/指数归属未知的实际持仓：510300/)).toBeVisible();
	await expect(valued.getByText(/目标现金 .*实际现金 .*现金差异/)).toBeVisible();
	await expect(page.getByTestId("history-comparison-submit")).toBeDisabled();
	await page.reload();
	await expect(review.getByLabel("复盘配置版本")).toHaveValue(versionId ?? "");
	await expect(review.getByLabel("复盘账户")).toHaveValue(`paper:${fixture.account_id}`);
	await expect(review.getByLabel("复盘账本日期")).toHaveValue(reviewDay);
	await expect(valued.getByText(/ETF 510300：目标/)).toBeVisible();
	await page.goBack();
	await expect(review.getByLabel("复盘配置版本")).toHaveValue(versionId ?? "");
	await review.getByRole("link", { name: "返回 ETF 配置" }).click();
	await expect(workspace.getByLabel("已保存版本")).toHaveValue(versionId ?? "");
});

test("restricted ETF cannot enter Paper and returns to tool selection", async ({
	page,
	request,
}) => {
	const fixtureResponse = await request.get(
		`${apiOrigin}/system-fixture/etf-paper`,
	);
	expect(fixtureResponse.ok()).toBe(true);
	const fixture = (await fixtureResponse.json()) as {
		signal_reference: string;
		signal_version: string;
		account_id: string;
	};
	await page.goto("/markets");
	const workspace = page.locator('[data-info-unit="etf-candidates"]');
	await workspace.getByLabel("研究日期").fill("2026-09-01");
	await workspace.getByLabel("知识截止").fill("2026-09-01T17:00");
	await workspace.getByLabel("来源快照").selectOption(fixture.signal_reference);
	await workspace.getByLabel("指数暴露").fill("000300.SH");
	await workspace.getByRole("checkbox", { name: /受限ETF-Paper验收/ }).check();
	await workspace.getByLabel("现金比例").fill("0.5");
	await workspace.getByLabel("配置理由").fill("restricted tool refusal");
	await workspace.getByRole("button", { name: "保存候选版本" }).click();
	await expect(workspace.getByText(/已保存 etf-allocation-/)).toBeVisible();
	await workspace.getByLabel("审查人").fill("browser reviewer");
	await workspace.getByLabel("审查理由").fill("research approval only");
	await workspace.getByRole("button", { name: "提交审查" }).click();
	await workspace.getByRole("button", { name: "研究审查通过" }).click();
	await workspace.getByLabel("Paper 账户").selectOption(fixture.account_id);
	await workspace.getByLabel("下一交易日").fill("2026-09-02");
	await workspace.getByLabel("信号日数据版本").fill(fixture.signal_version);
	await workspace.getByLabel("交接证据截止时间").fill("2026-09-01T17:00");
	await workspace.getByLabel("Paper 授权人").fill("browser operator");
	await workspace
		.getByLabel("Paper 授权理由")
		.fill("check restriction at handoff");
	await workspace.getByRole("button", { name: "授权此版本进入 Paper" }).click();
	await workspace.getByRole("button", { name: "创建 Paper 会话" }).click();
	await expect(workspace.getByRole("alert")).toContainText(
		"not investable; choose alternatives",
	);
	await expect(workspace.getByRole("alert")).toContainText("Lake v2 lacks the requested ETF bar");
	// The refusal names the restricted tool by its business ticker.
	await expect(workspace.getByRole("alert")).toContainText("510301");
	await expect(workspace.getByRole("alert")).not.toContainText("2000102");
	await expect(
		workspace.getByRole("link", { name: "返回工具选择" }),
	).toHaveAttribute("href", "#etf-tool-selection");
	expect(new URL(page.url()).searchParams.has("paperSession")).toBe(false);
});

test("signal and execution ETF publications survive handoff and execution", async ({ request }) => {
	const fixture = await (await request.get(`${apiOrigin}/system-fixture/etf-paper`)).json();
	const allocation = `${apiOrigin}/api/v1/portfolio/etf-allocations/composed`;
	const post = async (url: string, key: string, data: object) => {
		const response = await request.post(url, { headers: { "Idempotency-Key": key }, data });
		expect(response.ok(), await response.text()).toBe(true);
		return (await response.json()).data;
	};
	const version = await post(`${allocation}/versions`, "save", {
		asof: "2026-09-01", knowledge_cutoff: "2026-09-01T09:00:00Z",
		source_snapshot_id: fixture.signal_reference, instrument_ids: [2000101],
		mode: "equal", cash_weight: "0.5", max_position_weight: "0.5",
		reason: "isolated combination contract, not LIVE configuration",
	});
	const base = `${allocation}/versions/${version.version_id}`;
	for (const action of ["submit", "approve"]) {
		await post(`${base}/review`, action, { action, actor: "recorded test", reason: "exact version" });
	}
	const identity = {
		account_id: "etf-composed-inputs", session_id: "composed-session",
		intended_trade_date: "2026-09-02",
	};
	const authorization = await post(`${base}/paper-authorizations`, "authorize", {
		...identity, actor: "recorded test", reason: "isolated Paper only",
	});
	const common = { ...identity, authorization_id: authorization.authorization_id, signal_date: "2026-09-01" };
	const handoff = {
		...common, decision_date: "2026-09-01", knowledge_cutoff: "2026-09-01T09:00:00Z",
        data_version_id: fixture.signal_version,
    };
    for (const [id, reason] of [["lake-v2:etf_daily:gen-999", "drifted"], ["f".repeat(64), "invalid"]]) {
        const rejectAllocation = `${apiOrigin}/api/v1/portfolio/etf-allocations/composed-reject-${reason}`;
        const rejectVersion = await post(`${rejectAllocation}/versions`, `save-${reason}`, {
            asof: "2026-09-01", knowledge_cutoff: "2026-09-01T09:00:00Z",
            source_snapshot_id: fixture.signal_reference, instrument_ids: [2000101],
            mode: "equal", cash_weight: "0.5", max_position_weight: "0.5",
            reason: `reject ${reason} data_version_id`,
        });
        const rejectBase = `${rejectAllocation}/versions/${rejectVersion.version_id}`;
        for (const action of ["submit", "approve"]) {
            await post(`${rejectBase}/review`, `${action}-${reason}`, {
                action, actor: "recorded test", reason: "exact version",
            });
        }
        const rejectIdentity = {
            account_id: "etf-composed-inputs",
            session_id: `composed-reject-${reason}`,
            intended_trade_date: "2026-09-02",
        };
        const rejectAuth = await post(`${rejectBase}/paper-authorizations`, `auth-${reason}`, {
            ...rejectIdentity, actor: "recorded test", reason: "isolated Paper rejection check",
        });
        const rejected = await request.post(`${rejectBase}/paper-handoffs`, {
            headers: { "Idempotency-Key": `reject-${reason}` },
            data: {
                ...rejectIdentity,
                authorization_id: rejectAuth.authorization_id,
                signal_date: "2026-09-01",
                decision_date: "2026-09-01",
                knowledge_cutoff: "2026-09-01T09:00:00Z",
                data_version_id: id,
            },
        });
        expect(rejected.status()).toBe(422);
        expect(await rejected.text()).toContain(reason);
    }
	await post(`${base}/paper-handoffs`, "handoff", handoff);
	const execution = {
		...common, execution_cutoff: "2026-09-03T08:00:00Z",
		data_version_id: fixture.execution_version,
	};
	const first = await post(`${base}/paper-executions`, "execute", execution);
	expect(first.outcomes[0].status).toBe("filled");
	expect(await post(`${base}/paper-executions`, "execute", execution)).toEqual(first);
	const persisted = await request.get(`${apiOrigin}/system-fixture/etf-paper/composed-rule-identity`);
	expect(await persisted.json()).toEqual({ rule_snapshot_id: `canonical:${fixture.execution_version}`, rule_cutoff: "2026-09-03T08:00:00+00:00" });
});

test("saved allocation reopens from the business list without a kept URL", async ({
	page,
	request,
}) => {
	const fixtureResponse = await request.get(
		`${apiOrigin}/system-fixture/etf-paper`,
	);
	expect(fixtureResponse.ok()).toBe(true);
	const fixture = (await fixtureResponse.json()) as { signal_reference: string };
	await page.goto("/markets");
	const workspace = page.locator('[data-info-unit="etf-candidates"]');
	await workspace.getByLabel("研究日期").fill("2026-09-01");
	await workspace.getByLabel("知识截止").fill("2026-09-01T17:00");
	await workspace.getByLabel("来源快照").selectOption(fixture.signal_reference);
	await workspace.getByLabel("指数暴露").fill("000300.SH");
	await workspace
		.getByRole("checkbox", { name: /沪深300ETF-Paper验收/ })
		.check();
	await workspace.getByLabel("配置名称").fill("etf-find-back");
	await workspace.getByLabel("现金比例").fill("0.5");
	await workspace.getByLabel("配置理由").fill("reopen from business list");
	await workspace.getByRole("button", { name: "保存候选版本" }).click();
	await expect(workspace.getByText(/已保存 etf-allocation-/)).toBeVisible();
	expect(new URL(page.url()).searchParams.get("etfAllocation")).toBe(
		"etf-find-back",
	);
	// 离开工作面后不带任何 URL 身份重新进入，仅凭业务列表找回配置。
	await page.goto("/markets");
	const reopened = page.locator('[data-info-unit="etf-candidates"]');
	await reopened.getByLabel("已保存配置").selectOption("etf-find-back");
	await expect(reopened.getByLabel("配置名称")).toHaveValue("etf-find-back");
	expect(await reopened.getByLabel("已保存版本").inputValue()).toBeTruthy();
	await expect(reopened.getByText(/目标权重 510300:/)).toBeVisible();
	await expect(reopened.getByLabel("配置理由")).toHaveValue(
		"reopen from business list",
	);
});
