import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { HistoricalIndependentBanner } from "@/components/domain";
import { FilterDrawerTrigger } from "@/components/layout";
import { Button } from "@/components/ui/button";
import {
	type ConcentrationAblationResponse,
	PrivateResearchNotesPanel,
	type StudyValidationScopeLiteral,
	toDisplayRegime,
	useQueryClockStore,
} from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import {
	type FactorLabSubTab,
	type FactorResumeContext,
	readRecentResearchSnapshot,
	saveRecentResearchSnapshot,
} from "@/lib/recent-research";
import { readScopedSessionDraft, writeScopedSessionDraft } from "@/lib/scoped-session-draft";
import type { FactorCatalogItem } from "../api/factor-catalog";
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
	type MacroRegimeDimensionParam,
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
import { useUniverseMembers, useUniverses } from "../hooks/use-universes";
import { factorLabQueries } from "../queries/factor-lab-queries";
import { type DslErrorLocation, parseDslErrorLocation } from "./dsl-syntax";
import { FactorDslEditor } from "./factor-dsl-editor";
import { FactorFalsifiedArchiveDrawer } from "./factor-falsified-archive";
import { FactorCatalogDrawer, FactorUniverseDrawer } from "./factor-lab-drawers";
import { FactorMaskPreprocessBar } from "./factor-mask-preprocess-bar";
import { buildFactorEvaluationCsv, FactorOpenResearchPanel } from "./factor-open-research-panel";
import { FactorQuadrantDiagnostics, type FactorQuickChartSelection } from "./factor-quadrant-diagnostics";
import {
	loadScratchpadHistory,
	pushScratchpadEntry,
	type ScratchpadEntry,
	saveStrategyBlock2Draft,
} from "./scratchpad-storage";
import { originalStudyLabel, studyInputs, useMemberDigest } from "./study-evaluation";
import { StudyMonthTable } from "./study-month-table";

export interface FactorLabPageProps {
	readonly initialFactor?: string;
	readonly initialPreset?: string;
	readonly initialTab?: FactorLabSubTab;
	readonly initialMonth?: string;
	readonly initialStudyId?: string;
	readonly resumeFromRecent?: boolean;
	readonly onOpenQuickChart?: (selection: FactorQuickChartSelection) => void;
}

const DEFAULT_EXPRESSION = "ret = eq.close / ts_delay(eq.close, 20) - 1; cs_rank(ret)";

function defaultDateRange(): { readonly start: string; readonly end: string } {
	const end = new Date().toISOString().slice(0, 10);
	const start = isValidIsoCalendarDate(end) ? dateYearsBefore(end, 3) : "2022-01-01";
	return { start, end };
}

function normalizeDateWindow(startDate: string, endDate: string): { readonly start: string; readonly end: string } {
	const normalizedStart =
		startDate > endDate ? (isValidIsoCalendarDate(endDate) ? dateYearsBefore(endDate, 1) : endDate) : startDate;
	return { start: normalizedStart, end: endDate };
}

export function FactorLabPage({
	initialFactor,
	initialPreset,
	initialTab = "cross-section",
	initialMonth,
	initialStudyId,
	resumeFromRecent = false,
	onOpenQuickChart,
}: FactorLabPageProps) {
	const navigate = useNavigate();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const isHistoricalMode = clockMode === "historical";
	const effectiveClockCutoff =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) ? clockAsOfDate : null;

	const initialResume = useMemo<FactorResumeContext | null>(() => {
		if (!resumeFromRecent || initialFactor || initialPreset || initialStudyId) return null;
		const snapshot = readRecentResearchSnapshot();
		return snapshot?.kind === "factor" ? (snapshot.factorResumeContext ?? null) : null;
	}, [initialFactor, initialPreset, initialStudyId, resumeFromRecent]);

	const factorDraftScope = useMemo(
		() => ({
			task: "factor-lab-editor-draft",
			accountId: "global",
			objectId: initialStudyId ?? initialPreset ?? "scratch",
			clockKey: `${clockMode}:${effectiveClockCutoff ?? "live"}`,
			version: 1,
		}),
		[clockMode, effectiveClockCutoff, initialPreset, initialStudyId],
	);
	const savedEditorDraft = useMemo(() => {
		if (initialStudyId || initialFactor || initialPreset || initialResume) return null;
		return (
			readScopedSessionDraft<{
				expression: string;
				assetClass: AssetClassParam;
				holdingPeriod: number;
				startDate: string;
				endDate: string;
				mask: FactorMaskConfig;
				preprocess: FactorPreprocessConfig;
				selection?: { anchor: number; head: number } | null;
			}>(factorDraftScope).draft?.payload ?? null
		);
	}, [factorDraftScope, initialFactor, initialPreset, initialStudyId, initialResume]);

	const initialDates = useMemo(() => defaultDateRange(), []);
	const [expression, setExpression] = useState<string>(() =>
		initialFactor ? initialFactor : (savedEditorDraft?.expression ?? initialResume?.expression ?? DEFAULT_EXPRESSION),
	);
	const [assetClass, setAssetClass] = useState<AssetClassParam>(
		() => savedEditorDraft?.assetClass ?? initialResume?.assetClass ?? "stock",
	);
	const [holdingPeriod, setHoldingPeriod] = useState<number>(
		() => savedEditorDraft?.holdingPeriod ?? initialResume?.holdingPeriod ?? 5,
	);
	const [startDate, setStartDate] = useState<string>(
		() => savedEditorDraft?.startDate ?? initialResume?.startDate ?? initialDates.start,
	);
	const [endDate, setEndDate] = useState<string>(
		() => savedEditorDraft?.endDate ?? initialResume?.endDate ?? initialDates.end,
	);
	const [mask, setMask] = useState<FactorMaskConfig>(() => savedEditorDraft?.mask ?? DEFAULT_FACTOR_MASK);
	const [preprocess, setPreprocess] = useState<FactorPreprocessConfig>(
		() => savedEditorDraft?.preprocess ?? DEFAULT_FACTOR_PREPROCESS,
	);

	const selectionRef = useRef<{ anchor: number; head: number } | null>(savedEditorDraft?.selection ?? null);

	// Persist uncommitted draft only on explicit user edits so async hydration never overwrites sessionStorage.
	const persistEditorDraft = useCallback(
		(patch: {
			expression?: string;
			assetClass?: AssetClassParam;
			holdingPeriod?: number;
			startDate?: string;
			endDate?: string;
			mask?: FactorMaskConfig;
			preprocess?: FactorPreprocessConfig;
			selection?: { anchor: number; head: number } | null;
		}) => {
			if (patch.selection !== undefined) {
				selectionRef.current = patch.selection;
			}
			const nextAsset = patch.assetClass ?? assetClass;
			writeScopedSessionDraft(
				factorDraftScope,
				{
					expression: patch.expression ?? expression,
					assetClass: nextAsset,
					holdingPeriod: patch.holdingPeriod ?? holdingPeriod,
					startDate: patch.startDate ?? startDate,
					endDate: patch.endDate ?? endDate,
					mask: patch.mask ?? mask,
					preprocess: patch.preprocess ?? preprocess,
					selection: selectionRef.current,
				},
				`因子实验室草稿 (${nextAsset})`,
			);
		},
		[assetClass, endDate, expression, factorDraftScope, holdingPeriod, mask, preprocess, startDate],
	);
	const [regimeDimension, setRegimeDimension] = useState<MacroRegimeDimensionParam>("erp");

	const [pendingUniverse, setPendingUniverse] = useState<string | null>(initialResume?.universeId ?? null);
	const [selectedUniverse, setSelectedUniverse] = useState<UniverseDefinition | null>(null);
	const missingRecentId = Boolean(initialResume?.universeName && !initialResume.universeId && !selectedUniverse);
	const [resumedContext, setResumedContext] = useState<FactorResumeContext | null>(initialResume);
	const [universeDrawerOpen, setUniverseDrawerOpen] = useState(false);
	const [catalogDrawerOpen, setCatalogDrawerOpen] = useState(false);
	const [falsifiedArchiveOpen, setFalsifiedArchiveOpen] = useState(false);
	const [openResearchOpen, setOpenResearchOpen] = useState(false);
	const [maskBarOpen, setMaskBarOpen] = useState(false);
	const [notesOpen, setNotesOpen] = useState(false);
	const [bottomTab, setBottomTab] = useState<FactorLabSubTab>(() => initialResume?.bottomTab ?? initialTab);

	// Stage N3C strictly decoupled 3-axis research state (changing one NEVER resets the other two)
	const [validationTarget, setValidationTarget] = useState("急跌");
	const [excludedMonths, setExcludedMonths] = useState<readonly string[]>([]);
	const toggleExclusion = (month: string) =>
		setExcludedMonths((old) => (old.includes(month) ? old.filter((item) => item !== month) : [...old, month]));
	const [pinnedMonth, setPinnedMonth] = useState<string | null>(null);
	const [diagnosticsTab, setDiagnosticsTab] = useState<"primary" | "secondary">("primary");
	const [evaluationId, setEvaluationId] = useState(0);
	const [regimeHighlight, setRegimeHighlight] = useState<string | null>(null);
	const [observationMonth, setObservationMonth] = useState<string | null>(() => initialMonth ?? null);
	const [validationScope, setValidationScope] = useState<StudyValidationScopeLiteral>("all_target_regime");
	const [ablationActive, setAblationActive] = useState(false);
	const [ablationResult, setAblationResult] = useState<ConcentrationAblationResponse | null>(null);

	const studyDraftQuery = useQuery(factorLabQueries.studyDraft(initialStudyId ?? ""));
	const study = studyDraftQuery.data;
	const original = useMemo(() => (study ? studyInputs(study) : null), [study]);
	const [independent, setIndependent] = useState(false);
	const studyHydratedRef = useRef<string | null>(null);
	useEffect(() => {
		if (!initialStudyId || !studyDraftQuery.data || studyHydratedRef.current === initialStudyId) return;
		studyHydratedRef.current = initialStudyId;
		const draft = studyDraftQuery.data;
		setExpression(draft.formula);
		setSelectedUniverse(null);
		const source = draft.universe_scope;
		setPendingUniverse(original?.market ? null : source);
		if (isValidIsoCalendarDate(draft.start_date)) setStartDate(draft.start_date);
		if (isValidIsoCalendarDate(draft.end_date)) setEndDate(draft.end_date);
		setRegimeHighlight(draft.regime_highlight ?? null);
		setEvalResult(null);
		setDiagnosticsTab("primary");
		setEditorExpanded(true);
		abortRef.current?.abort();
		abortRef.current = null;
		const origin = draft.origin_snapshot;
		const target = origin["target_regime"];
		setValidationTarget(typeof target === "string" ? toDisplayRegime(target) : "急跌");
		if (original?.market) setAssetClass(original.market);
		else if (origin["asset_class"] === "etf" || origin["asset_class"] === "stock") setAssetClass(origin["asset_class"]);
		if (original?.holdingPeriod) setHoldingPeriod(original.holdingPeriod);
		if (original?.processing) {
			setMask(original.processing.mask);
			setPreprocess(original.processing.preprocess);
			setRegimeDimension(original.processing.dimension);
		}
		setValidationScope(draft.validation_scope);
		setObservationMonth(initialMonth ?? draft.active_month ?? draft.observation_months.at(-1) ?? null);
	}, [initialMonth, initialStudyId, studyDraftQuery.data, original]);

	useEffect(() => {
		if (initialMonth) {
			setObservationMonth(initialMonth);
		}
	}, [initialMonth]);

	const [evalResult, setEvalResult] = useState<FactorEvaluateResult | null>(null);
	const [showPoolIssue, setShowPoolIssue] = useState(false);
	const [errorLocation, setErrorLocation] = useState<DslErrorLocation | null>(null);
	const [correlationResult, setCorrelationResult] = useState<FactorCorrelationResult | null>(null);
	const [correlationError, setCorrelationError] = useState<string | null>(null);
	const [combineResult, setCombineResult] = useState<FactorCombineResult | null>(null);
	const [combineError, setCombineError] = useState<string | null>(null);
	const [scratchpad, setScratchpad] = useState<readonly ScratchpadEntry[]>(() => loadScratchpadHistory());

	const effectiveWindow = useMemo(() => normalizeDateWindow(startDate, endDate), [endDate, startDate]);
	const universeMembersQuery = useUniverseMembers(selectedUniverse?.universeId ?? "", effectiveWindow.end);
	const universeMemberIds = useMemo(
		() => (selectedUniverse && universeMembersQuery.data ? universeMembersQuery.data.map((m) => m.instrumentId) : []),
		[selectedUniverse, universeMembersQuery.data],
	);

	const members = useMemo(
		() => (universeMemberIds.length ? [...universeMemberIds].sort((a, b) => a - b).join(",") : ""),
		[universeMemberIds],
	);
	const memberDigest = useMemberDigest(members);
	const samePool = study && !original?.market && selectedUniverse?.universeId === study.universe_scope;
	const memberIssue =
		samePool && members
			? !original?.memberDigest
				? "缺少原池成员依据"
				: memberDigest === undefined
					? "正在核对原池成员"
					: memberDigest === null
						? "无法核对原池成员"
						: memberDigest !== original.memberDigest
							? "原池成员已变化"
							: null
			: null;
	const studyIssue = independent ? null : (original?.issue ?? memberIssue);

	const dictionaryQuery = useFactorSchemaDictionary();
	const presetsQuery = useFactorPresets();
	const universesQuery = useUniverses();
	useEffect(() => {
		if (!pendingUniverse || universesQuery.isFetching || universesQuery.isError) return;
		const matched = universesQuery.data?.find((u) => u.universeId === pendingUniverse);
		if (matched) {
			setSelectedUniverse(matched);
			setPendingUniverse(null);
		}
	}, [pendingUniverse, universesQuery.data, universesQuery.isFetching, universesQuery.isError]);
	const evaluateMutation = useEvaluateFactorMutation();
	const correlationMutation = useFactorCorrelationMutation();
	const combineMutation = useFactorCombineMutation();
	const [editorExpanded, setEditorExpanded] = useState(true);
	const [longFormulaExpanded, setLongFormulaExpanded] = useState(false);
	const [lastEvalSignature, setLastEvalSignature] = useState<string | null>(null);
	const currentInputSignature = JSON.stringify([
		expression.trim(),
		assetClass,
		holdingPeriod,
		effectiveWindow.start,
		effectiveWindow.end,
		selectedUniverse?.universeId ?? null,
		members,
		mask,
		preprocess,
		regimeDimension,
	]);
	const evalInputsStale =
		evalResult !== null && lastEvalSignature !== null && lastEvalSignature !== currentInputSignature;

	const abortRef = useRef<AbortController | null>(null);
	const corrAbortRef = useRef<AbortController | null>(null);
	const combineAbortRef = useRef<AbortController | null>(null);
	const presetAppliedRef = useRef(false);

	const resolveUniverseConstraint = useCallback((): {
		readonly blockedReason: string | null;
		readonly instrumentIds: readonly number[] | null;
	} => {
		if (initialStudyId && (!studyDraftQuery.data || studyDraftQuery.isError))
			return { blockedReason: "尚未取得指定草稿，无法按原条件评估", instrumentIds: null };
		if (missingRecentId) return { blockedReason: "缺少原池编号，请在资产池中核实并重新选择。", instrumentIds: null };
		if (pendingUniverse)
			return {
				blockedReason: `原资产池 ${pendingUniverse} 尚未匹配，请在资产池中核对截止日成员或另选池试算`,
				instrumentIds: null,
			};
		if (studyIssue) return { blockedReason: `${studyIssue}，已暂停按原条件重算。`, instrumentIds: null };
		if (!selectedUniverse) return { blockedReason: null, instrumentIds: null };
		if (universeMembersQuery.isLoading || universeMembersQuery.isFetching) {
			return {
				blockedReason: `正在按分析截止日 ${effectiveWindow.end} 解析资产池「${selectedUniverse.name}」成员，请稍候重试。`,
				instrumentIds: null,
			};
		}
		if (universeMembersQuery.isError) {
			return {
				blockedReason: `资产池「${selectedUniverse.name}」成员读取失败，请重试。`,
				instrumentIds: null,
			};
		}
		if (universeMemberIds.length === 0) {
			return {
				blockedReason: `资产池「${selectedUniverse.name}」在截止日 ${effectiveWindow.end} 无有效成员（0 只），请更换日期或资产池。`,
				instrumentIds: null,
			};
		}
		return { blockedReason: null, instrumentIds: universeMemberIds };
	}, [
		effectiveWindow.end,
		initialStudyId,
		studyDraftQuery.data,
		studyDraftQuery.isError,
		studyIssue,
		missingRecentId,
		pendingUniverse,
		selectedUniverse,
		universeMemberIds,
		universeMembersQuery.isError,
		universeMembersQuery.isFetching,
		universeMembersQuery.isLoading,
	]);

	const runEvaluation = useCallback(
		(override?: {
			readonly expression?: string;
			readonly assetClass?: AssetClassParam;
			readonly holdingPeriod?: number;
			readonly regimeDimension?: MacroRegimeDimensionParam;
		}) => {
			const expr = (override?.expression ?? expression).trim();
			if (!expr) {
				setErrorLocation({ line: 1, column: 1, message: "请输入因子表达式后再运行评估。", lineText: "" });
				return;
			}
			const universeCheck = resolveUniverseConstraint();
			setShowPoolIssue(Boolean(universeCheck.blockedReason));
			if (universeCheck.blockedReason) {
				setErrorLocation(null);
				return;
			}
			abortRef.current?.abort();
			const controller = new AbortController();
			abortRef.current = controller;
			setErrorLocation(null);
			const nextAsset = override?.assetClass ?? assetClass;
			const nextHorizon = override?.holdingPeriod ?? holdingPeriod;
			const nextRegimeDimension = override?.regimeDimension ?? regimeDimension;
			const reqUniverseId = selectedUniverse?.universeId ?? null;
			const reqMask = mask;
			const reqPreprocess = preprocess;
			const { start: windowStart, end: windowEnd } = normalizeDateWindow(startDate, endDate);

			evaluateMutation.mutate(
				{
					input: {
						expression: expr,
						startDate: windowStart,
						endDate: windowEnd,
						asOfDate: null,
						assetClass: nextAsset,
						holdingPeriod: nextHorizon,
						regimeDimension: nextRegimeDimension,
						instrumentIds: universeCheck.instrumentIds,
						mask,
						preprocess,
					},
					signal: controller.signal,
				},
				{
					onSuccess: (res) => {
						if (abortRef.current !== controller) return;
						setAblationActive(false);
						setAblationResult(null);
						setExcludedMonths([]);
						setPinnedMonth(null);
						setEvaluationId((id) => id + 1);
						setLongFormulaExpanded(false);
						setEvalResult(res);
						setErrorLocation(null);
						setLastEvalSignature(
							JSON.stringify([
								expr.trim(),
								nextAsset,
								nextHorizon,
								windowStart,
								windowEnd,
								reqUniverseId,
								members,
								reqMask,
								reqPreprocess,
								nextRegimeDimension,
							]),
						);
						setEditorExpanded(false);
						const entry: ScratchpadEntry = {
							id: `${Date.now()}-${crypto.randomUUID().slice(0, 8)}`,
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
							href: `/research/factors?tab=${bottomTab}&resume=1`,
							dateRange: `${windowStart} → ${windowEnd}`,
							pinnedDate: res.latestDate,
							baselineLabel: "扣费净超额",
							variantLabel: "纯多头超额",
							dates: res.dates.slice(-40),
							baselineValues: res.longOnlyNetExcessNav.slice(-40),
							variantValues: res.longOnlyExcessNav.slice(-40),
							factorResumeContext: {
								expression: res.expression,
								assetClass: nextAsset,
								startDate: windowStart,
								endDate: windowEnd,
								holdingPeriod: nextHorizon,
								universeId: selectedUniverse?.universeId ?? null,
								universeName: selectedUniverse?.name ?? null,
								bottomTab,
								summary: {
									meanRankIc: res.meanRankIc,
									icIr: res.icIr,
									longOnlyNetExcessAnnual: res.longOnlyNetExcessAnnual,
									avgTopTurnover: res.avgTopTurnover,
									latestDate: res.latestDate,
								},
							},
						});
						setResumedContext(null);
					},
					onError: (err) => {
						if (abortRef.current !== controller) return;
						if (err instanceof DOMException && err.name === "AbortError") return;
						setErrorLocation(parseDslErrorLocation(err, expr));
					},
				},
			);
		},
		[
			assetClass,
			bottomTab,
			endDate,
			evaluateMutation,
			expression,
			holdingPeriod,
			members,
			mask,
			preprocess,
			regimeDimension,
			resolveUniverseConstraint,
			selectedUniverse?.name,
			selectedUniverse?.universeId,
			startDate,
		],
	);

	// Apply initialPreset once presets load
	useEffect(() => {
		if (initialStudyId || !initialPreset || presetAppliedRef.current || !presetsQuery.data) return;
		const matched = presetsQuery.data.find((p) => p.presetId === initialPreset);
		if (!matched) return;
		presetAppliedRef.current = true;
		setExpression(matched.expression);
		setAssetClass(matched.assetClass);
		setHoldingPeriod(matched.holdingPeriod);
	}, [initialStudyId, initialPreset, presetsQuery.data]);

	useEffect(
		() => () => {
			abortRef.current?.abort();
			corrAbortRef.current?.abort();
			combineAbortRef.current?.abort();
		},
		[],
	);

	// Strictly filter correlation/combiner candidates to active assetClass so etf.* never collides with stock panels
	const candidateFactors = useMemo(() => {
		const seen = new Map<string, { readonly name: string; readonly expression: string }>();
		const currentExpr = expression.trim();
		if (currentExpr) {
			seen.set("current_factor", { name: "current_factor", expression: currentExpr });
		}
		for (const preset of presetsQuery.data ?? []) {
			if (preset.assetClass !== assetClass) continue;
			if (!seen.has(preset.presetId)) {
				seen.set(preset.presetId, { name: preset.presetId, expression: preset.expression });
			}
		}
		for (const item of scratchpad) {
			if (item.assetClass !== assetClass) continue;
			const key = `draft_${item.id.slice(-4)}`;
			if (!seen.has(key) && item.expression !== currentExpr) {
				seen.set(key, { name: key, expression: item.expression });
			}
			if (seen.size >= 8) break;
		}
		return [...seen.values()].slice(0, 8);
	}, [assetClass, expression, presetsQuery.data, scratchpad]);

	const handleRunCorrelation = useCallback(
		(factors: readonly { readonly name: string; readonly expression: string }[]) => {
			const universeCheck = resolveUniverseConstraint();
			if (universeCheck.blockedReason) {
				setCorrelationError(universeCheck.blockedReason);
				return;
			}
			corrAbortRef.current?.abort();
			const controller = new AbortController();
			corrAbortRef.current = controller;
			setCorrelationError(null);
			const { start: windowStart, end: windowEnd } = normalizeDateWindow(startDate, endDate);
			correlationMutation.mutate(
				{
					input: {
						factors,
						startDate: windowStart,
						endDate: windowEnd,
						asOfDate: null,
						assetClass,
						instrumentIds: universeCheck.instrumentIds,
						mask,
						preprocess,
					},
					signal: controller.signal,
				},
				{
					onSuccess: (res) => {
						if (corrAbortRef.current !== controller) return;
						setCorrelationResult(res);
						setCorrelationError(null);
					},
					onError: (err) => {
						if (corrAbortRef.current !== controller) return;
						if (err instanceof DOMException && err.name === "AbortError") return;
						setCorrelationError(describeApiError(err, "相关性计算失败"));
					},
				},
			);
		},
		[assetClass, correlationMutation, endDate, mask, preprocess, resolveUniverseConstraint, startDate],
	);

	const handleRunCombine = useCallback(
		(factors: readonly { readonly name: string; readonly expression: string }[], method: CombineMethodParam) => {
			const universeCheck = resolveUniverseConstraint();
			if (universeCheck.blockedReason) {
				setCombineError(universeCheck.blockedReason);
				return;
			}
			combineAbortRef.current?.abort();
			const controller = new AbortController();
			combineAbortRef.current = controller;
			setCombineError(null);
			const { start: windowStart, end: windowEnd } = normalizeDateWindow(startDate, endDate);
			combineMutation.mutate(
				{
					input: {
						factors,
						startDate: windowStart,
						endDate: windowEnd,
						asOfDate: null,
						method,
						assetClass,
						holdingPeriod,
						instrumentIds: universeCheck.instrumentIds,
						mask,
						preprocess,
					},
					signal: controller.signal,
				},
				{
					onSuccess: (res) => {
						if (combineAbortRef.current !== controller) return;
						setCombineResult(res);
						setCombineError(null);
					},
					onError: (err) => {
						if (combineAbortRef.current !== controller) return;
						if (err instanceof DOMException && err.name === "AbortError") return;
						setCombineError(describeApiError(err, "合成失败"));
					},
				},
			);
		},
		[assetClass, combineMutation, endDate, holdingPeriod, mask, preprocess, resolveUniverseConstraint, startDate],
	);

	const handleSendBlock2Draft = useCallback(
		(draft: StrategyBlock2Draft) => {
			saveStrategyBlock2Draft(draft);
			void navigate({ to: "/research/strategies" });
		},
		[navigate],
	);

	const activeMaskCount = useMemo(() => {
		let count = 0;
		if (mask.excludeSt) count += 1;
		if (mask.excludeSuspended) count += 1;
		if (mask.excludeOneWordLimit) count += 1;
		if (mask.excludeRecentUnlock30d) count += 1;
		if (mask.excludeRecentHolderReduce30d) count += 1;
		if (mask.excludeRecentEarningsLoss30d) count += 1;
		if (mask.minListingDays > 0) count += 1;
		if (mask.minAdv20d > 0) count += 1;
		return count;
	}, [mask]);

	const poolIssue = showPoolIssue ? resolveUniverseConstraint().blockedReason : null;
	return (
		<div
			data-testid="factor-lab-page"
			data-info-level="l1"
			data-info-unit="factor-lab-v2"
			className="flex min-h-full flex-col bg-(--surface-panel-base)"
		>
			<header className="flex min-h-[52px] shrink-0 flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-2">
				<div className="flex min-w-0 items-baseline gap-2.5">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">因子实验室</h1>
					<span className="hidden truncate text-xs text-(--text-tertiary) xl:inline">
						{evalResult
							? `依赖 ${evalResult.dependencies.join(", ") || "—"} · 回看 ${evalResult.lookback}d · 最新截面 ${evalResult.latestDate ?? "—"}`
							: "Polars 内存跨表评估 · PIT 可交易池掩码 · 多维 Regime 诊断"}
					</span>
				</div>
				<div className="flex shrink-0 flex-wrap items-center gap-1.5">
					<FilterDrawerTrigger
						label={`掩码(${activeMaskCount}) · 预处理`}
						active={maskBarOpen}
						onClick={() => setMaskBarOpen((v) => !v)}
						testId="factor-mask-preprocess-trigger"
					/>
					<Button
						type="button"
						size="xs"
						variant={openResearchOpen ? "default" : "outline"}
						data-testid="factor-open-research-toggle"
						onClick={() => setOpenResearchOpen((v) => !v)}
					>
						自定义因子 / 外部信号
					</Button>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="factor-header-falsified-btn"
						onClick={() => setFalsifiedArchiveOpen(true)}
					>
						证伪档案库
					</Button>
					{evalResult && !evalInputsStale && (
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="factor-export-csv-btn"
							onClick={() => {
								const csv = buildFactorEvaluationCsv(evalResult);
								const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
								const url = URL.createObjectURL(blob);
								const a = document.createElement("a");
								a.href = url;
								a.download = `ditto-factor-ic-${effectiveWindow.end}.csv`;
								a.click();
								URL.revokeObjectURL(url);
							}}
						>
							导出 IC CSV
						</Button>
					)}
					<Button
						type="button"
						size="xs"
						variant="default"
						data-testid="factor-promote-strategy-btn"
						onClick={() =>
							handleSendBlock2Draft({
								combineMethod: "equal_weight",
								assetClass,
								factors: [{ name: initialPreset ?? "custom_factor", expression, weight: 1 }],
								holdingPeriod,
								compositeExpression: expression,
							})
						}
					>
						转为新策略草稿
					</Button>
				</div>
			</header>

			<HistoricalIndependentBanner isHistorical={isHistoricalMode} asOfDate={effectiveClockCutoff} />

			{poolIssue && (
				<p role="alert" data-testid="factor-pool-issue" className="px-4 py-1 text-sm text-(--status-warn-fg)">
					{poolIssue}
				</p>
			)}
			{pendingUniverse && !showPoolIssue && (
				<p role="status" className="px-4 py-1 text-xs">
					原资产池 {pendingUniverse} 尚未匹配。保留原记录，请在资产池中核对截止日成员。
				</p>
			)}
			{study && !evalResult && <StudyMonthTable draft={study} month={observationMonth} onMonth={setObservationMonth} />}
			{study && (
				<div className="px-4 py-1 text-xs text-(--text-secondary)">
					{evalResult && <p>独立试算，未应用到原策略 · {originalStudyLabel(study)}</p>}
					{!evalResult &&
						samePool &&
						members &&
						!memberIssue &&
						!universeMembersQuery.isFetching &&
						!universeMembersQuery.isError && <p>原池成员已核对 · {universeMemberIds.length} 只</p>}
					{studyIssue && !pendingUniverse && (
						<p role="status">
							{studyIssue}，保留原判断。请在策略库核对来源或检查当前参数后另行试算。{" "}
							{memberDigest !== undefined && (
								<Button type="button" size="xs" variant="outline" onClick={() => setIndependent(true)}>
									改用当前参数独立试算
								</Button>
							)}
						</p>
					)}
					{!evalResult && !pendingUniverse && !studyIssue && <p>重算按当前数据独立试算，不修改已保存的研究与策略。</p>}
				</div>
			)}
			{initialStudyId && studyDraftQuery.isError && (
				<p role="alert">
					指定研究草稿读取失败，请从策略库重新核对。
					<Button size="xs" type="button" onClick={() => void studyDraftQuery.refetch()}>
						重试
					</Button>
				</p>
			)}
			{openResearchOpen && (
				<div className="border-b border-(--border-subtle) px-4 py-3">
					<FactorOpenResearchPanel
						currentExpression={expression}
						assetClass={assetClass}
						evalResult={evalInputsStale ? null : evalResult}
						stale={evalInputsStale}
						legacyScratchpad={scratchpad}
						onLoadExpression={(expr, nextAsset) => {
							setExpression(expr);
							setAssetClass(nextAsset);
						}}
						onInsertSnippet={(snippet) => setExpression(snippet)}
					/>
				</div>
			)}

			{evalResult && !editorExpanded ? (
				<div
					data-testid="factor-collapsed-summary-bar"
					className={`flex ${longFormulaExpanded ? "min-h-14 py-2" : "h-14 overflow-hidden"} shrink-0 flex-nowrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-4 text-sm`}
				>
					<div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
						<button
							type="button"
							onClick={() => setLongFormulaExpanded((v) => !v)}
							className={`min-w-0 font-data font-medium text-(--text-primary) text-left hover:underline ${
								longFormulaExpanded ? "break-all" : "max-w-[42vw] truncate"
							}`}
							title={expression}
						>
							{expression}
						</button>
						<span className="text-xs text-(--text-secondary)">
							{selectedUniverse ? selectedUniverse.name : assetClass === "etf" ? "ETF 池" : "A 股全市场"} ·{" "}
							{effectiveWindow.start} ~ {effectiveWindow.end} · H={holdingPeriod}d
							{!evalInputsStale &&
								evalResult.holdingPeriod !== holdingPeriod &&
								` · 实际 ${evalResult.holdingPeriod} 交易日`}
						</span>
						{evalInputsStale && (
							<span
								data-testid="factor-stale-inputs-badge"
								className="rounded-(--radius-2) bg-(--status-warn-bg) px-1.5 py-0.5 text-xs font-medium text-(--status-warn-fg)"
							>
								输入已变更，结果待重算
							</span>
						)}
					</div>
					<div className="flex shrink-0 items-center gap-1.5">
						<div className="inline-flex items-center gap-0.5 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) p-0.5">
							{([1, 5, 10, 20] as const).map((h) => (
								<button
									key={h}
									type="button"
									aria-pressed={holdingPeriod === h}
									data-testid={`factor-horizon-btn-${h}`}
									onClick={() => {
										setHoldingPeriod(h);
										persistEditorDraft({ holdingPeriod: h });
										runEvaluation({ holdingPeriod: h });
									}}
									className={`h-6 rounded-(--radius-2) px-1.5 font-data text-xs transition-colors ${
										holdingPeriod === h
											? "bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
											: "text-(--text-secondary) hover:text-(--text-primary)"
									}`}
								>
									{h}d
								</button>
							))}
						</div>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="factor-expand-editor-btn"
							onClick={() => setEditorExpanded(true)}
						>
							展开编辑
						</Button>
						<Button
							type="button"
							size="xs"
							variant="default"
							onClick={() => {
								runEvaluation();
							}}
						>
							{evaluateMutation.isPending ? "评估中…" : "重新评估"}
						</Button>
					</div>
				</div>
			) : (
				<div>
					{evalResult && (
						<div className="flex items-center justify-end border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-1">
							<Button
								type="button"
								size="xs"
								variant="ghost"
								data-testid="factor-collapse-editor-btn"
								onClick={() => setEditorExpanded(false)}
							>
								收起编辑器
							</Button>
						</div>
					)}
					<FactorDslEditor
						expression={expression}
						onExpressionChange={(next) => {
							setExpression(next);
							persistEditorDraft({ expression: next });
						}}
						initialSelection={savedEditorDraft?.selection ?? null}
						onSelectionChange={(sel) => {
							persistEditorDraft({ selection: sel });
						}}
						assetClass={assetClass}
						onAssetClassChange={(next) => {
							setAssetClass(next);
							persistEditorDraft({ assetClass: next });
						}}
						holdingPeriod={holdingPeriod}
						onHoldingPeriodChange={(h) => {
							setHoldingPeriod(h);
							persistEditorDraft({ holdingPeriod: h });
							if (evalResult) runEvaluation({ holdingPeriod: h });
						}}
						startDate={startDate}
						endDate={endDate}
						onStartDateChange={(next) => {
							setStartDate(next);
							persistEditorDraft({ startDate: next });
						}}
						onEndDateChange={(next) => {
							setEndDate(next);
							persistEditorDraft({ endDate: next });
						}}
						clockAsOfDate={effectiveClockCutoff}
						presets={presetsQuery.data ?? []}
						dictionary={dictionaryQuery.data}
						activeUniverseLabel={
							selectedUniverse
								? `${selectedUniverse.name} (${universeMembersQuery.isLoading ? "…" : universeMemberIds.length})`
								: pendingUniverse
									? `原池待核 · ${pendingUniverse}`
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
				</div>
			)}

			{maskBarOpen && (
				<div className="border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-2.5">
					<FactorMaskPreprocessBar
						mask={mask}
						onMaskChange={(next) => {
							setMask(next);
							persistEditorDraft({ mask: next });
						}}
						preprocess={preprocess}
						onPreprocessChange={(next) => {
							setPreprocess(next);
							persistEditorDraft({ preprocess: next });
						}}
						maskSummary={evalResult?.maskSummary ?? null}
					/>
				</div>
			)}

			{resumedContext && !evalResult && (
				<section
					data-testid="factor-lab-resumed-banner"
					className="flex flex-wrap items-center justify-between gap-3 rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-2) px-3 py-2.5 text-xs text-(--color-foreground)"
				>
					<div className="min-w-0 space-y-1">
						<div className="flex flex-wrap items-center gap-2">
							<span className="font-semibold">已恢复上次因子研究上下文</span>
							<span className="font-data text-(--color-foreground-secondary)">
								区间 {resumedContext.startDate} → {resumedContext.endDate} ·{" "}
								{resumedContext.assetClass === "etf" ? "ETF" : "A股"} · 持有 {resumedContext.holdingPeriod}d
								{resumedContext.universeName ? ` · 资产池：${resumedContext.universeName}` : ""}
							</span>
						</div>
						<p className="truncate font-data text-(--color-foreground-secondary)">公式：{resumedContext.expression}</p>
						<p>上次摘要未保存完整的成员与预处理依据，试算使用当前数据。</p>
						{resumedContext.summary && (
							<div className="flex flex-wrap gap-3 font-data text-(--color-foreground-secondary) tabular-nums">
								<span>
									上次 Rank IC：
									{resumedContext.summary.meanRankIc !== null ? resumedContext.summary.meanRankIc.toFixed(3) : "—"}
								</span>
								<span>ICIR：{resumedContext.summary.icIr !== null ? resumedContext.summary.icIr.toFixed(2) : "—"}</span>
								<span>
									扣费年化超额：
									{resumedContext.summary.longOnlyNetExcessAnnual !== null
										? `${(resumedContext.summary.longOnlyNetExcessAnnual * 100).toFixed(1)}%`
										: "—"}
								</span>
								{resumedContext.summary.latestDate && <span>截面日：{resumedContext.summary.latestDate}</span>}
							</div>
						)}
					</div>
					<div className="flex shrink-0 items-center gap-2">
						<button
							type="button"
							data-testid="factor-lab-resumed-rerun-btn"
							onClick={() => runEvaluation()}
							className="rounded-(--radius-sm) bg-(--action-primary-bg) px-2.5 py-1 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
						>
							按当前参数独立试算
						</button>
						<button
							type="button"
							onClick={() => setResumedContext(null)}
							className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground-secondary)"
						>
							收起
						</button>
					</div>
				</section>
			)}

			{evalResult && evalInputsStale ? (
				<p role="status" className="density-panel-padding text-sm text-(--text-secondary)">
					评估条件已变化。重新评估后可查看月点、验证范围与压力结果。
				</p>
			) : evalResult ? (
				<FactorQuadrantDiagnostics
					key={evaluationId}
					excludedMonths={excludedMonths}
					toggleExclusion={toggleExclusion}
					pinnedMonth={pinnedMonth}
					setPinnedMonth={setPinnedMonth}
					diagnosticsTab={diagnosticsTab}
					onDiagnosticsTabChange={setDiagnosticsTab}
					validationTarget={validationTarget}
					onValidationTargetChange={setValidationTarget}
					result={evalResult}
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
					correlationError={correlationError}
					onRunCorrelation={handleRunCorrelation}
					combineResult={combineResult}
					combinePending={combineMutation.isPending}
					combineError={combineError}
					onRunCombine={handleRunCombine}
					onSendBlock2Draft={handleSendBlock2Draft}
					{...(onOpenQuickChart ? { onOpenQuickChart } : {})}
					presetKey={initialPreset ?? studyDraftQuery.data?.preset_key ?? "custom-factor"}
					assetClass={assetClass}
					processing={{ mask, preprocess, regime_dimension: regimeDimension, member_digest: memberDigest ?? null }}
					universeScope={selectedUniverse?.universeId ?? (assetClass === "etf" ? "all_etf" : "all_stock")}
					startDate={effectiveWindow.start}
					endDate={effectiveWindow.end}
					regimeHighlight={regimeHighlight}
					onRegimeHighlightChange={setRegimeHighlight}
					observationMonth={observationMonth}
					onObservationMonthChange={setObservationMonth}
					autoFocusTargetMonth={initialMonth ?? null}
					validationScope={validationScope}
					onValidationScopeChange={setValidationScope}
					ablationActive={ablationActive}
					ablationResult={ablationResult}
					onAblationChange={(active, data) => {
						setAblationActive(active);
						setAblationResult(data);
					}}
					onOpenFalsifiedArchive={() => setFalsifiedArchiveOpen(true)}
					onNavigateToStrategyLibrary={() => {
						void navigate({ to: "/research/strategies" });
					}}
					regimeDimension={regimeDimension}
					onRegimeDimensionChange={(nextDim) => {
						setRegimeDimension(nextDim);
						runEvaluation({ regimeDimension: nextDim });
					}}
				/>
			) : initialStudyId ? null : (
				<section
					data-testid="factor-lab-empty-state"
					className="flex flex-1 flex-col items-center justify-center gap-3 px-6 py-12 text-center"
				>
					<p className="text-sm font-medium text-(--text-primary)">
						选择上方任一内置经典配方，或在编辑器中按 ⌘Enter 即时运行内存因子评估
					</p>
					<p className="max-w-xl text-xs text-(--text-secondary)">
						无需提前物化快照或填写 Snapshot ID；将同步产出 IC / 滚动 IR、多期秩衰减、A 股纯多头净超额、宏观 Regime
						热图及截面 Top 20 实票。
					</p>
					<Button type="button" size="sm" variant="default" onClick={() => runEvaluation()}>
						立即评估当前配方
					</Button>
				</section>
			)}

			{isHistoricalMode || notesOpen ? (
				<PrivateResearchNotesPanel
					snapshotAsOfDate={effectiveClockCutoff ?? effectiveWindow.end}
					subjectType="factor"
					subjectId={initialStudyId ?? initialPreset ?? "active-factor"}
					isHistoricalMode={isHistoricalMode}
					title="因子私人研究手记（绑定快照日）"
				/>
			) : (
				<div className="flex items-center justify-between rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) px-3 py-2 text-xs">
					<span className="text-(--text-secondary)">私人研究手记（绑定快照日 {effectiveWindow.end}）</span>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="factor-private-notes-toggle"
						onClick={() => setNotesOpen(true)}
					>
						展开私人手记
					</Button>
				</div>
			)}

			<FactorFalsifiedArchiveDrawer
				open={falsifiedArchiveOpen}
				onOpenChange={setFalsifiedArchiveOpen}
				currentFormula={expression}
				currentUniverse={
					selectedUniverse?.universeId ?? pendingUniverse ?? (assetClass === "etf" ? "all_etf" : "all_stock")
				}
			/>

			<FactorUniverseDrawer
				open={universeDrawerOpen}
				onOpenChange={setUniverseDrawerOpen}
				selectedUniverseId={selectedUniverse?.universeId ?? null}
				asOfDate={effectiveClockCutoff ?? effectiveWindow.end}
				onSelectUniverse={(universe) => {
					setPendingUniverse(null);
					setSelectedUniverse(universe);
				}}
			/>

			<FactorCatalogDrawer
				open={catalogDrawerOpen}
				onOpenChange={setCatalogDrawerOpen}
				onDeriveFactor={(item: FactorCatalogItem) => {
					if (item.expression) {
						setExpression(item.expression);
						if (item.lanes.includes("etf") && !item.lanes.includes("stock")) {
							setAssetClass("etf");
						}
						setErrorLocation(null);
						return;
					}
					const matchedPreset = (presetsQuery.data ?? []).find((p) => p.presetId === item.factorId);
					if (matchedPreset) {
						setExpression(matchedPreset.expression);
						setAssetClass(matchedPreset.assetClass);
						setHoldingPeriod(matchedPreset.holdingPeriod);
						setErrorLocation(null);
						return;
					}
					setErrorLocation({
						line: 1,
						column: 1,
						message: `因子 ${item.factorId} 未声明跨表 DSL 表达式；请在左侧字典选择 eq.*/etf.*/fin.*/macro.* 字段编写表达式。`,
						lineText: expression.split("\n")[0] ?? "",
					});
				}}
			/>
		</div>
	);
}
