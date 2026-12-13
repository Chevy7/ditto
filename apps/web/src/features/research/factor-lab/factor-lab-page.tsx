import { useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClockStore } from "@/features/shell";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { type FactorLabSubTab, saveRecentResearchSnapshot } from "@/lib/recent-research";
import {
	type AssetClassParam,
	type CombineMethodParam,
	DEFAULT_FACTOR_MASK,
	DEFAULT_FACTOR_PREPROCESS,
	type FactorCombineResult,
	type FactorCorrelationResult,
	type FactorEvaluateResult,
	type FactorMaskConfig,
	type FactorPreprocessConfig,
	type StrategyBlock2Draft,
} from "../api/factor-lab";
import type { UniverseDefinition } from "../api/universes";
import {
	useEvaluateFactorMutation,
	useFactorCombineMutation,
	useFactorCorrelationMutation,
	useFactorPresets,
	useFactorSchemaDictionary,
} from "../hooks/use-factor-lab";
import {
	type DslErrorLocation,
	loadScratchpadHistory,
	parseDslErrorLocation,
	pushScratchpadEntry,
	type ScratchpadEntry,
	saveStrategyBlock2Draft,
} from "./dsl-helpers";
import { FactorDslEditor } from "./factor-dsl-editor";
import { FactorCatalogDrawer, FactorUniverseDrawer } from "./factor-lab-drawers";
import { FactorMaskPreprocessBar } from "./factor-mask-preprocess-bar";
import { FactorQuadrantDiagnostics, type FactorQuickChartSelection } from "./factor-quadrant-diagnostics";

export interface FactorLabPageProps {
	readonly initialFactor?: string;
	readonly initialPreset?: string;
	readonly initialTab?: FactorLabSubTab;
	readonly onOpenQuickChart?: (selection: FactorQuickChartSelection) => void;
}

const DEFAULT_EXPRESSION = "ret = eq.close / ts_delay(eq.close, 20) - 1; cs_rank(ret)";

function defaultDateRange(asOfDate: string | null): { readonly start: string; readonly end: string } {
	const end = asOfDate && isValidIsoCalendarDate(asOfDate) ? asOfDate : new Date().toISOString().slice(0, 10);
	const year = Number(end.slice(0, 4));
	const start = Number.isFinite(year) ? `${year - 3}${end.slice(4)}` : "2022-01-01";
	return { start, end };
}

export function FactorLabPage({
	initialFactor,
	initialPreset,
	initialTab = "cross-section",
	onOpenQuickChart,
}: FactorLabPageProps) {
	const navigate = useNavigate();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const effectiveClockCutoff =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) ? clockAsOfDate : null;

	const initialDates = useMemo(() => defaultDateRange(effectiveClockCutoff), [effectiveClockCutoff]);
	const [expression, setExpression] = useState<string>(() => (initialFactor ? initialFactor : DEFAULT_EXPRESSION));
	const [assetClass, setAssetClass] = useState<AssetClassParam>("stock");
	const [holdingPeriod, setHoldingPeriod] = useState<number>(5);
	const [startDate, setStartDate] = useState<string>(initialDates.start);
	const [endDate, setEndDate] = useState<string>(initialDates.end);
	const [mask, setMask] = useState<FactorMaskConfig>(DEFAULT_FACTOR_MASK);
	const [preprocess, setPreprocess] = useState<FactorPreprocessConfig>(DEFAULT_FACTOR_PREPROCESS);

	const [selectedUniverse, setSelectedUniverse] = useState<UniverseDefinition | null>(null);
	const [universeMemberIds, setUniverseMemberIds] = useState<readonly number[]>([]);
	const [universeDrawerOpen, setUniverseDrawerOpen] = useState(false);
	const [catalogDrawerOpen, setCatalogDrawerOpen] = useState(false);
	const [bottomTab, setBottomTab] = useState<FactorLabSubTab>(initialTab);

	const [evalResult, setEvalResult] = useState<FactorEvaluateResult | null>(null);
	const [errorLocation, setErrorLocation] = useState<DslErrorLocation | null>(null);
	const [correlationResult, setCorrelationResult] = useState<FactorCorrelationResult | null>(null);
	const [combineResult, setCombineResult] = useState<FactorCombineResult | null>(null);
	const [scratchpad, setScratchpad] = useState<readonly ScratchpadEntry[]>(() => loadScratchpadHistory());

	const dictionaryQuery = useFactorSchemaDictionary();
	const presetsQuery = useFactorPresets();
	const evaluateMutation = useEvaluateFactorMutation();
	const correlationMutation = useFactorCorrelationMutation();
	const combineMutation = useFactorCombineMutation();

	const abortRef = useRef<AbortController | null>(null);
	const presetAppliedRef = useRef(false);

	// Clamp endDate whenever QueryClock enters historical mode
	useEffect(() => {
		if (effectiveClockCutoff && endDate > effectiveClockCutoff) {
			setEndDate(effectiveClockCutoff);
		}
	}, [effectiveClockCutoff, endDate]);

	const runEvaluation = useCallback(
		(override?: {
			readonly expression?: string;
			readonly assetClass?: AssetClassParam;
			readonly holdingPeriod?: number;
		}) => {
			const expr = (override?.expression ?? expression).trim();
			if (!expr) {
				setErrorLocation({ line: 1, column: 1, message: "请输入因子表达式后再运行评估。", lineText: "" });
				return;
			}
			abortRef.current?.abort();
			const controller = new AbortController();
			abortRef.current = controller;
			setErrorLocation(null);
			const nextAsset = override?.assetClass ?? assetClass;
			const nextHorizon = override?.holdingPeriod ?? holdingPeriod;
			const clampedEnd = effectiveClockCutoff && endDate > effectiveClockCutoff ? effectiveClockCutoff : endDate;

			evaluateMutation.mutate(
				{
					input: {
						expression: expr,
						startDate,
						endDate: clampedEnd,
						asOfDate: effectiveClockCutoff,
						assetClass: nextAsset,
						holdingPeriod: nextHorizon,
						instrumentIds: universeMemberIds.length > 0 ? universeMemberIds : null,
						mask,
						preprocess,
					},
					signal: controller.signal,
				},
				{
					onSuccess: (res) => {
						setEvalResult(res);
						setErrorLocation(null);
						const entry: ScratchpadEntry = {
							id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
							timestamp: new Date().toISOString(),
							expression: res.expression,
							assetClass: nextAsset,
							holdingPeriod: nextHorizon,
							meanRankIc: res.meanRankIc,
							icIr: res.icIr,
							longOnlyNetExcessAnnual: res.longOnlyNetExcessAnnual,
							avgTopTurnover: res.avgTopTurnover,
							elapsedMs: res.elapsedMs,
						};
						setScratchpad(pushScratchpadEntry(entry));
						saveRecentResearchSnapshot({
							title: `因子评估：${res.expression.slice(0, 32)}`,
							kind: "factor",
							href: `/research/factors?tab=${bottomTab}`,
							dateRange: `${startDate} → ${clampedEnd}`,
							pinnedDate: res.latestDate,
							baselineLabel: "扣费净超额",
							variantLabel: "纯多头超额",
							dates: res.dates.slice(-40),
							baselineValues: res.longOnlyNetExcessNav.slice(-40),
							variantValues: res.longOnlyExcessNav.slice(-40),
						});
					},
					onError: (err) => {
						if (err instanceof DOMException && err.name === "AbortError") return;
						setErrorLocation(parseDslErrorLocation(err, expr));
					},
				},
			);
		},
		[
			assetClass,
			bottomTab,
			effectiveClockCutoff,
			endDate,
			evaluateMutation,
			expression,
			holdingPeriod,
			mask,
			preprocess,
			startDate,
			universeMemberIds,
		],
	);

	// Apply initialPreset once presets load
	useEffect(() => {
		if (!initialPreset || presetAppliedRef.current || !presetsQuery.data) return;
		const matched = presetsQuery.data.find((p) => p.presetId === initialPreset);
		if (!matched) return;
		presetAppliedRef.current = true;
		setExpression(matched.expression);
		setAssetClass(matched.assetClass);
		setHoldingPeriod(matched.holdingPeriod);
	}, [initialPreset, presetsQuery.data]);

	useEffect(() => () => abortRef.current?.abort(), []);

	const candidateFactors = useMemo(() => {
		const seen = new Map<string, { readonly name: string; readonly expression: string }>();
		const currentExpr = expression.trim();
		if (currentExpr) {
			seen.set("current_factor", { name: "current_factor", expression: currentExpr });
		}
		for (const preset of presetsQuery.data ?? []) {
			if (!seen.has(preset.presetId)) {
				seen.set(preset.presetId, { name: preset.presetId, expression: preset.expression });
			}
		}
		for (const item of scratchpad.slice(0, 4)) {
			const key = `draft_${item.id.slice(-4)}`;
			if (!seen.has(key) && item.expression !== currentExpr) {
				seen.set(key, { name: key, expression: item.expression });
			}
		}
		return [...seen.values()].slice(0, 8);
	}, [expression, presetsQuery.data, scratchpad]);

	const handleRunCorrelation = useCallback(
		(factors: readonly { readonly name: string; readonly expression: string }[]) => {
			const clampedEnd = effectiveClockCutoff && endDate > effectiveClockCutoff ? effectiveClockCutoff : endDate;
			correlationMutation.mutate(
				{
					input: {
						factors,
						startDate,
						endDate: clampedEnd,
						asOfDate: effectiveClockCutoff,
						assetClass,
						instrumentIds: universeMemberIds.length > 0 ? universeMemberIds : null,
						mask,
						preprocess,
					},
				},
				{ onSuccess: (res) => setCorrelationResult(res) },
			);
		},
		[assetClass, correlationMutation, effectiveClockCutoff, endDate, mask, preprocess, startDate, universeMemberIds],
	);

	const handleRunCombine = useCallback(
		(factors: readonly { readonly name: string; readonly expression: string }[], method: CombineMethodParam) => {
			const clampedEnd = effectiveClockCutoff && endDate > effectiveClockCutoff ? effectiveClockCutoff : endDate;
			combineMutation.mutate(
				{
					input: {
						factors,
						startDate,
						endDate: clampedEnd,
						asOfDate: effectiveClockCutoff,
						method,
						assetClass,
						holdingPeriod,
						instrumentIds: universeMemberIds.length > 0 ? universeMemberIds : null,
						mask,
						preprocess,
					},
				},
				{ onSuccess: (res) => setCombineResult(res) },
			);
		},
		[
			assetClass,
			combineMutation,
			effectiveClockCutoff,
			endDate,
			holdingPeriod,
			mask,
			preprocess,
			startDate,
			universeMemberIds,
		],
	);

	const handleSendBlock2Draft = useCallback(
		(draft: StrategyBlock2Draft) => {
			saveStrategyBlock2Draft(draft);
			void navigate({ to: "/research/strategies" });
		},
		[navigate],
	);

	return (
		<div
			data-testid="factor-lab-page"
			data-info-level="l1"
			data-info-unit="factor-lab-v2"
			className="flex flex-col gap-(--density-gutter) p-(--density-panel-padding)"
		>
			<header className="flex flex-wrap items-baseline justify-between gap-2">
				<div>
					<h1 className="font-heading text-lg font-semibold text-(--color-foreground)">因子实验室 · Factor Lab</h1>
					<p className="text-xs text-(--color-foreground-secondary)">
						零物化内存 Polars 因子评估（&lt;2s）· 跨表 DSL · 可交易池掩码与中性化 · A 股纯多头实战诊断
					</p>
				</div>
				{evalResult && (
					<span className="font-data text-xs text-(--color-foreground-secondary) tabular-nums">
						依赖列：{evalResult.dependencies.join(", ") || "—"} · 回看 {evalResult.lookback}d · 最新截面{" "}
						{evalResult.latestDate ?? "—"}
					</span>
				)}
			</header>

			<FactorDslEditor
				expression={expression}
				onExpressionChange={setExpression}
				assetClass={assetClass}
				onAssetClassChange={setAssetClass}
				holdingPeriod={holdingPeriod}
				onHoldingPeriodChange={(h) => {
					setHoldingPeriod(h);
					if (evalResult) runEvaluation({ holdingPeriod: h });
				}}
				startDate={startDate}
				endDate={endDate}
				onStartDateChange={setStartDate}
				onEndDateChange={setEndDate}
				clockAsOfDate={effectiveClockCutoff}
				presets={presetsQuery.data ?? []}
				dictionary={dictionaryQuery.data}
				activeUniverseLabel={
					selectedUniverse
						? `${selectedUniverse.name}${universeMemberIds.length > 0 ? ` (${universeMemberIds.length})` : ""}`
						: null
				}
				evaluating={evaluateMutation.isPending}
				errorLocation={errorLocation}
				elapsedMs={evalResult?.elapsedMs ?? null}
				onEvaluate={runEvaluation}
				onCancel={() => abortRef.current?.abort()}
				onOpenUniverseDrawer={() => setUniverseDrawerOpen(true)}
				onOpenCatalogDrawer={() => setCatalogDrawerOpen(true)}
			/>

			<FactorMaskPreprocessBar
				mask={mask}
				onMaskChange={setMask}
				preprocess={preprocess}
				onPreprocessChange={setPreprocess}
				maskSummary={evalResult?.maskSummary ?? null}
			/>

			{evalResult ? (
				<FactorQuadrantDiagnostics
					result={evalResult}
					activeHorizon={holdingPeriod}
					onSelectHorizon={(h) => {
						setHoldingPeriod(h);
						runEvaluation({ holdingPeriod: h });
					}}
					scratchpad={scratchpad}
					onRestoreScratchpad={(entry) => {
						setExpression(entry.expression);
						setAssetClass(entry.assetClass);
						setHoldingPeriod(entry.holdingPeriod);
						runEvaluation({
							expression: entry.expression,
							assetClass: entry.assetClass,
							holdingPeriod: entry.holdingPeriod,
						});
					}}
					activeBottomTab={bottomTab}
					onBottomTabChange={setBottomTab}
					candidateFactors={candidateFactors}
					correlationResult={correlationResult}
					correlationPending={correlationMutation.isPending}
					onRunCorrelation={handleRunCorrelation}
					combineResult={combineResult}
					combinePending={combineMutation.isPending}
					onRunCombine={handleRunCombine}
					onSendBlock2Draft={handleSendBlock2Draft}
					{...(onOpenQuickChart ? { onOpenQuickChart } : {})}
				/>
			) : (
				<section
					data-testid="factor-lab-empty-state"
					className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-6 text-center"
				>
					<p className="text-sm font-medium text-(--color-foreground)">
						选择上方任一冷启动经典配方，或在编辑器中按 ⌘Enter 即时运行内存因子评估
					</p>
					<p className="mt-1 text-xs text-(--color-foreground-secondary)">
						无需提前物化快照或填写 Snapshot ID；将同步产出 IC/滚动 IR、多期秩衰减、A 股纯多头净超额、宏观 Regime
						热图及截面 Top 20 实票。
					</p>
				</section>
			)}

			<FactorUniverseDrawer
				open={universeDrawerOpen}
				onOpenChange={setUniverseDrawerOpen}
				selectedUniverseId={selectedUniverse?.universeId ?? null}
				asOfDate={effectiveClockCutoff ?? endDate}
				onSelectUniverse={(universe, members) => {
					setSelectedUniverse(universe);
					setUniverseMemberIds(members);
				}}
			/>

			<FactorCatalogDrawer
				open={catalogDrawerOpen}
				onOpenChange={setCatalogDrawerOpen}
				onDeriveFactor={(factorId) => {
					const derived = `cs_rank(${factorId})`;
					setExpression(derived);
				}}
			/>
		</div>
	);
}
