import { useQueries } from "@tanstack/react-query";
import { type FormEvent, useMemo, useState } from "react";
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
	onDone,
}: {
	readonly factorId: string;
	readonly scope: FactorDiagnosticsScope | null;
	readonly onDone: (runId: string) => void;
}) {
	const create = useCreateFactorEvaluationRun(factorId);
	const [idempotencyKey, setIdempotencyKey] = useState<string | null>(null);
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
						setIdempotencyKey(null);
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
		const request: FactorEvaluationRunCreateRequest = {
			...(startDate ? { startDate } : {}),
			...(endDate ? { endDate } : {}),
			holdingPeriod: Number(data.get("holdingPeriod")),
			nQuantiles: Number(data.get("nQuantiles")),
			rollingIrWindow: Number(data.get("rollingIrWindow")),
			assetClass: "etf",
			adj: "none",
			datasetId: String(data.get("datasetId") ?? "").trim(),
			catalogSnapshotId: String(data.get("catalogSnapshotId") ?? "").trim(),
			universe: String(data.get("universe") ?? "").trim(),
			costBps: Number(data.get("costBps")),
		};
		if (!request.datasetId || !request.catalogSnapshotId || !request.universe) {
			return; // required 属性已在输入层拦截；此处不再发起。
		}
		const key = idempotencyKey ?? globalThis.crypto.randomUUID();
		setIdempotencyKey(key);
		create.mutate({ request, idempotencyKey: key });
	}

	return (
		<form
			onSubmit={submit}
			data-state={create.isPending ? "creating" : "idle"}
			className="grid gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs"
			aria-label="生成评价运行"
		>
			<p className="text-(--color-foreground-tertiary)">
				显式评估一次并保存完整序列工件（真实生产者：物化因子帧 + 前向收益 + IC/分位计算）。
				样本身份（数据集/快照/universe）与评估窗口一起进入运行身份。
			</p>
			<div className="grid gap-2 min-[900px]:grid-cols-3">
				<label className="flex flex-col gap-1">
					<span>开始日</span>
					<input
						name="startDate"
						type="date"
						required
						defaultValue={scope?.startDate ?? ""}
						className={FORM_INPUT_CLASS}
					/>
				</label>
				<label className="flex flex-col gap-1">
					<span>结束日</span>
					<input name="endDate" type="date" required defaultValue={scope?.endDate ?? ""} className={FORM_INPUT_CLASS} />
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
					<span>换手成本（bps）</span>
					<input name="costBps" type="number" min={0} step="0.5" defaultValue={0} className={FORM_INPUT_CLASS} />
				</label>
				<label className="flex flex-col gap-1">
					<span>数据集标识</span>
					<input name="datasetId" required defaultValue="" className={FORM_INPUT_CLASS} />
				</label>
				<label className="flex flex-col gap-1">
					<span>目录快照标识</span>
					<input
						name="catalogSnapshotId"
						required
						defaultValue={scope?.snapshotId ?? ""}
						className={FORM_INPUT_CLASS}
					/>
				</label>
				<label className="flex flex-col gap-1">
					<span>Universe</span>
					<input name="universe" required defaultValue="" className={FORM_INPUT_CLASS} />
				</label>
			</div>
			{create.error ? (
				<div
					role="alert"
					data-state="create-failed"
					className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-2) p-3 text-xs"
				>
					<p className="text-(--color-led-danger)">{formatApiError(create.error)}</p>
					<p className="mt-1 text-(--color-foreground-tertiary)">
						评估失败不留下已完成假产物；修正参数或物化输入后重试（复用同一 Idempotency-Key）。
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
							if (idempotencyKey === null) return;
							const lastRequest = create.variables?.request;
							if (lastRequest === undefined) return;
							create.mutate({ request: lastRequest, idempotencyKey });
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
	runs,
	selectedIds,
}: {
	readonly factorId: string;
	readonly runs: readonly FactorEvaluationRunSummary[];
	readonly selectedIds: readonly string[];
}) {
	const selected = useMemo(() => runs.filter((run) => selectedIds.includes(run.runId)), [runs, selectedIds]);
	const partition = useMemo(() => partitionRunsByComparability(selected), [selected]);
	const details = useQueries({
		queries: selected.map((run) => ({
			queryKey: factorEvaluationRunKeys.detail(factorId, run.runId),
			queryFn: () => fetchFactorEvaluationRun(factorId, run.runId),
		})),
	});
	const summaryByRun = useMemo(() => new Map(runs.map((run) => [run.runId, run])), [runs]);
	const detailByRun = useMemo(() => {
		const map = new Map<string, FactorEvaluationRunDetail>();
		selected.forEach((run, index) => {
			const detail = details[index]?.data;
			if (detail !== undefined) map.set(run.runId, detail);
		});
		return map;
	}, [selected, details]);

	const rows: readonly FactorRunMetricsRow[] = useMemo(() => {
		const ordered = partition.members
			.map((runId) => summaryByRun.get(runId))
			.filter((run): run is FactorEvaluationRunSummary => run !== undefined);
		const excludedOrdered = partition.excluded
			.map((item) => summaryByRun.get(item.runId))
			.filter((run): run is FactorEvaluationRunSummary => run !== undefined);
		return [...ordered, ...excludedOrdered]
			.map((run) => {
				const detail = detailByRun.get(run.runId);
				return detail === undefined ? null : factorRunMetricsRow(run, detail);
			})
			.filter((row): row is FactorRunMetricsRow => row !== null);
	}, [partition, summaryByRun, detailByRun]);

	const loadingDetails = details.some((detail) => detail.isLoading);
	const memberDetailsLoaded = partition.members.every((runId) => detailByRun.has(runId));

	return (
		<section
			aria-label="评价运行比较"
			data-info-level="l3"
			data-info-unit="factor-run-compare"
			className="flex flex-col gap-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4"
		>
			<CaliberTable partition={partition} />
			{loadingDetails ? (
				<LoadingSkeleton variant="table" rows={2} />
			) : partition.members.length > 1 && memberDetailsLoaded ? (
				<IcOverlay factorId={factorId} partition={partition} detailByRun={detailByRun} />
			) : (
				<p className="text-xs text-(--color-foreground-tertiary)">
					{partition.members.length > 1
						? "相容运行的序列读取中。"
						: "相容成员不足两个：仅展示汇总表，不制造跨窗口叠加。"}
				</p>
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
					disabled={rows.length === 0}
					onClick={() =>
						downloadTextBlob(toFactorRunComparisonCsv(rows, partition), `factor-evaluation-runs-${factorId}.csv`)
					}
				>
					导出比较 CSV（与表同值）
				</button>
				<span className="text-xs text-(--color-foreground-tertiary)">
					CSV 携带运行身份、口径结论与保存工件的汇总指标；不合成跨窗口指标。
				</span>
			</div>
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
				<p className="mt-2 text-xs text-(--color-foreground-tertiary)">所选运行五轴同值：IC 叠加与汇总表同图呈现。</p>
			)}
		</section>
	);
}

function IcOverlay({
	factorId,
	partition,
	detailByRun,
}: {
	readonly factorId: string;
	readonly partition: RunComparabilityPartition;
	readonly detailByRun: ReadonlyMap<string, FactorEvaluationRunDetail>;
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
	const knowledgeCutoff = detailByRun.get(partition.members[0] ?? "")?.series.period_end ?? "";
	return (
		<div data-testid={`factor-run-ic-overlay-${factorId}`}>
			<ChartCockpit
				chartId={`factor-run-ic-overlay-${factorId}`}
				rangeId={`factor-run-${factorId}`}
				ariaLabel="相容评价运行 Rank IC 叠加"
				height={240}
				series={series}
				identity={{ dataSourceName: RUN_SOURCE_NOTE, knowledgeCutoff }}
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
	const runs = runsQuery.data ?? [];
	const activeRunId = selectedRunId ?? runs[0]?.runId ?? null;
	const detailQuery = useFactorEvaluationRun(factorId, activeRunId);

	function toggleCompare(runId: string): void {
		setCompareIds((previous) =>
			previous.includes(runId)
				? previous.filter((id) => id !== runId)
				: previous.length >= 4
					? previous
					: [...previous, runId],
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
							缺失原因：评价序列只在显式「生成评价运行」动作中计算并保存；读取不会即时计算前向收益 （研究语义，生产环境
							fail closed），也不会补写工件。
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
										className={`cursor-pointer border-b border-(--color-border-subtle) last:border-b-0 ${
											run.runId === activeRunId ? "bg-(--color-surface-2)" : ""
										}`}
										onClick={() => setSelectedRunId(run.runId)}
									>
										<td className="px-2 py-1.5">
											<input
												type="checkbox"
												aria-label={`选择运行 ${shortIdentity(run.runId)} 进入比较`}
												checked={compareIds.includes(run.runId)}
												onChange={() => toggleCompare(run.runId)}
												onClick={(event) => event.stopPropagation()}
											/>
										</td>
										<td className="max-w-44 px-2 py-1.5 font-data text-(--color-foreground)">
											<IdentityText value={run.runId} />
										</td>
										<td className="px-2 py-1.5 font-data text-(--color-foreground-secondary)">
											{run.periodStart} → {run.periodEnd}
										</td>
										<td className="px-2 py-1.5 font-data text-(--color-foreground-secondary)">
											{run.holdingPeriod}日/{run.nQuantiles}组
										</td>
										<td className="px-2 py-1.5 font-data text-(--color-foreground-tertiary)">
											{run.universe} · <IdentityText value={run.catalogSnapshotId} />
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
					{detailQuery.data ? (
						<>
							<FactorSeriesCharts factorId={factorId} series={detailQuery.data.series} sourceNote={RUN_SOURCE_NOTE} />
							<div className="min-w-0 overflow-x-auto" data-info-level="l3" data-info-unit="factor-run-summary">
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
											<td className="px-2 py-1.5">{detailQuery.data.ic_summary.mean.toFixed(4)}</td>
											<td className="px-2 py-1.5">{detailQuery.data.ic_summary.std.toFixed(4)}</td>
											<td className="px-2 py-1.5">{detailQuery.data.ic_summary.icir.toFixed(4)}</td>
											<td className="px-2 py-1.5">{detailQuery.data.ic_summary.t_stat.toFixed(4)}</td>
											<td className="px-2 py-1.5">{detailQuery.data.ic_summary.p_value.toFixed(4)}</td>
											<td className="px-2 py-1.5">{detailQuery.data.ic_summary.win_rate.toFixed(4)}</td>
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
					) : (
						<LoadingSkeleton variant="chart" />
					)}
					{compareIds.length >= 2 ? (
						<FactorRunCompareSection factorId={factorId} runs={runs} selectedIds={compareIds} />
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
