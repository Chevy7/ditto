import { useEffect, useId, useMemo, useRef, useState } from "react";
import { floorSharesToLot, QuantDecimal, resolveBoardLotRules } from "@/lib/quant-decimal";

export interface PreTrade1RCalcInput {
	readonly totalCapital: number;
	readonly riskPct: number;
	readonly entryPrice: number;
	readonly stopPrice: number;
	readonly targetPrice?: number | null | undefined;
	readonly instrumentCode?: string | undefined;
	readonly board?: string | null | undefined;
	readonly availableCash?: number | null | undefined;
	readonly maxPositionWeight?: number | undefined;
}

export interface PreTrade1RLocalResult {
	readonly lotStep: number;
	readonly isStarBoard: boolean;
	readonly riskBudget: number;
	readonly riskPerShare: number;
	readonly rawShares: number;
	readonly suggestedShares: number;
	readonly notionalAmount: number;
	readonly positionWeightPct: number;
	readonly risk1r: number;
	readonly actualRiskPct: number;
	readonly rewardRiskRatio: number | null;
	readonly cappedByCash: boolean;
	readonly cappedByWeight: boolean;
	readonly valid: boolean;
	readonly validationError: string | null;
}

export interface IndustryConcentrationItem {
	readonly industry: string;
	readonly preBuyWeightPct: number;
	readonly postBuyWeightPct: number;
}

export interface PreTrade1RServerResult {
	readonly minBuyQty?: number | undefined;
	readonly buyStepQty?: number | undefined;
	readonly priceIncrement?: number | undefined;
	readonly lotStep: number;
	readonly isStarBoard: boolean;
	readonly suggestedShares: number;
	readonly notionalAmount: number;
	readonly positionWeightPct: number;
	readonly risk1r: number;
	readonly actualRiskPct: number;
	readonly rewardRiskRatio: number | null;
	readonly instrumentIndustry: string;
	readonly preBuyIndustryWeightPct: number;
	readonly postBuyIndustryWeightPct: number;
	readonly postBuyIndustryBreakdown: readonly IndustryConcentrationItem[];
}

export interface PreTrade1RApplyPayload {
	readonly suggestedShares: number;
	readonly entryPrice: number;
	readonly stopPrice: number;
	readonly targetPrice: number | null;
	readonly risk1r: number;
}

export interface PreTrade1RCalculatorProps {
	readonly instrumentCode?: string | undefined;
	readonly instrumentName?: string | undefined;
	readonly board?: string | null | undefined;
	readonly initialCapital?: number | undefined;
	readonly initialRiskPct?: number | undefined;
	readonly initialEntryPrice?: number | undefined;
	readonly initialStopPrice?: number | undefined;
	readonly initialTargetPrice?: number | undefined;
	readonly capital?: string | undefined;
	readonly onCapitalChange?: ((value: string) => void) | undefined;
	readonly riskPct?: string | undefined;
	readonly onRiskPctChange?: ((value: string) => void) | undefined;
	readonly entryPrice?: string | undefined;
	readonly onEntryPriceChange?: ((value: string) => void) | undefined;
	readonly stopPrice?: string | undefined;
	readonly onStopPriceChange?: ((value: string) => void) | undefined;
	readonly targetPrice?: string | undefined;
	readonly onTargetPriceChange?: ((value: string) => void) | undefined;
	readonly standaloneMode?: boolean | undefined;
	readonly disabledWrite?: boolean | undefined;
	readonly writeDisabledReason?: string | undefined;
	readonly maxPositionWeight?: number | undefined;
	readonly availableCash?: number | null | undefined;
	readonly serverResult?: PreTrade1RServerResult | null | undefined;
	readonly isCalculatingServer?: boolean | undefined;
	readonly onCalculateServer?: ((input: PreTrade1RCalcInput) => void) | undefined;
	readonly onApplyToOrder?: ((payload: PreTrade1RApplyPayload) => void) | undefined;
	readonly testId?: string | undefined;
}

/**
 * Pure A-share pre-trade 1R lot calculator:
 * - Main / ChiNext / ETF: min 100, step 100 (floor to 100s)
 * - STAR board (`688*`/`689*` or board="STAR"): min 200, step 1 (0 when raw < 200)
 * - BSE (`8*`/`4*`/`920*`/`.BJ` or board="BSE"): min 100, step 1 (0 when raw < 100)
 */
export function computeLocalPreTrade1R(input: PreTrade1RCalcInput): PreTrade1RLocalResult {
	const rules = resolveBoardLotRules(input.instrumentCode, input.board);
	const { isStarBoard, minBuyQty: lotStep, buyStepQty } = rules;

	if (!Number.isFinite(input.totalCapital) || input.totalCapital <= 0) {
		return invalidResult(lotStep, isStarBoard, "总资金必须大于 0");
	}
	if (!Number.isFinite(input.riskPct) || input.riskPct <= 0 || input.riskPct > 0.2) {
		return invalidResult(lotStep, isStarBoard, "单笔风险比例须在 (0%, 20%] 之间");
	}
	if (!Number.isFinite(input.entryPrice) || input.entryPrice <= 0) {
		return invalidResult(lotStep, isStarBoard, "计划入场价必须大于 0");
	}
	if (!Number.isFinite(input.stopPrice) || input.stopPrice <= 0 || input.stopPrice >= input.entryPrice) {
		return invalidResult(lotStep, isStarBoard, "结构止损价须大于 0 且低于入场价");
	}

	const equity = QuantDecimal.from(input.totalCapital);
	const budget = equity.mul(input.riskPct).round(2);
	const riskBudget = budget.toNumber();
	const loss = QuantDecimal.from(input.entryPrice).sub(input.stopPrice);
	const riskPerShare = loss.toNumber();
	const rawShares = budget.wholeUnitsAt(loss);
	let cappedShares = rawShares;
	let cappedByCash = false;
	let cappedByWeight = false;

	const maxWeight = input.maxPositionWeight ?? 1.0;
	const weightCapShares = equity.mul(maxWeight).wholeUnitsAt(input.entryPrice);
	if (weightCapShares < cappedShares) {
		cappedShares = weightCapShares;
		cappedByWeight = true;
	}
	if (input.availableCash !== undefined && input.availableCash !== null && input.availableCash >= 0) {
		const cashCapShares = QuantDecimal.from(input.availableCash).wholeUnitsAt(input.entryPrice);
		if (cashCapShares < cappedShares) {
			cappedShares = cashCapShares;
			cappedByCash = true;
		}
	}

	const suggestedShares = floorSharesToLot(cappedShares, lotStep, buyStepQty);
	const notionalAmount = QuantDecimal.from(input.entryPrice).mul(suggestedShares).round(2).toNumber();
	const positionWeightPct = (notionalAmount / input.totalCapital) * 100;
	const risk1r = loss.mul(suggestedShares).round(2).toNumber();
	const actualRiskPct = (risk1r / input.totalCapital) * 100;
	const rewardRiskRatio =
		input.targetPrice !== undefined && input.targetPrice !== null && input.targetPrice > input.entryPrice
			? (input.targetPrice - input.entryPrice) / riskPerShare
			: null;

	return {
		lotStep,
		isStarBoard,
		riskBudget,
		riskPerShare,
		rawShares,
		suggestedShares,
		notionalAmount,
		positionWeightPct,
		risk1r,
		actualRiskPct,
		rewardRiskRatio,
		cappedByCash,
		cappedByWeight,
		valid: true,
		validationError: null,
	};
}

function invalidResult(lotStep: number, isStarBoard: boolean, message: string): PreTrade1RLocalResult {
	return {
		lotStep,
		isStarBoard,
		riskBudget: 0,
		riskPerShare: 0,
		rawShares: 0,
		suggestedShares: 0,
		notionalAmount: 0,
		positionWeightPct: 0,
		risk1r: 0,
		actualRiskPct: 0,
		rewardRiskRatio: null,
		cappedByCash: false,
		cappedByWeight: false,
		valid: false,
		validationError: message,
	};
}

function fmtMoney(val: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(val);
}

const INPUT_CLASS =
	"w-full rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-sm text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

/**
 * Interactive pre-trade 1R position sizing & post-buy SW L1 concentration calculator.
 */
export function PreTrade1RCalculator({
	instrumentCode = "",
	instrumentName = "",
	board = null,
	initialCapital = 250_000,
	initialRiskPct = 1.0,
	initialEntryPrice = 10,
	initialStopPrice = 9.2,
	initialTargetPrice = 12,
	capital,
	onCapitalChange,
	riskPct,
	onRiskPctChange,
	entryPrice,
	onEntryPriceChange,
	stopPrice,
	onStopPriceChange,
	targetPrice,
	onTargetPriceChange,
	standaloneMode = false,
	disabledWrite = false,
	writeDisabledReason,
	maxPositionWeight,
	availableCash = null,
	serverResult = null,
	isCalculatingServer = false,
	onCalculateServer,
	onApplyToOrder,
	testId = "pre-trade-1r-calculator",
}: PreTrade1RCalculatorProps) {
	const headingId = useId();
	const [internalCapitalStr, setInternalCapitalStr] = useState(String(initialCapital));
	const [internalRiskPctStr, setInternalRiskPctStr] = useState(String(initialRiskPct));
	const [internalEntryStr, setInternalEntryStr] = useState(String(initialEntryPrice));
	const [internalStopStr, setInternalStopStr] = useState(String(initialStopPrice));
	const [internalTargetStr, setInternalTargetStr] = useState(initialTargetPrice ? String(initialTargetPrice) : "");

	const capitalStr = capital ?? internalCapitalStr;
	const riskPctStr = riskPct ?? internalRiskPctStr;
	const entryStr = entryPrice ?? internalEntryStr;
	const stopStr = stopPrice ?? internalStopStr;
	const targetStr = targetPrice ?? internalTargetStr;

	const handleCapitalChange = (next: string) => {
		if (capital === undefined) setInternalCapitalStr(next);
		onCapitalChange?.(next);
	};
	const handleRiskPctChange = (next: string) => {
		if (riskPct === undefined) setInternalRiskPctStr(next);
		onRiskPctChange?.(next);
	};
	const handleEntryChange = (next: string) => {
		if (entryPrice === undefined) setInternalEntryStr(next);
		onEntryPriceChange?.(next);
	};
	const handleStopChange = (next: string) => {
		if (stopPrice === undefined) setInternalStopStr(next);
		onStopPriceChange?.(next);
	};
	const handleTargetChange = (next: string) => {
		if (targetPrice === undefined) setInternalTargetStr(next);
		onTargetPriceChange?.(next);
	};

	const parsedInput = useMemo<PreTrade1RCalcInput>(() => {
		const targetVal = targetStr.trim() ? Number(targetStr) : null;
		return {
			totalCapital: Number(capitalStr),
			riskPct: Number(riskPctStr) / 100,
			entryPrice: Number(entryStr),
			stopPrice: Number(stopStr),
			targetPrice: targetVal !== null && Number.isFinite(targetVal) ? targetVal : null,
			instrumentCode,
			board,
			availableCash,
			...(maxPositionWeight === undefined ? {} : { maxPositionWeight }),
		};
	}, [availableCash, maxPositionWeight, board, capitalStr, entryStr, instrumentCode, riskPctStr, stopStr, targetStr]);

	const inputSignature = `${capitalStr}|${riskPctStr}|${entryStr}|${stopStr}|${targetStr}|${instrumentCode ?? ""}|${board ?? ""}|${availableCash ?? ""}`;
	const [serverResultSig, setServerResultSig] = useState<string | null>(() => (serverResult ? inputSignature : null));
	const prevServerResultRef = useRef<PreTrade1RServerResult | null>(serverResult);
	useEffect(() => {
		if (serverResult !== prevServerResultRef.current) {
			prevServerResultRef.current = serverResult;
			setServerResultSig(serverResult ? inputSignature : null);
		}
	}, [serverResult, inputSignature]);

	const activeServerResult = serverResult !== null && serverResultSig === inputSignature ? serverResult : null;
	const isServerResultStale = serverResult !== null && activeServerResult === null;

	const local = useMemo(() => computeLocalPreTrade1R(parsedInput), [parsedInput]);
	const displayedShares = activeServerResult?.suggestedShares ?? local.suggestedShares;
	const displayedRisk1r = activeServerResult?.risk1r ?? local.risk1r;
	const displayedActualRiskPct = activeServerResult?.actualRiskPct ?? local.actualRiskPct;
	const displayedNotional = activeServerResult?.notionalAmount ?? local.notionalAmount;
	const displayedWeightPct = activeServerResult?.positionWeightPct ?? local.positionWeightPct;
	const displayedRr = activeServerResult?.rewardRiskRatio ?? local.rewardRiskRatio;
	const rules = resolveBoardLotRules(instrumentCode, board);
	const lot = {
		minBuyQty: activeServerResult?.minBuyQty ?? rules.minBuyQty,
		buyStepQty: activeServerResult?.buyStepQty ?? rules.buyStepQty,
	};
	const quoteStep = activeServerResult?.priceIncrement || rules.priceIncrement;
	const budgetPctThreshold = Number.isFinite(Number(riskPctStr)) && Number(riskPctStr) > 0 ? Number(riskPctStr) : 1.0;
	const exceedsBudgetLine = local.valid && displayedActualRiskPct > budgetPctThreshold;
	const budgetExcessCny = Math.max(0, displayedRisk1r - local.riskBudget);

	return (
		<section
			aria-labelledby={headingId}
			data-testid={testId}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<h2 id={headingId} className="text-sm font-semibold text-(--color-foreground)">
						事前 1R 仓位与风险试算器
					</h2>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						{instrumentCode ? `${instrumentCode} ${instrumentName} · ` : ""}
						{local.isStarBoard ? "科创板" : "新买入"} · 理论止损参与试算
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2">
					{standaloneMode && (
						<span
							data-testid={`${testId}-standalone-badge`}
							className="rounded-(--radius-sm) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-2 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
						>
							独立试算 · 不关联当前信号
						</span>
					)}
					<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2 py-0.5 font-data text-xs text-(--color-foreground-secondary)">
						起报 {lot.minBuyQty} 股 · 递增 {lot.buyStepQty} 股
					</span>
				</div>
			</div>

			<div className="mt-2.5 grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
				<label className="grid gap-1 text-xs text-(--color-foreground-secondary)">
					总资金（元）
					<input
						aria-label="总资金"
						type="number"
						step="1000"
						value={capitalStr}
						onChange={(e) => handleCapitalChange(e.currentTarget.value)}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-xs text-(--color-foreground-secondary)">
					单笔风险（%）
					<input
						aria-label="单笔风险比例"
						type="number"
						step="0.25"
						min="0.1"
						max="20"
						value={riskPctStr}
						onChange={(e) => handleRiskPctChange(e.currentTarget.value)}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-xs text-(--color-foreground-secondary)">
					入场价
					<input
						aria-label="计划入场价"
						type="number"
						step={quoteStep}
						value={entryStr}
						onChange={(e) => handleEntryChange(e.currentTarget.value)}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-xs text-(--color-foreground-secondary)">
					结构止损价
					<input
						aria-label="结构止损价"
						type="number"
						step="0.01"
						value={stopStr}
						onChange={(e) => handleStopChange(e.currentTarget.value)}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-xs text-(--color-foreground-secondary)">
					目标价（选填）
					<input
						aria-label="计划目标价"
						type="number"
						step="0.01"
						value={targetStr}
						onChange={(e) => handleTargetChange(e.currentTarget.value)}
						className={INPUT_CLASS}
					/>
				</label>
			</div>

			{local.validationError ? (
				<p role="alert" className="mt-2 text-xs text-(--risk-critical-fg)">
					{local.validationError}
				</p>
			) : (
				<div className="mt-3 grid gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5 sm:grid-cols-2 lg:grid-cols-5">
					<div>
						<div className="text-xs text-(--color-foreground-secondary)">建议股数</div>
						<div
							data-testid={`${testId}-shares`}
							className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)"
						>
							{displayedShares.toLocaleString("zh-CN")} 股
						</div>
					</div>
					<div>
						<div className="text-xs text-(--color-foreground-secondary)">初始风险 1R</div>
						<div
							data-testid={`${testId}-risk1r`}
							className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)"
						>
							¥{fmtMoney(displayedRisk1r)}
						</div>
						<div
							data-testid={`${testId}-risk1r-4dp`}
							className={`min-h-4 font-data text-xs tabular-nums ${
								exceedsBudgetLine ? "text-(--status-danger-fg)" : "text-(--text-secondary)"
							}`}
						>
							占比 {displayedActualRiskPct.toFixed(4)}%
							{exceedsBudgetLine ? ` · 超预算 +¥${fmtMoney(budgetExcessCny)}` : ""}
						</div>
					</div>
					<div>
						<div className="text-xs text-(--color-foreground-secondary)">占用金额 / 仓位</div>
						<div className="mt-0.5 font-data text-sm tabular-nums text-(--color-foreground)">
							¥{fmtMoney(displayedNotional)} ({displayedWeightPct.toFixed(1)}%)
						</div>
					</div>
					<div>
						<div className="text-xs text-(--color-foreground-secondary)">预期盈亏比</div>
						<div className="mt-0.5 font-data text-sm tabular-nums text-(--color-foreground)">
							{displayedRr !== null ? `${displayedRr.toFixed(2)} R` : "—"}
						</div>
					</div>
					<div>
						<div className="text-xs text-(--color-foreground-secondary)">买入后行业集中度</div>
						<div className="mt-0.5 font-data text-sm tabular-nums text-(--color-foreground)">
							{activeServerResult
								? `${activeServerResult.instrumentIndustry} ${activeServerResult.preBuyIndustryWeightPct.toFixed(1)}% → ${activeServerResult.postBuyIndustryWeightPct.toFixed(1)}% / 30%${activeServerResult.postBuyIndustryWeightPct > 30 ? ` · 超 ${(activeServerResult.postBuyIndustryWeightPct - 30).toFixed(1)} 个百分点` : ""}`
								: "点击试算核对申万一级"}
						</div>
					</div>
				</div>
			)}

			{isServerResultStale && (
				<p data-testid={`${testId}-stale-hint`} className="mt-2 text-xs text-(--risk-medium-fg)">
					参数已变更，当前显示为本地实时 1R 试算；如需更新申万行业集中度请重新点击「核算行业集中度」。
				</p>
			)}

			{activeServerResult && activeServerResult.postBuyIndustryBreakdown.length > 0 && (
				<div className="mt-2 space-y-1 text-xs">
					<p className="font-medium text-(--color-foreground-secondary)">申万一级行业买入后集中度预览</p>
					{activeServerResult.postBuyIndustryBreakdown.slice(0, 5).map((row) => (
						<div key={row.industry} className="flex items-center justify-between gap-2 font-data tabular-nums">
							<span className="truncate text-(--color-foreground)">{row.industry}</span>
							<span className="text-(--color-foreground-secondary)">
								{row.preBuyWeightPct.toFixed(1)}% →{" "}
								<strong className="text-(--color-foreground)">{row.postBuyWeightPct.toFixed(1)}%</strong>
							</span>
						</div>
					))}
				</div>
			)}

			<div className="mt-3 flex flex-wrap items-center justify-end gap-2">
				{onCalculateServer && (
					<button
						type="button"
						disabled={!local.valid || isCalculatingServer}
						onClick={() => onCalculateServer(parsedInput)}
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg) disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					>
						{isCalculatingServer ? "试算中…" : "核算行业集中度"}
					</button>
				)}
				{onApplyToOrder && (
					<button
						type="button"
						disabled={!local.valid || displayedShares <= 0 || disabledWrite}
						title={disabledWrite ? (writeDisabledReason ?? "历史快照只读模式已禁用实盘录单") : undefined}
						onClick={() =>
							onApplyToOrder({
								suggestedShares: displayedShares,
								entryPrice: parsedInput.entryPrice,
								stopPrice: parsedInput.stopPrice,
								targetPrice: parsedInput.targetPrice ?? null,
								risk1r: displayedRisk1r,
							})
						}
						className="rounded-(--radius-sm) bg-(--action-primary-bg) px-3 py-1.5 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover) disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					>
						{disabledWrite
							? (writeDisabledReason ?? "历史只读 · 禁录单")
							: `带入实盘录单（${displayedShares} 股 / 1R ¥${fmtMoney(displayedRisk1r)}）`}
					</button>
				)}
			</div>
		</section>
	);
}
