import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import { fetchManualAccounts } from "../api/manual-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	type ExposureBarItemResponse,
	type FactorHealthLightResponse,
	fetchPortfolioRiskOverview,
	riskV2Keys,
} from "../api/risk-v2";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

const HEALTH_BADGE: Readonly<
	Record<FactorHealthLightResponse["status"], { readonly label: string; readonly symbol: string; readonly cls: string }>
> = {
	healthy: {
		label: "健康 Healthy",
		symbol: "●",
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	},
	degrading: {
		label: "衰减预警 Degrading",
		symbol: "▲",
		cls: "border-(--model-degrading-fg)/40 bg-(--model-degrading-bg) text-(--model-degrading-fg)",
	},
	broken: {
		label: "失效 Broken",
		symbol: "■",
		cls: "border-(--model-invalid-fg)/40 bg-(--model-invalid-bg) text-(--model-invalid-fg)",
	},
	insufficient_history: {
		label: "样本不足",
		symbol: "○",
		cls: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
	},
};

function fmtOpt(val: number | null, digits = 3): string {
	return val !== null ? val.toFixed(digits) : "—";
}

function ExposureList({
	title,
	items,
}: {
	readonly title: string;
	readonly items: readonly ExposureBarItemResponse[];
}) {
	return (
		<section
			aria-label={title}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-2"
		>
			<h2 className="text-sm font-semibold text-(--color-foreground)">{title}</h2>
			{items.length === 0 ? (
				<p className="py-4 text-xs text-(--color-foreground-secondary)">当前评估日暂无持仓暴露。</p>
			) : (
				<div className="space-y-2">
					{items.map((item) => {
						const pct = Math.max(0, Math.min(100, item.weight_pct));
						return (
							<div key={item.label} className="space-y-1 text-xs">
								<div className="flex items-center justify-between gap-2">
									<span className="truncate font-medium text-(--color-foreground)">
										{item.label}（{item.position_count} 只）
									</span>
									<span className="font-data tabular-nums text-(--color-foreground-secondary)">
										{item.weight_pct.toFixed(1)}% · ¥
										{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(item.market_value)}
									</span>
								</div>
								<svg
									viewBox="0 0 100 6"
									preserveAspectRatio="none"
									className="h-1.5 w-full rounded-xs"
									aria-hidden="true"
								>
									<rect x={0} y={0} width={100} height={6} fill="var(--risk-gauge-track)" />
									<rect x={0} y={0} width={pct} height={6} fill="var(--brand-accent)" />
								</svg>
							</div>
						);
					})}
				</div>
			)}
		</section>
	);
}

const FACTOR_HEALTH_COLUMNS: readonly DittoTableColumn<FactorHealthLightResponse>[] = [
	{
		id: "factor",
		header: "活跃策略 / Block 2 因子",
		sticky: true,
		alwaysVisible: true,
		render: (row) => (
			<div className="flex flex-col">
				<span className="font-data font-medium text-(--color-foreground)">{row.factor_name}</span>
				<span className="text-xs text-(--color-foreground-secondary)">{row.strategy_id}</span>
			</div>
		),
	},
	{
		id: "status",
		header: "IC 衰减健康灯",
		alwaysVisible: true,
		render: (row) => {
			const badge = HEALTH_BADGE[row.status];
			return (
				<span
					data-testid={`factor-health-${row.strategy_id}-${row.factor_name}`}
					className={`inline-flex items-center gap-1 rounded-(--radius-sm) border px-2 py-0.5 text-xs font-medium ${badge.cls}`}
				>
					<span aria-hidden="true">{badge.symbol}</span>
					{badge.label}
				</span>
			);
		},
	},
	{
		id: "ic20",
		header: "20d Rank IC",
		numeric: true,
		render: (row) => fmtOpt(row.rolling_ic_20d),
	},
	{
		id: "ic60",
		header: "60d Rank IC",
		numeric: true,
		render: (row) => fmtOpt(row.rolling_ic_60d),
	},
	{
		id: "ic252",
		header: "252d Rank IC",
		numeric: true,
		render: (row) => fmtOpt(row.rolling_ic_252d),
	},
	{
		id: "icir60",
		header: "60d ICIR",
		numeric: true,
		render: (row) => fmtOpt(row.icir_60d, 2),
	},
	{
		id: "decay",
		header: "60d / 252d 衰减比",
		numeric: true,
		render: (row) =>
			row.decay_ratio_60d_vs_252d !== null ? `${(row.decay_ratio_60d_vs_252d * 100).toFixed(0)}%` : "—",
	},
	{
		id: "samples",
		header: "样本天数",
		numeric: true,
		render: (row) => String(row.sample_count),
	},
];

/**
 * Live Portfolio Risk Center v2 (/portfolio/risk):
 * Real concentration, SW L1 & market-cap exposure, tail risk, and active factor IC decay health lights.
 */
export function RiskPage() {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const [asOfDate, setAsOfDate] = useState(() =>
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : shanghaiTodayIso(),
	);
	const [accountId, setAccountId] = useState("");

	const accountsQuery = useQuery({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: fetchManualAccounts,
	});
	const effectiveAccountId = accountId || accountsQuery.data?.[0]?.account_id || undefined;

	const riskQuery = useQuery({
		queryKey: riskV2Keys.overview(asOfDate, effectiveAccountId),
		queryFn: () => fetchPortfolioRiskOverview({ asOfDate, accountId: effectiveAccountId }),
		enabled: Boolean(asOfDate),
	});

	const overview = riskQuery.data;

	return (
		<div data-testid="portfolio-risk-v2-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			<header
				data-info-level="l1"
				data-info-unit="portfolio-risk-header"
				className="flex flex-wrap items-center justify-between gap-3 border-b border-(--color-border-subtle) pb-3"
			>
				<div>
					<h1 className="text-lg font-semibold text-(--color-foreground)">实盘风险中心 · 集中度与因子衰减监测</h1>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						真实持仓 Top-N / HHI 集中度、申万一级行业与市值暴露、滚动回撤与尾险，以及 Active 策略因子滚动 IC
						衰减健康灯。
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2 text-xs">
					<label className="flex items-center gap-1.5 text-(--color-foreground-secondary)">
						评估日
						<input
							aria-label="风险评估日"
							type="date"
							value={asOfDate}
							onChange={(e) => setAsOfDate(e.currentTarget.value)}
							className={INPUT_CLASS}
						/>
					</label>
					<select
						aria-label="评估账户"
						value={effectiveAccountId ?? ""}
						onChange={(e) => setAccountId(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						<option value="">默认账户</option>
						{(accountsQuery.data ?? []).map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Manual · {acc.account_name}
							</option>
						))}
					</select>
				</div>
			</header>

			{riskQuery.isLoading ? (
				<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-6 text-center text-xs text-(--color-foreground-secondary)">
					正在计算实盘风险暴露与活跃因子滚动 IC…
				</div>
			) : riskQuery.isError || !overview ? (
				<div
					role="alert"
					className="rounded-(--radius-md) border border-(--risk-critical-fg) p-4 text-xs text-(--risk-critical-fg)"
				>
					风险总览加载失败：{String(riskQuery.error)}
				</div>
			) : (
				<>
					{/* Concentration & Tail Risk KPI Strip */}
					<section
						aria-label="集中度与尾险指标"
						className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-8 text-xs"
					>
						{[
							[
								"总权益",
								`¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(overview.total_equity)}`,
							],
							["现金占比", overview.cash_weight_pct !== null ? `${overview.cash_weight_pct.toFixed(1)}%` : "—"],
							["持仓标的", `${overview.position_count} 只`],
							["Top-1 / Top-5", `${overview.top1_weight_pct.toFixed(1)}% / ${overview.top5_weight_pct.toFixed(1)}%`],
							["HHI 集中度", overview.hhi.toFixed(3)],
							["最大回撤", overview.max_drawdown_pct !== null ? `${overview.max_drawdown_pct.toFixed(2)}%` : "—"],
							[
								"年化波动率",
								overview.annualized_volatility_pct !== null ? `${overview.annualized_volatility_pct.toFixed(2)}%` : "—",
							],
							["95% 日 VaR", overview.var_95_daily_pct !== null ? `${overview.var_95_daily_pct.toFixed(2)}%` : "—"],
						].map(([label, val]) => (
							<div
								key={label}
								className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5"
							>
								<div className="text-(--color-foreground-secondary)">{label}</div>
								<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
									{val}
								</div>
							</div>
						))}
					</section>

					{/* SW L1 Industry & Market-Cap Exposures */}
					<div className="grid gap-3 lg:grid-cols-2">
						<ExposureList title="申万一级行业暴露" items={overview.industry_exposures} />
						<ExposureList title="市值分层暴露（亿元 RMB 口径）" items={overview.market_cap_exposures} />
					</div>

					{/* Active Factor Rolling IC Decay Health Lights */}
					<section aria-label="实盘激活因子滚动 IC 衰减健康灯" className="space-y-2">
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							实盘激活策略因子滚动 IC 衰减健康灯（20d / 60d / 252d）
						</h2>
						<DittoTable
							tableId="risk-v2-factor-health"
							caption="激活因子滚动 IC 健康灯"
							tableAriaLabel="激活因子滚动 IC 健康灯"
							rows={overview.factor_health}
							columns={FACTOR_HEALTH_COLUMNS}
							getRowKey={(r) => `${r.strategy_id}:${r.factor_name}`}
							showPresetBar={false}
							emptyMessage="当前暂无 Active 策略因子样本；激活 5 积木策略后自动追踪滚动 Rank IC 衰减。"
						/>
					</section>
				</>
			)}
		</div>
	);
}
