import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { ApiError } from "@/api/errors";
import { InstrumentAutocomplete, type InstrumentAutocompleteOption } from "@/components/data";
import { Button } from "@/components/ui/button";
import { signalPlanKeys } from "@/entities/account";
import { useInstrumentSearchOptions } from "@/entities/instrument";
import { describeApiError } from "@/lib/api-error-text";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import { tradingKeys } from "../../api/query-keys";
import {
	type PortfolioRiskScenarioRecomputeRequest,
	recomputeRiskScenario,
	riskKeys,
	type ScenarioTradeDraftRequest,
} from "../../api/risk";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface RiskScenarioRecomputePanelProps {
	readonly accountId: string | undefined;
	readonly asOfDate: string;
	readonly ledgerHash?: string | undefined;
	readonly phase: PortfolioRiskScenarioRecomputeRequest["phase"];
	readonly generation: number;
	readonly defaultDraftTrade?: ScenarioTradeDraftRequest | null | undefined;
}

function fmtSignedRatePct(val: number | null | undefined, digits = 2): string {
	if (val === null || val === undefined || !Number.isFinite(val)) return "—";
	const pct = val * 100;
	const sign = pct > 0 ? "+" : "";
	return `${sign}${pct.toFixed(digits)}%`;
}

function fmtRatePct(val: number | null | undefined, digits = 2): string {
	if (val === null || val === undefined || !Number.isFinite(val)) return "—";
	return `${(val * 100).toFixed(digits)}%`;
}

function fmtSignedCny(val: number | null | undefined): string {
	if (val === null || val === undefined || !Number.isFinite(val)) return "—";
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(Math.abs(val))}`;
}

/**
 * Lazy-loaded On-Demand Scenario Covariance VaR & 3-Tier Macro Stress Recompute panel.
 * Remains honestly "未重算" until explicitly clicked by the user.
 */
export function RiskScenarioRecomputePanel({
	accountId,
	asOfDate,
	phase,
	generation,
	ledgerHash,
	defaultDraftTrade,
}: RiskScenarioRecomputePanelProps) {
	const [covarianceMethod, setCovarianceMethod] = useState<"cne6_lite" | "ledoit_wolf">("cne6_lite");
	const [windowDays, setWindowDays] = useState<number>(120);
	const defaultInstrumentId = defaultDraftTrade?.instrument_id;
	const defaultSide = defaultDraftTrade?.side ?? "buy";
	const defaultAmountCny = defaultDraftTrade?.amount_cny;

	const [selectedInstrument, setSelectedInstrument] = useState<InstrumentAutocompleteOption | null>(() =>
		defaultInstrumentId !== undefined
			? { instrumentId: defaultInstrumentId, ...instrumentFallbackLabels(defaultInstrumentId) }
			: null,
	);
	const [side, setSide] = useState<"buy" | "sell">(defaultSide);
	const [amountCnyText, setAmountCnyText] = useState<string>(
		defaultAmountCny !== null && defaultAmountCny !== undefined ? String(defaultAmountCny) : "",
	);
	const [basketLegs, setBasketLegs] = useState<
		readonly {
			readonly id: string;
			readonly instrument: InstrumentAutocompleteOption;
			readonly side: "buy" | "sell";
			readonly amountCny: number;
		}[]
	>([]);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);
	const instrumentSearch = useInstrumentSearchOptions(selectedInstrument ? [selectedInstrument] : []);

	useEffect(() => {
		setSelectedInstrument(
			defaultInstrumentId !== undefined
				? { instrumentId: defaultInstrumentId, ...instrumentFallbackLabels(defaultInstrumentId) }
				: null,
		);
		setSide(defaultSide);
		setAmountCnyText(defaultAmountCny !== null && defaultAmountCny !== undefined ? String(defaultAmountCny) : "");
	}, [defaultAmountCny, defaultInstrumentId, defaultSide]);

	const queryClient = useQueryClient();
	const router = useRouter({ warn: false });
	const mutation = useMutation({
		mutationFn: (payload: PortfolioRiskScenarioRecomputeRequest) => recomputeRiskScenario(payload),
	});
	const conflictError = mutation.error instanceof ApiError && mutation.error.status === 409 ? mutation.error : null;
	const result = conflictError ? undefined : mutation.data;
	function clearResult(): void {
		mutation.reset();
		setErrorMsg(null);
	}
	async function handleRefreshLedger(): Promise<void> {
		clearResult();
		await Promise.all([
			queryClient.invalidateQueries({ queryKey: tradingKeys.all }),
			queryClient.invalidateQueries({ queryKey: signalPlanKeys.all }),
			queryClient.invalidateQueries({ queryKey: riskKeys.all }),
		]);
	}
	function handleAddBasketLeg(): void {
		const parsedAmount = Number(amountCnyText.trim());
		if (!selectedInstrument || !Number.isFinite(parsedAmount) || parsedAmount <= 0) {
			setErrorMsg("请先选择标的并填写正数拟变动金额，再加入试算篮子。");
			return;
		}
		setErrorMsg(null);
		setBasketLegs((prev) => [
			...prev,
			{
				id: `${selectedInstrument.instrumentId}-${side}-${Date.now()}`,
				instrument: selectedInstrument,
				side,
				amountCny: parsedAmount,
			},
		]);
		setSelectedInstrument(null);
		setAmountCnyText("");
		clearResult();
	}

	function handleRecompute(): void {
		setErrorMsg(null);
		const trades: ScenarioTradeDraftRequest[] = basketLegs.map((leg) => ({
			instrument_id: leg.instrument.instrumentId,
			side: leg.side,
			amount_cny: leg.amountCny,
		}));
		const parsedAmount = Number(amountCnyText.trim());
		if (
			selectedInstrument !== null &&
			amountCnyText.trim() !== "" &&
			Number.isFinite(parsedAmount) &&
			parsedAmount > 0
		) {
			trades.push({
				instrument_id: selectedInstrument.instrumentId,
				side,
				amount_cny: parsedAmount,
			});
		}
		mutation.mutate({
			account_id: accountId ?? null,
			as_of_date: asOfDate,
			phase,
			lake_generation_id: generation,
			expected_ledger_hash: ledgerHash || null,
			covariance_method: covarianceMethod,
			window_days: windowDays,
			trades,
		});
	}

	const isComputed = result?.status === "computed" && result.scenario !== null;
	const hasStress = isComputed && result.scenario?.portfolio_beta != null && result.scenario.stress_shocks.length > 0;

	return (
		<section
			aria-label="自定义情景协方差 VaR 与压力测试重算"
			data-testid="risk-scenario-recompute-panel"
			className="rounded-(--radius-md) border border-(--border-default) bg-(--surface-panel-base) p-3 text-xs space-y-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div>
					<h2 className="text-sm font-semibold text-(--text-primary)">
						按需协方差 VaR 与三档宏观压力测试重算（CNE6-Lite / Ledoit-Wolf）
					</h2>
					<p className="mt-0.5 text-(--text-secondary)">试算不改账本。压力损益按沪深 300 的历史配对估计。</p>
				</div>
				<div className="flex flex-wrap items-center gap-1.5">
					<span
						className={`rounded-(--radius-2) border px-1.5 py-0.5 font-medium ${
							isComputed
								? "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)"
								: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)"
						}`}
					>
						VaR：{isComputed ? "已重算" : "未重算"}
					</span>
					<span
						className={`rounded-(--radius-2) border px-1.5 py-0.5 font-medium ${
							hasStress
								? "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)"
								: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)"
						}`}
					>
						压力测试：{hasStress ? "已重算" : isComputed ? "缺基准配对" : "未重算"}
					</span>
				</div>
			</div>

			{/* Parameters & Custom Draft Trade Delta */}
			<div className="flex flex-wrap items-end gap-2">
				<label className="flex flex-col gap-1 text-(--color-foreground-secondary)">
					协方差估计模型
					<select
						aria-label="协方差估计模型"
						value={covarianceMethod}
						onChange={(e) => {
							setCovarianceMethod(e.currentTarget.value as "cne6_lite" | "ledoit_wolf");
							clearResult();
						}}
						className={INPUT_CLASS}
					>
						<option value="cne6_lite">CNE6-Lite 多风格收缩协方差</option>
						<option value="ledoit_wolf">Ledoit-Wolf 样本收缩协方差</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-(--color-foreground-secondary)">
					历史窗口
					<select
						aria-label="协方差历史窗口"
						value={windowDays}
						onChange={(e) => {
							setWindowDays(Number(e.currentTarget.value));
							clearResult();
						}}
						className={INPUT_CLASS}
					>
						<option value={60}>60 交易日</option>
						<option value={120}>120 交易日</option>
						<option value={252}>252 交易日</option>
					</select>
				</label>
				<div className="min-w-56">
					<InstrumentAutocomplete
						label="拟交易标的（可选，代码/名称/拼音）"
						placeholder="搜索 600519 / 茅台 / gzmt"
						options={instrumentSearch.options}
						value={selectedInstrument}
						isLoading={instrumentSearch.isLoading}
						onQueryChange={instrumentSearch.setQuery}
						onSelect={(opt) => {
							setSelectedInstrument(opt);
							clearResult();
						}}
						testId="risk-scenario-instrument-autocomplete"
					/>
				</div>
				<label className="flex flex-col gap-1 text-(--color-foreground-secondary)">
					方向
					<select
						aria-label="拟交易方向"
						value={side}
						onChange={(e) => {
							setSide(e.currentTarget.value as "buy" | "sell");
							clearResult();
						}}
						className={INPUT_CLASS}
					>
						<option value="buy">买入</option>
						<option value="sell">卖出</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-(--color-foreground-secondary)">
					拟变动金额 (CNY)
					<input
						aria-label="拟变动金额"
						inputMode="decimal"
						placeholder="如 30000"
						value={amountCnyText}
						onChange={(e) => {
							setAmountCnyText(e.currentTarget.value);
							clearResult();
						}}
						className={`${INPUT_CLASS} w-28`}
					/>
				</label>
				<Button
					type="button"
					size="sm"
					variant="outline"
					data-testid="risk-add-basket-leg-btn"
					onClick={handleAddBasketLeg}
				>
					+ 加入多标的试算篮子
				</Button>
				<Button
					type="button"
					size="sm"
					variant="default"
					data-testid="risk-recompute-scenario-btn"
					disabled={mutation.isPending || !asOfDate}
					onClick={handleRecompute}
				>
					{mutation.isPending ? "正在重算协方差 VaR…" : "重算协方差 VaR 与压力测试"}
				</Button>
			</div>

			{basketLegs.length > 0 && (
				<div
					data-testid="risk-scenario-basket-legs"
					className="flex flex-wrap items-center gap-1.5 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-2.5 py-2"
				>
					<span className="font-medium text-(--text-secondary)">待试算多标的篮子（{basketLegs.length} 笔）：</span>
					{basketLegs.map((leg) => (
						<span
							key={leg.id}
							className="inline-flex items-center gap-1 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-0.5 font-data text-(--text-primary)"
						>
							{leg.side === "buy" ? "买" : "卖"} {leg.instrument.tsCode} ¥
							{new Intl.NumberFormat("zh-CN").format(leg.amountCny)}
							<button
								type="button"
								aria-label={`移除 ${leg.instrument.tsCode}`}
								onClick={() => {
									setBasketLegs((prev) => prev.filter((item) => item.id !== leg.id));
									clearResult();
								}}
								className="ml-0.5 text-(--text-tertiary) hover:text-(--text-primary)"
							>
								×
							</button>
						</span>
					))}
				</div>
			)}

			{(errorMsg || mutation.error) && (
				<div
					role="alert"
					data-testid={conflictError ? "risk-scenario-ledger-conflict" : undefined}
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) px-3 py-2 text-(--risk-critical-fg)"
				>
					<span>
						{conflictError
							? `账本已变化（${accountId ?? "未指定账户"} · 未写入情景重算）。旧试算已停用，请先重读并重新生成预览。`
							: `情景重算失败 · ${errorMsg ?? describeApiError(mutation.error)}`}
					</span>
					{conflictError && (
						<span className="flex flex-wrap items-center gap-2">
							{accountId &&
								(router ? (
									<Link
										to="/portfolio/accounts"
										search={{ tab: "manual", account_id: accountId, session_id: undefined }}
										className="text-(--text-link) underline underline-offset-2"
									>
										查看新账
									</Link>
								) : (
									<a
										href={`/portfolio/accounts?tab=manual&account_id=${encodeURIComponent(accountId)}`}
										className="text-(--text-link) underline underline-offset-2"
									>
										查看新账
									</a>
								))}
							<Button type="button" size="xs" variant="outline" onClick={() => void handleRefreshLedger()}>
								重读账本与计划
							</Button>
						</span>
					)}
				</div>
			)}

			{result?.status === "insufficient_history" && (
				<p
					role="status"
					className="rounded-(--radius-sm) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-3 py-2 text-(--risk-medium-fg)"
				>
					协方差未算出 · 共同收益 {result.sample_days} / {result.window_days} 日
					{result.covariance_min_days != null && ` · 至少 ${result.covariance_min_days} 日`}
					{result.note ?? "暂无法构建正定协方差矩阵。"}
				</p>
			)}

			{result && result.beta_samples?.length > 0 && (
				<details className="text-sm text-(--text-secondary)">
					<summary>沪深 300 配对 · 至少 {result.beta_samples[0]?.min_days} 日 · 估计 β 限于 0.2–2.5</summary>
					{result.beta_samples.map((s) => (
						<p key={s.instrument_id}>
							{s.ticker ?? `证券 #${s.instrument_id}`} · {s.overlap_days} / {result.window_days} 日 ·{" "}
							{s.reason === "missing_benchmark"
								? "缺基准行情"
								: s.reason === "flat_benchmark"
									? "基准无波动"
									: s.reason === "insufficient_overlap"
										? "重叠样本不足"
										: `β ${s.value?.toFixed(2) ?? "—"}`}
						</p>
					))}
				</details>
			)}
			{isComputed && result.scenario && (
				<div className="space-y-3">
					<div
						data-testid="risk-scenario-var-summary"
						className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 font-data tabular-nums"
					>
						<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
							<div className="font-sans text-(--color-foreground-secondary)">情景 95% 日 VaR</div>
							<div className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
								{fmtRatePct(result.scenario.var_95_daily_rate)}
								{result.delta_var_95_daily_rate !== null && (
									<span className="ml-1.5 text-xs font-normal text-(--color-foreground-secondary)">
										({fmtSignedRatePct(result.delta_var_95_daily_rate)})
									</span>
								)}
							</div>
							{result.baseline && (
								<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
									基线 {fmtRatePct(result.baseline.var_95_daily_rate)}
								</div>
							)}
						</div>

						<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
							<div className="font-sans text-(--color-foreground-secondary)">情景年化波动率</div>
							<div className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
								{fmtRatePct(result.scenario.annualized_volatility_rate)}
								{result.delta_annualized_volatility_rate !== null && (
									<span className="ml-1.5 text-xs font-normal text-(--color-foreground-secondary)">
										({fmtSignedRatePct(result.delta_annualized_volatility_rate)})
									</span>
								)}
							</div>
							{result.baseline && (
								<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
									基线 {fmtRatePct(result.baseline.annualized_volatility_rate)}
								</div>
							)}
						</div>

						<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
							<div className="font-sans text-(--color-foreground-secondary)">情景组合 Beta / 总敞口</div>
							<div className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
								β {result.scenario.portfolio_beta?.toFixed(2) ?? "—"} ·{" "}
								{fmtRatePct(result.scenario.gross_exposure_ratio, 1)}
							</div>
							<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
								现金占比 {fmtRatePct(result.scenario.cash_weight, 1)}
							</div>
						</div>

						<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
							<div className="font-sans text-(--color-foreground-secondary)">协方差矩阵口径与正定性</div>
							<div className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
								{result.covariance_method_used} · {result.sample_days} / {result.window_days} 日
								{result.covariance_min_days != null && ` · 至少 ${result.covariance_min_days} 日`}
								{result.sample_days < result.window_days && " · 窗口未满"}
							</div>
							<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
								λ_min{" "}
								{result.min_covariance_eigenvalue !== null ? result.min_covariance_eigenvalue.toExponential(2) : "—"}
								{result.shrinkage !== null ? ` · 收缩 ${result.shrinkage.toFixed(2)}` : ""}
							</div>
						</div>
					</div>

					{(result.scenario.portfolio_beta == null || result.baseline?.portfolio_beta == null) && (
						<p role="status">
							{result.scenario.portfolio_beta == null ? "情景" : ""}
							{result.baseline?.portfolio_beta == null ? "基线" : ""}缺可用基准配对，无法估计 β 和对应压力损益。
						</p>
					)}
					{/* 3-Tier Macro Stress Shock Table */}
					<div
						data-testid="risk-scenario-stress-shocks"
						className="overflow-x-auto rounded-(--radius-sm) border border-(--color-border-subtle)"
					>
						<table aria-label="三档宏观压力测试冲击" className="w-full border-collapse text-xs">
							<thead>
								<tr className="border-b border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)">
									<th scope="col" className="px-3 py-1.5 text-left font-medium">
										压力情景档位
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										大盘冲击
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										基线预估跌幅
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										情景预估跌幅
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										情景预估损益 (CNY)
									</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--color-border-subtle) font-data tabular-nums">
								{result.scenario.stress_shocks.length === 0 &&
									result.baseline?.stress_shocks.map((shock) => (
										<tr key={shock.tier_id}>
											<td>{shock.label}</td>
											<td>{fmtSignedRatePct(shock.market_shock_rate, 1)}</td>
											<td>{fmtSignedRatePct(shock.estimated_return_rate)}</td>
											<td>—</td>
											<td>—</td>
										</tr>
									))}
								{result.scenario.stress_shocks.map((shock) => {
									const baseShock = result.baseline?.stress_shocks.find((item) => item.tier_id === shock.tier_id);
									return (
										<tr key={shock.tier_id}>
											<td className="px-3 py-1.5 font-sans font-medium text-(--color-foreground)">{shock.label}</td>
											<td className="px-3 py-1.5 text-right text-(--color-foreground-secondary)">
												{fmtSignedRatePct(shock.market_shock_rate, 1)}
											</td>
											<td className="px-3 py-1.5 text-right text-(--color-foreground-secondary)">
												{baseShock ? fmtSignedRatePct(baseShock.estimated_return_rate) : "—"}
											</td>
											<td className="px-3 py-1.5 text-right font-semibold text-(--risk-critical-fg)">
												{fmtSignedRatePct(shock.estimated_return_rate)}
											</td>
											<td className="px-3 py-1.5 text-right font-semibold text-(--color-foreground)">
												{fmtSignedCny(shock.estimated_pnl_cny)}
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
				</div>
			)}
		</section>
	);
}
