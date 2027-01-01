import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { IdentityText } from "@/components/ui/identity-text";
import { describeApiError } from "@/lib/api-error-text";
import {
	type ComparisonLegKind,
	type HistoryComparison,
	type HistoryComparisonBenchmarkRun,
	type HistoryComparisonRun,
	LEG_ABSENT_REASON,
} from "../../api/account-models";
import type { HistoryComparisonIdentity, StrategyOption } from "../../api/portfolio-comparison";
import {
	historyComparisonQueryOptions,
	manualAccountsQueryOptions,
	paperAccountsQueryOptions,
	paperSessionsQueryOptions,
	strategyOptionsQueryOptions,
} from "../queries/accounts-queries";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";

const LEG_COLORS: Readonly<Record<ComparisonLegKind, string>> = {
	model: "var(--chart-combo-model)",
	paper: "var(--chart-combo-paper)",
	manual: "var(--chart-combo-manual)",
};

const BENCHMARK_COLOR = "var(--chart-series-neutral)";

const LEG_TEXT_CLASSES: Readonly<Record<ComparisonLegKind, string>> = {
	model: "text-(--chart-combo-model)",
	paper: "text-(--chart-combo-paper)",
	manual: "text-(--chart-combo-manual)",
};

const LEG_LABELS: Readonly<Record<ComparisonLegKind, string>> = {
	model: "MODEL",
	paper: "PAPER",
	manual: "MANUAL",
};

const BENCHMARK_LABEL = "BENCHMARK";

const STATUS_LABELS: Readonly<Record<HistoryComparison["status"], string>> = {
	comparable: "可比区间",
	single_common_point: "仅单点共同资产",
	incomparable: "不可比",
};

const ABSENT_LEG_NOTES: Readonly<Record<ComparisonLegKind, string>> = {
	model: "未选择 Model 策略：该腿无保存目标可重放，不参与共同窗口计算。",
	paper: "未选择 Paper 账户：该腿无模拟账本可重放，不参与共同窗口计算。",
	manual: "未选择 Manual 账户：该腿无实盘账本可重放，不参与共同窗口计算。",
};

const KIND_SELECTORS: Readonly<Record<ComparisonLegKind, string>> = {
	model: "Model 策略",
	paper: "Paper 账户",
	manual: "Manual 账户",
};

/**
 * Entry focus prefill（票 777）：`comparisonFocus=model:<strategy>` /
 * `paper:<account>` / `manual:<account>`，从账户工作面的入口链接带入。
 */
function comparisonFocusPrefill(): { kind: ComparisonLegKind; id: string } | null {
	const raw = new URLSearchParams(window.location.search).get("comparisonFocus") ?? "";
	for (const kind of Object.keys(KIND_SELECTORS) as readonly ComparisonLegKind[]) {
		const prefix = `${kind}:`;
		if (raw.startsWith(prefix) && raw.slice(prefix.length).trim() !== "") {
			return { kind, id: raw.slice(prefix.length) };
		}
	}
	return null;
}

type PinnedLedgerRevision = { readonly event_count: number; readonly ledger_hash: string };

// A restored identity may pin either leg's ledger revision; lift the pins
// into local state so a later replay of one leg keeps the other intact.
function restoredPin(
	eventCount: number | null | undefined,
	ledgerHash: string | null | undefined,
): PinnedLedgerRevision | null {
	return eventCount !== null && eventCount !== undefined && ledgerHash !== null && ledgerHash !== undefined
		? { event_count: eventCount, ledger_hash: ledgerHash }
		: null;
}

function restoredIdentity(): HistoryComparisonIdentity | null {
	const params = new URLSearchParams(window.location.search);
	const encoded = params.has("etfAllocation") ? params.get("historyComparison") : null;
	if (!encoded) return null;
	if (params.get("historyComparisonVersion") !== params.get("etfVersion")) return null;
	if (params.get("historyComparisonAccount") !== params.get("etfReviewAccount")) return null;
	try {
		const value: unknown = JSON.parse(encoded);
		if (!value || typeof value !== "object") return null;
		const record = value as Record<string, unknown>;
		if (record["origin_version_id"] !== params.get("etfVersion")) return null;
		const required = [
			"strategy_id",
			"paper_account_id",
			"paper_session_id",
			"manual_account_id",
			"start_date",
			"end_date",
		];
		if (required.some((field) => typeof record[field] !== "string" || !record[field])) return null;
		if (
			!Array.isArray(record["data_version_ids"]) ||
			record["data_version_ids"].length === 0 ||
			!record["data_version_ids"].every((id) => typeof id === "string" && id)
		)
			return null;
		if (
			typeof record["model_initial_capital"] !== "number" ||
			!Number.isFinite(record["model_initial_capital"]) ||
			record["model_initial_capital"] <= 0
		)
			return null;
		return value as HistoryComparisonIdentity;
	} catch {
		return null;
	}
}

function rememberIdentity(identity: HistoryComparisonIdentity) {
	const url = new URL(window.location.href);
	if (!url.searchParams.has("etfAllocation")) return;
	url.searchParams.set("historyComparison", JSON.stringify(identity));
	url.searchParams.set("historyComparisonVersion", url.searchParams.get("etfVersion") ?? "");
	url.searchParams.set("historyComparisonAccount", url.searchParams.get("etfReviewAccount") ?? "");
	window.history.replaceState(window.history.state, "", url);
}

function pinnedRevisionParams(
	paper: PinnedLedgerRevision | null,
	manual: PinnedLedgerRevision | null,
): Partial<HistoryComparisonIdentity> {
	return {
		...(paper !== null ? { paper_ledger_event_count: paper.event_count, paper_ledger_hash: paper.ledger_hash } : {}),
		...(manual !== null
			? { manual_ledger_event_count: manual.event_count, manual_ledger_hash: manual.ledger_hash }
			: {}),
	};
}

function identityWithoutPins(identity: HistoryComparisonIdentity): HistoryComparisonIdentity {
	const {
		paper_ledger_event_count: _paperCount,
		paper_ledger_hash: _paperHash,
		manual_ledger_event_count: _manualCount,
		manual_ledger_hash: _manualHash,
		...rest
	} = identity;
	return rest;
}

const CHART_WIDTH = 720;
const CHART_HEIGHT = 240;
const CHART_PADDING = 36;

function splitList(text: string): readonly string[] {
	return text
		.split(/[,,，\s]+/)
		.map((value) => value.trim())
		.filter(Boolean);
}

function formatGrowth(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return parsed.toFixed(4);
}

function formatMoney(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
}

function formatWindowReturn(value: string | null): string {
	if (value === null) return "—";
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return `${parsed >= 0 ? "+" : ""}${(parsed * 100).toFixed(2)}%`;
}

function downloadBlob(blob: Blob, filename: string): void {
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement("a");
	anchor.href = url;
	anchor.download = filename;
	anchor.click();
	URL.revokeObjectURL(url);
}

function buildComparisonCsv(
	comparison: HistoryComparison,
	run: HistoryComparisonRun,
	benchmarkRun: HistoryComparisonBenchmarkRun | null,
	kinds: readonly ComparisonLegKind[],
): string {
	const benchmarkGrowthByDate = new Map(benchmarkRun?.points.map((point) => [point.on_date, point.growth]) ?? []);
	const header = (field: string) => kinds.map((kind) => `${kind}_${field}`);
	const lines = [
		`# result_id=${comparison.result_id}`,
		`# method=${comparison.method} valuation=${comparison.valuation_policy_version} comparison=${comparison.comparison_policy_version}`,
		`# currency=${comparison.currency} run=${run.start_date}..${run.end_date}`,
		...(comparison.benchmark != null
			? [`# benchmark=${comparison.benchmark.symbol} type=${comparison.benchmark.type}`]
			: []),
		// The benchmark column keeps its fixed middle position; an undeclared
		// benchmark leaves it empty rather than shifting leg columns.
		["date", ...header("growth"), "benchmark_growth", ...header("assets")].join(","),
	];
	for (const point of run.points) {
		lines.push(
			[
				point.on_date,
				...kinds.map((kind) => point.growth[kind] ?? ""),
				benchmarkGrowthByDate.get(point.on_date) ?? "",
				...kinds.map((kind) => point.assets[kind] ?? ""),
			].join(","),
		);
	}
	lines.push(
		[
			"window_return",
			...kinds.map((kind) => run.window_returns[kind] ?? ""),
			benchmarkRun?.window_return ?? "",
			...kinds.map(() => ""),
		].join(","),
	);
	return `${lines.join("\n")}\n`;
}

async function exportChartPng(options: {
	readonly svg: SVGSVGElement;
	readonly comparison: HistoryComparison;
	readonly run: HistoryComparisonRun;
	readonly benchmarkRun: HistoryComparisonBenchmarkRun | null;
	readonly kinds: readonly ComparisonLegKind[];
}): Promise<void> {
	const { svg, comparison, run, benchmarkRun, kinds } = options;
	const canvas = document.createElement("canvas");
	const context = canvas.getContext("2d");
	if (context === null) {
		throw new Error("当前环境不支持 PNG 导出");
	}
	const clone = svg.cloneNode(true) as SVGSVGElement;
	clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
	const serialized = new XMLSerializer().serializeToString(clone);
	const image = new Image();
	await new Promise<void>((resolve, reject) => {
		image.onload = () => resolve();
		image.onerror = () => reject(new Error("图表光栅化失败"));
		image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(serialized)}`;
	});
	const scale = 2;
	const footerLines = [
		comparison.result_id,
		`${comparison.method} · ${comparison.valuation_policy_version} · ${comparison.comparison_policy_version} · ${comparison.currency}`,
		`共同段 ${run.start_date} ~ ${run.end_date} · ${kinds
			.map((kind) => `${LEG_LABELS[kind]} ${formatWindowReturn(run.window_returns[kind] ?? null)}`)
			.join(" · ")}`,
		...(comparison.benchmark !== null
			? [
					`基准 ${comparison.benchmark.symbol}（${comparison.benchmark.type}）${formatWindowReturn(benchmarkRun?.window_return ?? null)}`,
				]
			: []),
	];
	const exportWidth = svg.viewBox?.baseVal?.width || Number(svg.getAttribute("width")) || CHART_WIDTH;
	const exportHeight = svg.viewBox?.baseVal?.height || Number(svg.getAttribute("height")) || CHART_HEIGHT;
	const footerHeight = 16 * footerLines.length + 16;
	canvas.width = exportWidth * scale;
	canvas.height = (exportHeight + footerHeight) * scale;
	const styles = getComputedStyle(document.documentElement);
	const background = styles.getPropertyValue("--color-surface-1").trim();
	if (background !== "") {
		context.fillStyle = background;
		context.fillRect(0, 0, canvas.width, canvas.height);
	}
	context.drawImage(image, 0, 0, exportWidth * scale, exportHeight * scale);
	const footerColor = styles.getPropertyValue("--color-foreground-secondary").trim();
	if (footerColor !== "") {
		context.fillStyle = footerColor;
	}
	context.font = `${12 * scale}px monospace`;
	footerLines.forEach((line, index) => {
		context.fillText(line, 8 * scale, (exportHeight + 20 + index * 16) * scale);
	});
	const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
	if (blob === null) {
		throw new Error("PNG 编码失败");
	}
	downloadBlob(blob, `history-comparison-${run.start_date}-${run.end_date}.png`);
}

function ComparisonRunChart({
	run,
	benchmarkRun,
	svgRef,
	kinds,
}: {
	readonly run: HistoryComparisonRun;
	readonly benchmarkRun: HistoryComparisonBenchmarkRun | null;
	readonly svgRef: React.RefObject<SVGSVGElement | null>;
	readonly kinds: readonly ComparisonLegKind[];
}) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [containerWidth, setContainerWidth] = useState(CHART_WIDTH);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const next = Math.round(el.getBoundingClientRect().width);
			if (next >= 200) setContainerWidth(next);
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const viewWidth = Math.max(360, containerWidth);
	// One shared y scale across all legs (anchored at 1) so the normalized
	// lines stay visually comparable; per-leg scaling would erase the signal.
	const allValues = kinds.flatMap((kind) => run.points.map((point) => Number(point.growth[kind])));
	// The benchmark joins the shared scale only where it actually has prices;
	// missing-price days stay explicit gaps instead of being interpolated.
	const benchmarkValues = (benchmarkRun?.points ?? [])
		.map((point) => point.growth)
		.filter((growth): growth is string => growth !== null)
		.map(Number);
	const min = Math.min(1, ...allValues, ...benchmarkValues);
	const max = Math.max(1, ...allValues, ...benchmarkValues);
	const span = max > min ? max - min : 0.01;
	const step = run.points.length > 1 ? (viewWidth - CHART_PADDING * 2) / (run.points.length - 1) : 0;
	const legendCount = kinds.length + (benchmarkRun !== null ? 1 : 0);
	const legendStep = Math.min(104, Math.max(76, (viewWidth - CHART_PADDING * 2) / Math.max(legendCount, 1)));
	const polylineOf = (kind: ComparisonLegKind) =>
		run.points
			.map((point, index) => {
				const x = CHART_PADDING + index * step;
				const y =
					CHART_HEIGHT -
					CHART_PADDING -
					((Number(point.growth[kind]) - min) / span) * (CHART_HEIGHT - CHART_PADDING * 2);
				return `${x.toFixed(1)},${y.toFixed(1)}`;
			})
			.join(" ");
	// One polyline per contiguous non-null stretch: a missing benchmark price
	// stays an explicit gap instead of a connecting segment.
	const benchmarkSegments: string[][] = [];
	let benchmarkCurrentSegment: string[] | null = null;
	for (const [index, point] of (benchmarkRun?.points ?? []).entries()) {
		if (point.growth === null) {
			benchmarkCurrentSegment = null;
			continue;
		}
		const x = CHART_PADDING + index * step;
		const y = CHART_HEIGHT - CHART_PADDING - ((Number(point.growth) - min) / span) * (CHART_HEIGHT - CHART_PADDING * 2);
		const coordinate = `${x.toFixed(1)},${y.toFixed(1)}`;
		if (benchmarkCurrentSegment === null) {
			benchmarkCurrentSegment = [coordinate];
			benchmarkSegments.push(benchmarkCurrentSegment);
		} else {
			benchmarkCurrentSegment.push(coordinate);
		}
	}
	const dateLabels = [run.points[0]?.on_date, run.points[run.points.length - 1]?.on_date];
	return (
		<div ref={containerRef} className="w-full min-w-0 overflow-x-auto">
			<svg
				ref={svgRef}
				className="block"
				data-testid="history-comparison-chart"
				role="img"
				aria-label={`共同段 ${run.start_date} 至 ${run.end_date} 的归一曲线`}
				width={viewWidth}
				height={CHART_HEIGHT}
				viewBox={`0 0 ${viewWidth} ${CHART_HEIGHT}`}
				fontFamily="monospace"
			>
				<rect x={0} y={0} width={viewWidth} height={CHART_HEIGHT} fill="var(--color-surface-1)" />
				{kinds.map((kind) => (
					<polyline
						key={kind}
						data-testid={`history-comparison-line-${kind}`}
						points={polylineOf(kind)}
						fill="none"
						stroke={LEG_COLORS[kind]}
						strokeWidth={2}
					/>
				))}
				{benchmarkRun !== null &&
					benchmarkSegments.map((segment) => (
						<polyline
							key={`benchmark-segment-${segment[0] ?? ""}`}
							data-testid="history-comparison-line-benchmark"
							points={segment.join(" ")}
							fill="none"
							stroke={BENCHMARK_COLOR}
							strokeWidth={2}
							strokeDasharray="6 3"
						/>
					))}
				<text x={CHART_PADDING} y={18} fontSize={12} fill="var(--chart-series-neutral)">
					{dateLabels[0] ?? ""}
				</text>
				<text x={viewWidth - CHART_PADDING} y={18} fontSize={12} fill="var(--chart-series-neutral)" textAnchor="end">
					{dateLabels[1] ?? ""}
				</text>
				{kinds.map((kind, index) => (
					<text
						key={kind}
						x={CHART_PADDING + index * legendStep}
						y={CHART_HEIGHT - 8}
						fontSize={12}
						fill={LEG_COLORS[kind]}
					>
						■ {LEG_LABELS[kind]}
					</text>
				))}
				{benchmarkRun !== null && (
					<text x={CHART_PADDING + legendStep * kinds.length} y={CHART_HEIGHT - 8} fontSize={12} fill={BENCHMARK_COLOR}>
						■ {BENCHMARK_LABEL}
					</text>
				)}
			</svg>
		</div>
	);
}

/**
 * Three-portfolio common-window comparison panel (#263).
 *
 * Entity pickers (strategy / PAPER account + session / MANUAL account) remove
 * hand-typed identifiers; every rendered number, and both exports, reference
 * the single backend ``result_id``.
 */
export function HistoryComparisonPanel({ etfAllocationId }: { readonly etfAllocationId?: string | undefined } = {}) {
	const [restored] = useState(restoredIdentity);
	const accountFromETF = new URLSearchParams(window.location.search).get("etfReviewAccount") ?? "";
	const focus = useState(comparisonFocusPrefill)[0];
	const strategiesQuery = useQuery(strategyOptionsQueryOptions());
	const manualAccountsQuery = useQuery(manualAccountsQueryOptions());
	const paperAccountsQuery = useQuery(paperAccountsQueryOptions());
	const etfStrategyId = etfAllocationId ? `etf-allocation:${etfAllocationId}` : "";
	const [strategyId, setStrategyId] = useState(
		restored?.strategy_id ?? (etfStrategyId !== "" ? etfStrategyId : focus?.kind === "model" ? focus.id : ""),
	);
	const [paperAccountId, setPaperAccountId] = useState(
		restored?.paper_account_id ??
			(accountFromETF.startsWith("paper:") ? accountFromETF.slice(6) : focus?.kind === "paper" ? focus.id : ""),
	);
	const [paperSessionId, setPaperSessionId] = useState(
		restored?.paper_session_id ?? new URLSearchParams(window.location.search).get("paperSession") ?? "",
	);
	const [manualAccountId, setManualAccountId] = useState(
		restored?.manual_account_id ??
			(accountFromETF.startsWith("manual:") ? accountFromETF.slice(7) : focus?.kind === "manual" ? focus.id : ""),
	);
	const sessionsQuery = useQuery(paperSessionsQueryOptions(paperAccountId, { enabled: paperAccountId !== "" }));

	const [startDate, setStartDate] = useState(restored?.start_date ?? "");
	const [endDate, setEndDate] = useState(restored?.end_date ?? "");
	const [cutoff, setCutoff] = useState(restored?.as_of_date ?? new Date().toISOString().slice(0, 10));
	const [capitalText, setCapitalText] = useState(String(restored?.model_initial_capital ?? 100000));
	const [versionsText, setVersionsText] = useState(restored?.data_version_ids.join(",") ?? "");
	const [artifactsText, setArtifactsText] = useState(restored?.model_artifact_ids?.join(",") ?? "");
	const [benchmarkText, setBenchmarkText] = useState(restored?.benchmark_code ?? "");
	const [identity, setIdentity] = useState<HistoryComparisonIdentity | null>(restored);
	const [pinnedPaper, setPinnedPaper] = useState<PinnedLedgerRevision | null>(
		restoredPin(restored?.paper_ledger_event_count, restored?.paper_ledger_hash),
	);
	const [pinnedManual, setPinnedManual] = useState<PinnedLedgerRevision | null>(
		restoredPin(restored?.manual_ledger_event_count, restored?.manual_ledger_hash),
	);
	const [selectedRunIndex, setSelectedRunIndex] = useState(0);
	const [exportError, setExportError] = useState<string | null>(null);
	// 显式「不参与比较」的腿：阻止目录到达时的自动首选项回填。
	const [excludedLegs, setExcludedLegs] = useState<ReadonlySet<ComparisonLegKind>>(() => new Set());
	const chartRef = useRef<SVGSVGElement | null>(null);

	const strategies = strategiesQuery.data ?? [];
	const strategyOptions =
		etfStrategyId && !strategies.some((strategy) => strategy.strategy_id === etfStrategyId)
			? [{ strategy_id: etfStrategyId, name: "ETF 配置交接策略（需已生成 Model 历史工件）" }, ...strategies]
			: strategies;
	const manualAccounts = manualAccountsQuery.data ?? [];
	const paperAccounts = paperAccountsQuery.data ?? [];
	const sessions = sessionsQuery.data ?? [];
	const capital = Number(capitalText);
	const snapshots = splitList(versionsText);
	const artifactIds = splitList(artifactsText);

	// Auto-select the first option once catalogs arrive; still user-changeable.
	// An explicit「不参与比较」selection wins over the auto-fill（票 777）.
	useEffect(() => {
		if (strategyId === "" && strategyOptions.length > 0 && !excludedLegs.has("model")) {
			setStrategyId((strategyOptions[0] as StrategyOption).strategy_id);
		}
	}, [strategyOptions, strategyId, excludedLegs]);
	useEffect(() => {
		if (paperAccountId === "" && paperAccounts.length > 0 && !excludedLegs.has("paper")) {
			setPaperAccountId(paperAccounts[0]?.account_id ?? "");
		}
	}, [paperAccounts, paperAccountId, excludedLegs]);
	useEffect(() => {
		if (manualAccountId === "" && manualAccounts.length > 0 && !excludedLegs.has("manual")) {
			setManualAccountId(manualAccounts[0]?.account_id ?? "");
		}
	}, [manualAccounts, manualAccountId, excludedLegs]);
	useEffect(() => {
		if (paperSessionId === "" && sessions.length > 0) {
			setPaperSessionId(sessions[0]?.session_id ?? "");
		}
	}, [sessions, paperSessionId]);

	const toggleExcludedLeg = (kind: ComparisonLegKind, excluded: boolean) => {
		setExcludedLegs((current) => {
			const next = new Set(current);
			if (excluded) {
				next.add(kind);
			} else {
				next.delete(kind);
			}
			return next;
		});
	};

	// 缺腿不阻断（票 777）：至少声明一条腿即可提交；Paper 账户一旦声明，
	// 会话仍须选齐（服务端同口径校验）。缺哪类腿由结果区的占位卡解释。
	const paperDeclared = paperAccountId !== "";
	const anyLegDeclared = strategyId !== "" || paperDeclared || manualAccountId !== "";
	const versionsInput = useRef<HTMLInputElement>(null);
	const missing = [
		!anyLegDeclared && "至少选择一个比较对象",
		paperDeclared && !paperSessionId && "选择 Paper 会话",
		etfAllocationId && !new URLSearchParams(window.location.search).get("etfVersion") && "从已发布的 ETF 版本重新进入",
		(!startDate || !endDate) && "补齐日期区间",
		endDate && startDate > endDate && "结束日期不能早于开始日期",
		!cutoff && "填写知识截止",
		(!Number.isFinite(capital) || capital <= 0) && "初始资本须为正数",
	].filter(Boolean);
	const canSubmit = missing.length === 0 && snapshots.length > 0;

	// 入口预填身份与目录核对：预填的账户/策略不存在时明确解释，不静默换选。
	const focusMismatch =
		focus !== null &&
		((focus.kind === "model" &&
			strategiesQuery.isSuccess &&
			!strategyOptions.some((option) => option.strategy_id === focus.id)) ||
			(focus.kind === "paper" &&
				paperAccountsQuery.isSuccess &&
				!paperAccounts.some((account) => account.account_id === focus.id)) ||
			(focus.kind === "manual" &&
				manualAccountsQuery.isSuccess &&
				!manualAccounts.some((account) => account.account_id === focus.id)));

	const comparisonQuery = useQuery(historyComparisonQueryOptions(identity));
	const comparison = comparisonQuery.data ?? null;
	const runs = comparison?.runs ?? [];
	const runIndex = Math.min(selectedRunIndex, Math.max(runs.length - 1, 0));
	const selectedRun = runs[runIndex] ?? null;
	const selectedBenchmarkRun = comparison?.benchmark?.runs[runIndex] ?? null;
	// 参与腿来自服务端腿卡：缺失腿（leg_not_declared）不进曲线、表格与汇总。
	const legsByKind = new Map((comparison?.legs ?? []).map((leg) => [leg.kind, leg]));
	const presentKinds = (Object.keys(LEG_LABELS) as readonly ComparisonLegKind[]).filter(
		(kind) => (legsByKind.get(kind)?.empty_reason ?? null) !== LEG_ABSENT_REASON,
	);

	const csvText = useMemo(
		() =>
			comparison !== null && selectedRun !== null
				? buildComparisonCsv(comparison, selectedRun, selectedBenchmarkRun, presentKinds)
				: "",
		[comparison, selectedRun, selectedBenchmarkRun, presentKinds],
	);

	// Backfill the displayed leg revision as a pin (or clear it) and replay
	// the exact same request identity against that ledger revision.
	const pinLedgerRevision = (kind: ComparisonLegKind, revision: PinnedLedgerRevision | null) => {
		if (kind === "model" || identity === null) return;
		const nextPaper = kind === "paper" ? revision : pinnedPaper;
		const nextManual = kind === "manual" ? revision : pinnedManual;
		setPinnedPaper(nextPaper);
		setPinnedManual(nextManual);
		const next = { ...identityWithoutPins(identity), ...pinnedRevisionParams(nextPaper, nextManual) };
		setIdentity(next);
		rememberIdentity(next);
	};

	return (
		<section
			aria-label="三组合共同区间比较"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)"
			data-testid="history-comparison-panel"
		>
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="text-sm font-semibold text-(--color-foreground)">三组合共同区间比较</h2>
					<span className="rounded-full bg-(--color-surface-strip) px-2 py-0.5 text-xs text-(--color-foreground-secondary)">
						Model / Paper / Manual
					</span>
				</div>
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
					从首个共同有效估值点归一比较；断口与再注资分段不连接，缺口不跨段归一。缺哪类腿都可提交：
					已有腿照常比较，缺失腿在结果区解释为什么不可比（票 777）。
				</p>
			</header>
			{focusMismatch && focus !== null && (
				<p
					role="alert"
					data-testid="history-comparison-focus-mismatch"
					className="mx-4 mt-3 rounded-(--radius-sm) border border-(--color-risk-warning-fg) bg-(--color-risk-warning-bg) px-3 py-2 text-xs text-(--color-risk-warning-fg)"
				>
					入口预填的{KIND_SELECTORS[focus.kind]}（{focus.id}）不存在于当前目录，可能已删除或链接过期；
					该腿未预填，请重新选择或留空跳过。
				</p>
			)}
			<div className="grid gap-2 px-4 py-3 sm:grid-cols-2 xl:grid-cols-4">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					Model 策略
					<select
						aria-label="Model 策略"
						className={INPUT_CLASS}
						value={strategyId}
						onChange={(event) => {
							setStrategyId(event.currentTarget.value);
							toggleExcludedLeg("model", event.currentTarget.value === "");
						}}
					>
						{strategyOptions.length === 0 && <option value="">（暂无策略）</option>}
						{strategyOptions.length > 0 && <option value="">（不参与比较）</option>}
						{strategyOptions.map((strategy) => (
							<option key={strategy.strategy_id} value={strategy.strategy_id}>
								{strategy.name}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					Paper 账户
					<select
						aria-label="Paper 账户"
						className={INPUT_CLASS}
						value={paperAccountId}
						onChange={(event) => {
							setPaperAccountId(event.currentTarget.value);
							setPaperSessionId("");
							// A pin belongs to one account's ledger stream.
							setPinnedPaper(null);
							toggleExcludedLeg("paper", event.currentTarget.value === "");
						}}
					>
						{paperAccounts.length === 0 && <option value="">（暂无模拟账户）</option>}
						{paperAccounts.length > 0 && <option value="">（不参与比较）</option>}
						{paperAccounts.map((account) => (
							<option key={account.account_id} value={account.account_id}>
								{account.account_name}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					Paper 会话
					<select
						aria-label="Paper 会话"
						className={INPUT_CLASS}
						value={paperSessionId}
						disabled={paperAccountId === ""}
						onChange={(event) => setPaperSessionId(event.currentTarget.value)}
					>
						{sessions.length === 0 && <option value="">（该账户暂无会话）</option>}
						{sessions.map((session) => (
							<option key={session.session_id} value={session.session_id}>
								{session.trade_date} · {session.session_id}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					Manual 账户
					<select
						aria-label="Manual 账户"
						className={INPUT_CLASS}
						value={manualAccountId}
						onChange={(event) => {
							setManualAccountId(event.currentTarget.value);
							// A pin belongs to one account's ledger stream.
							setPinnedManual(null);
							toggleExcludedLeg("manual", event.currentTarget.value === "");
						}}
					>
						{manualAccounts.length === 0 && <option value="">（暂无实盘账户）</option>}
						{manualAccounts.length > 0 && <option value="">（不参与比较）</option>}
						{manualAccounts.map((account) => (
							<option key={account.account_id} value={account.account_id}>
								{account.account_name}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					开始日期
					<input
						aria-label="比较开始日期"
						type="date"
						className={INPUT_CLASS}
						value={startDate}
						onChange={(event) => setStartDate(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					结束日期
					<input
						aria-label="比较结束日期"
						type="date"
						className={INPUT_CLASS}
						value={endDate}
						onChange={(event) => setEndDate(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					知识/发布截止
					<input
						aria-label="比较知识截止"
						className={INPUT_CLASS}
						value={cutoff}
						onChange={(event) => setCutoff(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					Model 初始资本
					<input
						aria-label="比较 Model 初始资本"
						className={INPUT_CLASS}
						inputMode="decimal"
						value={capitalText}
						onChange={(event) => setCapitalText(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary) sm:col-span-2">
					规范数据版本（逗号分隔）
					<input
						ref={versionsInput}
						aria-label="比较规范数据版本"
						className={INPUT_CLASS}
						placeholder="已发布的规范数据版本 ID"
						value={versionsText}
						onChange={(event) => setVersionsText(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary) sm:col-span-2">
					钉住 Model 工件（可选，逗号分隔）
					<input
						aria-label="比较钉住工件"
						className={INPUT_CLASS}
						placeholder="留空则按知识截止解析当时有效目标"
						value={artifactsText}
						onChange={(event) => setArtifactsText(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary) sm:col-span-2">
					基准序列（可选，ETF 代码）
					<input
						aria-label="比较基准代码"
						className={INPUT_CLASS}
						placeholder="如 510300；留空不叠加基准，类型固定 price"
						value={benchmarkText}
						onChange={(event) => setBenchmarkText(event.currentTarget.value)}
					/>
				</label>
				<div className="flex items-end">
					<button
						type="button"
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 text-xs font-medium text-(--color-foreground) disabled:opacity-50"
						disabled={!canSubmit}
						aria-describedby={canSubmit ? undefined : "comparison-requirements"}
						data-testid="history-comparison-submit"
						onClick={() => {
							if (!canSubmit) return;
							setExportError(null);
							setSelectedRunIndex(0);
							const next: HistoryComparisonIdentity = {
								strategy_id: strategyId,
								paper_account_id: paperAccountId,
								paper_session_id: paperSessionId,
								manual_account_id: manualAccountId,
								start_date: startDate,
								end_date: endDate,
								model_initial_capital: capital,
								as_of_date: cutoff.slice(0, 10) || endDate,
								phase: "POST_CLOSE",
								data_version_ids: [...snapshots],
								...(artifactIds.length > 0 ? { model_artifact_ids: [...artifactIds] } : {}),
								...(etfAllocationId
									? { origin_version_id: new URLSearchParams(window.location.search).get("etfVersion") ?? "" }
									: {}),
								...pinnedRevisionParams(pinnedPaper, pinnedManual),
								...(benchmarkText.trim() !== ""
									? { benchmark_code: benchmarkText.trim(), benchmark_type: "price" }
									: {}),
							};
							setIdentity(next);
							rememberIdentity(next);
						}}
					>
						比较历史
					</button>
				</div>
			</div>
			{!canSubmit && (
				<div
					id="comparison-requirements"
					role="status"
					className="space-y-1 px-4 pb-3 text-xs text-(--color-foreground-secondary)"
				>
					{missing.length > 0 && <p>{missing.join(" · ")}</p>}
					{snapshots.length === 0 && (
						<p>
							<button
								type="button"
								className="mr-2 font-medium text-(--color-foreground) underline underline-offset-4"
								onClick={() => versionsInput.current?.focus()}
							>
								填写规范数据版本
							</button>
							从同一截止时点的账户历史结果中核对并复制版本 ID。版本无法确认时请暂停比较。
						</p>
					)}
				</div>
			)}
			{identity === null && (
				<p className="px-4 pb-4 text-xs text-(--color-foreground-tertiary)">
					只比较已选对象。Paper 和 Manual 账本修订随结果保存，可在各自卡片中钉住后重放。
				</p>
			)}
			{(pinnedPaper !== null || pinnedManual !== null) && (
				<div
					className="flex flex-wrap items-center gap-2 px-4 pb-3 text-xs text-(--color-foreground-secondary)"
					data-testid="history-comparison-pin-chips"
				>
					{pinnedPaper !== null && (
						<span className="flex items-center gap-1 rounded-full bg-(--color-surface-strip) px-2 py-0.5">
							Paper 钉住 {pinnedPaper.event_count}@<IdentityText value={pinnedPaper.ledger_hash} />
							<button
								type="button"
								aria-label="解除 Paper 账本钉住"
								data-testid="history-comparison-pin-clear-paper"
								className="underline"
								onClick={() => pinLedgerRevision("paper", null)}
							>
								解除
							</button>
						</span>
					)}
					{pinnedManual !== null && (
						<span className="flex items-center gap-1 rounded-full bg-(--color-surface-strip) px-2 py-0.5">
							Manual 钉住 {pinnedManual.event_count}@<IdentityText value={pinnedManual.ledger_hash} />
							<button
								type="button"
								aria-label="解除 Manual 账本钉住"
								data-testid="history-comparison-pin-clear-manual"
								className="underline"
								onClick={() => pinLedgerRevision("manual", null)}
							>
								解除
							</button>
						</span>
					)}
				</div>
			)}
			{comparisonQuery.isError && (
				<div
					role="alert"
					className="mx-4 mb-4 flex items-center justify-between rounded-(--radius-sm) border border-(--color-risk-critical-fg) px-3 py-2 text-xs"
				>
					<span>共同区间比较失败：{describeApiError(comparisonQuery.error)}</span>
					<button type="button" className="underline" onClick={() => void comparisonQuery.refetch()}>
						重试
					</button>
				</div>
			)}
			{comparison !== null && (
				<div
					className="grid gap-4 border-t border-(--color-border-subtle) px-4 py-4"
					data-testid="history-comparison-result"
				>
					<div className="flex flex-wrap items-center gap-2">
						<span className="rounded-full bg-(--color-surface-strip) px-2 py-0.5 text-xs text-(--color-foreground)">
							{STATUS_LABELS[comparison.status]}
						</span>
						{comparison.status === "incomparable" && comparison.empty_reason !== null && (
							<span className="text-xs text-(--color-foreground-secondary)">无交集原因：{comparison.empty_reason}</span>
						)}
						<span className="text-xs text-(--color-foreground-tertiary)">
							区间 {comparison.start_date} ~ {comparison.end_date} · {comparison.currency}
						</span>
					</div>
					<p className="break-all font-data text-xs text-(--color-foreground-tertiary)">
						{comparison.data_limitations.join("；")} · <IdentityText value={comparison.result_id} /> ·{" "}
						{comparison.method} · {comparison.valuation_policy_version} · {comparison.comparison_policy_version}
					</p>
					{comparison.status === "incomparable" && (
						<p className="text-xs text-(--color-foreground-secondary)">
							{comparison.empty_reason === "insufficient_legs"
								? "只有一条腿参与：共同窗口需要至少两条腿，先在腿卡查看该腿自身事实；补齐第二类账本后即可比较。"
								: "参与腿在请求区间内没有共同有效估值日，仅可独立查看各自资产。"}
						</p>
					)}
					{comparison.benchmark !== null && (
						<p
							className="text-xs text-(--color-foreground-secondary)"
							data-testid="history-comparison-benchmark-summary"
						>
							基准 {comparison.benchmark.symbol}（{comparison.benchmark.type}）
							{comparison.benchmark.empty_reason === "no_common_window"
								? " · 无可对齐的共同段"
								: comparison.benchmark.empty_reason !== null
									? ` 在该区间无可见价格：${comparison.benchmark.empty_reason}`
									: selectedBenchmarkRun !== null
										? ` · 共同段收益 ${formatWindowReturn(selectedBenchmarkRun.window_return)}`
										: ""}
						</p>
					)}
					{runs.length > 1 && (
						<div className="flex flex-wrap gap-2" role="tablist" aria-label="共同连续段">
							{runs.map((run, index) => (
								<button
									key={`${run.start_date}-${run.end_date}`}
									type="button"
									role="tab"
									aria-selected={index === runIndex}
									className={`rounded-(--radius-sm) border px-2 py-1 text-xs ${
										index === runIndex
											? "border-(--color-border-strong) bg-(--color-surface-strip) text-(--color-foreground)"
											: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
									}`}
									onClick={() => setSelectedRunIndex(index)}
								>
									共同段 {index + 1}：{run.start_date} ~ {run.end_date}
								</button>
							))}
						</div>
					)}
					{selectedRun !== null && (
						<>
							<div className="grid gap-2 md:grid-cols-3">
								{presentKinds.map((kind) => (
									<div
										key={kind}
										className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2"
										data-testid={`history-comparison-window-return-${kind}`}
									>
										<p className={`text-xs ${LEG_TEXT_CLASSES[kind]}`}>{LEG_LABELS[kind]} 共同段收益</p>
										<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
											{formatWindowReturn(selectedRun.window_returns[kind] ?? null)}
										</p>
										<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
											{selectedRun.start_date} ~ {selectedRun.end_date} · {selectedRun.point_count} 点
										</p>
									</div>
								))}
							</div>
							{selectedRun.points.length >= 2 ? (
								<ComparisonRunChart
									run={selectedRun}
									benchmarkRun={selectedBenchmarkRun}
									svgRef={chartRef}
									kinds={presentKinds}
								/>
							) : (
								<p
									className="text-xs text-(--color-foreground-tertiary)"
									data-testid="history-comparison-single-point-note"
								>
									该共同段只有单点：仅显示资产，不报告区间收益。
								</p>
							)}
							{exportError !== null && (
								<p role="alert" className="text-xs text-(--color-risk-critical-fg)">
									{exportError}
								</p>
							)}
							<div className="flex flex-wrap gap-2">
								<button
									type="button"
									data-testid="history-comparison-export-csv"
									className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 text-xs font-medium text-(--color-foreground)"
									onClick={() => {
										downloadBlob(
											new Blob([csvText], { type: "text/csv;charset=utf-8" }),
											`history-comparison-${selectedRun.start_date}-${selectedRun.end_date}.csv`,
										);
									}}
								>
									导出 CSV
								</button>
								<button
									type="button"
									data-testid="history-comparison-export-png"
									className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 text-xs font-medium text-(--color-foreground)"
									onClick={() => {
										setExportError(null);
										const svg = chartRef.current;
										if (svg === null) {
											setExportError("图表尚未渲染，无法导出 PNG");
											return;
										}
										void exportChartPng({
											svg,
											comparison,
											run: selectedRun,
											benchmarkRun: selectedBenchmarkRun,
											kinds: presentKinds,
										}).catch((error: unknown) => {
											setExportError(describeApiError(error));
										});
									}}
								>
									导出 PNG
								</button>
							</div>
							<DittoTable
								tableId="portfolio-history-comparison"
								caption="多账本历史归一对比"
								tableAriaLabel="多账本历史归一对比"
								rows={selectedRun.points}
								columns={
									[
										{
											id: "date",
											header: "日期",
											sticky: true,
											alwaysVisible: true,
											sortable: true,
											sortKey: "on_date",
											render: (p) => <span className="whitespace-nowrap font-data">{p.on_date}</span>,
										},
										...presentKinds.map(
											(kind): DittoTableColumn<(typeof selectedRun.points)[number]> => ({
												id: `growth-${kind}`,
												header: `${LEG_LABELS[kind]} 归一`,
												numeric: true,
												render: (p) => formatGrowth(p.growth[kind] ?? "—"),
											}),
										),
										...(comparison.benchmark !== null
											? ([
													{
														id: "growth-benchmark",
														header: `${BENCHMARK_LABEL} 归一`,
														numeric: true,
														render: (p) => {
															if (selectedBenchmarkRun === null) return "—";
															const growth =
																selectedBenchmarkRun.points.find((entry) => entry.on_date === p.on_date)?.growth ??
																null;
															return growth === null ? "—" : formatGrowth(growth);
														},
													},
												] satisfies readonly DittoTableColumn<(typeof selectedRun.points)[number]>[])
											: []),
										...presentKinds.map(
											(kind): DittoTableColumn<(typeof selectedRun.points)[number]> => ({
												id: `assets-${kind}`,
												header: `${LEG_LABELS[kind]} 资产`,
												numeric: true,
												render: (p) => formatMoney(p.assets[kind] ?? "—"),
											}),
										),
									] satisfies readonly DittoTableColumn<(typeof selectedRun.points)[number]>[]
								}
								getRowKey={(p) => p.on_date}
								showPresetBar={false}
							/>
						</>
					)}
					<section aria-label="来源下钻" className="grid gap-2 md:grid-cols-3">
						{comparison.legs.map((leg) => {
							const pinned = leg.kind === "paper" ? pinnedPaper : leg.kind === "manual" ? pinnedManual : null;
							if (leg.empty_reason === LEG_ABSENT_REASON) {
								// 缺腿占位解释卡（票 777）：说明缺哪类账本、为何不可比。
								return (
									<div
										key={leg.kind}
										data-testid={`history-comparison-leg-${leg.kind}`}
										className="rounded-(--radius-sm) border border-dashed border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2"
									>
										<p className={`text-xs font-semibold ${LEG_TEXT_CLASSES[leg.kind]}`}>{LEG_LABELS[leg.kind]}</p>
										<p
											data-testid={`history-comparison-leg-absent-${leg.kind}`}
											className="mt-1 text-xs text-(--color-foreground-secondary)"
										>
											{ABSENT_LEG_NOTES[leg.kind]}（empty_reason={LEG_ABSENT_REASON}）
										</p>
									</div>
								);
							}
							return (
								<div
									key={leg.kind}
									data-testid={`history-comparison-leg-${leg.kind}`}
									className="rounded-(--radius-sm) border border-(--color-border-subtle) px-3 py-2"
								>
									<p className={`text-xs font-semibold ${LEG_TEXT_CLASSES[leg.kind]}`}>{LEG_LABELS[leg.kind]}</p>
									<p className="mt-1 break-all font-data text-xs text-(--color-foreground-tertiary)">
										<IdentityText value={leg.result_id} />
									</p>
									<p className="mt-1 break-all text-xs text-(--color-foreground-secondary)">
										{leg.point_count} 点 · 缺口 {leg.gap_count} · 分段 {leg.segment_count}
										{leg.ledger_revision !== null ? (
											<>
												{" "}
												· 账本 {leg.ledger_revision.event_count}@
												<IdentityText value={leg.ledger_revision.ledger_hash} />
											</>
										) : (
											""
										)}
										{leg.target_count !== null ? ` · 目标 ${leg.target_count}` : ""}
									</p>
									<p className="text-xs text-(--color-foreground-tertiary)">
										有效日 {leg.first_valued_date ?? "—"} ~ {leg.last_valued_date ?? "—"}
									</p>
									{leg.kind !== "model" && leg.ledger_revision !== null && identity !== null && (
										<button
											type="button"
											data-testid={`history-comparison-pin-${leg.kind}`}
											className="mt-1 text-xs underline"
											onClick={() => pinLedgerRevision(leg.kind, pinned === null ? leg.ledger_revision : null)}
										>
											{pinned === null ? "按此修订重放" : "解除钉住（解析当前）"}
										</button>
									)}
								</div>
							);
						})}
					</section>
				</div>
			)}
		</section>
	);
}
