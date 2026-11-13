import type { AccountRisk } from "../api/account-models";

/**
 * 账户历史风险块（票 777）：服务端派生、同源可回放的风险指标。
 *
 * 只渲染后端数字，不在前端二次计算；缺口（缺估值日）显著标注而非
 * 静默平滑，序列不足时如实标注「不可计算」，绝不显示假的 0。
 */

const TWR_REASON_LABELS: Readonly<Record<string, string>> = {
	segmented_window: "窗口被分段（估值缺口或再注资），不做跨段链接；按分段展示",
	no_valued_points: "区间内没有可估值时点，区间 TWR 不可计算",
	return_unknown: "资金流时点未知使收益链中断，区间 TWR 不可计算",
};

function twrReasonNote(risk: AccountRisk, single: AccountRisk["segments"][number] | undefined): string {
	if (risk.window_twr_reason !== "return_unknown") {
		return TWR_REASON_LABELS[risk.window_twr_reason ?? ""] ?? risk.window_twr_reason ?? "";
	}
	// 段内没有任何可链接日收益时（如仅一个可估值点），中断与资金流时点无关，
	// 用中性文案，不误归因（票 777 对抗轴）。
	if (single !== undefined && single.return_count === 0) {
		return "该段没有可链接的日收益，区间 TWR 不可计算";
	}
	return TWR_REASON_LABELS["return_unknown"] ?? "";
}

function formatPercent(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return `${parsed >= 0 ? "+" : ""}${(parsed * 100).toFixed(2)}%`;
}

function formatDrawdown(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return `${(parsed * 100).toFixed(2)}%`;
}

function formatRatio(value: string | null): string {
	if (value === null) return "—";
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return `${(parsed * 100).toFixed(1)}%`;
}

function HeadlineMetric({
	label,
	value,
	note,
	testId,
}: {
	readonly label: string;
	readonly value: string;
	readonly note: string | null;
	readonly testId: string;
}) {
	return (
		<div
			className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2"
			data-testid={testId}
		>
			<p className="text-[11px] text-(--color-foreground-tertiary)">{label}</p>
			<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
				<span className="block">{value}</span>
			</p>
			{note !== null && <p className="mt-1 text-[11px] text-(--color-foreground-secondary)">{note}</p>}
		</div>
	);
}

function SegmentRiskCard({
	segment,
	index,
}: {
	readonly segment: AccountRisk["segments"][number];
	readonly index: number;
}) {
	const volatility = segment.annualized_volatility === null ? "不可计算" : formatPercent(segment.annualized_volatility);
	const volatilityNote =
		segment.annualized_volatility === null
			? `可用日收益 ${segment.return_count} 条（<2）`
			: `基于 ${segment.return_count} 条日收益`;
	const drawdown = segment.max_drawdown === null ? "不可计算" : formatDrawdown(segment.max_drawdown);
	const drawdownNote =
		segment.max_drawdown === null
			? `可链接点不足（${segment.point_count} 点）`
			: `峰 ${segment.max_drawdown_peak_date ?? "—"} · 谷 ${segment.max_drawdown_trough_date ?? "—"}`;
	// 链中断披露（票 777 对抗轴）：回撤只算首个连续已知链，不跨断点。
	const chainDisclosure =
		segment.chain_point_count < segment.point_count
			? ` · 指数指标仅覆盖断链前 ${segment.chain_point_count}/${segment.point_count} 点（波动率样本含断点后单日收益）`
			: "";
	return (
		<div
			className="rounded-(--radius-sm) border border-(--color-border-subtle) px-3 py-2"
			data-testid={`account-risk-segment-${segment.segment_id}`}
		>
			<p className="text-[11px] text-(--color-foreground-tertiary)">
				分段 {index + 1}（{segment.segment_id}）· {segment.start_date} ~ {segment.end_date}
			</p>
			<dl className="mt-1 grid grid-cols-3 gap-2 text-[11px]">
				<div>
					<dt className="text-(--color-foreground-tertiary)">年化波动率</dt>
					<dd className="mt-0.5 font-data tabular-nums text-(--color-foreground)">{volatility}</dd>
				</div>
				<div>
					<dt className="text-(--color-foreground-tertiary)">最大回撤</dt>
					<dd className="mt-0.5 font-data tabular-nums text-(--color-foreground)">{drawdown}</dd>
				</div>
				<div>
					<dt className="text-(--color-foreground-tertiary)">分段 TWR</dt>
					<dd className="mt-0.5 font-data tabular-nums text-(--color-foreground)">
						{segment.window_return === null ? "不可链接" : formatPercent(segment.window_return)}
					</dd>
				</div>
			</dl>
			<p className="mt-1 text-[11px] text-(--color-foreground-tertiary)">
				{segment.point_count} 点 · {volatilityNote} · 回撤 {drawdownNote}
				{chainDisclosure}
			</p>
		</div>
	);
}

export function AccountHistoryRiskPanel({ risk }: { readonly risk: AccountRisk }) {
	const single = risk.segments.length === 1 ? risk.segments[0] : undefined;
	const anyComputable =
		risk.segments.some((segment) => segment.annualized_volatility !== null || segment.max_drawdown !== null) ||
		risk.window_twr !== null;
	const twrValue = risk.window_twr === null ? "不可计算" : formatPercent(risk.window_twr);
	const twrNote =
		risk.window_twr === null
			? twrReasonNote(risk, single)
			: `${single?.point_count ?? risk.valued_point_count} 点单段链接`;
	return (
		<section
			aria-label="账户历史风险"
			className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-3 py-3"
			data-testid="account-history-risk-panel"
		>
			<div className="flex flex-wrap items-center gap-2">
				<h3 className="text-sm font-semibold text-(--color-foreground)">账户历史风险</h3>
				<span className="rounded-full bg-(--color-surface-strip) px-2 py-0.5 text-[11px] text-(--color-foreground-tertiary)">
					{risk.risk_policy_version}
				</span>
			</div>
			{risk.gap_day_count > 0 && (
				<p
					role="note"
					data-testid="account-risk-gap-note"
					className="mt-2 rounded-(--radius-sm) border border-(--color-risk-warning-fg) bg-(--color-risk-warning-bg) px-2 py-1 text-[11px] text-(--color-risk-warning-fg)"
				>
					估值缺口 {risk.gap_day_count} 天（占窗口 {formatRatio(risk.gap_day_ratio)}）：
					缺口日不参与分段与风险计算，指标只覆盖可估值区间，未跨缺口平滑。
				</p>
			)}
			<div className="mt-2 grid gap-2 md:grid-cols-3">
				<HeadlineMetric testId="account-risk-window-twr" label="区间 TWR" value={twrValue} note={twrNote} />
				<HeadlineMetric
					testId="account-risk-drawdown"
					label="最大回撤"
					value={single?.max_drawdown != null ? formatDrawdown(single.max_drawdown) : single ? "不可计算" : "见分段"}
					note={
						single?.max_drawdown != null
							? `峰 ${single.max_drawdown_peak_date ?? "—"} · 谷 ${single.max_drawdown_trough_date ?? "—"}${
									single.chain_point_count < single.point_count
										? ` · 仅覆盖断链前 ${single.chain_point_count}/${single.point_count} 点`
										: ""
								}`
							: single
								? `可链接点不足（${single.point_count} 点）`
								: "多段窗口按分段展示回撤"
					}
				/>
				<HeadlineMetric
					testId="account-risk-volatility"
					label="年化波动率"
					value={
						single?.annualized_volatility != null
							? formatPercent(single.annualized_volatility)
							: single
								? "不可计算"
								: "见分段"
					}
					note={
						single
							? single.annualized_volatility === null
								? `可用日收益 ${single.return_count} 条（<2）`
								: `基于 ${single.return_count} 条日收益`
							: "多段窗口按分段展示波动率"
					}
				/>
			</div>
			{risk.segments.length > 1 && (
				<div className="mt-2 grid gap-2 md:grid-cols-2 xl:grid-cols-3">
					{risk.segments.map((segment, index) => (
						<SegmentRiskCard key={segment.segment_id} segment={segment} index={index} />
					))}
				</div>
			)}
			{!anyComputable && risk.segments.length <= 1 && (
				<p
					className="mt-2 text-[11px] text-(--color-foreground-secondary)"
					data-testid="account-risk-insufficient-note"
				>
					序列不足：可用估值点 {risk.valued_point_count} 个 （{single?.return_count ?? 0} 条日收益），
					波动率与回撤不可计算；下方表格展示原始逐日数据，不以 0 冒充。
				</p>
			)}
			<p className="mt-2 text-[11px] text-(--color-foreground-tertiary)">
				窗口 {risk.point_count} 行 · 可估值 {risk.valued_point_count} 点 · 分段 {risk.segment_count} · 指标由服务端按{" "}
				{risk.risk_policy_version} 从同一重放序列派生，跨段不链接。
			</p>
		</section>
	);
}
