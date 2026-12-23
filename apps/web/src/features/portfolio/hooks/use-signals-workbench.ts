import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
	computeLocalPreTrade1R,
	type PreTrade1RApplyPayload,
	type PreTrade1RCalcInput,
	type PreTrade1RServerResult,
} from "@/components/data";
import {
	type BatchSignalItemRequest,
	type BatchSimulateResponse,
	batchSimulateSignals,
	previewSignalVeto,
	type SignalPlanDetailResponse,
	signalPlanKeys,
	unvetoSignalPlan,
	useSignalPlansProgress,
	type VetoPreviewModeLiteral,
	type VetoPreviewResponse,
	vetoSignalPlan,
} from "@/entities/account";
import {
	fetchLiveMicrostructure,
	type LiveMicrostructureItemResponse,
	useLiveMicrostructure,
	useLiveQuotes,
} from "@/entities/instrument";
import { useQueryClockStore } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { shanghaiTodayIso } from "@/lib/format-market";
import { recordManualAccountEvent } from "../api/manual-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	adaptLotDiagnosticsToViewModel,
	diagnoseSignalBasketLots,
	type PreOpenCheckItemResponse,
	type PreOpenCheckResponse,
	recordSignalVeto,
	runSignalsPreOpenCheck,
	signalsKeys,
	sizePreTrade1R,
	type TodaySignalRowResponse,
} from "../api/signals";
import { downloadTextBlob } from "../lib/download";
import {
	formatOrderBasketCsv,
	ORDER_BASKET_FORMAT_OPTIONS,
	type OrderBasketFormat,
	type OrderBasketRowInput,
} from "../lib/order-basket-export";
import {
	DEFAULT_1R_CAPITAL,
	DEFAULT_1R_RISK_PCT,
	DEFAULT_1R_STOP_RATIO,
	DEFAULT_1R_TARGET_RATIO,
	defaultPlanForSignal,
	isAuctionAnomaly,
	isMorningAuctionWindow,
	type ManualFillDraft,
	makeFillDraftKey,
	mintFillIdempotencyKey,
	type SignalFeedback,
	type SignalPlanParams,
	type SignalsViewMode,
	VETO_REASONS,
	type VetoDraft,
} from "../model/signals-view-model";
import { signalsQueries } from "../queries/signals-queries";

export function useSignalsWorkbench(initialViewMode: SignalsViewMode, onViewModeChange?: (m: SignalsViewMode) => void) {
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const isHistoricalReadOnly = clockMode === "historical";

	const [viewMode, setViewModeState] = useState<SignalsViewMode>(initialViewMode);
	useEffect(() => {
		setViewModeState(initialViewMode);
	}, [initialViewMode]);

	const setViewMode = useCallback(
		(next: SignalsViewMode) => {
			setViewModeState(next);
			onViewModeChange?.(next);
		},
		[onViewModeChange],
	);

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
	const preOpenSeqRef = useRef(0);
	const selectedSignalIdRef = useRef<string | null>(null);
	const [fillDraft, setFillDraft] = useState<ManualFillDraft | null>(null);
	const [vetoDraft, setVetoDraft] = useState<VetoDraft | null>(null);
	const [feedback, setFeedback] = useState<SignalFeedback | null>(null);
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
	const [basketFormat, setBasketFormat] = useState<OrderBasketFormat>("qmt");
	const [batchSelectedIds, setBatchSelectedIds] = useState<readonly string[]>([]);
	const [batchRevision, setBatchRevision] = useState(0);
	const [batchSimResult, setBatchSimResult] = useState<BatchSimulateResponse | null>(null);
	const [vetoPreviewResult, setVetoPreviewResult] = useState<VetoPreviewResponse | null>(null);
	const [vetoRestoreMap, setVetoRestoreMap] = useState<
		Readonly<Record<string, { readonly wasInBatch: boolean; readonly revision: number }>>
	>({});
	const [locallyVetoedSignalIds, setLocallyVetoedSignalIds] = useState<readonly string[]>([]);
	const [strategyFilter, setStrategyFilter] = useState<string>("");
	const [nettedPortfolioOnly, setNettedPortfolioOnly] = useState<boolean>(false);
	const [auctionAnomalyOnly, setAuctionAnomalyOnly] = useState<boolean>(false);

	// React immediately to global QueryClock changes (including live cross-day rollover)
	const effectiveClockDate = clockMode === "historical" ? (clockAsOfDate ?? "") : (clockLiveDate ?? "");
	const prevClockSigRef = useRef(`${clockMode}|${effectiveClockDate}`);
	useEffect(() => {
		const prevSig = prevClockSigRef.current;
		const nextSig = `${clockMode}|${effectiveClockDate}`;
		if (nextSig === prevSig) return;
		prevClockSigRef.current = nextSig;
		// Initial liveDate hydration (live| -> live|D) must not clobber explicit URL dates.
		if (prevSig === "live|" && clockMode === "live") return;
		setFillDraft(null);
		setVetoDraft(null);
		setServerSizeResult(null);
		setSelectedSignalId(null);
		setQuickChartOpen(false);
		preOpenSeqRef.current += 1;
		setPreOpenResult(null);
		setCheckedMicrostructure(null);
		if (effectiveClockDate) {
			setSignalDate(effectiveClockDate);
		}
	}, [clockMode, effectiveClockDate]);

	const manualAccountsQuery = useQuery(signalsQueries.manualAccounts());
	const paperAccountsQuery = useQuery(signalsQueries.paperAccounts());

	const effectiveManualId = manualAccountId || manualAccountsQuery.data?.[0]?.account_id || "";
	const activeManualAccountName = useMemo(() => {
		const matched = (manualAccountsQuery.data ?? []).find((acc) => acc.account_id === effectiveManualId);
		return matched?.account_name ?? (effectiveManualId || "未选择 Manual 账户");
	}, [effectiveManualId, manualAccountsQuery.data]);
	const effectivePaperId = paperAccountId || paperAccountsQuery.data?.[0]?.account_id || "";

	const manualLedgerQuery = useQuery(signalsQueries.manualLedger(effectiveManualId, signalDate));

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

	// Fail-closed draft isolation
	useEffect(() => {
		if (fillDraft && (fillDraft.accountId !== effectiveManualId || fillDraft.signalDate !== signalDate)) {
			setFillDraft(null);
			setFeedback({ kind: "ok", text: "目标 Manual 账户或信号日已变更，原录单草稿已自动清空隔离。" });
		}
		if (vetoDraft && (vetoDraft.accountId !== effectiveManualId || vetoDraft.signalDate !== signalDate)) {
			setVetoDraft(null);
		}
	}, [effectiveManualId, fillDraft, signalDate, vetoDraft]);

	const signalsQuery = useQuery(
		signalsQueries.today({
			signalDate,
			manualAccountId: effectiveManualId || undefined,
			paperAccountId: effectivePaperId || undefined,
			clockMode,
			clockAsOfDate,
		}),
	);

	const vetoesQuery = useQuery(
		signalsQueries.vetoes({
			signalDate,
			clockMode,
			clockAsOfDate,
		}),
	);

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

	const preOpenByInstrumentId = useMemo(() => {
		const map = new Map<number, PreOpenCheckItemResponse>();
		for (const item of preOpenResult?.items ?? []) {
			map.set(item.instrument_id, item);
		}
		return map;
	}, [preOpenResult]);

	const baseSignals = useMemo(() => {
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

	const anomalyCount = useMemo(
		() => baseSignals.filter((s) => isAuctionAnomaly(s, preOpenByInstrumentId.get(s.instrument_id))).length,
		[baseSignals, preOpenByInstrumentId],
	);

	const signals = useMemo(() => {
		if (!auctionAnomalyOnly) return baseSignals;
		return baseSignals.filter((s) => isAuctionAnomaly(s, preOpenByInstrumentId.get(s.instrument_id)));
	}, [auctionAnomalyOnly, baseSignals, preOpenByInstrumentId]);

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

	const effectiveCapitalNum = useMemo(() => {
		const parsed = Number(effectiveCapitalStr);
		return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_1R_CAPITAL;
	}, [effectiveCapitalStr]);

	const effectiveStartingCash = useMemo(() => {
		const avail = Number(manualLedgerQuery.data?.snapshot.cash.available ?? 0);
		return Number.isFinite(avail) && avail > 0 ? avail : effectiveCapitalNum;
	}, [effectiveCapitalNum, manualLedgerQuery.data?.snapshot.cash.available]);

	const active1RNotional = useMemo(() => {
		if (serverSizeResult && serverSizeResult.notionalAmount > 0) {
			return serverSizeResult.notionalAmount;
		}
		if (!selectedSignal) return null;
		const riskPctNum = Number(riskPctStr) / 100;
		const entryNum = Number(activePlan.entry);
		const stopNum = Number(activePlan.stop);
		const targetNum = activePlan.target.trim() ? Number(activePlan.target) : null;
		const local = computeLocalPreTrade1R({
			totalCapital: effectiveCapitalNum,
			riskPct: Number.isFinite(riskPctNum) && riskPctNum > 0 ? riskPctNum : DEFAULT_1R_RISK_PCT / 100,
			entryPrice: Number.isFinite(entryNum) && entryNum > 0 ? entryNum : selectedSignal.reference_price || 10,
			stopPrice: Number.isFinite(stopNum) && stopNum > 0 ? stopNum : (selectedSignal.reference_price || 10) * 0.92,
			targetPrice: targetNum !== null && Number.isFinite(targetNum) ? targetNum : null,
			instrumentCode: selectedSignal.ticker,
		});
		return local.valid && local.notionalAmount > 0 ? local.notionalAmount : null;
	}, [activePlan, effectiveCapitalNum, riskPctStr, selectedSignal, serverSizeResult]);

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

	const updateFillDraft = useCallback(
		(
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
				prev ? { ...prev, ...patch, idempotencyKey: mintFillIdempotencyKey(prev.row.signal_id) } : null,
			);
		},
		[],
	);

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

	const preOpenMutation = useMutation({
		mutationFn: async () => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不执行盘前实时预检");
			const reqSeq = ++preOpenSeqRef.current;
			const riskPctNum = Number(riskPctStr) / 100;
			const items = signals.slice(0, 50).map((row) => {
				const plan = getPlanForRow(row);
				const entryNum = Number(plan.entry) || row.reference_price || 10;
				const stopNum = Number(plan.stop) || entryNum * DEFAULT_1R_STOP_RATIO;
				const local = computeLocalPreTrade1R({
					totalCapital: effectiveCapitalNum,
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
					...(Number.isFinite(stopNum) && stopNum > 0 ? { stop_loss_price: stopNum } : {}),
				};
			});
			const singleStrategyId =
				strategyFilter && !strategyFilter.startsWith("portfolio:")
					? strategyFilter
					: strategyFilterOptions.length === 1 && !strategyFilterOptions[0]!.isPortfolio
						? strategyFilterOptions[0]!.id
						: undefined;
			const preOpenAsOfDate = clockMode === "live" ? shanghaiTodayIso() : signalDate;
			const res = await runSignalsPreOpenCheck({
				as_of_date: preOpenAsOfDate,
				clock_mode: clockMode,
				items,
				...(effectiveManualId ? { account_id: effectiveManualId } : {}),
				...(singleStrategyId ? { strategy_id: singleStrategyId } : {}),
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
					// Microstructure depth is best-effort enrichment
				}
			}
			return { reqSeq, res, microItem };
		},
		onSuccess: ({ reqSeq, res, microItem }) => {
			if (reqSeq !== preOpenSeqRef.current) return;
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
			setFeedback({ kind: "error", text: `盘前预检失败：${describeApiError(err)}` });
		},
	});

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
			setFeedback({ kind: "error", text: `1R 试算失败：${describeApiError(err)}` });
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
			void queryClient.invalidateQueries({ queryKey: signalsKeys.all });
			void queryClient.invalidateQueries({ queryKey: tradingKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `记入实盘成交失败：${describeApiError(err)}` });
		},
	});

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
		onSuccess: (res) => setBatchSimResult(res),
		onError: (err) => {
			setFeedback({ kind: "error", text: `批量试算失败：${describeApiError(err)}` });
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
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可记录信号否决");
			if (draft.row.direction === "hold") {
				throw new Error("持有信号（hold）无须否决，仅买入/卖出调仓信号可记录 Veto");
			}
			const plan = getPlanForSignal(draft.row);
			if (plan?.confirmed_pending) throw new Error("已有待登记成交腿，禁止整笔否决");
			if (plan) await vetoSignalPlan(plan.plan_id);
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
			setVetoRestoreMap((prev) => ({ ...prev, [signalId]: { wasInBatch, revision: batchRevision } }));
			if (wasInBatch) setBatchSelectedIds((prev) => prev.filter((id) => id !== signalId));
			setLocallyVetoedSignalIds((prev) => (prev.includes(signalId) ? prev : [...prev, signalId]));
			setVetoDraft(null);
			setVetoPreviewResult(null);
			setFeedback({
				kind: "ok",
				text: `已记录信号否决 ${saved.ticker || saved.instrument_id}（${saved.veto_reason_code}），将自动计入复盘驾驶舱 Veto Alpha 腿。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalsKeys.all });
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `记录否决失败：${describeApiError(err)}` });
		},
	});

	const unvetoMutation = useMutation({
		mutationFn: async (row: TodaySignalRowResponse) => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可撤销否决");
			const plan = getPlanForSignal(row);
			if (plan) await unvetoSignalPlan(plan.plan_id);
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
			void queryClient.invalidateQueries({ queryKey: signalsKeys.all });
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `撤销否决失败：${describeApiError(err)}` });
		},
	});

	const openFillDraftFromRow = useCallback(
		(row: TodaySignalRowResponse, prefill?: PreTrade1RApplyPayload) => {
			if (isHistoricalReadOnly) return;
			setVetoDraft(null);
			setSelectedSignalId(row.signal_id);
			if (selectedSignalIdRef.current !== row.signal_id) setServerSizeResult(null);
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

			const sharedRiskPct = Number(riskPctStr) / 100;
			const auto1r = prefill
				? null
				: computeLocalPreTrade1R({
						totalCapital: effectiveCapitalNum,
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
			effectiveCapitalNum,
			effectiveManualId,
			getPlanForRow,
			isHistoricalReadOnly,
			riskPctStr,
			signalDate,
		],
	);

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
			return [{ tsCode: row.ticker, name: row.name, side, quantity: shares, price, strategyName: row.strategy_name }];
		});
	}, [batchSelectedIds, buildBatchItemForRow, getPlanForRow, getPlanForSignal, signals]);

	const handleDownloadBasketCsv = useCallback(() => {
		if (exportableBasketRows.length === 0) return;
		const csv = formatOrderBasketCsv(basketFormat, exportableBasketRows, { includeBom: true });
		const meta = ORDER_BASKET_FORMAT_OPTIONS.find((opt) => opt.id === basketFormat);
		const filename = `ditto-order-basket-${meta?.fileSuffix ?? basketFormat}-${signalDate}.csv`;
		downloadTextBlob(csv, filename);
		setFeedback({
			kind: "ok",
			text: `已导出 ${meta?.label ?? basketFormat} 指令篮子（${exportableBasketRows.length} 条，纯离线文件，不触发自动下单）。`,
		});
	}, [basketFormat, exportableBasketRows, signalDate]);

	const handleCopyBasketClipboard = useCallback(async () => {
		if (exportableBasketRows.length === 0) return;
		const text = formatOrderBasketCsv(basketFormat, exportableBasketRows, { includeBom: false });
		try {
			if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
			const meta = ORDER_BASKET_FORMAT_OPTIONS.find((opt) => opt.id === basketFormat);
			setFeedback({
				kind: "ok",
				text: `已复制 ${meta?.label ?? basketFormat} 指令篮子（${exportableBasketRows.length} 条）至剪贴板，请至券商终端核对后手动导入。`,
			});
		} catch (err) {
			setFeedback({ kind: "error", text: `复制指令篮子失败：${describeApiError(err)}` });
		}
	}, [basketFormat, exportableBasketRows]);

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

	const lotBasketItems = useMemo(
		() =>
			baseSignals
				.filter((row) => !row.is_vetoed && row.target_weight > 0 && row.reference_price > 0)
				.slice(0, 100)
				.map((row) => ({
					instrument_id: row.instrument_id,
					target_weight: row.target_weight,
					price: row.reference_price,
				})),
		[baseSignals],
	);

	const lotDiagnosticsQuery = useQuery({
		queryKey: [
			...signalsKeys.all,
			"lot-diagnostics",
			signalDate,
			clockPhase,
			effectiveManualId || "nav",
			effectiveCapitalNum,
			lotBasketItems.map((it) => `${it.instrument_id}:${it.target_weight.toFixed(4)}`).join(","),
		] as const,
		queryFn: ({ signal }) =>
			diagnoseSignalBasketLots(
				{
					as_of_date: signalDate,
					phase: clockPhase,
					...(effectiveManualId ? { account_id: effectiveManualId } : {}),
					account_nav_cny: effectiveCapitalNum,
					max_single_weight: 0.25,
					items: lotBasketItems,
				},
				signal,
			),
		select: adaptLotDiagnosticsToViewModel,
		enabled: lotBasketItems.length > 0,
		staleTime: 60_000,
		retry: false,
	});

	const showMorningAuctionPill = useMemo(() => isMorningAuctionWindow(), []);

	return {
		clockAsOfDate,
		isHistoricalReadOnly,
		viewMode,
		setViewMode,
		signalDate,
		setSignalDate: (rawDate: string) => {
			const clamped = isHistoricalReadOnly && clockAsOfDate && rawDate > clockAsOfDate ? clockAsOfDate : rawDate;
			setSignalDate(clamped);
			preOpenSeqRef.current += 1;
			setPreOpenResult(null);
			setCheckedMicrostructure(null);
			setFillDraft(null);
			setVetoDraft(null);
			setServerSizeResult(null);
		},
		effectiveManualId,
		setManualAccountId: (id: string) => {
			setManualAccountId(id);
			preOpenSeqRef.current += 1;
			setPreOpenResult(null);
			setCheckedMicrostructure(null);
			setFillDraft(null);
			setVetoDraft(null);
			setServerSizeResult(null);
		},
		manualAccounts: manualAccountsQuery.data ?? [],
		effectivePaperId,
		setPaperAccountId,
		paperAccounts: paperAccountsQuery.data ?? [],
		strategyFilter,
		setStrategyFilter,
		strategyFilterOptions,
		hasNettedPortfolioSignals,
		nettedPortfolioOnly,
		setNettedPortfolioOnly,
		auctionAnomalyOnly,
		setAuctionAnomalyOnly,
		showMorningAuctionPill,
		anomalyCount,
		signalsQuery,
		vetoesQuery,
		signals,
		baseSignals,
		selectedSignal,
		selectedSignalId,
		setSelectedSignalId,
		selectedPlan,
		selectedHasConfirmedPending,
		selectedSide,
		getPlanForSignal,
		liveQuotes,
		liveMicro,
		activeMicroItem,
		activePlan,
		active1RNotional,
		effectiveCapitalStr,
		effectiveCapitalNum,
		setCapitalOverride,
		riskPctStr,
		setRiskPctStr,
		standalonePlan,
		standaloneCalcOpen,
		setStandaloneCalcOpen,
		updateActivePlanField,
		serverSizeResult,
		setServerSizeResult,
		sizeMutation,
		preOpenResult,
		preOpenByInstrumentId,
		preOpenMutation,
		lotDiagnostics: lotDiagnosticsQuery.data ?? null,
		checkedMicrostructure,
		basketFormat,
		setBasketFormat,
		exportableBasketRows,
		handleDownloadBasketCsv,
		handleCopyBasketClipboard,
		batchSelectedIds,
		selectedBatchItems,
		toggleBatchSelection,
		buildBatchItemForRow,
		batchSimResult,
		batchSimulateMutation,
		fillDraft,
		setFillDraft,
		updateFillDraft,
		fillDeviation,
		openFillDraftFromRow,
		recordFillMutation,
		vetoDraft,
		setVetoDraft,
		vetoPreviewResult,
		openVetoForRow,
		vetoMutation,
		unvetoMutation,
		locallyVetoedSignalIds,
		feedback,
		setFeedback,
		quickChartOpen,
		setQuickChartOpen,
		returnFocusEl,
		setReturnFocusEl,
	};
}
