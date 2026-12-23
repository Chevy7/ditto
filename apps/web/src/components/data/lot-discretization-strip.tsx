export interface LotDiscretizationDiagnosticsDto {
	readonly account_nav_cny: number;
	readonly max_single_weight: number;
	readonly target_count: number;
	readonly realized_count: number;
	readonly excluded_over_cap_count: number;
	readonly truncated_to_zero_count: number;
	readonly l1_truncation_error_rate: number;
	readonly idle_cash_drag_rate: number;
	readonly is_adjustment_recommended: boolean;
	readonly recommended_max_positions?: number | null | undefined;
	readonly recommended_etf_tickers?: readonly string[] | undefined;
	readonly advice_summary?: string | null | undefined;
	readonly target_weight_sum?: number | undefined;
	readonly realized_weight_sum?: number | undefined;
	readonly items?: readonly unknown[] | undefined;
}

export interface LotDiscretizationViewModel {
	readonly accountNavCny: number;
	readonly maxSingleWeight: number;
	readonly targetCount: number;
	readonly realizedCount: number;
	readonly excludedOverCapCount: number;
	readonly truncatedToZeroCount: number;
	readonly l1TruncationErrorRate: number;
	readonly idleCashDragRate: number;
	readonly isAdjustmentRecommended: boolean;
	readonly recommendedMaxPositions: number | null;
	readonly recommendedEtfTickers: readonly string[];
	readonly adviceSummary: string | null;
}

export function mapLotDiagnosticsDtoToViewModel(dto: LotDiscretizationDiagnosticsDto): LotDiscretizationViewModel {
	return {
		accountNavCny: dto.account_nav_cny,
		maxSingleWeight: dto.max_single_weight,
		targetCount: dto.target_count,
		realizedCount: dto.realized_count,
		excludedOverCapCount: dto.excluded_over_cap_count,
		truncatedToZeroCount: dto.truncated_to_zero_count,
		l1TruncationErrorRate: dto.l1_truncation_error_rate,
		idleCashDragRate: dto.idle_cash_drag_rate,
		isAdjustmentRecommended: dto.is_adjustment_recommended,
		recommendedMaxPositions: dto.recommended_max_positions ?? null,
		recommendedEtfTickers: dto.recommended_etf_tickers ?? [],
		adviceSummary: dto.advice_summary ?? null,
	};
}

export interface LotDiscretizationStripProps {
	readonly diagnostics: LotDiscretizationViewModel | null | undefined;
	readonly testId?: string | undefined;
	readonly label?: string | undefined;
}

/**
 * Compact V15 hairline strip presenting real-account NAV lot-size discretization
 * diagnostics (excluded over-cap count, L1 truncation error, idle cash drag,
 * and structured reduction / ETF substitution advice when L1 > 15%).
 */
export function LotDiscretizationStrip({
	diagnostics,
	testId = "lot-discretization-strip",
	label = "整手离散化可买性诊断",
}: LotDiscretizationStripProps) {
	if (!diagnostics || diagnostics.targetCount === 0) return null;

	const warn = diagnostics.isAdjustmentRecommended;
	const l1Pct = `${(diagnostics.l1TruncationErrorRate * 100).toFixed(1)}%`;
	const dragPct = `${(diagnostics.idleCashDragRate * 100).toFixed(1)}%`;
	const navLabel = `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(diagnostics.accountNavCny)}`;

	return (
		<section
			aria-label={label}
			data-testid={testId}
			className={`border-b border-(--border-subtle) px-4 py-1.5 text-xs ${
				warn ? "bg-(--risk-medium-bg)/35" : "bg-(--surface-canvas)"
			}`}
		>
			<div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
				<div className="flex flex-wrap items-center gap-3 font-tabular">
					<span className="font-semibold text-(--text-primary)">{label}</span>
					<span className="text-(--text-tertiary)">净值 {navLabel}</span>
					<span>
						单手超上限排除{" "}
						<strong
							data-testid={`${testId}-excluded`}
							className={diagnostics.excludedOverCapCount > 0 ? "text-(--risk-critical-fg)" : "text-(--text-primary)"}
						>
							{diagnostics.excludedOverCapCount}
						</strong>
						/{diagnostics.targetCount}
					</span>
					<span>
						L1 截断误差{" "}
						<strong data-testid={`${testId}-l1`} className={warn ? "text-(--risk-medium-fg)" : "text-(--status-ok-fg)"}>
							{l1Pct}
						</strong>
					</span>
					<span>
						闲置现金拖累{" "}
						<strong data-testid={`${testId}-drag`} className="text-(--text-primary)">
							{dragPct}
						</strong>
					</span>
				</div>

				<span
					data-testid={`${testId}-status`}
					className={`rounded-(--radius-2) border px-1.5 py-0.5 font-medium ${
						warn
							? "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)"
							: "border-(--status-ok-fg)/30 bg-(--status-ok-bg) text-(--status-ok-fg)"
					}`}
				>
					{warn ? "整手截断误差 > 15% · 建议缩减持仓或换 ETF" : "当前资金规模整手可买性良好"}
				</span>
			</div>

			{warn && diagnostics.adviceSummary && (
				<p data-testid={`${testId}-advice`} className="mt-1 text-(--text-secondary)">
					{diagnostics.adviceSummary}
				</p>
			)}
		</section>
	);
}
