import { useQueries } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { ApiError } from "@/api/errors";
import { ChartCockpit, type CockpitSeriesSpec } from "@/components/chart";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { IdentityText } from "@/components/ui/identity-text";
import { shortIdentity } from "@/lib/short-identity";
import type { FactorDiagnosticsScope } from "../api/factor-diagnostics";
import {
	type FactorEvaluationRunCreateRequest,
	type FactorEvaluationRunDetail,
	type FactorEvaluationRunSummary,
	fetchFactorEvaluationRun,
} from "../api/factor-evaluation-runs";
import { factorEvaluationRunKeys } from "../api/query-keys";
import {
	useCreateFactorEvaluationRun,
	useFactorEvaluationExport,
	useFactorEvaluationRun,
	useFactorEvaluationRuns,
} from "../hooks/use-factor-evaluation-runs";
import { downloadTextBlob } from "../lib/download";
import {
	partitionRunsByComparability,
	RUN_CALIBER_AXES,
	RUN_CALIBER_AXIS_LABELS,
	type RunComparabilityPartition,
} from "../lib/factor-run-comparability";
import {
	type FactorRunMetricsRow,
	factorRunMetricsRow,
	toFactorRunComparisonCsv,
} from "../lib/factor-run-comparison-csv";
import { FactorSeriesCharts } from "./factor-series-charts";

const FORM_INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-(--color-foreground)";

const RUN_SOURCE_NOTE = "已保存评价运行工件（读取不重算前向收益）";

function formatApiError(error: Error): string {
	return error instanceof ApiError
		? `${error.status} ${error.errorCode ?? "FACTOR_EVALUATION_RUN_ERROR"}: ${error.message}`
		: error.message;
}

/** 显式生成评价运行表单（票 749 story 35 的显式创建入口）。 */
function EvaluationRunCreateForm({
	factorId,
	scope,
	runs,
	onDone,
}: {
	readonly factorId: string;
	readonly scope: FactorDiagnosticsScope | null;
	readonly runs: readonly FactorEvaluationRunSummary[];
	readonly onDone: (runId: string) => void;
}) {
	const create = useCreateFactorEvaluationRun(factorId);
	const submitted = create.data;

	if (submitted) {
		return (
			<div
				data-state="create-succeeded"
				className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs"
			>
				<p>
					已保存评价运行 <span className="font-data">{submitted.runId}</span>（{submitted.nDates} 个因子评估日）。
				</p>
				<p className="mt-1 text-(--color-foreground-tertiary)">
					同一请求身份重复提交会收敛到同一运行（内容寻址）；下方列表选择后读取已保存序列。
				</p>
				<button
					type="button"
					className="mt-2 underline"
					onClick={() => {
						onDone(submitted.runId);
						create.reset();
					}}
				>
					读取该运行序列
				</button>
			</div>
		);
	}

	function submit(event: FormEvent<HTMLFormElement>): void {
		event.preventDefault();
		const data = new FormData(event.currentTarget);
		const startDate = String(data.get("startDate") ?? "").trim();
		const endDate = String(data.get("endDate") ?? "").trim();
		const note = String(data.get("note") ?? "").trim();
		const original = String(data.get("correctsRunId") ?? "");
		const request: FactorEvaluationRunCreateRequest = {
			...(startDate ? { startDate } : {}),
			...(endDate ? { endDate } : {}),
			holdingPeriod: Number(data.get("holdingPeriod")),
			nQuantiles: Number(data.get("nQuantiles")),
			rollingIrWindow: Number(data.get("rollingIrWindow")),
			assetClass: data.get("assetClass") === "stock" ? "stock" : "etf",
			...(note ? { universe: note } : {}),
			...(original ? { correctsRunId: original } : {}),
		};
		const key =
			create.variables && JSON.stringify(create.variables.request) === JSON.stringify(request)
				? create.variables.idempotencyKey
				: undefined;
		create.mutate({ request, idempotencyKey: key ?? globalThis.crypto.randomUUID() });
	}

	return (
		<form
			onSubmit={submit}
			data-state={create.isPending ? "creating" : "idle"}
			className="grid gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs"
			aria-label="生成评价运行"
		>
			<p className="text-(--color-foreground-tertiary)">
				按已物化的因子及其固定数据版本评估。分位收益按持有期展示毛前向收益。
			</p>
			<div className="grid gap-2 min-[900px]:grid-cols-3">
				<label className="flex flex-col gap-1">
					<span>开始日</span>
					<input name="startDate" type="date" defaultValue={scope?.startDate ?? ""} className={FORM_INPUT_CLASS} />
				</label>
				<label className="flex flex-col gap-1">
					<span>结束日</span>
					<input name="endDate" type="date" defaultValue={scope?.endDate ?? ""} className={FORM_INPUT_CLASS} />
				</label>
				<label className="flex flex-col gap-1">
					<span>持有期（交易日）</span>
					<input name="holdingPeriod" type="number" min={1} max={60} defaultValue={5} className={FORM_INPUT_CLASS} />
				</label>
				<label className="flex flex-col gap-1">
					<span>分位组数</span>
					<input name="nQuantiles" type="number" min={2} max={10} defaultValue={5} className={FORM_INPUT_CLASS} />
				</label>
				<label className="flex flex-col gap-1">
					<span>滚动 IR 窗口</span>
					<input
						name="rollingIrWindow"
						type="number"
						min={2}
						max={250}
						defaultValue={20}
						className={FORM_INPUT_CLASS}
					/>
				</label>
				<label className="flex flex-col gap-1">
					<span>资产类别</span>
					<select name="assetClass" defaultValue="etf" className={FORM_INPUT_CLASS}>
						<option value="etf">ETF</option>
						<option value="stock">A 股</option>
					</select>
				</label>
				<label className="flex flex-col gap-1">
					<span>人工备注（可选）</span>
					<input name="note" className={FORM_INPUT_CLASS} />
				</label>
				{runs.length > 0 && (
					<label className="flex flex-col gap-1">
						<span>关联原评价（可选）</span>
						<select name="correctsRunId" className={FORM_INPUT_CLASS}>
							<option value="">请选择</option>
							{runs.map((run) => (
								<option key={run.runId} value={run.runId}>
									{run.periodStart} 至 {run.periodEnd} · {shortIdentity(run.runId)}
								</option>
							))}
						</select>
					</label>
				)}
			</div>
			{create.error ? (
				<div
					role="alert"
					data-state="create-failed"
					className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-2) p-3 text-xs"
				>
					<p className="text-(--color-led-danger)">{formatApiError(create.error)}</p>
					<p className="mt-1 text-(--color-foreground-tertiary)">
						修正参数或准备物化输入后可重新提交。重试按钮会重发上一次请求。
					</p>
				</div>
			) : null}
			<div className="flex items-center gap-2">
				<button
					type="submit"
					disabled={create.isPending}
					className="rounded-(--radius-sm) bg-(--brand-accent) px-3 py-2 text-xs text-(--brand-accent-fg) disabled:opacity-50"
				>
					{create.isPending ? "评估中…" : "评估并保存运行"}
				</button>
				{create.error ? (
					<button
						type="button"
						className="underline"
						onClick={() => {
							if (create.variables) create.mutate(create.variables);
						}}
					>
						重试
					</button>
				) : null}
			</div>
		</form>
	);
}

/** 运行比较区（票 750）：口径核对 → 相容叠加 + 汇总表，不相容分开解释；CSV 与表同值。 */
function FactorRunCompareSection({
	factorId,
	selected,
}: {
	readonly factorId: string;
	readonly selected: readonly FactorEvaluationRunSummary[];
}) {
	const details = useQueries({
		queries: selected.map((run) => ({
			queryKey: factorEvaluationRunKeys.detail(factorId, run.runId),
			queryFn: () => fetchFactorEvaluationRun(factorId, run.runId),
			staleTime: 0,
			refetchOnMount: "always" as const,
		})),
	});
	const loadingDetails = details.some((detail) => detail.isPending || detail.isFetching);
	const detailByRun = new Map<string, FactorEvaluationRunDetail>();
	if (!loadingDetails) {
		for (const result of details) {
			if (result.isSuccess) detailByRun.set(result.data.runId, result.data);
		}
	}
	const partition = partitionRunsByComparability(selected.filter((run) => detailByRun.has(run.runId)));
	const rows: readonly FactorRunMetricsRow[] = [
		...partition.members,
		...partition.excluded.map(({ runId }) => runId),
	].flatMap((runId) => {
		const detail = detailByRun.get(runId);
		return detail ? [factorRunMetricsRow(detail)] : [];
	});

	const { recheck, isPending, error } = useFactorEvaluationExport(factorId);

	async function exportComparison(): Promise<void> {
		const fresh = await recheck(rows.map(({ runId }) => runId));
		if (!fresh) return;
		downloadTextBlob(
			toFactorRunComparisonCsv(fresh.map(factorRunMetricsRow), partition),
			`factor-evaluation-runs-${factorId}.csv`,
		);
	}

	return (
		<section
			aria-label="评价运行比较"
			data-info-level="l3"
			data-info-unit="factor-run-compare"
			className="flex flex-col gap-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4"
		>
			{rows.length > 0 ? <CaliberTable partition={partition} /> : null}
			{selected.map((run, index) => {
				const issue = details[index]?.error;
				return issue ? (
					<p key={run.runId} role="alert" className="text-xs text-(--color-led-danger)">
						{shortIdentity(run.runId)} · {formatApiError(issue)}
					</p>
				) : null;
			})}
			{loadingDetails ? (
				<LoadingSkeleton variant="table" rows={2} />
			) : partition.members.length > 1 ? (
				<IcOverlay
					factorId={factorId}
					partition={partition}
					detailByRun={detailByRun}
					beforeExport={async () => (await recheck(partition.members)) !== null}
				/>
			) : (
				<p className="text-xs text-(--color-foreground-tertiary)">相容成员不足两个，仅展示可用运行的汇总。</p>
			)}
			{rows.length > 0 ? (
				<div className="min-w-0 overflow-x-auto">
					<table className="w-full min-w-3xl border-collapse text-xs" data-testid="factor-run-compare-metrics">
						<thead>
							<tr className="border-b border-(--color-border-subtle) text-left uppercase tracking-[0.08em] text-(--color-foreground-tertiary)">
								<th className="px-2 py-2 font-medium">Run</th>
								<th className="px-2 py-2 font-medium">窗口</th>
								<th className="px-2 py-2 font-medium">持有/分位</th>
								<th className="px-2 py-2 text-right font-medium">IC 均值</th>
								<th className="px-2 py-2 text-right font-medium">IC 标准差</th>
								<th className="px-2 py-2 text-right font-medium">ICIR</th>
								<th className="px-2 py-2 text-right font-medium">t 值</th>
								<th className="px-2 py-2 text-right font-medium">p 值</th>
								<th className="px-2 py-2 text-right font-medium">胜率</th>
								<th className="px-2 py-2 font-medium">标签终点</th>
								<th className="px-2 py-2 font-medium">成熟/有限/候选</th>
								<th className="px-2 py-2 font-medium">结论</th>
							</tr>
						</thead>
						<tbody>
							{rows.map((row) => {
								const excluded = partition.excluded.find((item) => item.runId === row.runId);
								return (
									<tr
										key={row.runId}
										data-run-id={row.runId}
										className="border-b border-(--color-border-subtle) last:border-b-0"
									>
										<td className="max-w-40 px-2 py-2 font-data text-(--color-foreground)">
											<IdentityText value={row.runId} />
										</td>
										<td className="px-2 py-2 font-data text-(--color-foreground-secondary)">{row.period}</td>
										<td className="px-2 py-2 font-data text-(--color-foreground-secondary)">
											{row.holdingPeriod}日/{row.nQuantiles}组
										</td>
										<td className="px-2 py-2 text-right font-data tabular-nums text-(--color-foreground-secondary)">
											{row.icMean}
										</td>
										<td className="px-2 py-2 text-right font-data tabular-nums text-(--color-foreground-secondary)">
											{row.icStd}
										</td>
										<td className="px-2 py-2 text-right font-data tabular-nums text-(--color-foreground-secondary)">
											{row.icir}
										</td>
										<td className="px-2 py-2 text-right font-data tabular-nums text-(--color-foreground-secondary)">
											{row.tStat}
										</td>
										<td className="px-2 py-2 text-right font-data tabular-nums text-(--color-foreground-secondary)">
											{row.pValue}
										</td>
										<td className="px-2 py-2 text-right font-data tabular-nums text-(--color-foreground-secondary)">
											{row.winRate}
										</td>
										<td className="px-2 py-2 font-data">{row.labelEnd}</td>
										<td className="px-2 py-2 font-data">{row.coverage}</td>
										<td className="px-2 py-2 text-(--color-foreground-secondary)">
											{excluded ? `分开解释：${excluded.reasons[0]}` : "并入比较"}
										</td>
									</tr>
								);
							})}
						</tbody>
					</table>
				</div>
			) : null}
			<div className="flex items-center gap-2">
				<button
					type="button"
					className="rounded-(--radius-sm) border border-(--color-border-subtle) px-3 py-2 text-xs disabled:opacity-50"
					disabled={rows.length === 0 || isPending}
					onClick={() => void exportComparison()}
				>
					导出比较 CSV（与表同值）
				</button>
				<span className="text-xs text-(--color-foreground-tertiary)">
					CSV 携带运行身份、口径结论与保存工件的汇总指标；不合成跨窗口指标。
				</span>
			</div>
			{error ? (
				<p role="alert" className="text-xs text-(--color-led-danger)">
					{formatApiError(error)}
				</p>
			) : null}
		</section>
	);
}

function CaliberTable({ partition }: { readonly partition: RunComparabilityPartition }) {
	return (
		// biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users need to scroll all comparison columns.
		<section className="min-w-0 overflow-x-auto" aria-label="运行比较口径" tabIndex={0}>
			<table className="w-full min-w-3xl border-collapse text-xs" data-testid="factor-run-caliber">
				<thead>
					<tr className="border-b border-(--color-border-subtle) text-left text-(--color-foreground-tertiary)">
						<th className="px-2 py-1.5 font-medium">Run</th>
						{RUN_CALIBER_AXES.map((axis) => (
							<th key={axis} className="px-2 py-1.5 font-medium">
								{RUN_CALIBER_AXIS_LABELS[axis]}
							</th>
						))}
					</tr>
				</thead>
				<tbody>
					{partition.facts.map((fact) => {
						const excluded = partition.excluded.find((item) => item.runId === fact.runId);
						return (
							<tr
								key={fact.runId}
								data-run-id={fact.runId}
								className="border-b border-(--color-border-subtle) last:border-b-0"
							>
								<td className="max-w-40 px-2 py-1.5 font-data text-(--color-foreground)">
									<IdentityText value={fact.runId} />
								</td>
								{RUN_CALIBER_AXES.map((axis) => (
									<td
										key={axis}
										className={`px-2 py-1.5 font-data text-(--color-foreground-secondary) ${
											excluded?.reasons.some((reason) => reason.includes(RUN_CALIBER_AXIS_LABELS[axis]))
												? "text-(--color-led-warning)"
												: ""
										}`}
									>
										{fact.values[axis]}
									</td>
								))}
							</tr>
						);
					})}
				</tbody>
			</table>
			{partition.excluded.length > 0 ? (
				<ul
					data-testid="factor-run-incompatible"
					className="mt-2 flex flex-col gap-1 text-xs text-(--color-foreground-secondary)"
				>
					{partition.excluded.map((item) => (
						<li key={item.runId} data-run-id={item.runId}>
							<span className="font-data">
								<IdentityText value={item.runId} />
							</span>{" "}
							不并入比较：
							{item.reasons.join("；")}
						</li>
					))}
				</ul>
			) : (
				<p className="mt-2 text-xs text-(--color-foreground-tertiary)">所选运行的样本与收益口径一致。</p>
			)}
		</section>
	);
}

function IcOverlay({
	factorId,
	partition,
	detailByRun,
	beforeExport,
}: {
	readonly factorId: string;
	readonly partition: RunComparabilityPartition;
	readonly detailByRun: ReadonlyMap<string, FactorEvaluationRunDetail>;
	readonly beforeExport: () => Promise<boolean>;
}) {
	const series: CockpitSeriesSpec[] = partition.members.map((runId, index) => {
		const detail = detailByRun.get(runId);
		const dates = detail?.series.dates ?? [];
		const ic = detail?.series.ic ?? [];
		return {
			id: `ic-${runId}`,
			label: `IC ${shortIdentity(runId)}`,
			bars: dates.map((tradeDate, position) => ({
				time: Date.parse(`${tradeDate}T00:00:00Z`) / 1000,
				close: ic[position] ?? null,
				volume: null,
			})),
			color: `var(--chart-run-${(index % 8) + 1})`,
			lineWidth: 2,
			format: (value: number) => `${value > 0 ? "+" : ""}${value.toFixed(3)}`,
			priceScaleId: "left",
		};
	});
	const anchor = detailByRun.get(partition.anchorRunId ?? "");
	const endpoints = anchor?.series.grossForwardReturns?.labelEndDates;
	return (
		<div data-testid={`factor-run-ic-overlay-${factorId}`}>
			<ChartCockpit
				chartId={`factor-run-ic-overlay-${factorId}`}
				rangeId={`factor-run-${factorId}`}
				ariaLabel="相容评价运行 Rank IC 叠加"
				hideCsvExport
				beforeExport={beforeExport}
				height={240}
				series={series}
				identity={{
					dataSourceName: `${RUN_SOURCE_NOTE} · ${anchor?.periodStart ?? ""} → ${anchor?.periodEnd ?? ""} · ${anchor?.holdingPeriod ?? ""} 个交易日 · ${anchor?.labelDefinition ?? ""} · 标签终点 ${endpoints?.[0] ?? "未知"} → ${endpoints?.at(-1) ?? "未知"}`,
					snapshotId: anchor?.inputIdentity.dataVersionId ?? null,
					knowledgeCutoff: anchor?.sample?.knowledgeCutoff ?? null,
					adjustment: anchor?.adj ?? null,
				}}
				exportName={`factor-run-ic-overlay-${factorId}`}
			/>
		</div>
	);
}

/**
 * 评价运行工作台（票 749）：读取只返回已保存工件；无工件空态给出缺失原因与
 * 显式生成入口；生成走真实 POST，失败不留下假产物。比较入口见票 750 区块。
 */
export function FactorEvaluationWorkbench({
	factorId,
	scope,
}: {
	readonly factorId: string;
	readonly scope: FactorDiagnosticsScope | null;
}) {
	const runsQuery = useFactorEvaluationRuns(factorId);
	const [showCreate, setShowCreate] = useState(false);
	const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
	const [compareIds, setCompareIds] = useState<readonly string[]>([]);
	const runs = runsQuery.data?.items ?? [];
	const savedRunTotal = runsQuery.data?.total ?? null;
	const availableRuns = runs.filter((run) => !run.unavailableReason);
	const activeRunId =
		selectedRunId && !runs.some((run) => run.runId === selectedRunId && run.unavailableReason)
			? selectedRunId
			: (availableRuns[0]?.runId ?? null);
	const detailQuery = useFactorEvaluationRun(factorId, activeRunId);
	const detail = detailQuery.isSuccess && !detailQuery.isFetching ? detailQuery.data : null;
	const activeMetrics = detail ? factorRunMetricsRow(detail) : null;
	const selectedRuns = availableRuns.filter((run) => compareIds.includes(run.runId));
	const selectedCompareIds = selectedRuns.map((run) => run.runId);

	function toggleCompare(runId: string): void {
		setCompareIds(
			selectedCompareIds.includes(runId)
				? selectedCompareIds.filter((id) => id !== runId)
				: selectedCompareIds.length >= 4
					? selectedCompareIds
					: [...selectedCompareIds, runId],
		);
	}

	return (
		<div data-info-level="l2" data-info-unit="factor-series" className="flex flex-col gap-3">
			<div className="flex flex-wrap items-center justify-between gap-2">
				<p className="text-xs text-(--color-foreground-tertiary)">
					IC/滚动 IR、分位分层与多空 spread、月度 IC 热力图——全部读取已保存的评价运行工件；
					打开页面不会触发计算，也不会写任何工件。
				</p>
				<button
					type="button"
					data-testid="open-create-evaluation-run"
					className="rounded-(--radius-sm) border border-(--color-border-subtle) px-3 py-1.5 text-xs"
					onClick={() => setShowCreate((previous) => !previous)}
				>
					{showCreate ? "收起生成表单" : "新建评价运行"}
				</button>
			</div>
			{showCreate ? (
				<EvaluationRunCreateForm
					factorId={factorId}
					scope={scope}
					runs={runs}
					onDone={(runId) => {
						setSelectedRunId(runId);
						setShowCreate(false);
					}}
				/>
			) : null}
			{runsQuery.isLoading ? (
				<LoadingSkeleton variant="table" rows={3} />
			) : runsQuery.error ? (
				<div
					data-state="runs-unavailable"
					className="rounded-(--radius-md) border border-(--color-border-subtle) p-4 text-xs"
				>
					<p role="alert" className="text-(--color-led-danger)">
						{formatApiError(runsQuery.error)}
					</p>
					<button type="button" className="mt-2 underline" onClick={() => void runsQuery.refetch()}>
						重试读取
					</button>
				</div>
			) : runs.length === 0 ? (
				<div
					data-state="runs-empty"
					className="flex flex-col items-start gap-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs"
				>
					<div>
						<p className="font-medium text-(--color-foreground-secondary)">该因子还没有已保存的评价运行</p>
						<p className="mt-1 text-(--color-foreground-tertiary)">
							缺失原因：评价序列只在显式「生成评价运行」动作中计算并保存；读取不会即时计算前向收益。
						</p>
					</div>
					<button
						type="button"
						data-testid="create-evaluation-run-entry"
						className="rounded-(--radius-sm) bg-(--brand-accent) px-3 py-2 text-xs text-(--brand-accent-fg)"
						onClick={() => setShowCreate(true)}
					>
						生成评价运行
					</button>
				</div>
			) : (
				<>
					<div className="min-w-0 overflow-x-auto">
						<table className="w-full min-w-3xl border-collapse text-xs" data-testid="factor-evaluation-runs-table">
							<caption className="mb-2 text-left text-(--color-foreground-tertiary)">
								{savedRunTotal === null ? `最近 ${runs.length} 次评价` : `已保存 ${savedRunTotal} 次评价`}
							</caption>
							<thead>
								<tr className="border-b border-(--color-border-subtle) text-left text-(--color-foreground-tertiary)">
									<th className="px-2 py-1.5 font-medium">比较</th>
									<th className="px-2 py-1.5 font-medium">Run</th>
									<th className="px-2 py-1.5 font-medium">窗口</th>
									<th className="px-2 py-1.5 font-medium">持有/分位</th>
									<th className="px-2 py-1.5 font-medium">样本身份</th>
									<th className="px-2 py-1.5 font-medium">创建时间</th>
								</tr>
							</thead>
							<tbody>
								{runs.map((run) => (
									<tr
										key={run.runId}
										data-run-id={run.runId}
										data-selected={run.runId === activeRunId}
										className={`border-b border-(--color-border-subtle) last:border-b-0 ${
											run.runId === activeRunId ? "bg-(--color-surface-2)" : ""
										}`}
									>
										<td className="px-2 py-1.5">
											<input
												type="checkbox"
												aria-label={`选择运行 ${shortIdentity(run.runId)} 进入比较`}
												checked={selectedCompareIds.includes(run.runId)}
												disabled={Boolean(run.unavailableReason)}
												onChange={() => toggleCompare(run.runId)}
											/>
										</td>
										<td className="max-w-44 px-2 py-1.5 font-data text-(--color-foreground)">
											<IdentityText value={run.runId} />
											{!run.unavailableReason && (
												<button
													type="button"
													className="ml-2 underline"
													aria-label={`读取运行 ${shortIdentity(run.runId)}`}
													onClick={() => {
														setSelectedRunId(run.runId);
														if (run.runId === activeRunId) void detailQuery.refetch();
													}}
												>
													读取
												</button>
											)}
										</td>
										<td className="px-2 py-1.5 font-data text-(--color-foreground-secondary)">
											{run.periodStart} → {run.periodEnd}
										</td>
										<td className="px-2 py-1.5 font-data text-(--color-foreground-secondary)">
											{run.holdingPeriod}日/{run.nQuantiles}组
										</td>
										<td className="px-2 py-1.5 font-data text-(--color-foreground-tertiary)">
											{run.unavailableReason ? (
												<span className="block text-(--color-led-danger)">输入不可用 · {run.unavailableReason}</span>
											) : run.sample ? (
												`${run.sample.scopeKey} · ${run.sample.instrumentCount} 只证券`
											) : (
												"历史样本证据不足"
											)}
											<span className="block font-data">
												数据版本 <IdentityText value={run.inputIdentity.dataVersionId} />
											</span>
											<span className="block">{run.inputIdentity.dataLimitations.join("；") || "无额外数据限制"}</span>
										</td>
										<td className="px-2 py-1.5 font-data text-(--color-foreground-tertiary)">
											<span className="block max-w-40 break-all">{run.createdAt}</span>
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
					{detail && activeMetrics ? (
						<>
							<FactorSeriesCharts key={activeRunId} factorId={factorId} detail={detail} sourceNote={RUN_SOURCE_NOTE} />
							<div className="min-w-0 overflow-x-auto" data-info-level="l3" data-info-unit="factor-run-summary">
								<p className="text-xs text-(--color-foreground-secondary)">
									Rank IC 有效交易日 {activeMetrics.icDays}
									{activeMetrics.icDays === 0 ? " · IC 不可计算" : ""}
									{detail.sample && detail.holdingPeriod > 1 && detail.sample.unpricedLabelCount == null
										? " · 持有期可能重叠，展示描述性统计。"
										: ""}
								</p>
								<table className="w-full min-w-2xl border-collapse text-xs" data-testid="factor-run-ic-summary">
									<caption className="sr-only">已保存运行的 IC 汇总（保存时计算，读取不重算）</caption>
									<thead>
										<tr className="border-b border-(--color-border-subtle) text-left text-(--color-foreground-tertiary)">
											<th className="px-2 py-1.5 font-medium">IC 均值</th>
											<th className="px-2 py-1.5 font-medium">IC 标准差</th>
											<th className="px-2 py-1.5 font-medium">ICIR</th>
											<th className="px-2 py-1.5 font-medium">t 值</th>
											<th className="px-2 py-1.5 font-medium">p 值</th>
											<th className="px-2 py-1.5 font-medium">胜率</th>
										</tr>
									</thead>
									<tbody>
										<tr className="font-data tabular-nums text-(--color-foreground-secondary)">
											<td className="px-2 py-1.5">{activeMetrics.icMean}</td>
											<td className="px-2 py-1.5">{activeMetrics.icStd}</td>
											<td className="px-2 py-1.5">{activeMetrics.icir}</td>
											<td className="px-2 py-1.5">{activeMetrics.tStat}</td>
											<td className="px-2 py-1.5">{activeMetrics.pValue}</td>
											<td className="px-2 py-1.5">{activeMetrics.winRate}</td>
										</tr>
									</tbody>
								</table>
							</div>
						</>
					) : detailQuery.error ? (
						<div
							data-state="run-detail-unavailable"
							className="rounded-(--radius-md) border border-(--color-border-subtle) p-4 text-xs"
						>
							<p role="alert" className="text-(--color-led-danger)">
								{formatApiError(detailQuery.error)}
							</p>
						</div>
					) : activeRunId ? (
						<LoadingSkeleton variant="chart" />
					) : null}
					{selectedCompareIds.length >= 2 ? (
						<FactorRunCompareSection key={selectedCompareIds.join("|")} factorId={factorId} selected={selectedRuns} />
					) : (
						<p className="text-xs text-(--color-foreground-tertiary)">
							勾选两个以上运行进入比较（口径核对后叠加或分开解释）。
						</p>
					)}
				</>
			)}
		</div>
	);
}
