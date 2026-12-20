import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import type { MouseEvent as ReactMouseEvent, ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchLiveMicrostructure, type LiveMicrostructureItemResponse } from "@/api/intraday";
import {
	type BatchSignalItemRequest,
	type BatchSimulateResponse,
	batchSimulateSignals,
	formatPlanProgressShort,
	previewSignalVeto,
	type SignalPlanDetailResponse,
	signalPlanKeys,
	unvetoSignalPlan,
	type VetoPreviewModeLiteral,
	type VetoPreviewResponse,
	vetoSignalPlan,
} from "@/api/signal-plans";
import {
	AuctionPrecheckBadge,
	computeLocalPreTrade1R,
	DittoTable,
	type DittoTableColumn,
	OrderBookDepthLadder,
	type PreTrade1RApplyPayload,
	type PreTrade1RCalcInput,
	PreTrade1RCalculator,
	type PreTrade1RServerResult,
	TriStateDecisionGlyph,
} from "@/components/data";
import { Button } from "@/components/ui/button";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { useLiveMicrostructure, useLiveQuotes } from "@/hooks/use-live-quotes";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
import { shanghaiTodayIso } from "@/lib/format-market";
import { fetchManualAccountLedger, fetchManualAccounts, recordManualAccountEvent } from "../api/manual-accounts";
import { fetchPaperAccounts } from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	fetchSignalVetoes,
	fetchTodaySignals,
	type PreOpenCheckItemResponse,
	type PreOpenCheckResponse,
	recordSignalVeto,
	runSignalsPreOpenCheck,
	signalsV2Keys,
	sizePreTrade1R,
	type TodaySignalRowResponse,
} from "../api/signals-v2";
import { downloadTextBlob } from "../lib/download";
import {
	formatOrderBasketCsv,
	ORDER_BASKET_FORMAT_OPTIONS,
	type OrderBasketFormat,
	type OrderBasketRowInput,
} from "../lib/order-basket-export";
import { SignalBatchSimulationPanel } from "./signal-batch-simulation-panel";
import { SignalPlanExecutionPanel } from "./signal-plan-execution-panel";

type SignalsLayoutPreset = "62/38" | "48/52" | "59/41";

const LAYOUT_PRESETS: readonly {
	readonly id: SignalsLayoutPreset;
	readonly label: string;
	readonly gridClass: string;
}[] = [
	{ id: "62/38", label: "62/38 队列优先", gridClass: "xl:grid-cols-[62fr_38fr]" },
	{ id: "48/52", label: "48/52 试算展开", gridClass: "xl:grid-cols-[48fr_52fr]" },
	{ id: "59/41", label: "59/41 均衡审阅", gridClass: "xl:grid-cols-[59fr_41fr]" },
];

export interface SignalsQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: {
		readonly instrumentId: number;
		readonly ticker: string;
		readonly name: string;
		readonly observeDate?: string | null;
	} | null;
	readonly onClose: () => void;
	readonly returnFocusEl: HTMLElement | null;
}

export interface SignalsPageProps {
	readonly renderQuickChartSplit?: ((props: SignalsQuickChartSlotProps) => ReactNode) | undefined;
}

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5 font-data text-sm text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

const VETO_REASONS: readonly { readonly code: string; readonly label: string }[] = [
	{ code: "ICT_LiquiditySweep", label: "ICT 流动性猎杀 / 假突破" },
	{ code: "ICT_FVG_Unfilled", label: "ICT FVG 未回补，盈亏比不足" },
	{ code: "Wyckoff_UTAD", label: "威科夫派发 / UTAD 顶部结构" },
	{ code: "PA_Resistance_Rejection", label: "PA 关键阻力位受阻" },
	{ code: "Discipline_ChaseHigh", label: "违纪规避：短线偏离过大不追高" },
	{ code: "Minefield_Event", label: "排雷规避：解禁/减持/公告风险" },
];

const PRESET_TRADE_TAGS = [
	"ICT_FVG",
	"ICT_LiquiditySweep",
	"Wyckoff_Spring",
	"Wyckoff_UTAD",
	"PA_BOS_Retest",
	"违纪_追高",
] as const;

function mintFillIdempotencyKey(signalId: string): string {
	return `signal-fill:${signalId}:${crypto.randomUUID()}`;
}

function fmtPct(fraction: number): string {
	const val = fraction * 100;
	return `${val >= 0 ? "+" : "−"}${Math.abs(val).toFixed(1)}%`;
}

const DEFAULT_1R_CAPITAL = 250_000;
const DEFAULT_1R_RISK_PCT = 1.0;
const DEFAULT_1R_STOP_RATIO = 0.92;
const DEFAULT_1R_TARGET_RATIO = 1.18;

interface SignalPlanParams {
	readonly entry: string;
	readonly stop: string;
	readonly target: string;
}

function defaultPlanForSignal(row: TodaySignalRowResponse): SignalPlanParams {
	const refPrice = row.reference_price > 0 ? row.reference_price : 10;
	return {
		entry: String(refPrice),
		stop: String(Number((refPrice * DEFAULT_1R_STOP_RATIO).toFixed(2))),
		target: String(Number((refPrice * DEFAULT_1R_TARGET_RATIO).toFixed(2))),
	};
}

function makeFillDraftKey(accountId: string, signalDate: string, instrumentId: number, signalId: string): string {
	return `${accountId}|${signalDate}|${instrumentId}|${signalId}`;
}

interface ManualFillDraft {
	readonly draftKey: string;
	readonly accountId: string;
	readonly accountName: string;
	readonly signalDate: string;
	readonly row: TodaySignalRowResponse;
	readonly side: "buy" | "sell";
	readonly idempotencyKey: string;
	readonly plannedQuantity: number;
	readonly plannedEntrySnapshot: number;
	readonly plannedRisk1rSnapshot: number;
	readonly quantity: string;
	readonly price: string;
	readonly fees: string;
	readonly tradeDate: string;
	readonly executedAt: string;
	readonly plannedEntry: string;
	readonly plannedStop: string;
	readonly plannedTarget: string;
	readonly risk1r: string;
	readonly tags: readonly string[];
	readonly note: string;
}

interface VetoDraft {
	readonly accountId: string;
	readonly signalDate: string;
	readonly row: TodaySignalRowResponse;
	readonly reasonCode: string;
	readonly tags: readonly string[];
	readonly note: string;
}

export function SignalsPage({ renderQuickChartSplit }: SignalsPageProps = {}) {
	const queryClient = useQueryClient();
	const router = useRouter({ warn: false });
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const isHistoricalReadOnly = clockMode === "historical";

	const [signalDate, setSignalDate] = useState(() =>
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? shanghaiTodayIso()),
	);
	const [manualAccountId, setManualAccountId] = useState("");
	const [paperAccountId, setPaperAccountId] = useState("");
	const [selectedSignalId, setSelectedSignalId] = useState<string | null>(null);
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);
	const [serverSizeResult, setServerSizeResult] = useState<PreTrade1RServerResult | null>(null);
	const sizeRequestSeqRef = useRef(0);
	const selectedSignalIdRef = useRef<string | null>(null);
	const [fillDraft, setFillDraft] = useState<ManualFillDraft | null>(null);
	const [vetoDraft, setVetoDraft] = useState<VetoDraft | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error"; readonly text: string } | null>(null);
	const [capitalOverride, setCapitalOverride] = useState<{ readonly accountId: string; readonly value: string } | null>(
		null,
	);
	const [riskPctStr, setRiskPctStr] = useState(String(DEFAULT_1R_RISK_PCT));
	const [signalPlanEdits, setSignalPlanEdits] = useState<Record<string, SignalPlanParams>>({});
	const [standalonePlan, setStandalonePlan] = useState<SignalPlanParams>({
		entry: "10",
		stop: "9.2",
		target: "11.8",
	});
	const [standaloneCalcOpen, setStandaloneCalcOpen] = useState(false);
	const [preOpenResult, setPreOpenResult] = useState<PreOpenCheckResponse | null>(null);
	const [checkedMicrostructure, setCheckedMicrostructure] = useState<LiveMicrostructureItemResponse | null>(null);
	const [layoutPreset, setLayoutPreset] = useState<SignalsLayoutPreset>("62/38");
	const [basketFormat, setBasketFormat] = useState<OrderBasketFormat>("qmt");
	const [batchSelectedIds, setBatchSelectedIds] = useState<readonly string[]>([]);
	const [batchRevision, setBatchRevision] = useState(0);
	const [batchSimResult, setBatchSimResult] = useState<BatchSimulateResponse | null>(null);
	const [vetoPreviewResult, setVetoPreviewResult] = useState<VetoPreviewResponse | null>(null);
	const [vetoRestoreMap, setVetoRestoreMap] = useState<
		Readonly<Record<string, { readonly wasInBatch: boolean; readonly revision: number }>>
	>({});
	const [locallyVetoedSignalIds, setLocallyVetoedSignalIds] = useState<readonly string[]>([]);
	const calcSectionRef = useRef<HTMLDivElement | null>(null);

	// React immediately to global QueryClock mode/date changes: clamp date & drop out-of-range drafts/selections
	const prevClockSigRef = useRef(`${clockMode}|${clockAsOfDate ?? ""}`);
	useEffect(() => {
		const nextSig = `${clockMode}|${clockAsOfDate ?? ""}`;
		if (nextSig === prevClockSigRef.current) return;
		prevClockSigRef.current = nextSig;
		setFillDraft(null);
		setVetoDraft(null);
		setServerSizeResult(null);
		setSelectedSignalId(null);
		setQuickChartOpen(false);
		setPreOpenResult(null);
		setCheckedMicrostructure(null);
		if (clockMode === "historical" && clockAsOfDate) {
			setSignalDate(clockAsOfDate);
		} else if (clockMode === "live" && clockLiveDate) {
			setSignalDate(clockLiveDate);
		}
	}, [clockMode, clockAsOfDate, clockLiveDate]);

	const updateFillDraft = (
		patch: Partial<
			Omit<
				ManualFillDraft,
				| "draftKey"
				| "accountId"
				| "accountName"
				| "signalDate"
				| "row"
				| "idempotencyKey"
				| "plannedQuantity"
				| "plannedEntrySnapshot"
				| "plannedRisk1rSnapshot"
			>
		>,
	) => {
		setFillDraft((prev) =>
			prev
				? {
						...prev,
						...patch,
						idempotencyKey: mintFillIdempotencyKey(prev.row.signal_id),
					}
				: null,
		);
	};

	const manualAccountsQuery = useQuery({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: fetchManualAccounts,
	});
	const paperAccountsQuery = useQuery({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
	});

	const effectiveManualId = manualAccountId || manualAccountsQuery.data?.[0]?.account_id || "";
	const activeManualAccountName = useMemo(() => {
		const matched = (manualAccountsQuery.data ?? []).find((acc) => acc.account_id === effectiveManualId);
		return matched?.account_name ?? (effectiveManualId || "未选择 Manual 账户");
	}, [effectiveManualId, manualAccountsQuery.data]);
	const effectivePaperId = paperAccountId || paperAccountsQuery.data?.[0]?.account_id || "";

	// Pull real Manual account equity as single default capital source for 1R sizing
	const manualLedgerQuery = useQuery({
		queryKey: ["signals-manual-equity", effectiveManualId, signalDate],
		queryFn: () => fetchManualAccountLedger(effectiveManualId, signalDate),
		enabled: Boolean(effectiveManualId && signalDate),
		retry: false,
	});

	const effectiveCapitalStr = useMemo(() => {
		if (capitalOverride && capitalOverride.accountId === effectiveManualId) {
			return capitalOverride.value;
		}
		const ledgerEquity = Number(manualLedgerQuery.data?.snapshot.total_value ?? 0);
		if (Number.isFinite(ledgerEquity) && ledgerEquity > 0) {
			return String(Math.round(ledgerEquity));
		}
		return String(DEFAULT_1R_CAPITAL);
	}, [capitalOverride, effectiveManualId, manualLedgerQuery.data]);

	// Fail-closed draft isolation: clear draft immediately if bound account or date drifts
	useEffect(() => {
		if (fillDraft && (fillDraft.accountId !== effectiveManualId || fillDraft.signalDate !== signalDate)) {
			setFillDraft(null);
			setFeedback({ kind: "ok", text: "目标 Manual 账户或信号日已变更，原录单草稿已自动清空隔离。" });
		}
		if (vetoDraft && (vetoDraft.accountId !== effectiveManualId || vetoDraft.signalDate !== signalDate)) {
			setVetoDraft(null);
		}
	}, [effectiveManualId, fillDraft, signalDate, vetoDraft]);

	const signalsQuery = useQuery({
		queryKey: [
			...signalsV2Keys.today({
				signalDate,
				manualAccountId: effectiveManualId || undefined,
				paperAccountId: effectivePaperId || undefined,
			}),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () =>
			fetchTodaySignals({
				signalDate,
				manualAccountId: effectiveManualId || undefined,
				paperAccountId: effectivePaperId || undefined,
			}),
		enabled: Boolean(signalDate),
	});

	const vetoesQuery = useQuery({
		queryKey: [
			...signalsV2Keys.vetoes({ startDate: signalDate, endDate: signalDate }),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () => fetchSignalVetoes({ startDate: signalDate, endDate: signalDate }),
		enabled: Boolean(signalDate),
	});

	const [strategyFilter, setStrategyFilter] = useState<string>("");
	const [nettedPortfolioOnly, setNettedPortfolioOnly] = useState<boolean>(false);

	const strategyFilterOptions = useMemo(() => {
		const raw = signalsQuery.data?.signals ?? [];
		const map = new Map<string, { readonly id: string; readonly name: string; readonly isPortfolio: boolean }>();
		for (const row of raw) {
			if (!map.has(row.strategy_id)) {
				map.set(row.strategy_id, {
					id: row.strategy_id,
					name: row.strategy_name,
					isPortfolio: row.strategy_id.startsWith("portfolio:"),
				});
			}
		}
		return Array.from(map.values());
	}, [signalsQuery.data?.signals]);

	const hasNettedPortfolioSignals = useMemo(
		() => strategyFilterOptions.some((o) => o.isPortfolio),
		[strategyFilterOptions],
	);

	const signals = useMemo(() => {
		let rows = signalsQuery.data?.signals ?? [];
		if (clockMode === "historical" && clockAsOfDate) {
			rows = rows.filter((s) => s.signal_date <= clockAsOfDate);
		}
		if (nettedPortfolioOnly) {
			rows = rows.filter((s) => s.strategy_id.startsWith("portfolio:"));
		} else if (strategyFilter) {
			rows = rows.filter((s) => s.strategy_id === strategyFilter);
		}
		return rows;
	}, [clockAsOfDate, clockMode, nettedPortfolioOnly, signalsQuery.data?.signals, strategyFilter]);

	const plansProgress = useSignalPlansProgress({
		accountId: effectiveManualId || undefined,
		enabled: Boolean(signalDate),
	});

	const getPlanForSignal = useCallback(
		(row: TodaySignalRowResponse): SignalPlanDetailResponse | null => {
			const exact = plansProgress.plans.find(
				(p) => p.instrument_id === row.instrument_id && p.signal_date === row.signal_date,
			);
			return exact ?? plansProgress.byInstrumentId.get(row.instrument_id) ?? null;
		},
		[plansProgress.byInstrumentId, plansProgress.plans],
	);

	const selectedSignal = useMemo(
		() => signals.find((s) => s.signal_id === selectedSignalId) ?? signals[0] ?? null,
		[selectedSignalId, signals],
	);
	selectedSignalIdRef.current = selectedSignal?.signal_id ?? null;
	const selectedPlan = selectedSignal ? getPlanForSignal(selectedSignal) : null;
	const selectedHasConfirmedPending = Boolean(selectedPlan?.confirmed_pending);

	const signalInstrumentIds = useMemo(() => signals.map((s) => s.instrument_id), [signals]);
	const liveQuotes = useLiveQuotes({
		instrumentIds: signalInstrumentIds,
		clockMode,
		asOfDate: clockMode === "historical" ? clockAsOfDate : null,
		enabled: signalInstrumentIds.length > 0,
	});

	const getPlanForRow = useCallback(
		(row: TodaySignalRowResponse): SignalPlanParams => {
			const planKey = `${signalDate}|${row.signal_id}`;
			return signalPlanEdits[planKey] ?? defaultPlanForSignal(row);
		},
		[signalDate, signalPlanEdits],
	);

	const activePlan = useMemo<SignalPlanParams>(
		() => (selectedSignal ? getPlanForRow(selectedSignal) : standalonePlan),
		[getPlanForRow, selectedSignal, standalonePlan],
	);

	const active1RNotional = useMemo(() => {
		if (serverSizeResult && serverSizeResult.notionalAmount > 0) {
			return serverSizeResult.notionalAmount;
		}
		if (!selectedSignal) return null;
		const capitalNum = Number(effectiveCapitalStr);
		const riskPctNum = Number(riskPctStr) / 100;
		const entryNum = Number(activePlan.entry);
		const stopNum = Number(activePlan.stop);
		const targetNum = activePlan.target.trim() ? Number(activePlan.target) : null;
		const local = computeLocalPreTrade1R({
			totalCapital: Number.isFinite(capitalNum) && capitalNum > 0 ? capitalNum : DEFAULT_1R_CAPITAL,
			riskPct: Number.isFinite(riskPctNum) && riskPctNum > 0 ? riskPctNum : DEFAULT_1R_RISK_PCT / 100,
			entryPrice: Number.isFinite(entryNum) && entryNum > 0 ? entryNum : selectedSignal.reference_price || 10,
			stopPrice: Number.isFinite(stopNum) && stopNum > 0 ? stopNum : (selectedSignal.reference_price || 10) * 0.92,
			targetPrice: targetNum !== null && Number.isFinite(targetNum) ? targetNum : null,
			instrumentCode: selectedSignal.ticker,
		});
		return local.valid && local.notionalAmount > 0 ? local.notionalAmount : null;
	}, [activePlan, effectiveCapitalStr, riskPctStr, selectedSignal, serverSizeResult]);

	const selectedSide: "buy" | "sell" =
		selectedSignal?.direction === "sell"
			? "sell"
			: selectedSignal?.direction === "buy"
				? "buy"
				: (selectedSignal?.weight_delta_vs_manual ?? 0) < 0
					? "sell"
					: "buy";

	const selectedInstrumentIds = useMemo(() => (selectedSignal ? [selectedSignal.instrument_id] : []), [selectedSignal]);
	const plannedOrderCnyById = useMemo(
		() =>
			selectedSignal && active1RNotional !== null
				? { [String(selectedSignal.instrument_id)]: active1RNotional }
				: undefined,
		[active1RNotional, selectedSignal],
	);
	const sideById = useMemo(
		() => (selectedSignal ? { [String(selectedSignal.instrument_id)]: selectedSide } : undefined),
		[selectedSide, selectedSignal],
	);

	const liveMicro = useLiveMicrostructure({
		instrumentIds: selectedInstrumentIds,
		clockMode,
		asOfDate: clockMode === "historical" ? clockAsOfDate : null,
		plannedOrderCnyById,
		sideById,
		enabled: selectedSignal !== null,
	});

	const preOpenByInstrumentId = useMemo(() => {
		const map = new Map<number, PreOpenCheckItemResponse>();
		for (const item of preOpenResult?.items ?? []) {
			map.set(item.instrument_id, item);
		}
		return map;
	}, [preOpenResult]);

	const activeMicroItem = useMemo<LiveMicrostructureItemResponse | null>(() => {
		if (!selectedSignal || isHistoricalReadOnly) return null;
		if (liveMicro.isActive) {
			const polled = liveMicro.query.data?.items?.find((item) => item.instrument_id === selectedSignal.instrument_id);
			if (polled) return polled;
		}
		if (checkedMicrostructure && checkedMicrostructure.instrument_id === selectedSignal.instrument_id) {
			return checkedMicrostructure;
		}
		return null;
	}, [checkedMicrostructure, isHistoricalReadOnly, liveMicro.isActive, liveMicro.query.data?.items, selectedSignal]);

	const preOpenMutation = useMutation({
		mutationFn: async () => {
			if (isHistoricalReadOnly) {
				throw new Error("历史快照只读模式下不执行盘前实时预检");
			}
			const capitalNum = Number(effectiveCapitalStr);
			const riskPctNum = Number(riskPctStr) / 100;
			const items = signals.slice(0, 50).map((row) => {
				const plan = getPlanForRow(row);
				const entryNum = Number(plan.entry) || row.reference_price || 10;
				const stopNum = Number(plan.stop) || entryNum * DEFAULT_1R_STOP_RATIO;
				const local = computeLocalPreTrade1R({
					totalCapital: Number.isFinite(capitalNum) && capitalNum > 0 ? capitalNum : DEFAULT_1R_CAPITAL,
					riskPct: Number.isFinite(riskPctNum) && riskPctNum > 0 ? riskPctNum : DEFAULT_1R_RISK_PCT / 100,
					entryPrice: entryNum,
					stopPrice: stopNum,
					instrumentCode: row.ticker,
				});
				const side: "buy" | "sell" =
					row.direction === "sell"
						? "sell"
						: row.direction === "buy"
							? "buy"
							: row.weight_delta_vs_manual < 0
								? "sell"
								: "buy";
				return {
					instrument_id: row.instrument_id,
					side,
					...(local.valid && local.notionalAmount > 0 ? { planned_order_cny: local.notionalAmount } : {}),
				};
			});
			const res = await runSignalsPreOpenCheck({
				as_of_date: signalDate,
				clock_mode: clockMode,
				items,
				...(effectiveManualId ? { account_id: effectiveManualId } : {}),
			});
			let microItem: LiveMicrostructureItemResponse | null = null;
			if (selectedSignal) {
				try {
					const microRes = await fetchLiveMicrostructure({
						instrument_ids: [selectedSignal.instrument_id],
						clock_mode: clockMode,
						...(active1RNotional !== null
							? { planned_order_cny_by_id: { [String(selectedSignal.instrument_id)]: active1RNotional } }
							: {}),
						side_by_id: { [String(selectedSignal.instrument_id)]: selectedSide },
					});
					microItem = (microRes.items ?? []).find((it) => it.instrument_id === selectedSignal.instrument_id) ?? null;
				} catch {
					// Microstructure depth is best-effort enrichment on explicit pre-open check.
				}
			}
			return { res, microItem };
		},
		onSuccess: ({ res, microItem }) => {
			setPreOpenResult(res);
			if (microItem) setCheckedMicrostructure(microItem);
			setFeedback({
				kind: "ok",
				text: res.short_circuited
					? `盘前预检已短路（${res.short_circuit_reason ?? res.market_session}），未发起盘中上游请求。`
					: `盘前竞价与 5 档预检完成：可执行 ${res.executable_count} · 追高警示 ${res.chase_warning_count} · 流动性偏紧 ${res.tight_liquidity_count} · 停牌拦截 ${res.blocked_count}。`,
			});
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `盘前预检失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const updateActivePlanField = useCallback(
		(field: keyof SignalPlanParams, value: string) => {
			if (selectedSignal) {
				const planKey = `${signalDate}|${selectedSignal.signal_id}`;
				setSignalPlanEdits((prev) => {
					const base = prev[planKey] ?? defaultPlanForSignal(selectedSignal);
					return { ...prev, [planKey]: { ...base, [field]: value } };
				});
			} else {
				setStandalonePlan((prev) => ({ ...prev, [field]: value }));
			}
		},
		[selectedSignal, signalDate],
	);

	const sizeMutation = useMutation({
		mutationFn: async (input: PreTrade1RCalcInput) => {
			const reqSeq = ++sizeRequestSeqRef.current;
			const reqSignalId = selectedSignal?.signal_id ?? null;
			const payload: Parameters<typeof sizePreTrade1R>[0] = {
				total_capital: input.totalCapital,
				risk_rate: input.riskPct,
				entry_price: input.entryPrice,
				stop_price: input.stopPrice,
				max_position_weight: 0.25,
				ticker: selectedSignal?.ticker ?? "",
				as_of_date: signalDate,
			};
			if (selectedSignal) payload.instrument_id = selectedSignal.instrument_id;
			if (input.targetPrice) payload.target_price = input.targetPrice;
			if (effectiveManualId) payload.account_id = effectiveManualId;
			const res = await sizePreTrade1R(payload);
			const mapped: PreTrade1RServerResult = {
				lotStep: res.lot_step,
				isStarBoard: res.is_star_board,
				suggestedShares: res.suggested_shares,
				notionalAmount: Number(res.notional_amount),
				positionWeightPct: Number(res.position_weight) * 100,
				risk1r: Number(res.risk_1r),
				actualRiskPct: Number(res.actual_risk_rate) * 100,
				rewardRiskRatio: res.reward_risk_ratio !== null ? Number(res.reward_risk_ratio) : null,
				instrumentIndustry: res.instrument_industry,
				preBuyIndustryWeightPct: Number(res.pre_buy_industry_weight) * 100,
				postBuyIndustryWeightPct: Number(res.post_buy_industry_weight) * 100,
				postBuyIndustryBreakdown: res.post_buy_industry_breakdown.map((b) => ({
					industry: b.industry,
					preBuyWeightPct: Number(b.pre_buy_weight) * 100,
					postBuyWeightPct: Number(b.post_buy_weight) * 100,
				})),
			};
			return { reqSeq, reqSignalId, mapped };
		},
		onSuccess: ({ reqSeq, reqSignalId, mapped }) => {
			if (reqSeq !== sizeRequestSeqRef.current || reqSignalId !== selectedSignalIdRef.current) return;
			setServerSizeResult(mapped);
			setFeedback({
				kind: "ok",
				text: `1R 服务端试算完成：建议 ${mapped.suggestedShares} 股，${mapped.instrumentIndustry} 买入后占比 ${mapped.postBuyIndustryWeightPct.toFixed(1)}%。`,
			});
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `1R 试算失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const recordFillMutation = useMutation({
		mutationFn: async (draft: ManualFillDraft) => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可写入实盘成交");
			if (!draft.accountId || draft.accountId !== effectiveManualId) {
				throw new Error("目标 Manual 账户已变更或未选择，请重新核对账户后再录单");
			}
			const qty = Number(draft.quantity);
			const price = Number(draft.price);
			const feesNum = Number(draft.fees);
			if (!Number.isFinite(qty) || qty <= 0 || !Number.isFinite(price) || price <= 0) {
				throw new Error("股数与成交价必须大于 0");
			}
			if (!Number.isFinite(feesNum) || feesNum < 0) {
				throw new Error("手续费须为非负数字");
			}
			const eventType = draft.side;
			const gross = qty * price;
			const effectiveTradeDate = draft.tradeDate || draft.row.intended_trade_date || draft.signalDate;
			const rawExecutedAt = draft.executedAt.trim();
			let normalizedExecutedAt: string | undefined;
			if (rawExecutedAt) {
				if (!/^\d{2}:\d{2}(:\d{2})?$/.test(rawExecutedAt)) {
					throw new Error("成交时刻须为 HH:MM:SS（或 HH:MM）格式，例如 10:15:20");
				}
				normalizedExecutedAt = rawExecutedAt.length === 5 ? `${rawExecutedAt}:00` : rawExecutedAt;
			}
			return recordManualAccountEvent(draft.accountId, {
				event_type: eventType,
				trade_date: effectiveTradeDate,
				settlement_date: effectiveTradeDate,
				idempotency_key: draft.idempotencyKey,
				actor: "manual-trader",
				instrument_id: draft.row.instrument_id,
				quantity: qty,
				price,
				gross_amount: gross.toFixed(2),
				fees: feesNum.toFixed(2),
				tax: eventType === "sell" ? (gross * 0.0005).toFixed(2) : "0",
				note: draft.note.trim() || `执行信号 ${draft.row.strategy_name}`,
				attachment_refs: [],
				planned_entry: draft.plannedEntry ? Number(draft.plannedEntry) : null,
				planned_stop: draft.plannedStop ? Number(draft.plannedStop) : null,
				planned_target: draft.plannedTarget ? Number(draft.plannedTarget) : null,
				risk_1r: draft.risk1r ? Number(draft.risk1r) : null,
				tags: [...draft.tags],
				signal_id: draft.row.signal_id,
				...(normalizedExecutedAt ? { executed_at: normalizedExecutedAt } : {}),
			});
		},
		onSuccess: (_receipt, draft) => {
			setFillDraft(null);
			setFeedback({
				kind: "ok",
				text: `已记入 Manual 实盘账本（${draft.accountName}）：${draft.row.ticker} ${draft.quantity} 股（含 1R 参数与 signal_id 追踪）。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalsV2Keys.all });
			void queryClient.invalidateQueries({ queryKey: tradingKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `记入实盘成交失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const effectiveCapitalNum = useMemo(() => {
		const parsed = Number(effectiveCapitalStr);
		return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_1R_CAPITAL;
	}, [effectiveCapitalStr]);

	const effectiveStartingCash = useMemo(() => {
		const avail = Number(manualLedgerQuery.data?.snapshot.cash.available ?? 0);
		return Number.isFinite(avail) && avail > 0 ? avail : effectiveCapitalNum;
	}, [effectiveCapitalNum, manualLedgerQuery.data?.snapshot.cash.available]);

	const buildBatchItemForRow = useCallback(
		(row: TodaySignalRowResponse): BatchSignalItemRequest => {
			const plan = getPlanForSignal(row);
			const localParams = getPlanForRow(row);
			const entryNum = Number(localParams.entry) || row.reference_price || 10;
			const stopNum = Number(localParams.stop) || Number((entryNum * DEFAULT_1R_STOP_RATIO).toFixed(2));
			const side: "buy" | "sell" =
				plan?.side ??
				(row.direction === "sell"
					? "sell"
					: row.direction === "buy"
						? "buy"
						: row.weight_delta_vs_manual < 0
							? "sell"
							: "buy");
			if (plan) {
				return {
					plan_id: plan.plan_id,
					instrument_id: row.instrument_id,
					ticker: row.ticker,
					name: row.name,
					industry: row.industry || "未分类",
					side,
					planned_shares: plan.progress.planned_shares,
					booked_shares: plan.progress.booked_shares,
					confirmed_pending_shares: plan.progress.confirmed_pending_shares,
					confirmed_pending_price: plan.confirmed_pending ? Number(plan.confirmed_pending.price) : null,
					remaining_unconfirmed_shares: plan.progress.remaining_shares,
					plan_price: Number(plan.plan_price),
					stop_price: plan.stop_price != null ? Number(plan.stop_price) : stopNum,
				};
			}
			const local1r = computeLocalPreTrade1R({
				totalCapital: effectiveCapitalNum,
				riskPct: (Number(riskPctStr) || DEFAULT_1R_RISK_PCT) / 100,
				entryPrice: entryNum,
				stopPrice: stopNum,
				instrumentCode: row.ticker,
			});
			const plannedShares = local1r.valid && local1r.suggestedShares > 0 ? local1r.suggestedShares : local1r.lotStep;
			return {
				instrument_id: row.instrument_id,
				ticker: row.ticker,
				name: row.name,
				industry: row.industry || "未分类",
				side,
				planned_shares: plannedShares,
				booked_shares: 0,
				confirmed_pending_shares: 0,
				remaining_unconfirmed_shares: plannedShares,
				plan_price: entryNum,
				stop_price: stopNum,
			};
		},
		[effectiveCapitalNum, getPlanForRow, getPlanForSignal, riskPctStr],
	);

	const selectedBatchItems = useMemo(
		() => signals.filter((row) => batchSelectedIds.includes(row.signal_id)).map(buildBatchItemForRow),
		[batchSelectedIds, buildBatchItemForRow, signals],
	);

	const toggleBatchSelection = useCallback((signalId: string) => {
		setBatchRevision((rev) => rev + 1);
		setBatchSelectedIds((prev) =>
			prev.includes(signalId) ? prev.filter((id) => id !== signalId) : [...prev, signalId],
		);
	}, []);

	const batchSimulateMutation = useMutation({
		mutationFn: async (items: readonly BatchSignalItemRequest[]) =>
			batchSimulateSignals({
				account_id: effectiveManualId || null,
				as_of_date: signalDate,
				starting_cash: effectiveStartingCash,
				total_equity: effectiveCapitalNum,
				items: [...items],
				focus_plan_id: selectedPlan?.plan_id ?? null,
				focus_instrument_id: selectedSignal?.instrument_id ?? null,
			}),
		onSuccess: (res) => {
			setBatchSimResult(res);
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `批量试算失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const vetoPreviewMutation = useMutation({
		mutationFn: async ({
			row,
			mode,
		}: {
			readonly row: TodaySignalRowResponse;
			readonly mode: VetoPreviewModeLiteral;
		}) =>
			previewSignalVeto({
				mode,
				account_id: effectiveManualId || null,
				as_of_date: signalDate,
				starting_cash: effectiveStartingCash,
				total_equity: effectiveCapitalNum,
				target: buildBatchItemForRow(row),
				batch_items: selectedBatchItems.map((it) => ({ ...it })),
			}),
		onSuccess: (res) => setVetoPreviewResult(res),
		onError: () => setVetoPreviewResult(null),
	});

	const openVetoForRow = useCallback(
		(row: TodaySignalRowResponse) => {
			if (isHistoricalReadOnly) return;
			setFillDraft(null);
			setVetoPreviewResult(null);
			const mode: VetoPreviewModeLiteral =
				batchSelectedIds.length === 0
					? "single_view"
					: batchSelectedIds.includes(row.signal_id)
						? "in_batch"
						: "not_in_batch";
			setVetoDraft({
				accountId: effectiveManualId,
				signalDate,
				row,
				reasonCode: VETO_REASONS[0]!.code,
				tags: ["ICT_LiquiditySweep"],
				note: "",
			});
			vetoPreviewMutation.mutate({ row, mode });
		},
		[batchSelectedIds, effectiveManualId, isHistoricalReadOnly, signalDate, vetoPreviewMutation],
	);

	const vetoMutation = useMutation({
		mutationFn: async (draft: VetoDraft) => {
			if (isHistoricalReadOnly) {
				throw new Error("历史快照只读模式下不可记录信号否决");
			}
			if (draft.row.direction === "hold") {
				throw new Error("持有信号（hold）无须否决，仅买入/卖出调仓信号可记录 Veto");
			}
			const plan = getPlanForSignal(draft.row);
			if (plan?.confirmed_pending) {
				throw new Error("已有待登记成交腿，禁止整笔否决");
			}
			if (plan) {
				await vetoSignalPlan(plan.plan_id);
			}
			const saved = await recordSignalVeto({
				signal_id: draft.row.signal_id,
				strategy_id: draft.row.strategy_id,
				signal_date: draft.row.signal_date,
				instrument_id: draft.row.instrument_id,
				ticker: draft.row.ticker,
				direction: draft.row.direction === "sell" ? "sell" : "buy",
				signal_weight: Math.max(draft.row.target_weight, 0.0001),
				reference_price: Math.max(draft.row.reference_price, 0.0001),
				veto_reason_code: draft.reasonCode,
				veto_tags: [...draft.tags],
				note: draft.note.trim(),
				...(draft.accountId ? { account_id: draft.accountId } : {}),
			});
			return { saved, signalId: draft.row.signal_id };
		},
		onSuccess: ({ saved, signalId }) => {
			const wasInBatch = batchSelectedIds.includes(signalId);
			setVetoRestoreMap((prev) => ({
				...prev,
				[signalId]: { wasInBatch, revision: batchRevision },
			}));
			if (wasInBatch) {
				setBatchSelectedIds((prev) => prev.filter((id) => id !== signalId));
			}
			setLocallyVetoedSignalIds((prev) => (prev.includes(signalId) ? prev : [...prev, signalId]));
			setVetoDraft(null);
			setVetoPreviewResult(null);
			setFeedback({
				kind: "ok",
				text: `已记录信号否决 ${saved.ticker || saved.instrument_id}（${saved.veto_reason_code}），将自动计入复盘驾驶舱 Veto Alpha 腿。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalsV2Keys.all });
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `记录否决失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const unvetoMutation = useMutation({
		mutationFn: async (row: TodaySignalRowResponse) => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可撤销否决");
			const plan = getPlanForSignal(row);
			if (plan) {
				await unvetoSignalPlan(plan.plan_id);
			}
			return row;
		},
		onSuccess: (row) => {
			const restoreInfo = vetoRestoreMap[row.signal_id];
			if (restoreInfo?.wasInBatch && restoreInfo.revision === batchRevision) {
				setBatchSelectedIds((prev) => (prev.includes(row.signal_id) ? prev : [...prev, row.signal_id]));
			}
			setLocallyVetoedSignalIds((prev) => prev.filter((id) => id !== row.signal_id));
			setFeedback({
				kind: "ok",
				text:
					restoreInfo?.wasInBatch && restoreInfo.revision === batchRevision
						? `已撤销 ${row.ticker} 否决并自动恢复原批量勾选。`
						: `已撤销 ${row.ticker} 否决。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalsV2Keys.all });
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `撤销否决失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const openFillDraftFromRow = useCallback(
		(row: TodaySignalRowResponse, prefill?: PreTrade1RApplyPayload) => {
			if (isHistoricalReadOnly) return;
			setVetoDraft(null);
			setSelectedSignalId(row.signal_id);
			if (selectedSignalIdRef.current !== row.signal_id) {
				setServerSizeResult(null);
			}
			const plan = getPlanForRow(row);
			const planEntryNum = Number(plan.entry);
			const planStopNum = Number(plan.stop);
			const planTargetNum = plan.target.trim() ? Number(plan.target) : null;
			const refPrice = Number.isFinite(planEntryNum) && planEntryNum > 0 ? planEntryNum : row.reference_price || 10;
			const defaultStop =
				Number.isFinite(planStopNum) && planStopNum > 0
					? planStopNum
					: Number((refPrice * DEFAULT_1R_STOP_RATIO).toFixed(2));
			const defaultTarget =
				planTargetNum !== null && Number.isFinite(planTargetNum) && planTargetNum > 0
					? planTargetNum
					: Number((refPrice * DEFAULT_1R_TARGET_RATIO).toFixed(2));

			const sharedCapital = Number(effectiveCapitalStr);
			const sharedRiskPct = Number(riskPctStr) / 100;
			const auto1r = prefill
				? null
				: computeLocalPreTrade1R({
						totalCapital: Number.isFinite(sharedCapital) && sharedCapital > 0 ? sharedCapital : DEFAULT_1R_CAPITAL,
						riskPct: Number.isFinite(sharedRiskPct) && sharedRiskPct > 0 ? sharedRiskPct : DEFAULT_1R_RISK_PCT / 100,
						entryPrice: refPrice,
						stopPrice: defaultStop,
						targetPrice: defaultTarget,
						instrumentCode: row.ticker,
					});
			const defaultQty = prefill
				? prefill.suggestedShares
				: auto1r?.valid
					? auto1r.suggestedShares
					: (auto1r?.lotStep ?? 100);
			const defaultEntry = prefill ? prefill.entryPrice : refPrice;
			const defaultStopPrice = prefill ? prefill.stopPrice : defaultStop;
			const defaultTargetPrice = prefill ? (prefill.targetPrice ?? defaultTarget) : defaultTarget;
			const defaultRisk1r = prefill
				? prefill.risk1r
				: auto1r?.valid
					? auto1r.risk1r
					: Number((defaultQty * Math.max(defaultEntry - defaultStopPrice, 0)).toFixed(2));
			const side: "buy" | "sell" =
				row.direction === "sell"
					? "sell"
					: row.direction === "buy"
						? "buy"
						: row.weight_delta_vs_manual < 0
							? "sell"
							: "buy";
			const estimatedFees = (defaultQty * defaultEntry * 0.0003).toFixed(2);
			const defaultTradeDate = row.intended_trade_date || signalDate;

			setFillDraft({
				draftKey: makeFillDraftKey(effectiveManualId, signalDate, row.instrument_id, row.signal_id),
				accountId: effectiveManualId,
				accountName: activeManualAccountName,
				signalDate,
				row,
				side,
				idempotencyKey: mintFillIdempotencyKey(row.signal_id),
				plannedQuantity: defaultQty,
				plannedEntrySnapshot: defaultEntry,
				plannedRisk1rSnapshot: defaultRisk1r,
				quantity: String(defaultQty),
				price: String(defaultEntry),
				fees: estimatedFees,
				tradeDate: defaultTradeDate,
				executedAt: "",
				plannedEntry: String(defaultEntry),
				plannedStop: String(defaultStopPrice),
				plannedTarget: String(defaultTargetPrice),
				risk1r: defaultRisk1r > 0 ? defaultRisk1r.toFixed(2) : "0.00",
				tags: [],
				note: "",
			});
		},
		[
			activeManualAccountName,
			effectiveCapitalStr,
			effectiveManualId,
			getPlanForRow,
			isHistoricalReadOnly,
			riskPctStr,
			signalDate,
		],
	);

	const columns = useMemo<readonly DittoTableColumn<TodaySignalRowResponse>[]>(
		() => [
			{
				id: "batch",
				header: "批量",
				alwaysVisible: true,
				render: (row) => {
					const plan = getPlanForSignal(row);
					const isRowVetoed =
						row.is_vetoed || plan?.status === "vetoed" || locallyVetoedSignalIds.includes(row.signal_id);
					return (
						<input
							type="checkbox"
							aria-label={`加入批量试算 ${row.ticker}`}
							data-testid={`signal-batch-check-${row.signal_id}`}
							checked={batchSelectedIds.includes(row.signal_id)}
							disabled={isRowVetoed}
							onClick={(e) => e.stopPropagation()}
							onChange={() => toggleBatchSelection(row.signal_id)}
						/>
					);
				},
			},
			{
				id: "instrument",
				header: "标的 / 策略",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ticker,
				render: (row) => {
					const plan = getPlanForSignal(row);
					const progressLabel = plan ? formatPlanProgressShort(plan.progress) : null;
					const glyphState =
						plan?.progress.booked_shares && plan.progress.booked_shares > 0
							? "booked"
							: plan?.confirmed_pending
								? "simulated"
								: "planned";
					const chartHref = `/instruments/${row.instrument_id}?tab=chart&source=signals&observeDate=${encodeURIComponent(signalDate)}`;
					const pushSignalsTrail = () => {
						useNavigationTrailStore.getState().pushFrame({
							route: "/portfolio/signals",
							label: "今日信号",
							selectionKey: row.signal_id,
							focusSelector: `[data-testid="signal-open-chart-${row.instrument_id}"]`,
						});
					};
					return (
						<div className="flex flex-col gap-0.5">
							<div className="flex items-center gap-1.5">
								<TriStateDecisionGlyph state={glyphState} />
								<span className="font-data font-medium text-(--color-foreground)">
									{row.ticker} {row.name}
								</span>
								{router ? (
									<Link
										to="/instruments/$id"
										params={{ id: String(row.instrument_id) }}
										search={{ tab: "chart", source: "signals", observeDate: signalDate }}
										data-testid={`signal-open-chart-${row.instrument_id}`}
										data-trail-selection-key={row.signal_id}
										onClick={(e: ReactMouseEvent) => {
											e.stopPropagation();
											pushSignalsTrail();
										}}
										className="text-xs text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
									>
										看图 →
									</Link>
								) : (
									<a
										href={chartHref}
										data-testid={`signal-open-chart-${row.instrument_id}`}
										data-trail-selection-key={row.signal_id}
										onClick={(e: ReactMouseEvent) => {
											e.stopPropagation();
											pushSignalsTrail();
										}}
										className="text-xs text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
									>
										看图 →
									</a>
								)}
							</div>
							<span className="text-xs text-(--color-foreground-secondary)">
								{row.strategy_name} · #{row.rank} · {row.industry || "未分类"}
							</span>
							{progressLabel && (
								<span
									data-testid={`signal-row-progress-${row.instrument_id}`}
									className="w-fit rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs font-medium text-(--brand-accent-stamp-fg)"
								>
									{progressLabel}
								</span>
							)}
						</div>
					);
				},
			},
			{
				id: "direction",
				header: "方向",
				alwaysVisible: true,
				render: (row) => (
					<span
						className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-xs font-medium ${
							row.direction === "buy"
								? "border-(--market-up-fg)/40 bg-(--market-up-stamp-bg) text-(--market-up-fg)"
								: row.direction === "sell"
									? "border-(--market-down-fg)/40 bg-(--market-down-stamp-bg) text-(--market-down-fg)"
									: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
						}`}
					>
						{row.direction === "buy" ? "买入" : row.direction === "sell" ? "卖出" : "持有"}
					</span>
				),
			},
			{
				id: "weights",
				header: "Model / Paper / Manual 权重",
				numeric: true,
				render: (row) => (
					<div className="flex items-center justify-end gap-1.5 font-data text-xs tabular-nums">
						<span className="text-(--chart-combo-model)">{(row.target_weight * 100).toFixed(1)}%</span>
						<span className="text-(--color-foreground-secondary)">/</span>
						<span className="text-(--chart-combo-paper)">{(row.paper_current_weight * 100).toFixed(1)}%</span>
						<span className="text-(--color-foreground-secondary)">/</span>
						<span className="text-(--chart-combo-manual)">{(row.manual_current_weight * 100).toFixed(1)}%</span>
					</div>
				),
			},
			{
				id: "delta",
				header: "较 Manual 差值",
				numeric: true,
				sortable: true,
				accessor: (row) => row.weight_delta_vs_manual,
				render: (row) => fmtPct(row.weight_delta_vs_manual),
			},
			{
				id: "price",
				header: liveQuotes.isActive ? "参考价 / 盘中" : "参考价",
				numeric: true,
				render: (row) => {
					const quote = liveQuotes.quoteByInstrumentId.get(row.instrument_id);
					if (!quote || quote.last_price == null) {
						return <span className="font-data tabular-nums">{row.reference_price.toFixed(2)}</span>;
					}
					const pct = quote.change_rate != null ? quote.change_rate * 100 : null;
					const toneClass =
						pct === null || pct === 0
							? "text-(--text-secondary)"
							: pct > 0
								? "text-(--market-up-fg)"
								: "text-(--market-down-fg)";
					return (
						<div className="flex flex-col items-end font-data tabular-nums leading-tight">
							<span className="text-(--color-foreground)">{quote.last_price.toFixed(2)}</span>
							<span className={`text-xs ${toneClass}`}>
								{pct !== null ? `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%` : `参考 ${row.reference_price.toFixed(2)}`}
							</span>
						</div>
					);
				},
			},
			{
				id: "minefields",
				header: "排雷与状态",
				render: (row) => {
					const precheck = preOpenByInstrumentId.get(row.instrument_id);
					return (
						<div className="flex flex-wrap items-center gap-1">
							{precheck && (
								<AuctionPrecheckBadge
									verdict={precheck.verdict}
									gapAtr={precheck.gap_atr}
									gapPct={precheck.gap_rate}
									auctionVolRatio={precheck.auction_vol_ratio}
									auctionTrend={precheck.auction_trend_0920_0925}
									auctionPriceChangePct={precheck.auction_price_change_0920_0925_rate}
									isSuspended={precheck.is_suspended}
									isSt={precheck.is_st}
									isOneWordLimit={precheck.is_one_word_limit}
									isLimitUpBlocked={precheck.is_limit_up_blocked}
									isLimitDownBlocked={precheck.is_limit_down_blocked}
									reasons={precheck.reasons}
								/>
							)}
							{row.is_one_word_limit && (
								<span className="rounded-(--radius-sm) bg-(--risk-critical-bg) px-1.5 py-0.5 text-xs text-(--risk-critical-fg)">
									一字板
								</span>
							)}
							{row.is_suspended && (
								<span className="rounded-(--radius-sm) bg-(--risk-critical-bg) px-1.5 py-0.5 text-xs text-(--risk-critical-fg)">
									停牌
								</span>
							)}
							{row.has_recent_unlock_30d && (
								<span className="rounded-(--radius-sm) bg-(--risk-medium-bg) px-1.5 py-0.5 text-xs text-(--risk-medium-fg)">
									近30日解禁
								</span>
							)}
							{row.is_vetoed && (
								<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)">
									已否决 · {row.veto_reason_code}
								</span>
							)}
							{!precheck &&
								!row.is_one_word_limit &&
								!row.is_suspended &&
								!row.has_recent_unlock_30d &&
								!row.is_vetoed && <span className="text-xs text-(--color-foreground-secondary)">正常可交易</span>}
						</div>
					);
				},
			},
			{
				id: "actions",
				header: "执行动作",
				alwaysVisible: true,
				render: (row) => {
					const plan = getPlanForSignal(row);
					const hasPendingConfirm = Boolean(plan?.confirmed_pending);
					const isRowVetoed =
						row.is_vetoed || plan?.status === "vetoed" || locallyVetoedSignalIds.includes(row.signal_id);
					return (
						<div className="flex items-center gap-1.5">
							<Button
								size="sm"
								variant="default"
								disabled={isHistoricalReadOnly}
								title={isHistoricalReadOnly ? "历史快照只读模式下不可录单" : undefined}
								data-testid={`signal-fill-btn-${row.signal_id}`}
								onClick={() => openFillDraftFromRow(row)}
							>
								记入实盘成交
							</Button>
							{isRowVetoed ? (
								<Button
									size="sm"
									variant="outline"
									disabled={isHistoricalReadOnly || unvetoMutation.isPending}
									data-testid={`signal-unveto-btn-${row.signal_id}`}
									onClick={() => unvetoMutation.mutate(row)}
								>
									撤销否决
								</Button>
							) : !hasPendingConfirm ? (
								<Button
									size="sm"
									variant="secondary"
									disabled={isHistoricalReadOnly || row.direction === "hold"}
									title={isHistoricalReadOnly ? "历史快照只读模式下不可否决" : undefined}
									data-testid={`signal-veto-btn-${row.signal_id}`}
									onClick={() => openVetoForRow(row)}
								>
									{row.direction === "hold" ? "持有免否决" : "放弃并选理由"}
								</Button>
							) : null}
						</div>
					);
				},
			},
		],
		[
			batchSelectedIds,
			getPlanForSignal,
			isHistoricalReadOnly,
			liveQuotes.isActive,
			liveQuotes.quoteByInstrumentId,
			locallyVetoedSignalIds,
			openFillDraftFromRow,
			openVetoForRow,
			preOpenByInstrumentId,
			router,
			signalDate,
			toggleBatchSelection,
			unvetoMutation,
		],
	);

	const quickChartTarget = selectedSignal
		? (() => {
				const matchedPlan = getPlanForSignal(selectedSignal);
				const planPriceNum = matchedPlan ? Number(matchedPlan.plan_price) : selectedSignal.reference_price;
				const stopPriceNum = matchedPlan?.stop_price != null ? Number(matchedPlan.stop_price) : null;
				return {
					instrumentId: selectedSignal.instrument_id,
					ticker: selectedSignal.ticker,
					name: selectedSignal.name,
					observeDate: signalDate,
					planPrice: Number.isFinite(planPriceNum) && planPriceNum > 0 ? planPriceNum : null,
					stopPrice: stopPriceNum !== null && Number.isFinite(stopPriceNum) && stopPriceNum > 0 ? stopPriceNum : null,
				};
			})()
		: null;

	const minefieldCount = signals.filter((s) => s.is_one_word_limit || s.is_suspended || s.has_recent_unlock_30d).length;
	const isSignalsError = signalsQuery.isError;
	const hasSignals = !isSignalsError && signals.length > 0;

	const exportableBasketRows = useMemo<readonly OrderBasketRowInput[]>(() => {
		const actionableRows = signals.filter((row) => row.direction !== "hold" && !row.is_vetoed);
		const targetRows =
			batchSelectedIds.length > 0
				? actionableRows.filter((row) => batchSelectedIds.includes(row.signal_id))
				: actionableRows;
		return targetRows.flatMap((row) => {
			const plan = getPlanForSignal(row);
			const planPrice = plan ? Number(plan.plan_price) : Number(getPlanForRow(row).entry);
			const price = Number.isFinite(planPrice) && planPrice > 0 ? planPrice : row.reference_price;
			const shares =
				plan?.progress.remaining_shares ??
				plan?.progress.planned_shares ??
				buildBatchItemForRow(row).planned_shares ??
				100;
			if (!Number.isFinite(shares) || shares <= 0) return [];
			const side: "buy" | "sell" =
				row.direction === "sell" || (row.direction !== "buy" && row.weight_delta_vs_manual < 0) ? "sell" : "buy";
			return [
				{
					tsCode: row.ticker,
					name: row.name,
					side,
					quantity: shares,
					price,
					strategyName: row.strategy_name,
				},
			];
		});
	}, [batchSelectedIds, buildBatchItemForRow, getPlanForRow, getPlanForSignal, signals]);

	const handleDownloadBasketCsv = () => {
		if (exportableBasketRows.length === 0) return;
		const csv = formatOrderBasketCsv(basketFormat, exportableBasketRows, { includeBom: true });
		const meta = ORDER_BASKET_FORMAT_OPTIONS.find((opt) => opt.id === basketFormat);
		const filename = `ditto-order-basket-${meta?.fileSuffix ?? basketFormat}-${signalDate}.csv`;
		downloadTextBlob(csv, filename);
		setFeedback({
			kind: "ok",
			text: `已导出 ${meta?.label ?? basketFormat} 指令篮子（${exportableBasketRows.length} 条，纯离线文件，不触发自动下单）。`,
		});
	};

	const handleCopyBasketClipboard = async () => {
		if (exportableBasketRows.length === 0) return;
		const text = formatOrderBasketCsv(basketFormat, exportableBasketRows, { includeBom: false });
		try {
			if (navigator.clipboard?.writeText) {
				await navigator.clipboard.writeText(text);
			}
			const meta = ORDER_BASKET_FORMAT_OPTIONS.find((opt) => opt.id === basketFormat);
			setFeedback({
				kind: "ok",
				text: `已复制 ${meta?.label ?? basketFormat} 指令篮子（${exportableBasketRows.length} 条）至剪贴板，请至券商终端核对后手动导入。`,
			});
		} catch (err) {
			setFeedback({
				kind: "error",
				text: `复制指令篮子失败：${err instanceof Error ? err.message : String(err)}`,
			});
		}
	};

	const fillDeviation = useMemo(() => {
		if (!fillDraft) return null;
		const actualQty = Number(fillDraft.quantity);
		const actualPrice = Number(fillDraft.price);
		const qtyDelta = Number.isFinite(actualQty) ? actualQty - fillDraft.plannedQuantity : null;
		const priceDelta =
			Number.isFinite(actualPrice) && fillDraft.plannedEntrySnapshot > 0
				? actualPrice - fillDraft.plannedEntrySnapshot
				: null;
		const priceDeltaPct =
			priceDelta !== null && fillDraft.plannedEntrySnapshot > 0
				? (priceDelta / fillDraft.plannedEntrySnapshot) * 100
				: null;
		return { qtyDelta, priceDelta, priceDeltaPct };
	}, [fillDraft]);

	const content = (
		<div data-testid="portfolio-signals-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			<header
				data-info-level="l1"
				data-info-unit="portfolio-signals-summary"
				className="hairline-band flex flex-wrap items-center justify-between gap-3 px-1 pb-3"
			>
				<div>
					<div className="flex flex-wrap items-center gap-2">
						<h1 className="text-lg font-semibold text-(--color-foreground)">今日执行与信号流</h1>
						{liveQuotes.isActive && (
							<span
								data-testid="signals-live-reference-badge"
								className="rounded-(--radius-3) border border-(--border-subtle) bg-(--status-ok-bg) px-2 py-0.5 text-xs font-medium text-(--status-ok-fg)"
							>
								盘中实时参考{liveQuotes.isLiveFetching ? " · 刷新中" : ""}
							</span>
						)}
						{isHistoricalReadOnly && (
							<span
								data-testid="signals-historical-readonly-badge"
								className="rounded-(--radius-sm) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-2 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
							>
								历史快照只读（≤ {clockAsOfDate}）· 写操作已禁用
							</span>
						)}
					</div>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						Active 策略目标 vs Paper / Manual 持仓差异、一字板/解禁排雷、事前 1R 取整试算与 PA/ICT 否决留痕（J/K + Space
						快查 K 线）。
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2 text-xs">
					<label className="flex items-center gap-1.5 text-(--color-foreground-secondary)">
						信号日
						<input
							aria-label="信号日期"
							type="date"
							max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
							value={signalDate}
							onChange={(e) => {
								const rawDate = e.currentTarget.value;
								const clamped =
									isHistoricalReadOnly && clockAsOfDate && rawDate > clockAsOfDate ? clockAsOfDate : rawDate;
								setSignalDate(clamped);
								setFillDraft(null);
								setVetoDraft(null);
								setServerSizeResult(null);
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<select
						aria-label="对照 Manual 账户"
						value={effectiveManualId}
						onChange={(e) => {
							setManualAccountId(e.currentTarget.value);
							setFillDraft(null);
							setVetoDraft(null);
							setServerSizeResult(null);
						}}
						className={INPUT_CLASS}
					>
						<option value="">Manual 账户（默认）</option>
						{(manualAccountsQuery.data ?? []).map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Manual · {acc.account_name}
							</option>
						))}
					</select>
					<select
						aria-label="对照 Paper 账户"
						value={effectivePaperId}
						onChange={(e) => setPaperAccountId(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						<option value="">Paper 账户（默认）</option>
						{(paperAccountsQuery.data ?? []).map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Paper · {acc.account_name}
							</option>
						))}
					</select>
					<select
						aria-label="筛选策略或策略组合"
						data-testid="signals-strategy-filter"
						value={strategyFilter}
						disabled={nettedPortfolioOnly}
						onChange={(e) => setStrategyFilter(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						<option value="">全部策略与组合</option>
						{strategyFilterOptions.map((opt) => (
							<option key={opt.id} value={opt.id}>
								{opt.isPortfolio ? `组合净头寸 · ${opt.name}` : `策略 · ${opt.name}`}
							</option>
						))}
					</select>
					{hasNettedPortfolioSignals && (
						<label className="inline-flex items-center gap-1.5 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 text-(--text-primary)">
							<input
								type="checkbox"
								data-testid="signals-netted-only-toggle"
								checked={nettedPortfolioOnly}
								onChange={(e) => setNettedPortfolioOnly(e.currentTarget.checked)}
							/>
							仅看组合净头寸
						</label>
					)}
					<fieldset
						className="m-0 inline-flex overflow-hidden rounded-(--radius-3) border border-(--border-subtle) p-0"
						aria-label="信号页三档分屏预设"
					>
						{LAYOUT_PRESETS.map((preset) => (
							<button
								key={preset.id}
								type="button"
								aria-pressed={layoutPreset === preset.id}
								data-testid={`signals-layout-preset-${preset.id}`}
								onClick={() => setLayoutPreset(preset.id)}
								className={`px-2 py-1 font-data text-xs transition-colors ${
									layoutPreset === preset.id
										? "bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
										: "bg-(--surface-panel-base) text-(--text-secondary) hover:bg-(--surface-hover)"
								}`}
							>
								{preset.id}
							</button>
						))}
					</fieldset>
					<Button
						type="button"
						size="sm"
						variant="outline"
						data-testid="signals-pre-open-check-btn"
						disabled={!hasSignals || isHistoricalReadOnly || preOpenMutation.isPending}
						title={isHistoricalReadOnly ? "历史快照只读模式下不可运行盘前实时预检" : undefined}
						onClick={() => preOpenMutation.mutate()}
					>
						{preOpenMutation.isPending ? "预检中…" : "盘前竞价与 5 档预检"}
					</Button>
				</div>
			</header>

			{/* Semi-automated Order Basket Export Strip (QMT / PTrade / THS / EastMoney — strictly offline CSV/clipboard) */}
			{hasSignals && (
				<div
					data-testid="signals-order-basket-bar"
					className="hairline-band flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
				>
					<div className="flex flex-wrap items-center gap-2">
						<span className="font-medium text-(--text-primary)">离线指令篮子导出（不直连券商下单）</span>
						<span className="font-data text-(--text-tertiary)">
							{batchSelectedIds.length > 0
								? `已勾选 ${exportableBasketRows.length} 条`
								: `全部可执行信号 ${exportableBasketRows.length} 条`}
						</span>
					</div>
					<div className="flex flex-wrap items-center gap-1.5">
						<select
							aria-label="指令篮子终端格式"
							data-testid="signals-basket-format-select"
							value={basketFormat}
							onChange={(e) => setBasketFormat(e.currentTarget.value as OrderBasketFormat)}
							className={INPUT_CLASS}
						>
							{ORDER_BASKET_FORMAT_OPTIONS.map((opt) => (
								<option key={opt.id} value={opt.id}>
									{opt.label}
								</option>
							))}
						</select>
						<Button
							type="button"
							size="xs"
							variant="secondary"
							data-testid="signals-basket-export-csv-btn"
							disabled={exportableBasketRows.length === 0}
							onClick={handleDownloadBasketCsv}
						>
							导出篮子 CSV
						</Button>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="signals-basket-copy-btn"
							disabled={exportableBasketRows.length === 0}
							onClick={() => void handleCopyBasketClipboard()}
						>
							复制指令篮子
						</Button>
					</div>
				</div>
			)}

			{preOpenResult && (
				<section
					aria-label="盘前竞价与 5 档流动性预检摘要"
					data-testid="signals-pre-open-summary"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-md) border border-(--border-subtle) bg-(--surface-panel-base) px-3 py-2 text-xs"
				>
					<div className="flex flex-wrap items-center gap-2 font-data tabular-nums">
						<span className="font-semibold text-(--text-primary)">盘前四级预检</span>
						<span className="rounded-(--radius-2) bg-(--status-ok-bg) px-1.5 py-0.5 text-(--status-ok-fg)">
							● 可执行 {preOpenResult.executable_count}
						</span>
						<span className="rounded-(--radius-2) bg-(--status-warn-bg) px-1.5 py-0.5 text-(--status-warn-fg)">
							▲ 追高警示 {preOpenResult.chase_warning_count}
						</span>
						<span className="rounded-(--radius-2) bg-(--status-warn-bg) px-1.5 py-0.5 text-(--status-warn-fg)">
							◆ 流动性偏紧 {preOpenResult.tight_liquidity_count}
						</span>
						<span className="rounded-(--radius-2) bg-(--status-danger-bg) px-1.5 py-0.5 text-(--status-danger-fg)">
							✕ 停牌拦截 {preOpenResult.blocked_count}
						</span>
					</div>
					<span className="font-data text-(--text-tertiary)">
						口径：{preOpenResult.freshness_semantics} · 会话 {preOpenResult.market_session}
					</span>
					{preOpenResult.degraded_reason && (
						<span data-testid="signals-pre-open-degraded" className="basis-full text-(--status-warn-fg)">
							{preOpenResult.freshness_semantics === "degraded_tencent_fallback"
								? "降级行情（腾讯兜底），缺五档不判为可执行："
								: "部分实时数据不可用："}
							{preOpenResult.degraded_reason}
						</span>
					)}
				</section>
			)}

			{isSignalsError && (
				<div
					role="alert"
					data-testid="signals-error-banner"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-md) border border-(--risk-critical-fg) bg-(--risk-critical-bg) px-3 py-2.5 text-xs text-(--risk-critical-fg)"
				>
					<div>
						<strong>信号接口读取失败（以下计数均标为未知，已保留当前日期与账户筛选）：</strong>
						<span className="ml-1">
							{signalsQuery.error instanceof Error ? signalsQuery.error.message : String(signalsQuery.error)}
						</span>
					</div>
					<Button
						size="sm"
						variant="secondary"
						onClick={() => {
							void signalsQuery.refetch();
							void vetoesQuery.refetch();
						}}
					>
						重试读取信号
					</Button>
				</div>
			)}

			<div className="hairline-band grid divide-y divide-(--border-subtle) sm:grid-cols-4 sm:divide-x sm:divide-y-0 text-xs">
				<div className="px-3 py-2">
					<div className="text-(--color-foreground-secondary)">活跃策略数</div>
					<div
						data-testid="signals-kpi-active-strategies"
						className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)"
					>
						{isSignalsError ? "—" : (signalsQuery.data?.active_strategy_count ?? 0)}
					</div>
				</div>
				<div className="px-3 py-2">
					<div className="text-(--color-foreground-secondary)">今日信号总数</div>
					<div
						data-testid="signals-kpi-total"
						className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)"
					>
						{isSignalsError ? "—" : signals.length}
					</div>
				</div>
				<div className="px-3 py-2">
					<div className="text-(--color-foreground-secondary)">排雷提示</div>
					<div
						data-testid="signals-kpi-minefield"
						className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)"
					>
						{isSignalsError ? "—" : minefieldCount}
					</div>
				</div>
				<div className="px-3 py-2">
					<div className="text-(--color-foreground-secondary)">已主动否决（Veto）</div>
					<div
						data-testid="signals-kpi-veto"
						className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)"
					>
						{isSignalsError ? "—" : (signalsQuery.data?.veto_count ?? vetoesQuery.data?.length ?? 0)}
					</div>
				</div>
			</div>

			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="signals-feedback"
					className={`rounded-(--radius-sm) border px-3 py-2 text-xs ${
						feedback.kind === "error"
							? "border-(--risk-critical-fg) bg-(--risk-critical-bg) text-(--risk-critical-fg)"
							: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			{/* Embedded Pre-Trade 1R Calculator + linked 5-Level Order Book Depth Ladder (hidden when active leg is confirmed_pending) */}
			{hasSignals && selectedSignal ? (
				!selectedHasConfirmedPending ? (
					<div
						ref={calcSectionRef}
						className={
							activeMicroItem
								? "grid gap-(--density-gutter) xl:grid-cols-[minmax(0,1.45fr)_minmax(300px,0.55fr)]"
								: undefined
						}
					>
						<PreTrade1RCalculator
							instrumentCode={selectedSignal.ticker}
							instrumentName={selectedSignal.name}
							capital={effectiveCapitalStr}
							onCapitalChange={(val) => setCapitalOverride({ accountId: effectiveManualId, value: val })}
							riskPct={riskPctStr}
							onRiskPctChange={setRiskPctStr}
							entryPrice={activePlan.entry}
							onEntryPriceChange={(val) => updateActivePlanField("entry", val)}
							stopPrice={activePlan.stop}
							onStopPriceChange={(val) => updateActivePlanField("stop", val)}
							targetPrice={activePlan.target}
							onTargetPriceChange={(val) => updateActivePlanField("target", val)}
							disabledWrite={isHistoricalReadOnly}
							serverResult={serverSizeResult}
							isCalculatingServer={sizeMutation.isPending}
							onCalculateServer={(input) => sizeMutation.mutate(input)}
							onApplyToOrder={(payload) => openFillDraftFromRow(selectedSignal, payload)}
						/>
						{!isHistoricalReadOnly && (liveMicro.isActive || checkedMicrostructure !== null) && activeMicroItem && (
							<OrderBookDepthLadder
								buyLevels={activeMicroItem.buy_levels ?? []}
								sellLevels={activeMicroItem.sell_levels ?? []}
								spreadBps={activeMicroItem.spread_bps}
								obi5={activeMicroItem.obi_5}
								sameSideDepth5Cny={activeMicroItem.same_side_depth_5_cny}
								plannedOrderCny={active1RNotional ?? null}
								orderToDepthRatio={
									active1RNotional !== null && activeMicroItem.same_side_depth_5_cny > 0
										? active1RNotional / activeMicroItem.same_side_depth_5_cny
										: activeMicroItem.order_to_depth_ratio
								}
								side={selectedSide}
								warningReasons={activeMicroItem.warning_reasons}
							/>
						)}
					</div>
				) : null
			) : !signalsQuery.isLoading && !isSignalsError ? (
				standaloneCalcOpen ? (
					<div className="space-y-2">
						<div className="flex items-center justify-end">
							<Button size="sm" variant="secondary" onClick={() => setStandaloneCalcOpen(false)}>
								收起独立 1R 试算
							</Button>
						</div>
						<PreTrade1RCalculator
							standaloneMode
							capital={effectiveCapitalStr}
							onCapitalChange={(val) => setCapitalOverride({ accountId: effectiveManualId, value: val })}
							riskPct={riskPctStr}
							onRiskPctChange={setRiskPctStr}
							entryPrice={standalonePlan.entry}
							onEntryPriceChange={(val) => updateActivePlanField("entry", val)}
							stopPrice={standalonePlan.stop}
							onStopPriceChange={(val) => updateActivePlanField("stop", val)}
							targetPrice={standalonePlan.target}
							onTargetPriceChange={(val) => updateActivePlanField("target", val)}
						/>
					</div>
				) : (
					<div
						data-testid="signals-empty-1r-collapsed"
						className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) px-3 py-2 text-xs text-(--color-foreground-secondary)"
					>
						<span>当前信号日队列为空，已收起信号建议股数（不显示虚假仓位建议）。</span>
						<Button size="sm" variant="secondary" onClick={() => setStandaloneCalcOpen(true)}>
							展开独立 1R 试算
						</Button>
					</div>
				)
			) : null}

			{/* Batch What-If & Leave-One-Out Cash Comparison Bar */}
			{hasSignals && (
				<SignalBatchSimulationPanel
					accountId={effectiveManualId}
					signalDate={signalDate}
					selectedCount={selectedBatchItems.length}
					simulation={batchSimResult}
					isSimulating={batchSimulateMutation.isPending}
					isHistoricalReadOnly={isHistoricalReadOnly}
					batchItems={selectedBatchItems}
					onRunCompare={() => batchSimulateMutation.mutate(selectedBatchItems)}
					onExcludeFromBatch={(instrumentId) => {
						const matched = signals.find((s) => s.instrument_id === instrumentId);
						if (matched) {
							toggleBatchSelection(matched.signal_id);
						}
					}}
					onFeedback={setFeedback}
				/>
			)}

			{/* 3-Preset Split Layout: Left Signal Queue + Right Multi-Fill Execution Plan */}
			<div
				data-testid="signals-layout-split"
				data-signals-layout={layoutPreset}
				className={`grid gap-(--density-gutter) ${
					LAYOUT_PRESETS.find((p) => p.id === layoutPreset)?.gridClass ?? "xl:grid-cols-[62fr_38fr]"
				}`}
			>
				{/* Active signals table */}
				<section aria-label="今日策略目标信号列表" className="min-w-0">
					{signalsQuery.isLoading ? (
						<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-6 text-center text-xs text-(--color-foreground-secondary)">
							正在读取 Active 策略今日信号包…
						</div>
					) : isSignalsError ? (
						<div className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs text-(--color-foreground-secondary)">
							信号列表暂不可用，请点击上方「重试读取信号」。
						</div>
					) : (
						<DittoTable
							tableId="portfolio-signals-v2"
							caption="今日策略信号与持仓差异"
							tableAriaLabel="今日策略信号与持仓差异"
							rows={signals}
							columns={columns}
							getRowKey={(row) => row.signal_id}
							showPresetBar={false}
							enableGlobalKeys
							activeRowKey={selectedSignal?.signal_id ?? null}
							onActiveRowChange={(row) => {
								setSelectedSignalId(row.signal_id);
								setServerSizeResult(null);
								if (fillDraft && fillDraft.row.signal_id !== row.signal_id) {
									setFillDraft(null);
								}
							}}
							onToggleQuickChart={(row, rowEl) => {
								setReturnFocusEl(rowEl);
								if (selectedSignalId !== row.signal_id) {
									setServerSizeResult(null);
								}
								setSelectedSignalId(row.signal_id);
								setQuickChartOpen((prev) => !prev || selectedSignalId !== row.signal_id);
							}}
							emptyMessage="当前信号日暂无 Active 策略目标信号；可在策略库激活策略并在 Wave 2 盘后自动产出。"
						/>
					)}
				</section>

				{/* Right pane: V15 Multi-Fill Execution Plan & Share Conservation */}
				{hasSignals && selectedSignal && (
					<div className="hairline-divider min-w-0 xl:border-l xl:pl-(--density-gutter)">
						<SignalPlanExecutionPanel
							signal={selectedSignal}
							plan={selectedPlan}
							accountId={effectiveManualId}
							totalEquity={effectiveCapitalNum}
							defaultPlannedShares={buildBatchItemForRow(selectedSignal).planned_shares ?? 100}
							defaultStopPrice={Number(activePlan.stop) || null}
							defaultTargetPrice={activePlan.target.trim() ? Number(activePlan.target) : null}
							existingIndustryWeightPct={
								serverSizeResult && serverSizeResult.instrumentIndustry === selectedSignal.industry
									? serverSizeResult.preBuyIndustryWeightPct
									: signals
											.filter((s) => s.industry && s.industry === selectedSignal.industry)
											.reduce((acc, s) => acc + s.manual_current_weight * 100, 0)
							}
							isHistoricalReadOnly={isHistoricalReadOnly}
							onOpenVeto={() => openVetoForRow(selectedSignal)}
							onOpen1RResize={() => calcSectionRef.current?.scrollIntoView({ behavior: "auto", block: "nearest" })}
							onFeedback={setFeedback}
						/>
					</div>
				)}
			</div>

			{/* Inline Manual Fill drawer/panel carrying 1R, planned-vs-actual & account isolation */}
			{fillDraft && (
				<section
					aria-label="记入实盘成交"
					data-testid="signal-manual-fill-panel"
					className="rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3 text-xs space-y-3"
				>
					<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
						<div className="flex flex-wrap items-center gap-2">
							<h2 className="text-sm font-semibold text-(--color-foreground)">
								记入实盘成交 · {fillDraft.row.ticker} {fillDraft.row.name}（
								{fillDraft.side === "sell" ? "卖出" : "买入"}）
							</h2>
							<span
								data-testid="signal-fill-target-account"
								className="rounded-(--radius-sm) border border-(--chart-combo-manual)/50 bg-(--color-surface-strip) px-2 py-0.5 font-medium text-(--chart-combo-manual)"
							>
								目标实盘账户：Manual · {fillDraft.accountName}
							</span>
							{fillDraft.row.direction === "hold" && (
								<select
									aria-label="持有调仓方向"
									value={fillDraft.side}
									onChange={(e) => updateFillDraft({ side: e.currentTarget.value as "buy" | "sell" })}
									className={INPUT_CLASS}
								>
									<option value="buy">加仓买入</option>
									<option value="sell">减仓卖出</option>
								</select>
							)}
						</div>
						<span className="font-data text-(--color-foreground-secondary)">signal_id: {fillDraft.row.signal_id}</span>
					</div>

					{/* Side-by-side Planned vs Actual summary & deviation */}
					<div className="grid gap-2 lg:grid-cols-2">
						<div
							data-testid="signal-fill-planned-summary"
							className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5"
						>
							<div className="font-medium text-(--color-foreground)">原计划 1R 方案（来自上方试算器）</div>
							<div className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1 font-data tabular-nums text-(--color-foreground-secondary)">
								<span>计划股数：{fillDraft.plannedQuantity.toLocaleString("zh-CN")} 股</span>
								<span>计划入场：¥{fillDraft.plannedEntrySnapshot.toFixed(2)}</span>
								<span>计划止损：¥{fillDraft.plannedStop || "—"}</span>
								<span>计划目标：¥{fillDraft.plannedTarget || "—"}</span>
								<span>计划 1R：¥{fillDraft.plannedRisk1rSnapshot.toFixed(2)}</span>
								<span>信号日：{fillDraft.signalDate}</span>
							</div>
						</div>
						<div
							data-testid="signal-fill-deviation"
							className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5"
						>
							<div className="font-medium text-(--color-foreground)">实际成交偏差核对</div>
							<div className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1 font-data tabular-nums text-(--color-foreground-secondary)">
								<span>
									数量偏差：
									{fillDeviation?.qtyDelta !== null && fillDeviation?.qtyDelta !== undefined
										? `${fillDeviation.qtyDelta > 0 ? "+" : ""}${fillDeviation.qtyDelta} 股`
										: "—"}
								</span>
								<span>
									价格滑点：
									{fillDeviation?.priceDelta !== null &&
									fillDeviation?.priceDelta !== undefined &&
									fillDeviation.priceDeltaPct !== null
										? `${fillDeviation.priceDelta >= 0 ? "+" : ""}${fillDeviation.priceDelta.toFixed(2)} (${fillDeviation.priceDeltaPct >= 0 ? "+" : ""}${fillDeviation.priceDeltaPct.toFixed(2)}%)`
										: "—"}
								</span>
								<span>实盘成交日：{fillDraft.tradeDate || "—"}</span>
								<span>实盘费用：¥{fillDraft.fees || "0.00"}</span>
							</div>
						</div>
					</div>

					<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							实际成交股数
							<input
								aria-label="实盘成交股数"
								type="number"
								value={fillDraft.quantity}
								onChange={(e) => updateFillDraft({ quantity: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							实际成交价格
							<input
								aria-label="实盘成交价"
								type="number"
								step="0.01"
								value={fillDraft.price}
								onChange={(e) => updateFillDraft({ price: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							实际手续费（元）
							<input
								aria-label="实际手续费"
								type="number"
								step="0.01"
								min="0"
								value={fillDraft.fees}
								onChange={(e) => updateFillDraft({ fees: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							实际成交日期
							<input
								aria-label="实际成交日期"
								type="date"
								value={fillDraft.tradeDate}
								onChange={(e) => updateFillDraft({ tradeDate: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							成交时刻（可选 HH:MM:SS）
							<input
								aria-label="成交时刻"
								data-testid="signal-fill-executed-at"
								type="text"
								placeholder="10:15:20"
								value={fillDraft.executedAt}
								onChange={(e) => updateFillDraft({ executedAt: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
					</div>

					<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							计划入场价
							<input
								aria-label="计划入场价"
								type="number"
								step="0.01"
								value={fillDraft.plannedEntry}
								onChange={(e) => updateFillDraft({ plannedEntry: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							结构止损价
							<input
								aria-label="结构止损价"
								type="number"
								step="0.01"
								value={fillDraft.plannedStop}
								onChange={(e) => updateFillDraft({ plannedStop: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							计划目标价
							<input
								aria-label="计划目标价"
								type="number"
								step="0.01"
								value={fillDraft.plannedTarget}
								onChange={(e) => updateFillDraft({ plannedTarget: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							初始风险 1R（元）
							<input
								aria-label="初始风险 1R"
								type="number"
								step="10"
								value={fillDraft.risk1r}
								onChange={(e) => updateFillDraft({ risk1r: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
					</div>
					<div className="flex flex-wrap items-center gap-1.5">
						<span className="text-(--color-foreground-secondary)">PA/ICT/威科夫标签：</span>
						{PRESET_TRADE_TAGS.map((tag) => {
							const active = fillDraft.tags.includes(tag);
							return (
								<button
									key={tag}
									type="button"
									aria-pressed={active}
									onClick={() =>
										updateFillDraft({
											tags: active ? fillDraft.tags.filter((t) => t !== tag) : [...fillDraft.tags, tag],
										})
									}
									className={`rounded-(--radius-sm) border px-2 py-0.5 text-xs ${
										active
											? "border-(--brand-accent) bg-(--brand-accent) text-(--brand-accent-fg)"
											: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground)"
									}`}
								>
									{tag}
								</button>
							);
						})}
					</div>
					<div className="flex flex-wrap items-center justify-between gap-2 border-t border-(--color-border-subtle) pt-2">
						<span className="text-(--color-foreground-secondary)">
							即将写入账户：<strong className="text-(--chart-combo-manual)">Manual · {fillDraft.accountName}</strong>
						</span>
						<div className="flex items-center gap-2">
							<Button size="sm" variant="secondary" onClick={() => setFillDraft(null)}>
								取消
							</Button>
							<Button
								size="sm"
								variant="default"
								disabled={recordFillMutation.isPending || isHistoricalReadOnly}
								onClick={() => recordFillMutation.mutate(fillDraft)}
								data-testid="signal-fill-submit"
							>
								{recordFillMutation.isPending ? "写入账本中…" : `确认写入「${fillDraft.accountName}」账本`}
							</Button>
						</div>
					</div>
				</section>
			)}

			{/* Inline PA/ICT/Wyckoff Veto Panel with 3-mode Veto Preview */}
			{vetoDraft && (
				<section
					aria-label="放弃信号并选择否决理由"
					data-testid="signal-veto-panel"
					className="rounded-(--radius-md) border border-(--risk-medium-fg)/60 bg-(--color-surface-1) p-3 text-xs space-y-3"
				>
					<h2 className="text-sm font-semibold text-(--color-foreground)">
						放弃信号并记录否决理由 · {vetoDraft.row.ticker} {vetoDraft.row.name}
					</h2>
					{vetoPreviewResult && (
						<div
							data-testid="signal-veto-preview-box"
							data-veto-mode={vetoPreviewResult.mode}
							className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5 space-y-1.5 font-data tabular-nums"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<span className="font-sans font-medium text-(--text-primary)">
									否决影响预览 ·{" "}
									{vetoPreviewResult.mode === "single_view"
										? "单笔视角"
										: vetoPreviewResult.mode === "in_batch"
											? "已入选批量"
											: "未入选批量（不影响当前批量现金）"}
								</span>
								<span className="text-(--text-tertiary)">VaR：未重算 · 压力测试：未重算</span>
							</div>
							<div className="grid gap-2 sm:grid-cols-3 text-(--text-secondary)">
								<span>
									批量现金变化 ¥
									{new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(
										vetoPreviewResult.batch_cash_delta,
									)}
								</span>
								<span>
									独立假设现金变化 {vetoPreviewResult.standalone_cash_delta >= 0 ? "+" : "−"}¥
									{new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(
										Math.abs(vetoPreviewResult.standalone_cash_delta),
									)}
								</span>
								<span>
									{vetoPreviewResult.industry} 占比 {(vetoPreviewResult.industry_weight_before * 100).toFixed(1)}% →{" "}
									{(vetoPreviewResult.industry_weight_after * 100).toFixed(1)}% · 冲突变化{" "}
									{vetoPreviewResult.conflict_count_delta}
								</span>
							</div>
							{!vetoPreviewResult.can_veto && vetoPreviewResult.block_reason && (
								<p role="alert" className="font-sans text-(--status-danger-fg)">
									{vetoPreviewResult.block_reason}
								</p>
							)}
						</div>
					)}
					<div className="grid gap-2 sm:grid-cols-2">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							PA / ICT / 威科夫否决主理由
							<select
								aria-label="否决理由代码"
								value={vetoDraft.reasonCode}
								onChange={(e) => setVetoDraft({ ...vetoDraft, reasonCode: e.currentTarget.value })}
								className={INPUT_CLASS}
							>
								{VETO_REASONS.map((item) => (
									<option key={item.code} value={item.code}>
										{item.label}
									</option>
								))}
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							复盘备注（事后核算 Veto Alpha）
							<input
								aria-label="否决备注"
								value={vetoDraft.note}
								onChange={(e) => setVetoDraft({ ...vetoDraft, note: e.currentTarget.value })}
								placeholder="记录盘面形态、量价背离或阻力结构依据…"
								className={INPUT_CLASS}
							/>
						</label>
					</div>
					<div className="flex items-center justify-end gap-2">
						<Button size="sm" variant="secondary" onClick={() => setVetoDraft(null)}>
							取消
						</Button>
						<Button
							size="sm"
							variant="default"
							disabled={vetoMutation.isPending || isHistoricalReadOnly || vetoPreviewResult?.can_veto === false}
							onClick={() => vetoMutation.mutate(vetoDraft)}
							data-testid="signal-veto-submit"
						>
							{vetoMutation.isPending ? "保存否决中…" : "确认放弃并记录 Veto"}
						</Button>
					</div>
				</section>
			)}
		</div>
	);

	if (!renderQuickChartSplit) return content;

	return renderQuickChartSplit({
		children: content,
		open: quickChartOpen && quickChartTarget !== null,
		target: quickChartTarget,
		onClose: () => setQuickChartOpen(false),
		returnFocusEl,
	});
}
