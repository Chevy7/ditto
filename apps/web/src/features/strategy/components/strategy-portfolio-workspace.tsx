import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { CorrelationMatrixGrid, DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import {
	createStrategyPortfolio,
	deleteStrategyPortfolio,
	generateStrategyPortfolioNettedSignals,
	getStrategyPortfolioAnalytics,
	type JointCashSimulationResponse,
	listStrategyPortfolios,
	type NettedSignalItemResponse,
	type NettedSymbolDetailResponse,
	type PortfolioMemberRequest,
	type PortfolioRebalanceSyncMode,
	type PortfolioStatus,
	type PortfolioWeightingMode,
	type RollingCorrelationResponse,
	type StrategyPortfolioNettedSignalsResponse,
	type StrategyPortfolioResponse,
	simulateStrategyPortfolioJointCash,
	strategyPortfolioKeys,
	updateStrategyPortfolio,
} from "../api/strategy-portfolios";
import { listStrategiesV3, strategyV3Keys } from "../api/strategy-v3";

const WEIGHTING_LABELS: Readonly<Record<PortfolioWeightingMode, string>> = {
	fixed: "固定配权",
	inverse_vol: "反波动率",
	risk_parity: "风险平价",
};

const SYNC_LABELS: Readonly<Record<PortfolioRebalanceSyncMode, string>> = {
	unified: "统一协同调仓",
	independent: "各策略独立调仓",
};

const PAIR_COLORS = [
	"var(--chart-run-1)",
	"var(--chart-run-2)",
	"var(--chart-run-3)",
	"var(--chart-run-4)",
	"var(--chart-run-5)",
] as const;

const INPUT_CLS =
	"w-full rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-0) px-2.5 py-1.5 font-data text-xs text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

function formatPct(val: number, digits = 1): string {
	return `${(val * 100).toFixed(digits)}%`;
}

function formatSignedPct(val: number, digits = 1): string {
	const pct = val * 100;
	const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
	return `${sign}${Math.abs(pct).toFixed(digits)}%`;
}

function RollingCorrelationChart({ points }: { readonly points: readonly RollingCorrelationResponse[] }) {
	const width = 580;
	const height = 180;
	const padL = 42;
	const padR = 16;
	const padT = 14;
	const padB = 26;
	const plotW = width - padL - padR;
	const plotH = height - padT - padB;

	const { dates, series } = useMemo(() => {
		const dateSet = [...new Set(points.map((p) => p.trade_date))].sort();
		const dateIdx = new Map(dateSet.map((d, idx) => [d, idx]));
		const byPair = new Map<
			string,
			{ readonly label: string; readonly pts: { readonly idx: number; readonly date: string; readonly val: number }[] }
		>();
		for (const pt of points) {
			const key = `${pt.strategy_a}↔${pt.strategy_b}`;
			const idx = dateIdx.get(pt.trade_date) ?? 0;
			const entry = byPair.get(key) ?? { label: key, pts: [] };
			entry.pts.push({ idx, date: pt.trade_date, val: pt.correlation });
			byPair.set(key, entry);
		}
		const toX = (idx: number) => (dateSet.length <= 1 ? padL + plotW / 2 : padL + (idx / (dateSet.length - 1)) * plotW);
		const toY = (val: number) => padT + ((1 - Math.max(-1, Math.min(1, val))) / 2) * plotH;

		const built = [...byPair.values()].map((entry, sIdx) => {
			const sorted = [...entry.pts].sort((a, b) => a.idx - b.idx);
			const color = PAIR_COLORS[sIdx % PAIR_COLORS.length]!;
			return {
				label: entry.label,
				color,
				latest: sorted.at(-1)?.val ?? 0,
				coords: sorted.map((p) => ({ x: toX(p.idx), y: toY(p.val), date: p.date, val: p.val })),
				polyline: sorted.map((p) => `${toX(p.idx).toFixed(1)},${toY(p.val).toFixed(1)}`).join(" "),
			};
		});
		return { dates: dateSet, series: built };
	}, [plotH, plotW, points]);

	if (series.length === 0) {
		return (
			<div
				data-testid="portfolio-rolling-corr-chart"
				className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-0) p-3 text-xs text-(--color-foreground-secondary)"
			>
				当前滚动窗口暂无成对滚动相关性序列。
			</div>
		);
	}

	const toX = (idx: number) => (dates.length <= 1 ? padL + plotW / 2 : padL + (idx / (dates.length - 1)) * plotW);
	const yTicks = [
		{ val: 1, y: padT, label: "+1.0" },
		{ val: 0, y: padT + plotH / 2, label: "0.0" },
		{ val: -1, y: padT + plotH, label: "−1.0" },
	];

	return (
		<div
			data-testid="portfolio-rolling-corr-chart"
			className="space-y-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-0) p-3 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<h4 className="font-semibold text-(--color-foreground)">成员策略滚动相关性轨迹</h4>
				<div className="flex flex-wrap items-center gap-3">
					{series.map((s) => (
						<span key={s.label} className="inline-flex items-center gap-1.5 font-mono text-(--color-foreground)">
							<svg width="14" height="6" viewBox="0 0 14 6" aria-hidden="true">
								<line x1="0" y1="3" x2="14" y2="3" stroke={s.color} strokeWidth="2.5" />
							</svg>
							<span>{s.label}</span>
							<span className="font-data text-(--color-foreground-secondary) tabular-nums">{s.latest.toFixed(2)}</span>
						</span>
					))}
				</div>
			</div>
			<svg
				viewBox={`0 0 ${width} ${height}`}
				role="img"
				aria-label="策略组合滚动两两相关性曲线"
				className="h-44 w-full rounded-(--radius-xs) bg-(--chart-bg)"
			>
				{yTicks.map((t) => (
					<g key={t.label}>
						<line
							x1={padL}
							y1={t.y}
							x2={width - padR}
							y2={t.y}
							stroke={t.val === 0 ? "var(--chart-zero-line)" : "var(--chart-grid)"}
							strokeWidth="1"
							strokeDasharray={t.val === 0 ? "3 3" : undefined}
						/>
						<text
							x={padL - 6}
							y={t.y + 3}
							textAnchor="end"
							fontSize="12"
							fill="var(--chart-axis-text)"
							className="font-data"
						>
							{t.label}
						</text>
					</g>
				))}
				{series.map((s) => (
					<g key={s.label}>
						{s.coords.length > 1 && <polyline fill="none" stroke={s.color} strokeWidth="2" points={s.polyline} />}
						{s.coords.map((pt) => (
							<circle key={`${s.label}-${pt.date}`} cx={pt.x} cy={pt.y} r="3" fill={s.color}>
								<title>{`${s.label} · ${pt.date}: ρ=${pt.val.toFixed(2)}`}</title>
							</circle>
						))}
					</g>
				))}
				{dates.length > 0 && (
					<>
						<text
							x={toX(0)}
							y={height - 6}
							textAnchor="start"
							fontSize="12"
							fill="var(--chart-axis-text)"
							className="font-data"
						>
							{dates[0]}
						</text>
						{dates.length > 1 && (
							<text
								x={toX(dates.length - 1)}
								y={height - 6}
								textAnchor="end"
								fontSize="12"
								fill="var(--chart-axis-text)"
								className="font-data"
							>
								{dates[dates.length - 1]}
							</text>
						)}
					</>
				)}
			</svg>
		</div>
	);
}

export function StrategyPortfolioWorkspace() {
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const effectiveAsOf = clockMode === "historical" ? clockAsOfDate : null;

	const portfoliosQuery = useQuery({
		queryKey: strategyPortfolioKeys.list(),
		queryFn: ({ signal }) => listStrategyPortfolios(undefined, signal),
	});
	const activeStrategiesQuery = useQuery({
		queryKey: strategyV3Keys.list("active"),
		queryFn: () => listStrategiesV3("active"),
	});

	const portfolios = portfoliosQuery.data ?? [];
	const activeStrategies = activeStrategiesQuery.data ?? [];

	const [selectedPortfolioId, setSelectedPortfolioId] = useState<string | null>(null);
	const resolvedPortfolio = portfolios.find((p) => p.portfolio_id === selectedPortfolioId) ?? portfolios[0] ?? null;

	// Create / Edit form state
	const [formMode, setFormMode] = useState<"closed" | "create" | "edit">("closed");
	const [editingId, setEditingId] = useState<string | null>(null);
	const [formName, setFormName] = useState("");
	const [formWeightingMode, setFormWeightingMode] = useState<PortfolioWeightingMode>("inverse_vol");
	const [formSyncMode, setFormSyncMode] = useState<PortfolioRebalanceSyncMode>("unified");
	const [formStatus, setFormStatus] = useState<PortfolioStatus>("active");
	const [selectedMemberIds, setSelectedMemberIds] = useState<readonly string[]>([]);
	const [fixedWeights, setFixedWeights] = useState<Readonly<Record<string, string>>>({});
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error"; readonly text: string } | null>(null);

	// Analytics parameters
	const [lookbackDays, setLookbackDays] = useState(60);
	const [rollingWindow, setRollingWindow] = useState(20);

	// Wave 2 Netted Signals form & result state
	const [capitalCny, setCapitalCny] = useState("1000000");
	const [signalDate, setSignalDate] = useState("");
	const [persistNetted, setPersistNetted] = useState(true);
	const [nettedResult, setNettedResult] = useState<StrategyPortfolioNettedSignalsResponse | null>(null);

	const analyticsQuery = useQuery({
		queryKey: strategyPortfolioKeys.analytics(
			resolvedPortfolio?.portfolio_id ?? "",
			effectiveAsOf,
			lookbackDays,
			rollingWindow,
		),
		queryFn: ({ signal }) =>
			getStrategyPortfolioAnalytics(
				resolvedPortfolio!.portfolio_id,
				{ asOfDate: effectiveAsOf, lookbackDays, rollingWindow },
				signal,
			),
		enabled: Boolean(resolvedPortfolio?.portfolio_id),
	});

	const openCreateForm = () => {
		setFormMode("create");
		setEditingId(null);
		setFormName("");
		setFormWeightingMode("inverse_vol");
		setFormSyncMode("unified");
		setFormStatus("active");
		setSelectedMemberIds([]);
		setFixedWeights({});
		setFeedback(null);
	};

	const openEditForm = (portfolio: StrategyPortfolioResponse) => {
		setFormMode("edit");
		setEditingId(portfolio.portfolio_id);
		setFormName(portfolio.name);
		setFormWeightingMode(portfolio.weighting_mode);
		setFormSyncMode(portfolio.rebalance_sync_mode);
		setFormStatus(portfolio.status);
		setSelectedMemberIds(portfolio.members.map((m) => m.strategy_id));
		setFixedWeights(
			Object.fromEntries(
				portfolio.members.map((m) => [m.strategy_id, m.fixed_weight !== null ? String(m.fixed_weight) : ""]),
			),
		);
		setFeedback(null);
	};

	const toggleMember = (strategyId: string) => {
		setSelectedMemberIds((prev) => {
			if (prev.includes(strategyId)) return prev.filter((id) => id !== strategyId);
			if (prev.length >= 5) return prev;
			return [...prev, strategyId];
		});
	};

	const buildMembersPayload = (): PortfolioMemberRequest[] => {
		const equalWeight = Number((1 / Math.max(1, selectedMemberIds.length)).toFixed(4));
		return selectedMemberIds.map((sid) => {
			if (formWeightingMode !== "fixed") {
				return { strategy_id: sid, fixed_weight: null, enabled: true };
			}
			const parsed = Number(fixedWeights[sid]);
			return {
				strategy_id: sid,
				fixed_weight: Number.isFinite(parsed) && parsed > 0 && parsed <= 1 ? parsed : equalWeight,
				enabled: true,
			};
		});
	};

	const saveMutation = useMutation({
		mutationFn: async () => {
			const trimmedName = formName.trim();
			if (!trimmedName) throw new Error("请输入策略组合名称");
			if (selectedMemberIds.length < 2 || selectedMemberIds.length > 5) {
				throw new Error("请绑定 2–5 条 Active 策略组成多策略组合");
			}
			const members = buildMembersPayload();
			if (formMode === "edit" && editingId) {
				return updateStrategyPortfolio(editingId, {
					name: trimmedName,
					weighting_mode: formWeightingMode,
					rebalance_sync_mode: formSyncMode,
					status: formStatus,
					members,
				});
			}
			return createStrategyPortfolio({
				name: trimmedName,
				weighting_mode: formWeightingMode,
				rebalance_sync_mode: formSyncMode,
				members,
			});
		},
		onSuccess: (saved) => {
			setFormMode("closed");
			setEditingId(null);
			setSelectedPortfolioId(saved.portfolio_id);
			setFeedback({ kind: "ok", text: `已保存策略组合「${saved.name}」（${saved.members.length} 条策略）。` });
			void queryClient.invalidateQueries({ queryKey: strategyPortfolioKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `保存组合失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const deleteMutation = useMutation({
		mutationFn: (portfolioId: string) => deleteStrategyPortfolio(portfolioId),
		onSuccess: (receipt) => {
			setConfirmDeleteId(null);
			if (selectedPortfolioId === receipt.portfolio_id) {
				setSelectedPortfolioId(null);
				setNettedResult(null);
			}
			setFeedback({ kind: "ok", text: `已删除策略组合 ${receipt.portfolio_id}。` });
			void queryClient.invalidateQueries({ queryKey: strategyPortfolioKeys.all });
		},
		onError: (err) => {
			setConfirmDeleteId(null);
			setFeedback({ kind: "error", text: `删除组合失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const [jointStartDate, setJointStartDate] = useState("2025-01-02");
	const [jointEndDate, setJointEndDate] = useState("2026-10-15");
	const [jointEnableGc001, setJointEnableGc001] = useState(true);
	const [jointHedgeProduct, setJointHedgeProduct] = useState<"" | "IF" | "IC" | "IM" | "IH">("");
	const [jointResult, setJointResult] = useState<JointCashSimulationResponse | null>(null);

	const jointSimMutation = useMutation({
		mutationFn: async () => {
			if (!resolvedPortfolio) throw new Error("请先选择一个策略组合");
			const parsedCap = Number(capitalCny);
			const validCap = Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : 1_000_000;
			return simulateStrategyPortfolioJointCash(resolvedPortfolio.portfolio_id, {
				start_date: jointStartDate,
				end_date: jointEndDate,
				as_of_date: effectiveAsOf ?? jointEndDate,
				initial_cash_cny: validCap,
				commission_rate: 0.00025,
				slippage_bps: 5.0,
				enable_gc001: jointEnableGc001,
				gc001_default_annual_rate: 0.018,
				hedge_product: jointHedgeProduct || null,
				target_beta: 0.0,
			});
		},
		onSuccess: (res) => {
			setJointResult(res);
			setFeedback({
				kind: "ok",
				text: `联合资金池 Track 2 轧差仿真完成：轧差效率 ${(res.netting_efficiency_ratio * 100).toFixed(1)}%，真实省费 ¥${res.realized_netting_savings_cny.toLocaleString("en-US", { maximumFractionDigits: 2 })}（+${res.netting_alpha_bps.toFixed(1)} bps）。`,
			});
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `联合资金池仿真失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const nettedSignalsMutation = useMutation({
		mutationFn: async () => {
			if (!resolvedPortfolio) throw new Error("请先选择一个策略组合");
			const parsedCap = Number(capitalCny);
			const validCap = Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : 1_000_000;
			return generateStrategyPortfolioNettedSignals(resolvedPortfolio.portfolio_id, {
				signalDate: signalDate.trim() || effectiveAsOf || null,
				totalCapitalCny: validCap,
				persist: persistNetted,
			});
		},
		onSuccess: (res) => {
			setNettedResult(res);
			setFeedback({
				kind: "ok",
				text: `Wave 2 净额轧差信号包 ${res.package_id} 已生成：轧差效率 ${(res.netting_efficiency_ratio * 100).toFixed(1)}%，对冲省下成交额 ¥${res.netting_saved_cny.toLocaleString("en-US")}（估算省下费税 ¥${res.netting_saved_cost_cny.toLocaleString("en-US", { maximumFractionDigits: 2 })}）。`,
			});
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `生成净额轧差信号失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const symbolDetailColumns = useMemo<readonly DittoTableColumn<NettedSymbolDetailResponse>[]>(
		() => [
			{
				id: "symbol",
				header: "标的",
				alwaysVisible: true,
				sortable: true,
				sortKey: "ticker",
				render: (r) => (
					<div className="flex items-center gap-1.5">
						<span className="font-data font-medium text-(--color-foreground)">{r.ticker}</span>
						<span className="text-(--color-foreground-secondary)">{r.name}</span>
					</div>
				),
			},
			{
				id: "current",
				header: "当前净权",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.current_net_weight)}</span>,
			},
			{
				id: "target",
				header: "目标净权",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.target_net_weight)}</span>,
			},
			{
				id: "grossBuySell",
				header: "毛买 / 毛卖",
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums">
						{formatPct(r.gross_buy_weight)} / {formatPct(r.gross_sell_weight)}
					</span>
				),
			},
			{
				id: "offset",
				header: "内部对冲权重",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "offset_weight",
				render: (r) => (
					<span className="font-data font-medium text-(--status-ok-fg) tabular-nums">{formatPct(r.offset_weight)}</span>
				),
			},
			{
				id: "saved",
				header: "省下成交额 (¥)",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "saved_notional_cny",
				render: (r) => (
					<span className="font-data font-semibold text-(--brand-accent) tabular-nums">
						¥{r.saved_notional_cny.toLocaleString("en-US", { maximumFractionDigits: 0 })}
					</span>
				),
			},
		],
		[],
	);

	const nettedItemColumns = useMemo<readonly DittoTableColumn<NettedSignalItemResponse>[]>(
		() => [
			{
				id: "symbol",
				header: "标的",
				alwaysVisible: true,
				render: (r) => (
					<div className="flex items-center gap-1.5">
						<span className="font-data font-medium text-(--color-foreground)">{r.ticker}</span>
						<span className="text-(--color-foreground-secondary)">{r.name}</span>
					</div>
				),
			},
			{
				id: "direction",
				header: "净方向",
				alwaysVisible: true,
				render: (r) => (
					<span className="rounded-(--radius-xs) border border-(--color-border-subtle) px-1.5 py-0.5 font-data text-xs uppercase">
						{r.direction}
					</span>
				),
			},
			{
				id: "weight",
				header: "总目标权重",
				numeric: true,
				alwaysVisible: true,
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.target_weight)}</span>,
			},
			{
				id: "price",
				header: "参考价",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums">{r.reference_price.toFixed(2)}</span>,
			},
			{
				id: "industry",
				header: "申万行业",
				render: (r) => <span>{r.industry || "—"}</span>,
			},
			{
				id: "flags",
				header: "执行预警",
				render: (r) => {
					const flags: string[] = [];
					if (r.is_suspended) flags.push("停牌");
					if (r.is_one_word_limit) flags.push("一字板");
					if (r.has_recent_unlock_30d) flags.push("30日解禁");
					return (
						<span className="text-(--color-foreground-secondary)">{flags.length > 0 ? flags.join(" · ") : "正常"}</span>
					);
				},
			},
		],
		[],
	);

	return (
		<div data-testid="strategy-portfolio-workspace" className="space-y-4">
			<section className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs">
				<div>
					<h2 className="text-sm font-semibold text-(--color-foreground)">
						多策略组合 (StrategyPortfolio) · 配权、相关性与 Wave 2 净额轧差
					</h2>
					<p className="mt-0.5 text-(--color-foreground-secondary)">
						绑定 2–5 条 Active
						策略统一分配资金权重；盘后先计算成员目标仓位再执行跨策略持仓净额轧差，消除同标的买卖双边磨损。
					</p>
				</div>
				<Button type="button" size="sm" data-testid="portfolio-create-open" onClick={openCreateForm}>
					+ 新建策略组合
				</Button>
			</section>

			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="portfolio-workspace-feedback"
					className={`rounded-(--radius-sm) border px-3 py-2 text-xs ${
						feedback.kind === "error"
							? "border-(--risk-critical-fg) bg-(--risk-critical-bg) text-(--risk-critical-fg)"
							: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			{formMode !== "closed" && (
				<form
					data-testid="portfolio-editor-form"
					className="space-y-3 rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3 text-xs"
					onSubmit={(e) => {
						e.preventDefault();
						saveMutation.mutate();
					}}
				>
					<div className="flex items-center justify-between">
						<h3 className="text-sm font-semibold text-(--color-foreground)">
							{formMode === "edit" ? `编辑策略组合 · ${editingId}` : "新建多策略组合（绑定 2–5 条 Active 策略）"}
						</h3>
						<Button type="button" size="xs" variant="outline" onClick={() => setFormMode("closed")}>
							取消
						</Button>
					</div>

					<div className="grid gap-2 sm:grid-cols-3">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							组合名称
							<input
								type="text"
								required
								placeholder="如：核心 ETF + 小市值双轮驱动"
								value={formName}
								onChange={(e) => setFormName(e.currentTarget.value)}
								className={INPUT_CLS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							策略配权模式
							<select
								value={formWeightingMode}
								onChange={(e) => setFormWeightingMode(e.currentTarget.value as PortfolioWeightingMode)}
								className={INPUT_CLS}
							>
								<option value="fixed">固定配权 (Fixed)</option>
								<option value="inverse_vol">反波动率 (Inverse Vol)</option>
								<option value="risk_parity">风险平价 (Risk Parity)</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							调仓协同方式
							<select
								value={formSyncMode}
								onChange={(e) => setFormSyncMode(e.currentTarget.value as PortfolioRebalanceSyncMode)}
								className={INPUT_CLS}
							>
								<option value="unified">统一协同调仓</option>
								<option value="independent">各策略独立调仓</option>
							</select>
						</label>
					</div>

					{formMode === "edit" && (
						<label className="grid max-w-xs gap-1 text-(--color-foreground-secondary)">
							组合状态
							<select
								value={formStatus}
								onChange={(e) => setFormStatus(e.currentTarget.value as PortfolioStatus)}
								className={INPUT_CLS}
							>
								<option value="active">Active（参与盘后轧差）</option>
								<option value="paused">Paused（暂停）</option>
								<option value="archived">Archived（归档）</option>
							</select>
						</label>
					)}

					<div className="space-y-1.5">
						<div className="flex flex-wrap items-center justify-between gap-2">
							<span className="font-medium text-(--color-foreground)">
								选择成员策略（已选 {selectedMemberIds.length} / 2–5 条 Active 策略）：
							</span>
							{formWeightingMode === "fixed" && selectedMemberIds.length >= 2 && (
								<Button
									type="button"
									size="xs"
									variant="outline"
									onClick={() => {
										const eq = (1 / selectedMemberIds.length).toFixed(3);
										setFixedWeights(Object.fromEntries(selectedMemberIds.map((id) => [id, eq])));
									}}
								>
									一键等分固定权重
								</Button>
							)}
						</div>
						{activeStrategies.length === 0 ? (
							<p className="text-(--color-foreground-secondary)">
								当前暂无 Active 策略，请先在单策略目录激活至少 2 条策略。
							</p>
						) : (
							<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
								{activeStrategies.map((strat) => {
									const picked = selectedMemberIds.includes(strat.strategy_id);
									return (
										<div
											key={strat.strategy_id}
											className={`flex items-center justify-between gap-2 rounded-(--radius-sm) border px-2.5 py-1.5 ${
												picked
													? "border-(--brand-accent) bg-(--color-surface-0)"
													: "border-(--color-border-subtle) bg-(--color-surface-0)"
											}`}
										>
											<button
												type="button"
												aria-pressed={picked}
												data-testid={`portfolio-member-toggle-${strat.strategy_id}`}
												onClick={() => toggleMember(strat.strategy_id)}
												className="min-w-0 flex-1 text-left focus-visible:outline-2 focus-visible:outline-(--border-focus)"
											>
												<div className="truncate font-medium text-(--color-foreground)">
													{picked ? "✓ " : "+ "}
													{strat.name}
												</div>
												<div className="truncate font-data text-(--color-foreground-secondary)">
													{strat.strategy_id}
												</div>
											</button>
											{picked && formWeightingMode === "fixed" && (
												<input
													type="number"
													step="0.001"
													min="0.001"
													max="1"
													aria-label={`${strat.name} 固定权重`}
													placeholder="0.50"
													value={fixedWeights[strat.strategy_id] ?? ""}
													onChange={(e) => {
														const val = e.currentTarget.value;
														setFixedWeights((prev) => ({ ...prev, [strat.strategy_id]: val }));
													}}
													className="h-7 w-20 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-1) px-1.5 font-data text-right tabular-nums"
												/>
											)}
										</div>
									);
								})}
							</div>
						)}
					</div>

					<div className="flex items-center gap-2">
						<Button
							type="submit"
							size="sm"
							disabled={saveMutation.isPending || selectedMemberIds.length < 2 || !formName.trim()}
							data-testid="portfolio-form-submit"
						>
							{saveMutation.isPending ? "保存中…" : formMode === "edit" ? "保存组合修改" : "创建策略组合"}
						</Button>
						{selectedMemberIds.length < 2 && (
							<span className="text-(--color-foreground-secondary)">至少选择 2 条 Active 策略</span>
						)}
					</div>
				</form>
			)}

			{/* Portfolio Selector Cards */}
			{portfoliosQuery.isLoading ? (
				<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-4 text-center text-xs text-(--color-foreground-secondary)">
					正在读取多策略组合目录…
				</div>
			) : portfoliosQuery.isError ? (
				<div
					role="alert"
					className="rounded-(--radius-md) border border-(--risk-critical-fg) p-3 text-xs text-(--risk-critical-fg)"
				>
					读取多策略组合失败：{String(portfoliosQuery.error)}
				</div>
			) : portfolios.length === 0 ? (
				<div className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-6 text-center text-xs text-(--color-foreground-secondary)">
					尚未创建多策略组合；点击右上角「+ 新建策略组合」绑定 2–5 条 Active 策略。
				</div>
			) : (
				<div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
					{portfolios.map((portfolio) => {
						const active = resolvedPortfolio?.portfolio_id === portfolio.portfolio_id;
						return (
							<article
								key={portfolio.portfolio_id}
								data-testid={`portfolio-card-${portfolio.portfolio_id}`}
								className={`space-y-2 rounded-(--radius-md) border p-3 text-xs ${
									active
										? "border-(--brand-accent) bg-(--color-surface-1)"
										: "border-(--color-border-subtle) bg-(--color-surface-1)"
								}`}
							>
								<div className="flex items-start justify-between gap-2">
									<button
										type="button"
										onClick={() => {
											setSelectedPortfolioId(portfolio.portfolio_id);
											setNettedResult(null);
										}}
										className="min-w-0 text-left focus-visible:outline-2 focus-visible:outline-(--border-focus)"
									>
										<h3 className="truncate text-sm font-semibold text-(--color-foreground)">{portfolio.name}</h3>
										<div className="font-data text-(--color-foreground-secondary)">
											{portfolio.portfolio_id} · {WEIGHTING_LABELS[portfolio.weighting_mode]} ·{" "}
											{SYNC_LABELS[portfolio.rebalance_sync_mode]}
										</div>
									</button>
									<span className="shrink-0 rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-strip) px-1.5 py-0.5 font-data uppercase">
										{portfolio.status}
									</span>
								</div>

								<div className="flex flex-wrap gap-1">
									{portfolio.members.map((m) => (
										<span
											key={m.strategy_id}
											className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) px-1.5 py-0.5 text-(--color-foreground-secondary)"
										>
											{m.strategy_name}
											{m.fixed_weight !== null ? ` (${(m.fixed_weight * 100).toFixed(0)}%)` : ""}
										</span>
									))}
								</div>

								<div className="flex flex-wrap items-center gap-2 border-t border-(--color-border-subtle) pt-2">
									<Button
										type="button"
										size="xs"
										variant="outline"
										data-testid={`portfolio-edit-${portfolio.portfolio_id}`}
										onClick={() => openEditForm(portfolio)}
									>
										编辑
									</Button>
									{confirmDeleteId === portfolio.portfolio_id ? (
										<span className="inline-flex items-center gap-1">
											<Button
												type="button"
												size="xs"
												data-testid={`portfolio-delete-confirm-${portfolio.portfolio_id}`}
												disabled={deleteMutation.isPending}
												onClick={() => deleteMutation.mutate(portfolio.portfolio_id)}
											>
												确认删除
											</Button>
											<Button type="button" size="xs" variant="outline" onClick={() => setConfirmDeleteId(null)}>
												取消
											</Button>
										</span>
									) : (
										<Button
											type="button"
											size="xs"
											variant="outline"
											data-testid={`portfolio-delete-${portfolio.portfolio_id}`}
											onClick={() => setConfirmDeleteId(portfolio.portfolio_id)}
										>
											删除
										</Button>
									)}
								</div>
							</article>
						);
					})}
				</div>
			)}

			{/* Selected Portfolio Analytics + Wave 2 Netted Signals */}
			{resolvedPortfolio && (
				<div className="space-y-4">
					<section
						aria-label="策略组合相关性与合成绩效分析"
						data-testid="portfolio-analytics-panel"
						className="space-y-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
					>
						<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
							<div>
								<h3 className="text-sm font-semibold text-(--color-foreground)">组合分析 · {resolvedPortfolio.name}</h3>
								<p className="text-(--color-foreground-secondary)">
									PIT 截止 {analyticsQuery.data?.as_of_date ?? (effectiveAsOf || "最新")} ·{" "}
									{WEIGHTING_LABELS[resolvedPortfolio.weighting_mode]}
								</p>
							</div>
							<div className="flex flex-wrap items-center gap-2">
								<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
									回看天数
									<input
										type="number"
										min={5}
										max={500}
										value={lookbackDays}
										onChange={(e) => setLookbackDays(Math.max(5, Math.min(500, Number(e.currentTarget.value) || 60)))}
										className="h-7 w-16 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 font-data text-right tabular-nums"
									/>
								</label>
								<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
									滚动窗口
									<input
										type="number"
										min={2}
										max={120}
										value={rollingWindow}
										onChange={(e) => setRollingWindow(Math.max(2, Math.min(120, Number(e.currentTarget.value) || 20)))}
										className="h-7 w-16 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 font-data text-right tabular-nums"
									/>
								</label>
							</div>
						</div>

						{analyticsQuery.isLoading ? (
							<p className="text-(--color-foreground-secondary)">正在计算组合相关性矩阵与合成绩效…</p>
						) : analyticsQuery.isError ? (
							<p role="alert" className="text-(--risk-critical-fg)">
								组合分析加载失败：{String(analyticsQuery.error)}
							</p>
						) : analyticsQuery.data ? (
							<>
								<dl className="grid grid-cols-2 gap-2 font-data tabular-nums sm:grid-cols-4 lg:grid-cols-7">
									{[
										["合成累计收益", formatSignedPct(analyticsQuery.data.total_return, 2)],
										["合成年化收益", formatSignedPct(analyticsQuery.data.annual_return, 2)],
										["年化波动率", formatPct(analyticsQuery.data.annual_volatility, 2)],
										["合成 Sharpe", analyticsQuery.data.sharpe.toFixed(2)],
										["最大回撤", formatPct(analyticsQuery.data.max_drawdown, 2)],
										["Calmar", analyticsQuery.data.calmar.toFixed(2)],
										["分散化比率 DR", analyticsQuery.data.diversification_ratio.toFixed(2)],
									].map(([label, val]) => (
										<div
											key={label}
											className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2"
										>
											<dt className="font-sans text-(--color-foreground-secondary)">{label}</dt>
											<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">{val}</dd>
										</div>
									))}
								</dl>

								<div className="flex flex-wrap items-center gap-2 rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) px-2.5 py-1.5">
									<span className="font-medium text-(--color-foreground)">有效策略配权：</span>
									{Object.entries(analyticsQuery.data.member_weights).map(([sid, weight]) => (
										<span key={sid} className="font-data text-(--color-foreground-secondary) tabular-nums">
											{sid} <strong className="text-(--color-foreground)">{(weight * 100).toFixed(1)}%</strong>
										</span>
									))}
								</div>

								<div className="grid gap-3 xl:grid-cols-2">
									<CorrelationMatrixGrid
										title="成员策略收益相关性矩阵"
										factorNames={analyticsQuery.data.strategy_ids}
										matrix={analyticsQuery.data.correlation_matrix}
										nDates={analyticsQuery.data.lookback_days}
										testId="portfolio-correlation-matrix"
									/>
									<RollingCorrelationChart points={analyticsQuery.data.rolling_correlations} />
								</div>
							</>
						) : null}
					</section>

					{/* Wave 2 Cross-Strategy Netted Signals */}
					<section
						aria-label="Wave 2 跨策略持仓净额轧差信号"
						data-testid="portfolio-netted-signals-panel"
						className="space-y-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
					>
						<div className="flex flex-wrap items-end justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
							<div>
								<h3 className="text-sm font-semibold text-(--color-foreground)">
									Wave 2 盘后跨策略净额轧差信号（{resolvedPortfolio.name}）
								</h3>
								<p className="text-(--color-foreground-secondary)">
									汇总所有成员策略目标仓位并按标的执行内部对冲轧差，输出唯一总目标信号包与省下成交额明细。
								</p>
							</div>
							<div className="flex flex-wrap items-end gap-2">
								<label className="grid gap-1 text-(--color-foreground-secondary)">
									组合总资金 (¥)
									<input
										type="number"
										min={10000}
										step={10000}
										value={capitalCny}
										onChange={(e) => setCapitalCny(e.currentTarget.value)}
										className="h-8 w-32 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data tabular-nums"
									/>
								</label>
								<label className="grid gap-1 text-(--color-foreground-secondary)">
									信号日（可留空取最新）
									<input
										type="date"
										value={signalDate}
										onChange={(e) => setSignalDate(e.currentTarget.value)}
										className="h-8 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data"
									/>
								</label>
								<label className="inline-flex h-8 items-center gap-1.5 text-(--color-foreground-secondary)">
									<input
										type="checkbox"
										checked={persistNetted}
										onChange={(e) => setPersistNetted(e.currentTarget.checked)}
									/>
									落盘持久化
								</label>
								<Button
									type="button"
									size="sm"
									disabled={nettedSignalsMutation.isPending}
									data-testid="portfolio-generate-netted-signals"
									onClick={() => nettedSignalsMutation.mutate()}
								>
									{nettedSignalsMutation.isPending ? "计算净额轧差中…" : "触发 Wave 2 净额轧差信号"}
								</Button>
							</div>
						</div>

						{nettedResult && (
							<div data-testid="portfolio-netted-signals-result" className="space-y-3">
								<dl className="grid grid-cols-2 gap-2 font-data tabular-nums sm:grid-cols-5">
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">毛换手 (Gross)</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
											{formatPct(nettedResult.gross_turnover)}
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">轧差后净换手 (Net)</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
											{formatPct(nettedResult.net_turnover)}
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--status-ok-fg)/40 bg-(--status-ok-bg) p-2">
										<dt className="font-sans text-(--status-ok-fg)">省下成交额 / 估算费税</dt>
										<dd
											data-testid="portfolio-netting-saved-cost"
											className="mt-0.5 text-sm font-semibold text-(--status-ok-fg)"
										>
											¥{nettedResult.netting_saved_cny.toLocaleString("en-US", { maximumFractionDigits: 0 })}
											<span className="ml-1.5 text-xs font-normal">
												(省费约 ¥
												{nettedResult.netting_saved_cost_cny.toLocaleString("en-US", {
													minimumFractionDigits: 2,
													maximumFractionDigits: 2,
												})}
												)
											</span>
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">轧差效率</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--brand-accent)">
											{(nettedResult.netting_efficiency_ratio * 100).toFixed(1)}%
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">信号日 → 执行日</dt>
										<dd className="mt-0.5 text-xs font-semibold text-(--color-foreground)">
											{nettedResult.signal_date} → {nettedResult.intended_trade_date}
										</dd>
									</div>
								</dl>

								<DittoTable
									tableId="portfolio-netted-symbol-details"
									caption="逐标的跨策略内部对冲与省下成交额明细"
									rows={nettedResult.symbol_details}
									columns={symbolDetailColumns}
									getRowKey={(r) => String(r.instrument_id)}
									showPresetBar={false}
									emptyMessage="本次轧差无逐标的偏移明细。"
								/>

								<DittoTable
									tableId="portfolio-netted-signal-items"
									caption={`总目标净额信号包 (${nettedResult.package_id})`}
									rows={nettedResult.items}
									columns={nettedItemColumns}
									getRowKey={(r) => r.signal_id}
									showPresetBar={false}
									emptyMessage="本次轧差未产生可执行净额信号。"
								/>
							</div>
						)}
					</section>

					<section
						data-testid="portfolio-joint-cash-sim-panel"
						className="space-y-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
					>
						<div className="flex flex-wrap items-end justify-between gap-2">
							<div>
								<h3 className="text-sm font-semibold text-(--color-foreground)">
									联合资金池 Track 2 轧差回测（含 GC001 闲置资金逆回购 &amp; 股指期货 Beta 对冲）
								</h3>
								<p className="mt-0.5 text-(--color-foreground-secondary)">
									所有成员策略共用单一现金/持仓池，同日反向买卖先内部轧差后再计真实历史印花税、佣金与滑点，直出轧差前后对比。
								</p>
							</div>
							<div className="flex flex-wrap items-end gap-2">
								<label className="grid gap-1 text-(--color-foreground-secondary)">
									开始日
									<input
										type="date"
										value={jointStartDate}
										onChange={(e) => setJointStartDate(e.currentTarget.value)}
										className={`${INPUT_CLS} w-36`}
									/>
								</label>
								<label className="grid gap-1 text-(--color-foreground-secondary)">
									截止日
									<input
										type="date"
										value={jointEndDate}
										onChange={(e) => setJointEndDate(e.currentTarget.value)}
										className={`${INPUT_CLS} w-36`}
									/>
								</label>
								<label className="grid gap-1 text-(--color-foreground-secondary)">
									期指 Beta 中性对冲
									<select
										aria-label="股指期货对冲品种"
										data-testid="portfolio-joint-hedge-select"
										value={jointHedgeProduct}
										onChange={(e) => setJointHedgeProduct(e.currentTarget.value as "" | "IF" | "IC" | "IM" | "IH")}
										className={`${INPUT_CLS} w-32`}
									>
										<option value="">纯多头不对冲</option>
										<option value="IF">IF (沪深300)</option>
										<option value="IC">IC (中证500)</option>
										<option value="IM">IM (中证1000)</option>
										<option value="IH">IH (上证50)</option>
									</select>
								</label>
								<label className="inline-flex h-8 items-center gap-1.5 text-(--color-foreground-secondary)">
									<input
										type="checkbox"
										data-testid="portfolio-joint-gc001-toggle"
										checked={jointEnableGc001}
										onChange={(e) => setJointEnableGc001(e.currentTarget.checked)}
									/>
									GC001 逆回购生息
								</label>
								<Button
									type="button"
									size="sm"
									disabled={jointSimMutation.isPending}
									data-testid="portfolio-run-joint-sim-btn"
									onClick={() => jointSimMutation.mutate()}
								>
									{jointSimMutation.isPending ? "联合资金池回测中…" : "运行联合轧差仿真"}
								</Button>
							</div>
						</div>

						{jointResult && (
							<dl
								data-testid="portfolio-joint-sim-result"
								className="grid grid-cols-2 gap-2 font-data tabular-nums sm:grid-cols-5"
							>
								<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
									<dt className="font-sans text-(--color-foreground-secondary)">真实省费 / 净值增益</dt>
									<dd className="mt-0.5 text-sm font-semibold text-(--status-ok-fg)">
										¥{jointResult.realized_netting_savings_cny.toLocaleString("en-US", { maximumFractionDigits: 2 })} (
										{jointResult.netting_alpha_bps >= 0 ? "+" : ""}
										{jointResult.netting_alpha_bps.toFixed(1)} bps)
									</dd>
								</div>
								<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
									<dt className="font-sans text-(--color-foreground-secondary)">毛换手 → 净换手</dt>
									<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
										{formatPct(jointResult.gross_turnover)} → {formatPct(jointResult.net_turnover)}
									</dd>
								</div>
								<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
									<dt className="font-sans text-(--color-foreground-secondary)">轧差后累计收益 / Sharpe</dt>
									<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
										{formatSignedPct(jointResult.netted_total_return)} · {jointResult.netted_sharpe.toFixed(2)}
									</dd>
								</div>
								<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
									<dt className="font-sans text-(--color-foreground-secondary)">GC001 闲置逆回购收益</dt>
									<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
										¥{jointResult.gc001_repo_income_cny.toLocaleString("en-US", { maximumFractionDigits: 2 })}
									</dd>
								</div>
								<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
									<dt className="font-sans text-(--color-foreground-secondary)">期指对冲 Beta / 损益</dt>
									<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
										{jointResult.realized_hedged_beta != null
											? `β ${jointResult.realized_unhedged_beta?.toFixed(2) ?? "—"}→${jointResult.realized_hedged_beta.toFixed(2)}`
											: "未启用对冲"}
									</dd>
								</div>
							</dl>
						)}
					</section>
				</div>
			)}
		</div>
	);
}
