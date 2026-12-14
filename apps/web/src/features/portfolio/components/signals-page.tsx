import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useCallback, useMemo, useRef, useState } from "react";
import {
	computeLocalPreTrade1R,
	DittoTable,
	type DittoTableColumn,
	type PreTrade1RApplyPayload,
	type PreTrade1RCalcInput,
	PreTrade1RCalculator,
	type PreTrade1RServerResult,
} from "@/components/data";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import { fetchManualAccounts, recordManualAccountEvent } from "../api/manual-accounts";
import { fetchPaperAccounts } from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	fetchSignalVetoes,
	fetchTodaySignals,
	recordSignalVeto,
	signalsV2Keys,
	sizePreTrade1R,
	type TodaySignalRowResponse,
} from "../api/signals-v2";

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
	return `signal-fill:${signalId}:${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function fmtPct(fraction: number): string {
	const val = fraction * 100;
	return `${val >= 0 ? "+" : "−"}${Math.abs(val).toFixed(1)}%`;
}

interface ManualFillDraft {
	readonly row: TodaySignalRowResponse;
	readonly side: "buy" | "sell";
	readonly idempotencyKey: string;
	readonly quantity: string;
	readonly price: string;
	readonly plannedEntry: string;
	readonly plannedStop: string;
	readonly plannedTarget: string;
	readonly risk1r: string;
	readonly tags: readonly string[];
	readonly note: string;
}

interface VetoDraft {
	readonly row: TodaySignalRowResponse;
	readonly reasonCode: string;
	readonly tags: readonly string[];
	readonly note: string;
}

export function SignalsPage({ renderQuickChartSplit }: SignalsPageProps = {}) {
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);

	const [signalDate, setSignalDate] = useState(() =>
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : shanghaiTodayIso(),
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

	const updateFillDraft = (patch: Partial<Omit<ManualFillDraft, "row" | "idempotencyKey">>) => {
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
	const effectivePaperId = paperAccountId || paperAccountsQuery.data?.[0]?.account_id || "";

	const signalsQuery = useQuery({
		queryKey: signalsV2Keys.today({
			signalDate,
			manualAccountId: effectiveManualId || undefined,
			paperAccountId: effectivePaperId || undefined,
		}),
		queryFn: () =>
			fetchTodaySignals({
				signalDate,
				manualAccountId: effectiveManualId || undefined,
				paperAccountId: effectivePaperId || undefined,
			}),
		enabled: Boolean(signalDate),
	});

	const vetoesQuery = useQuery({
		queryKey: signalsV2Keys.vetoes({ startDate: signalDate, endDate: signalDate }),
		queryFn: () => fetchSignalVetoes({ startDate: signalDate, endDate: signalDate }),
		enabled: Boolean(signalDate),
	});

	const signals = signalsQuery.data?.signals ?? [];
	const selectedSignal = useMemo(
		() => signals.find((s) => s.signal_id === selectedSignalId) ?? signals[0] ?? null,
		[selectedSignalId, signals],
	);
	selectedSignalIdRef.current = selectedSignal?.signal_id ?? null;

	const sizeMutation = useMutation({
		mutationFn: async (input: PreTrade1RCalcInput) => {
			const reqSeq = ++sizeRequestSeqRef.current;
			const reqSignalId = selectedSignal?.signal_id ?? null;
			const payload: Parameters<typeof sizePreTrade1R>[0] = {
				total_capital: input.totalCapital,
				risk_pct: input.riskPct,
				entry_price: input.entryPrice,
				stop_price: input.stopPrice,
				max_position_weight: 0.25,
				instrument_code: selectedSignal?.ts_code ?? "",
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
				positionWeightPct: Number(res.position_weight_pct),
				risk1r: Number(res.risk_1r),
				actualRiskPct: Number(res.actual_risk_pct),
				rewardRiskRatio: res.reward_risk_ratio !== null ? Number(res.reward_risk_ratio) : null,
				instrumentIndustry: res.instrument_industry,
				preBuyIndustryWeightPct: Number(res.pre_buy_industry_weight_pct),
				postBuyIndustryWeightPct: Number(res.post_buy_industry_weight_pct),
				postBuyIndustryBreakdown: res.post_buy_industry_breakdown.map((b) => ({
					industry: b.industry,
					preBuyWeightPct: Number(b.pre_buy_weight_pct),
					postBuyWeightPct: Number(b.post_buy_weight_pct),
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
			if (!effectiveManualId) throw new Error("请先在「三账户账本」创建或选择一个 Manual 账户");
			const qty = Number(draft.quantity);
			const price = Number(draft.price);
			if (!Number.isFinite(qty) || qty <= 0 || !Number.isFinite(price) || price <= 0) {
				throw new Error("股数与成交价必须大于 0");
			}
			const eventType = draft.side;
			const gross = qty * price;
			return recordManualAccountEvent(effectiveManualId, {
				event_type: eventType,
				trade_date: draft.row.intended_trade_date || signalDate,
				settlement_date: draft.row.intended_trade_date || signalDate,
				idempotency_key: draft.idempotencyKey,
				actor: "manual-trader",
				instrument_id: draft.row.instrument_id,
				quantity: qty,
				price,
				gross_amount: gross.toFixed(2),
				fees: (gross * 0.0003).toFixed(2),
				tax: eventType === "sell" ? (gross * 0.0005).toFixed(2) : "0",
				note: draft.note.trim() || `执行信号 ${draft.row.strategy_name}`,
				attachment_refs: [],
				planned_entry: draft.plannedEntry ? Number(draft.plannedEntry) : null,
				planned_stop: draft.plannedStop ? Number(draft.plannedStop) : null,
				planned_target: draft.plannedTarget ? Number(draft.plannedTarget) : null,
				risk_1r: draft.risk1r ? Number(draft.risk1r) : null,
				tags: [...draft.tags],
				signal_id: draft.row.signal_id,
			});
		},
		onSuccess: (_receipt, draft) => {
			setFillDraft(null);
			setFeedback({
				kind: "ok",
				text: `已记入 Manual 实盘账本：${draft.row.ts_code} ${draft.quantity} 股（含 1R 参数与 signal_id 追踪）。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalsV2Keys.all });
			void queryClient.invalidateQueries({ queryKey: tradingKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `记入实盘成交失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const vetoMutation = useMutation({
		mutationFn: async (draft: VetoDraft) => {
			if (draft.row.direction === "hold") {
				throw new Error("持有信号（hold）无须否决，仅买入/卖出调仓信号可记录 Veto");
			}
			return recordSignalVeto({
				signal_id: draft.row.signal_id,
				strategy_id: draft.row.strategy_id,
				signal_date: draft.row.signal_date,
				instrument_id: draft.row.instrument_id,
				ts_code: draft.row.ts_code,
				direction: draft.row.direction === "sell" ? "sell" : "buy",
				signal_weight: Math.max(draft.row.target_weight, 0.0001),
				reference_price: Math.max(draft.row.reference_price, 0.0001),
				veto_reason_code: draft.reasonCode,
				veto_tags: [...draft.tags],
				note: draft.note.trim(),
				...(effectiveManualId ? { account_id: effectiveManualId } : {}),
			});
		},
		onSuccess: (saved) => {
			setVetoDraft(null);
			setFeedback({
				kind: "ok",
				text: `已记录信号否决 ${saved.ts_code || saved.instrument_id}（${saved.veto_reason_code}），将自动计入复盘驾驶舱 Veto Alpha 腿。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalsV2Keys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `记录否决失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const openFillDraftFromRow = useCallback((row: TodaySignalRowResponse, prefill?: PreTrade1RApplyPayload) => {
		setVetoDraft(null);
		const refPrice = row.reference_price > 0 ? row.reference_price : 10;
		const defaultStop = Number((refPrice * 0.92).toFixed(2));
		const defaultTarget = Number((refPrice * 1.15).toFixed(2));
		const auto1r = prefill
			? null
			: computeLocalPreTrade1R({
					totalCapital: 250_000,
					riskPct: 0.01,
					entryPrice: refPrice,
					stopPrice: defaultStop,
					targetPrice: defaultTarget,
					instrumentCode: row.ts_code,
				});
		const defaultQty = prefill
			? prefill.suggestedShares
			: auto1r && auto1r.suggestedShares > 0
				? auto1r.suggestedShares
				: (auto1r?.lotStep ?? 100);
		const defaultEntry = prefill ? prefill.entryPrice : refPrice;
		const defaultRisk1r = prefill
			? prefill.risk1r
			: auto1r && auto1r.risk1r > 0
				? auto1r.risk1r
				: Number((defaultQty * Math.max(defaultEntry - defaultStop, 0)).toFixed(2));
		const side: "buy" | "sell" =
			row.direction === "sell"
				? "sell"
				: row.direction === "buy"
					? "buy"
					: row.weight_delta_vs_manual < 0
						? "sell"
						: "buy";

		setFillDraft({
			row,
			side,
			idempotencyKey: mintFillIdempotencyKey(row.signal_id),
			quantity: String(defaultQty),
			price: String(defaultEntry),
			plannedEntry: String(defaultEntry),
			plannedStop: String(prefill ? prefill.stopPrice : defaultStop),
			plannedTarget: prefill?.targetPrice ? String(prefill.targetPrice) : String(defaultTarget),
			risk1r: defaultRisk1r > 0 ? defaultRisk1r.toFixed(2) : "",
			tags: [],
			note: "",
		});
	}, []);

	const columns = useMemo<readonly DittoTableColumn<TodaySignalRowResponse>[]>(
		() => [
			{
				id: "instrument",
				header: "标的 / 策略",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ts_code,
				render: (row) => (
					<div className="flex flex-col">
						<span className="font-data font-medium text-(--color-foreground)">
							{row.ts_code} {row.name}
						</span>
						<span className="text-xs text-(--color-foreground-secondary)">
							{row.strategy_name} · #{row.rank} · {row.industry || "未分类"}
						</span>
					</div>
				),
			},
			{
				id: "direction",
				header: "方向",
				alwaysVisible: true,
				render: (row) => (
					<span
						className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-xs font-medium ${
							row.direction === "buy"
								? "border-(--market-up-fg)/40 bg-(--market-up-bg) text-(--market-up-fg)"
								: row.direction === "sell"
									? "border-(--market-down-fg)/40 bg-(--market-down-bg) text-(--market-down-fg)"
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
				header: "参考价",
				numeric: true,
				render: (row) => row.reference_price.toFixed(2),
			},
			{
				id: "minefields",
				header: "排雷与状态",
				render: (row) => (
					<div className="flex flex-wrap gap-1">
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
						{!row.is_one_word_limit && !row.is_suspended && !row.has_recent_unlock_30d && !row.is_vetoed && (
							<span className="text-xs text-(--color-foreground-secondary)">正常可交易</span>
						)}
					</div>
				),
			},
			{
				id: "actions",
				header: "执行动作",
				alwaysVisible: true,
				render: (row) => (
					<div className="flex items-center gap-1.5">
						<Button
							size="sm"
							variant="default"
							data-testid={`signal-fill-btn-${row.signal_id}`}
							onClick={() => openFillDraftFromRow(row)}
						>
							记入实盘成交
						</Button>
						<Button
							size="sm"
							variant="secondary"
							disabled={row.is_vetoed || row.direction === "hold"}
							data-testid={`signal-veto-btn-${row.signal_id}`}
							onClick={() => {
								setFillDraft(null);
								setVetoDraft({
									row,
									reasonCode: VETO_REASONS[0]!.code,
									tags: ["ICT_LiquiditySweep"],
									note: "",
								});
							}}
						>
							{row.is_vetoed ? "已否决" : row.direction === "hold" ? "持有免否决" : "放弃并选理由"}
						</Button>
					</div>
				),
			},
		],
		[openFillDraftFromRow],
	);

	const quickChartTarget = selectedSignal
		? {
				instrumentId: selectedSignal.instrument_id,
				ticker: selectedSignal.ts_code,
				name: selectedSignal.name,
				observeDate: signalDate,
			}
		: null;

	const minefieldCount = signals.filter((s) => s.is_one_word_limit || s.is_suspended || s.has_recent_unlock_30d).length;

	const content = (
		<div data-testid="portfolio-signals-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			<header
				data-info-level="l1"
				data-info-unit="portfolio-signals-summary"
				className="flex flex-wrap items-center justify-between gap-3 border-b border-(--color-border-subtle) pb-3"
			>
				<div>
					<h1 className="text-lg font-semibold text-(--color-foreground)">今日执行与信号流</h1>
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
							value={signalDate}
							onChange={(e) => setSignalDate(e.currentTarget.value)}
							className={INPUT_CLASS}
						/>
					</label>
					<select
						aria-label="对照 Manual 账户"
						value={effectiveManualId}
						onChange={(e) => setManualAccountId(e.currentTarget.value)}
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
				</div>
			</header>

			<div className="grid gap-2 sm:grid-cols-4 text-xs">
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="text-(--color-foreground-secondary)">活跃策略数</div>
					<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
						{signalsQuery.data?.active_strategy_count ?? 0}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="text-(--color-foreground-secondary)">今日信号总数</div>
					<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
						{signals.length}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="text-(--color-foreground-secondary)">排雷提示</div>
					<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
						{minefieldCount}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="text-(--color-foreground-secondary)">已主动否决（Veto）</div>
					<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
						{signalsQuery.data?.veto_count ?? vetoesQuery.data?.length ?? 0}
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

			{/* Embedded Pre-Trade 1R Calculator bound to selected signal */}
			<PreTrade1RCalculator
				key={selectedSignal?.signal_id ?? "default-1r"}
				instrumentCode={selectedSignal?.ts_code ?? ""}
				instrumentName={selectedSignal?.name ?? ""}
				initialEntryPrice={selectedSignal?.reference_price ?? 10}
				initialStopPrice={selectedSignal ? Number((selectedSignal.reference_price * 0.92).toFixed(2)) : 9.2}
				initialTargetPrice={selectedSignal ? Number((selectedSignal.reference_price * 1.18).toFixed(2)) : 11.8}
				serverResult={serverSizeResult}
				isCalculatingServer={sizeMutation.isPending}
				onCalculateServer={(input) => sizeMutation.mutate(input)}
				onApplyToOrder={selectedSignal ? (payload) => openFillDraftFromRow(selectedSignal, payload) : undefined}
			/>

			{/* Active signals table */}
			<section aria-label="今日策略目标信号列表">
				{signalsQuery.isLoading ? (
					<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-6 text-center text-xs text-(--color-foreground-secondary)">
						正在读取 Active 策略今日信号包…
					</div>
				) : signalsQuery.isError ? (
					<div
						role="alert"
						className="rounded-(--radius-md) border border-(--risk-critical-fg) p-4 text-xs text-(--risk-critical-fg)"
					>
						读取信号失败：{String(signalsQuery.error)}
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

			{/* Inline Manual Fill drawer/panel carrying 1R & signal_id */}
			{fillDraft && (
				<section
					aria-label="记入实盘成交"
					data-testid="signal-manual-fill-panel"
					className="rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3 text-xs space-y-3"
				>
					<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
						<div className="flex items-center gap-2">
							<h2 className="text-sm font-semibold text-(--color-foreground)">
								记入实盘成交 · {fillDraft.row.ts_code} {fillDraft.row.name}（
								{fillDraft.side === "sell" ? "卖出" : "买入"}）
							</h2>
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
					<div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							成交股数
							<input
								aria-label="实盘成交股数"
								type="number"
								value={fillDraft.quantity}
								onChange={(e) => updateFillDraft({ quantity: e.currentTarget.value })}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							成交价格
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
							计划入场价
							<input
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
					<div className="flex items-center justify-end gap-2">
						<Button size="sm" variant="secondary" onClick={() => setFillDraft(null)}>
							取消
						</Button>
						<Button
							size="sm"
							variant="default"
							disabled={recordFillMutation.isPending}
							onClick={() => recordFillMutation.mutate(fillDraft)}
							data-testid="signal-fill-submit"
						>
							{recordFillMutation.isPending ? "写入账本中…" : "确认写入单手工账本"}
						</Button>
					</div>
				</section>
			)}

			{/* Inline PA/ICT/Wyckoff Veto Panel */}
			{vetoDraft && (
				<section
					aria-label="放弃信号并选择否决理由"
					data-testid="signal-veto-panel"
					className="rounded-(--radius-md) border border-(--risk-medium-fg)/60 bg-(--color-surface-1) p-3 text-xs space-y-3"
				>
					<h2 className="text-sm font-semibold text-(--color-foreground)">
						放弃信号并记录否决理由 · {vetoDraft.row.ts_code} {vetoDraft.row.name}
					</h2>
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
							disabled={vetoMutation.isPending}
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
