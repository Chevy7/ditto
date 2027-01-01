import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { parseDecisionContextSearch, sanitizeIntraSiteReturnTo, useQueryClockStore } from "@/entities/query-clock";
import { restoreTrailFrameDom, useNavigationTrailStore } from "@/features/navigation";
import {
	clearScopedSessionDraftIfMatching,
	readScopedSessionDraft,
	writeScopedSessionDraft,
} from "@/lib/scoped-session-draft";
import { Route as RiskRoute, type RiskRouteSearch } from "@/routes/portfolio/risk";
import { server } from "@/test/setup-msw";
import * as manualAccountsApi from "../../api/manual-accounts";
import { RiskPage } from "../../risk/components/risk-page";
import { useManualDraftsStore } from "../stores/manual-drafts-store";
import { AccountPerformanceStrip } from "./account-performance-strip";
import { ManualAccountEntry } from "./manual-account-entry";
import {
	ManualAccountOnboardingWizard,
	parsePastedLots,
	validateOnboardingLotRow,
} from "./manual-account-onboarding-wizard";

function renderWithQuery(ui: React.ReactElement) {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("C3.1 DecisionContext URL validation", () => {
	it("flags invalid date 2026-13-70, invalid phase, duplicate conflict, and external returnTo", () => {
		const parsed = parseDecisionContextSearch({
			account_id: "manual-1",
			plan_id: "plan-1",
			plan_version: "2",
			observeDate: "2026-13-70",
			phase: "MIDDAY",
			lake_generation_id: "9007199254740993",
			returnTo: "https://evil.example/steal",
			as_of_date: ["2026-06-05", "2026-12-24"],
		});
		expect(parsed.accountId).toBe("manual-1");
		expect(parsed.planId).toBe("plan-1");
		expect(parsed.planVersion).toBe(2);
		expect(parsed.observeDate).toBeUndefined();
		expect(parsed.phase).toBeUndefined();
		expect(parsed.anomalies.map((a) => a.field)).toContain("lake_generation_id");
		expect(parsed.returnTo).toBeUndefined();
		const kinds = new Set(parsed.anomalies.map((a) => a.kind));
		expect(kinds.has("invalid_date")).toBe(true);
		expect(kinds.has("missing_phase")).toBe(true);
		expect(kinds.has("duplicate_param_conflict")).toBe(true);
		expect(kinds.has("invalid_return_to")).toBe(true);
	});

	it("allows valid intra-site returnTo and blocks protocol-relative / unknown prefixes", () => {
		expect(sanitizeIntraSiteReturnTo("/portfolio/signals?mode=verify").value).toBe("/portfolio/signals?mode=verify");
		expect(sanitizeIntraSiteReturnTo("//evil.example").anomaly?.kind).toBe("invalid_return_to");
		expect(sanitizeIntraSiteReturnTo("/unknown-app/x").anomaly?.kind).toBe("invalid_return_to");
		expect(sanitizeIntraSiteReturnTo(["/markets", "/system"]).anomaly?.kind).toBe("duplicate_param_conflict");
	});
});

describe("C3.2 Scoped session draft isolation", () => {
	beforeEach(() => {
		window.sessionStorage.clear();
	});

	it("isolates drafts by (task, accountId, objectId, clockKey, version) and clears only matching version", () => {
		const scopeA = {
			task: "signal-plan-draft",
			accountId: "manual-a",
			objectId: "sig-1",
			clockKey: "2026-06-05:POST_CLOSE",
			version: 1,
		};
		const scopeB = { ...scopeA, accountId: "manual-b" };
		const wr = writeScopedSessionDraft(scopeA, { shares: "300" }, "manual-a (06-05)");
		expect(wr.ok).toBe(true);
		expect(wr.storageUnprotected).toBe(false);

		const hitA = readScopedSessionDraft<{ shares: string }>(scopeA);
		expect(hitA.draft?.payload.shares).toBe("300");

		const missB = readScopedSessionDraft<{ shares: string }>(scopeB);
		expect(missB.draft).toBeNull();
		expect(missB.staleOriginNotice).toContain("manual-a (06-05)");

		expect(clearScopedSessionDraftIfMatching(scopeB)).toBe(false);
		expect(readScopedSessionDraft<{ shares: string }>(scopeA).draft?.payload.shares).toBe("300");
		expect(clearScopedSessionDraftIfMatching(scopeA)).toBe(true);
		expect(readScopedSessionDraft<{ shares: string }>(scopeA).draft).toBeNull();
	});

	it("reports storageUnprotected when sessionStorage throws", () => {
		const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
			throw new Error("QuotaExceededError");
		});
		const wr = writeScopedSessionDraft({ task: "factor-lab-editor-draft" }, { expr: "x" }, "lab");
		expect(wr.ok).toBe(false);
		expect(wr.storageUnprotected).toBe(true);
		spy.mockRestore();
	});
});

describe("C3.3 & C3.4 Day-0 Onboarding Wizard & 7-term mismatch auto-expand", () => {
	it("parses reverse-order lots and isolates per-row blur validation errors", () => {
		const parsed = parsePastedLots(
			"ticker,shares,unit_cost,acquired_date\n600519.SH,200,9.50,2026-11-20\n600519.SH,100,8.00,2025-09-01",
		);
		expect(parsed).toHaveLength(2);
		expect(parsed[0]?.acquiredDate).toBe("2026-11-20");
		expect(parsed[1]?.acquiredDate).toBe("2025-09-01");

		const badErrs = validateOnboardingLotRow(
			{
				id: "r1",
				ticker: "600519.SH",
				shares: "0",
				unitCost: "-1",
				acquiredDate: "2026-12-20",
				holdingPeriodTier: "",
				holdingTierAsOfDate: "",
				cumTaxableDivPerShare: "-0.5",
				dividendBasisStatus: "verified",
			},
			"2026-12-15",
		);
		expect(Object.keys(badErrs)).toEqual(
			expect.arrayContaining(["shares", "unitCost", "acquiredDate", "cumTaxableDivPerShare"]),
		);
	});

	it("runs 3-step zero-write preview (missing quote restricted) and atomic commit with statement handoff", async () => {
		const previewSpy = vi.spyOn(manualAccountsApi, "previewAccountOnboarding").mockResolvedValue({
			account_id: "manual-test",
			name: "Day0",
			cutoff_date: "2026-12-15",
			opening_cash: "0.00",
			skip_opening_cash_event: true,
			can_commit: true,
			preview_digest: "deadbeef1234567890abcdef",
			total_shares: "300",
			total_cost_cny: "2700.00",
			total_market_value_cny: null,
			estimated_equity_cny: null,
			valuation_complete: false,
			missing_quote_tickers: ["600519.SH"],
			errors: [],
			lots: [],
		});
		const commitSpy = vi.spyOn(manualAccountsApi, "commitAccountOnboarding").mockResolvedValue({
			account_id: "manual-test",
			name: "Day0",
			cutoff_date: "2026-12-15",
			opening_cash: "0.00",
			skip_opening_cash_event: true,
			event_count: 2,
			lot_count: 2,
			preview_digest: "deadbeef1234567890abcdef",
			replayed: false,
		});
		const onCompleted = vi.fn();

		renderWithQuery(<ManualAccountOnboardingWizard defaultCutoffDate="2026-12-15" onCompleted={onCompleted} />);

		fireEvent.change(screen.getByTestId("onboarding-account-name"), { target: { value: "Day0" } });
		fireEvent.change(screen.getByTestId("onboarding-opening-cash"), { target: { value: "0" } });
		fireEvent.click(screen.getByTestId("onboarding-next-step2"));

		fireEvent.change(screen.getByTestId("onboarding-paste-textarea"), {
			target: { value: "600519.SH,200,9.50,2026-11-20\n600519.SH,100,8.00,2025-09-01" },
		});
		fireEvent.click(screen.getByTestId("onboarding-parse-paste-btn"));
		fireEvent.click(screen.getByTestId("onboarding-preview-btn"));

		await waitFor(() => {
			expect(screen.getByTestId("onboarding-missing-quote-warning")).toHaveTextContent("600519.SH");
		});
		expect(previewSpy).toHaveBeenCalledTimes(1);
		expect(screen.getByTestId("onboarding-preview-panel")).toHaveTextContent("跳过零额流水");
		expect(screen.getByTestId("onboarding-preview-panel")).toHaveTextContent("缺价待补（不以成本充市值）");

		fireEvent.click(screen.getByTestId("onboarding-commit-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("onboarding-commit-receipt")).toHaveTextContent("建账成功");
		});
		expect(commitSpy).toHaveBeenCalledTimes(1);

		fireEvent.click(screen.getByTestId("onboarding-handoff-statement-btn"));
		expect(onCompleted).toHaveBeenCalledWith("manual-test", true);

		previewSpy.mockRestore();
		commitSpy.mockRestore();
	});

	it("auto-expands 7-term conservation detail and displays discrepancy sources on 0.01 mismatch", () => {
		render(
			<AccountPerformanceStrip
				summary={{
					accountId: "manual-1",
					accountKind: "manual",
					startDate: "2026-05-01",
					endDate: "2026-05-15",
					valuationEndDate: "2026-05-14",
					endingLedgerHash: "visible",
					endingValuations: [],
					dataGeneration: 2,
					ledgerHash: "rev",
					twrRate: 0.01,
					mwrXirrRate: 0.01,
					cashReconciled: true,
					openingValuationComplete: true,
					endingValuationComplete: true,
					missingQuoteInstruments: [],
					conservation: {
						openingAsOf: "2026-04-30",
						endingAsOf: "2026-05-15",
						openingEquity: 100000,
						netExternalInflow: 10000,
						realizedPricePnl: 1000,
						unrealizedPnlDelta: -200,
						pretaxCashDividends: 300,
						dividendAndWithholdingTaxes: 30,
						tradingFeesAndCharges: 20,
						endingEquity: 111049.99,
						expectedEndingEquity: 111050.0,
						residual: -0.01,
						isReconciled: false,
						cashReconciled: true,
						openingValuationComplete: true,
						endingValuationComplete: true,
						discrepancySources: ["疑似存在未记录费用或尾差 0.01 元"],
					},
				}}
			/>,
		);
		expect(screen.getByTestId("account-perf-conservation-detail")).toBeVisible();
		expect(screen.getByTestId("account-perf-discrepancy-sources")).toHaveTextContent(
			"疑似存在未记录费用或尾差 0.01 元",
		);
	});

	it("validates Step 1/2 errors, row edits/tier/remove, preview errors, and commit failure cleanly", async () => {
		const previewSpy = vi.spyOn(manualAccountsApi, "previewAccountOnboarding").mockResolvedValue({
			account_id: "manual-err",
			name: "ErrAcct",
			cutoff_date: "2026-12-15",
			opening_cash: "0.00",
			skip_opening_cash_event: true,
			can_commit: false,
			preview_digest: "bad0001",
			total_shares: "0",
			total_cost_cny: "0.00",
			total_market_value_cny: null,
			estimated_equity_cny: null,
			valuation_complete: false,
			missing_quote_tickers: [],
			errors: [{ row_index: 1, field: "ticker", reason: "未找到证券" }],
			lots: [],
		});
		renderWithQuery(<ManualAccountOnboardingWizard defaultCutoffDate="2026-12-15" />);

		fireEvent.change(screen.getByTestId("onboarding-opening-cash"), { target: { value: "-100" } });
		fireEvent.click(screen.getByTestId("onboarding-next-step2"));
		expect(screen.getByTestId("onboarding-err-name")).toBeInTheDocument();
		expect(screen.getByTestId("onboarding-err-opening-cash")).toBeInTheDocument();

		fireEvent.change(screen.getByTestId("onboarding-account-name"), { target: { value: "ErrAcct" } });
		fireEvent.change(screen.getByTestId("onboarding-opening-cash"), { target: { value: "1000" } });
		fireEvent.click(screen.getByTestId("onboarding-next-step2"));

		fireEvent.click(screen.getByTestId("onboarding-add-row-btn"));
		const tickerInput = screen.getByLabelText("第 1 行证券代码");
		const sharesInput = screen.getByLabelText("第 1 行股数");
		const costInput = screen.getByLabelText("第 1 行成本单价");
		const dateInput = screen.getByLabelText("第 1 行真实取得日");
		fireEvent.change(tickerInput, { target: { value: "!" } });
		fireEvent.blur(tickerInput);
		expect(screen.getByTestId("onboarding-lot-err-1-ticker")).toBeInTheDocument();
		fireEvent.change(dateInput, { target: { value: "2026-12-30" } });
		fireEvent.blur(dateInput);
		expect(screen.getByTestId("onboarding-lot-err-1-date")).toBeInTheDocument();
		fireEvent.change(tickerInput, { target: { value: "600519.SH" } });
		fireEvent.change(sharesInput, { target: { value: "100" } });
		fireEvent.change(costInput, { target: { value: "10" } });
		fireEvent.change(dateInput, { target: { value: "2026-06-01" } });
		fireEvent.blur(dateInput);
		fireEvent.change(screen.getByLabelText("第 1 行持有期限档位"), { target: { value: "gt_1m_lte_1y" } });
		fireEvent.change(screen.getByLabelText("第 1 行分红税基状态"), { target: { value: "tier_only" } });
		fireEvent.click(screen.getByTestId("onboarding-preview-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("onboarding-preview-panel")).toBeInTheDocument();
		});
		expect(screen.getByTestId("onboarding-commit-btn")).toBeDisabled();
		fireEvent.click(screen.getByRole("button", { name: "返回修改批次" }));
		fireEvent.click(screen.getByRole("button", { name: "移除" }));
		expect(screen.queryByTestId("onboarding-lot-row-1")).not.toBeInTheDocument();
		previewSpy.mockRestore();
	});
});

describe("C3.1 & C3.2 RiskPage basis lock, manual drafts store, and trail store", () => {
	beforeEach(() => {
		window.sessionStorage.clear();
		useManualDraftsStore.getState().resetAll();
		useNavigationTrailStore.getState().clearTrail();
		useQueryClockStore.setState({
			mode: "live",
			asOfDate: null,
			phase: "POST_CLOSE",
			liveDate: "2026-12-24",
			livePhase: "POST_CLOSE",
		});
	});

	it("locks RiskPage to 2026-06-05 under live 2026-12-24 clock and toggles re-valuation", async () => {
		const requestedDates: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "m1",
								account_name: "主实盘",
								account_kind: "manual",
								opened_at: "2026-01-01T00:00:00Z",
								currency: "CNY",
							},
						],
					},
				}),
			),
			http.get("/api/v1/portfolio/signal-plans", () => HttpResponse.json({ data: { plans: [] } })),
			http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
				const url = new URL(request.url);
				const d = url.searchParams.get("as_of_date") ?? "";
				requestedDates.push(`${d}:${url.searchParams.get("phase")}`);
				return HttpResponse.json({
					data: {
						as_of_date: d,
						phase: url.searchParams.get("phase"),
						lake_generation_id: 10,
						account_state: "empty_positions",
						account_id: "m1",
						total_equity: 100000,
						available_cash_cny: 100000,
						cash_weight: 1,
						position_count: 0,
						top1_weight: 0,
						top5_weight: 0,
						hhi: 0,
						realized_account_max_drawdown_rate: null,
						realized_account_observation_days: 0,
						industry_exposures: [],
						market_cap_exposures: [],
						factor_health: [],
						current_holdings_simulated_120d_risk: {
							var_95_daily_rate: null,
							cvar_95_daily_rate: null,
							var_99_daily_rate: null,
							cvar_99_daily_rate: null,
							annualized_volatility_rate: null,
							simulated_max_drawdown_rate: null,
							observation_days: 0,
							target_window_days: 120,
							sample_status: "insufficient_sample",
							histogram_bins: [],
						},
					},
				});
			}),
		);

		renderWithQuery(
			<RiskPage
				initialAccountId="m1"
				initialSignalDate="2026-06-05"
				initialBasisCloseDate="2026-06-04"
				initialAsOfDate="2026-06-05"
				initialPhase="PRE_OPEN"
				returnTo="/portfolio/signals"
				contextAnomalies={[{ kind: "invalid_date", field: "as_of_date", rawValue: "2026-13-70", message: "日期非法" }]}
			/>,
		);

		await waitFor(() => {
			expect(screen.getByTestId("risk-context-anomaly-banner")).toHaveTextContent("日期非法");
			expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("依据 2026-06-04 收盘");
			expect(requestedDates[0]).toBe("2026-06-05:PRE_OPEN");
		});

		fireEvent.click(screen.getByTestId("risk-revalue-latest-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("按 2026-12-24 重估");
		});

		await waitFor(() => expect(requestedDates.at(-1)).toBe("2026-12-24:POST_CLOSE"));
		fireEvent.click(screen.getByTestId("risk-restore-basis-btn"));
		await waitFor(() => expect(requestedDates.at(-1)).toBe("2026-06-05:PRE_OPEN"));
		await waitFor(() => {
			expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("依据 2026-06-04 收盘");
		});
	});

	it("isolates manual-drafts-store by (accountId, clockKey) and handles deleted-row trail fallback", () => {
		const store = useManualDraftsStore.getState();
		const baseDraft = {
			eventType: "buy" as const,
			tradeDate: "2026-06-05",
			executedAt: "",
			settlementDate: "2026-06-05",
			instrument: null,
			quantity: "300",
			price: "10",
			grossAmount: "",
			fees: "",
			tax: "",
			note: "",
			attachmentRefs: [],
			externalReference: "",
			flowPosition: "",
			plannedEntry: "",
			plannedStop: "",
			plannedTarget: "",
			risk1r: "",
			tags: [],
		};
		store.setDraft("m1", "buy", baseDraft, "2026-06-05");
		expect(store.getScopedDraft("m1", "buy", "2026-06-05").draft?.quantity).toBe("300");
		expect(store.getScopedDraft("m1", "buy", "2026-12-24").staleOriginNotice).toContain("m1");
		expect(store.getScopedDraft("m2", "buy", "2026-06-05").draft).toBeNull();
		store.clearDraft("m1", "buy", "2026-06-05");
		expect(store.getScopedDraft("m1", "buy", "2026-06-05").draft).toBeNull();

		document.body.innerHTML = `<div data-trail-group="g1"><h2 data-trail-group-header="g1" tabindex="-1">组标题</h2></div>`;
		useNavigationTrailStore.getState().pushFrame({
			route: "/portfolio/signals",
			label: "次日信号",
			selectionKey: "deleted-row",
			groupKey: "g1",
			clockSnapshot: { mode: "historical", asOfDate: "2026-06-05", phase: "POST_CLOSE" },
			accountId: "m1",
			planId: "p1",
			planVersion: 2,
		});
		const popped = useNavigationTrailStore.getState().popFrame();
		expect(popped?.groupKey).toBe("g1");
		if (popped) {
			restoreTrailFrameDom(popped);
		}
		expect(document.activeElement?.getAttribute("data-trail-group-header")).toBe("g1");
		document.body.innerHTML = "";
	});

	it("handles extra DecisionContext edge cases cleanly", () => {
		expect(sanitizeIntraSiteReturnTo(123).anomaly?.kind).toBe("invalid_return_to");
		expect(sanitizeIntraSiteReturnTo("").value).toBeUndefined();
		const conflict = parseDecisionContextSearch({
			as_of_date: "2026-06-05",
			observeDate: "2026-06-06",
			account_id: ["m1", "m1"],
			plan_version: "abc",
		});
		expect(conflict.accountId).toBe("m1");
		expect(conflict.anomalies.some((a) => a.kind === "duplicate_param_conflict")).toBe(true);
		expect(conflict.anomalies.some((a) => a.kind === "missing_phase")).toBe(true);
		expect(conflict.anomalies.some((a) => a.field === "plan_version")).toBe(true);
		// observeDate without explicit phase stays valid (no missing_phase anomaly).
		expect(parseDecisionContextSearch({ observeDate: "2026-03-10" }).anomalies).toHaveLength(0);
	});

	it("surfaces row_index=null account-level errors in wizard banner and defaults dividendBasisStatus to unknown", async () => {
		const previewSpy = vi.spyOn(manualAccountsApi, "previewAccountOnboarding").mockResolvedValue({
			account_id: "manual-acct-err",
			name: "Bad",
			cutoff_date: "2026-12-15",
			opening_cash: "0.00",
			skip_opening_cash_event: true,
			can_commit: false,
			preview_digest: "bad0002",
			total_shares: "0",
			total_cost_cny: "0.00",
			total_market_value_cny: null,
			estimated_equity_cny: null,
			valuation_complete: false,
			missing_quote_tickers: [],
			errors: [{ row_index: null, field: "account_id", reason: "账户 ID 无效" }],
			lots: [],
		});
		renderWithQuery(<ManualAccountOnboardingWizard defaultCutoffDate="2026-12-15" />);
		fireEvent.change(screen.getByTestId("onboarding-account-name"), { target: { value: "Bad" } });
		fireEvent.click(screen.getByTestId("onboarding-next-step2"));
		fireEvent.change(screen.getByTestId("onboarding-paste-textarea"), {
			target: { value: "600519.SH,100,8.00,2026-11-20" },
		});
		fireEvent.click(screen.getByTestId("onboarding-parse-paste-btn"));
		fireEvent.click(screen.getByTestId("onboarding-preview-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("onboarding-error-banner")).toHaveTextContent("account_id: 账户 ID 无效");
		});
		expect(previewSpy.mock.calls[0]?.[0].lots[0]?.dividend_basis_status).toBe("unknown");
		previewSpy.mockRestore();
	});

	it("parses optional 5th cumTaxableDivPerShare column and validates verified basis completeness in wizard", async () => {
		const parsed5 = parsePastedLots("600519.SH,200,9.50,2026-11-20,0");
		expect(parsed5[0]?.cumTaxableDivPerShare).toBe("0");
		expect(parsed5[0]?.dividendBasisStatus).toBe("verified");

		const parsed4 = parsePastedLots("600519.SH,200,9.50,2026-11-20");
		expect(parsed4[0]?.cumTaxableDivPerShare).toBe("");
		expect(parsed4[0]?.dividendBasisStatus).toBe("unknown");

		const verifiedErrs = validateOnboardingLotRow(
			{
				id: "v1",
				ticker: "600519.SH",
				shares: "200",
				unitCost: "9.50",
				acquiredDate: "",
				holdingPeriodTier: "",
				holdingTierAsOfDate: "",
				cumTaxableDivPerShare: "",
				dividendBasisStatus: "verified",
			},
			"2026-11-30",
		);
		expect(verifiedErrs["acquiredDate"]).toBeDefined();
		expect(verifiedErrs["cumTaxableDivPerShare"]).toBeDefined();

		const tierErrs = validateOnboardingLotRow(
			{
				id: "t1",
				ticker: "600519.SH",
				shares: "200",
				unitCost: "9.50",
				acquiredDate: "",
				holdingPeriodTier: "",
				holdingTierAsOfDate: "",
				cumTaxableDivPerShare: "",
				dividendBasisStatus: "tier_only",
			},
			"2026-11-30",
		);
		expect(tierErrs["holdingPeriodTier"]).toBeDefined();

		const previewSpy = vi.spyOn(manualAccountsApi, "previewAccountOnboarding");
		renderWithQuery(<ManualAccountOnboardingWizard defaultCutoffDate="2026-11-30" />);
		fireEvent.change(screen.getByTestId("onboarding-account-name"), { target: { value: "E2Wizard" } });
		fireEvent.click(screen.getByTestId("onboarding-next-step2"));
		fireEvent.change(screen.getByTestId("onboarding-paste-textarea"), {
			target: { value: "600519.SH,200,9.50,2026-11-20" },
		});
		fireEvent.click(screen.getByTestId("onboarding-parse-paste-btn"));
		fireEvent.change(screen.getByLabelText("第 1 行分红税基状态"), { target: { value: "verified" } });
		fireEvent.click(screen.getByTestId("onboarding-preview-btn"));
		expect(previewSpy).not.toHaveBeenCalled();
		expect(screen.getByTestId("onboarding-lot-err-1-cum-div")).toBeInTheDocument();

		// Quick "填0核实" fills 0 and clears error
		fireEvent.click(screen.getByRole("button", { name: "填0核实" }));
		expect(screen.getByLabelText("第 1 行每股累计应税红利")).toHaveValue("0");
		previewSpy.mockRestore();
	});

	it("validates RiskRoute multi-value duplicate keys and invalid signal_date via pure validateSearch", () => {
		const validate = RiskRoute.options.validateSearch;
		if (typeof validate === "function") {
			const out = validate({
				as_of_date: ["2026-06-05", "2026-12-24"],
				signal_date: "2026-13-70",
				phase: "POST_CLOSE",
			}) as RiskRouteSearch;
			expect(out.signal_date).toBeUndefined();
			expect(out.contextAnomalies?.some((a) => a.kind === "duplicate_param_conflict")).toBe(true);
			expect(out.contextAnomalies?.some((a) => a.field === "signal_date" && a.kind === "invalid_date")).toBe(true);

			// Must ignore ambient window.location.search when validating a new target search object
			const prevSearch = window.location.search;
			window.history.replaceState(null, "", "/portfolio/risk?scenario=single&account_id=stale");
			try {
				const fresh = validate({ scenario: "all_pending", account_id: "manual-1" }) as RiskRouteSearch;
				expect(fresh.scenario).toBe("all_pending");
				expect(fresh.account_id).toBe("manual-1");
			} finally {
				window.history.replaceState(null, "", `/portfolio/risk${prevSearch}`);
			}
		}
	});

	it("covers onboarding API client, preview/commit rejections, holdingTierAsOfDate, and ManualAccountEntry toggle", async () => {
		// Direct API client calls via MSW
		server.use(
			http.post("/api/v1/portfolio/accounts/onboarding/preview", () =>
				HttpResponse.json({
					data: {
						account_id: "m-api",
						name: "API",
						cutoff_date: "2026-12-15",
						opening_cash: "0.00",
						skip_opening_cash_event: true,
						can_commit: true,
						preview_digest: "api0001",
						total_shares: "0",
						total_cost_cny: "0.00",
						total_market_value_cny: "0.00",
						estimated_equity_cny: "0.00",
						valuation_complete: true,
						missing_quote_tickers: [],
						errors: [],
						lots: [],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts/onboarding/commit", () =>
				HttpResponse.json(
					{
						data: {
							account_id: "m-api",
							name: "API",
							cutoff_date: "2026-12-15",
							opening_cash: "0.00",
							skip_opening_cash_event: true,
							event_count: 0,
							lot_count: 0,
							preview_digest: "api0001",
							replayed: false,
						},
					},
					{ status: 201 },
				),
			),
			http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })),
		);

		const prevRes = await manualAccountsApi.previewAccountOnboarding({
			account_id: "m-api",
			name: "API",
			currency: "CNY",
			cutoff_date: "2026-12-15",
			opening_cash: "0",
			lots: [],
		});
		expect(prevRes.can_commit).toBe(true);
		const comRes = await manualAccountsApi.commitAccountOnboarding(
			{
				account_id: "m-api",
				name: "API",
				currency: "CNY",
				cutoff_date: "2026-12-15",
				opening_cash: "0",
				lots: [],
				expected_preview_digest: prevRes.preview_digest,
				actor: "tester",
			},
			"idem-api-1",
		);
		expect(comRes.account_id).toBe("m-api");

		// holdingTierAsOfDate invalid / future
		expect(
			validateOnboardingLotRow(
				{
					id: "t1",
					ticker: "600519.SH",
					shares: "100",
					unitCost: "10",
					acquiredDate: "",
					holdingPeriodTier: "lte_1m",
					holdingTierAsOfDate: "bad-date",
					cumTaxableDivPerShare: "",
					dividendBasisStatus: "tier_only",
				},
				"2026-12-15",
			)["holdingTierAsOfDate"],
		).toBeDefined();
		expect(
			validateOnboardingLotRow(
				{
					id: "t2",
					ticker: "600519.SH",
					shares: "100",
					unitCost: "10",
					acquiredDate: "",
					holdingPeriodTier: "lte_1m",
					holdingTierAsOfDate: "2026-12-20",
					cumTaxableDivPerShare: "",
					dividendBasisStatus: "tier_only",
				},
				"2026-12-15",
			)["holdingTierAsOfDate"],
		).toBeDefined();

		// Wizard preview & commit error handling + ManualAccountEntry initialOnboarding
		const failPrev = vi
			.spyOn(manualAccountsApi, "previewAccountOnboarding")
			.mockRejectedValueOnce(new Error("boom-preview"));
		const onSelect = vi.fn();
		renderWithQuery(<ManualAccountEntry asOf="2026-12-15" initialOnboarding onAccountSelected={onSelect} />);
		expect(screen.getByTestId("manual-onboarding-wizard")).toBeInTheDocument();
		fireEvent.change(screen.getByTestId("onboarding-account-name"), { target: { value: "Boom" } });
		fireEvent.click(screen.getByTestId("onboarding-next-step2"));
		fireEvent.click(screen.getByTestId("onboarding-preview-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("onboarding-error-banner")).toHaveTextContent("预览失败");
		});
		failPrev.mockRestore();

		// Toggle wizard closed
		fireEvent.click(screen.getByTestId("toggle-day0-onboarding-wizard"));
		expect(screen.queryByTestId("manual-onboarding-wizard")).not.toBeInTheDocument();

		// Corrupted scoped draft JSON & throwing getItem
		window.sessionStorage.setItem("ditto.scoped-draft.v1:bad-json", "{not-json");
		expect(readScopedSessionDraft({ task: "bad-json" }).storageUnprotected).toBe(true);
		window.sessionStorage.setItem("ditto.scoped-draft.v1:bad-shape", "{}");
		expect(readScopedSessionDraft({ task: "bad-shape" }).draft).toBeNull();
		const getItemSpy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
			throw new Error("SecurityError");
		});
		expect(clearScopedSessionDraftIfMatching({ task: "bad-shape" })).toBe(false);
		getItemSpy.mockRestore();

		// Wizard Step 2 client-side validation block + commit rejection + empty-state CTA
		const failCommit = vi
			.spyOn(manualAccountsApi, "commitAccountOnboarding")
			.mockRejectedValueOnce(new Error("commit-boom"));
		const okPrev = vi.spyOn(manualAccountsApi, "previewAccountOnboarding").mockResolvedValueOnce({
			account_id: "m-fail-commit",
			name: "FailC",
			cutoff_date: "2026-12-15",
			opening_cash: "0.00",
			skip_opening_cash_event: true,
			can_commit: true,
			preview_digest: "fc001",
			total_shares: "0",
			total_cost_cny: "0.00",
			total_market_value_cny: "0.00",
			estimated_equity_cny: "0.00",
			valuation_complete: true,
			missing_quote_tickers: [],
			errors: [],
			lots: [],
		});
		renderWithQuery(<ManualAccountOnboardingWizard defaultCutoffDate="2026-12-15" />);
		fireEvent.change(screen.getByTestId("onboarding-account-name"), { target: { value: "FailC" } });
		fireEvent.click(screen.getByTestId("onboarding-next-step2"));
		// Invalid row blocks preview call
		fireEvent.click(screen.getByTestId("onboarding-add-row-btn"));
		fireEvent.click(screen.getByTestId("onboarding-preview-btn"));
		expect(screen.getByTestId("onboarding-error-banner")).toHaveTextContent("部分持仓批次存在格式或日期错误");
		// Remove bad row -> preview succeeds -> commit rejects
		fireEvent.click(screen.getByRole("button", { name: "移除" }));
		fireEvent.click(screen.getByTestId("onboarding-preview-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("onboarding-commit-btn")).toBeEnabled();
		});
		fireEvent.click(screen.getByTestId("onboarding-commit-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("onboarding-error-banner")).toHaveTextContent("原子建账提交失败");
		});
		failCommit.mockRestore();
		okPrev.mockRestore();

		// SignalPlanExecutionPanel draft restore + edit handlers
		const { SignalPlanExecutionPanel } = await import("../../signals/components/signal-plan-execution-panel");
		writeScopedSessionDraft(
			{
				task: "signal-plan-draft",
				accountId: "m-1",
				objectId: "sig-cov",
				clockKey: "2026-12-24:POST_CLOSE",
				version: 0,
			},
			{ shares: "300", price: "10.50", executedAt: "10:10:00" },
			"m-1",
		);
		renderWithQuery(
			<SignalPlanExecutionPanel
				signal={{
					signal_id: "sig-cov",
					strategy_id: "s1",
					strategy_name: "S1",
					signal_date: "2026-12-24",
					intended_trade_date: "2026-12-25",
					instrument_id: 1,
					ticker: "600519.SH",
					name: "茅台",
					direction: "buy",
					rank: 1,
					reference_price: 10,
					target_weight: 0.1,
					manual_current_weight: 0,
					paper_current_weight: 0,
					score: 1.0,
					weight_delta_vs_manual: 0.1,
					industry: "食品饮料",
					is_vetoed: false,
					veto_reason_code: null,
					is_suspended: false,
					is_one_word_limit: false,
					has_recent_unlock_30d: false,
				}}
				plan={null}
				accountId="m-1"
				totalEquity={100000}
				defaultPlannedShares={500}
				defaultStopPrice={9}
				defaultTargetPrice={12}
				writesUnavailable={false}
				onOpenVeto={vi.fn()}
				onOpen1RResize={vi.fn()}
				onFeedback={vi.fn()}
			/>,
		);
		const sharesEl = screen.getByTestId("plan-draft-shares-input");
		expect(sharesEl).toHaveValue(300);
		fireEvent.change(sharesEl, { target: { value: "200" } });
		fireEvent.change(screen.getByTestId("plan-draft-price-input"), { target: { value: "10.20" } });
		fireEvent.change(screen.getByTestId("plan-executed-at-input"), { target: { value: "10:12:00" } });
		expect(screen.getByTestId("plan-executed-at-input")).toHaveValue("10:12:00");

		// Fresh module load of trail-store exercises sessionStorage hydration (valid + corrupt JSON)
		window.sessionStorage.setItem("ditto.nav-trail.v1", "{bad-json");
		vi.resetModules();
		const trailBad = await import("@/features/navigation/stores/trail-store");
		expect(trailBad.useNavigationTrailStore.getState().frames).toHaveLength(0);
		window.sessionStorage.setItem(
			"ditto.nav-trail.v1",
			JSON.stringify([
				{
					route: "/portfolio/signals",
					label: "次日信号",
					scrollTopByPane: { main: 42 },
				},
			]),
		);
		vi.resetModules();
		const trailOk = await import("@/features/navigation/stores/trail-store");
		expect(trailOk.useNavigationTrailStore.getState().frames).toHaveLength(1);
	});
});
