import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { IdentityText } from "@/components/ui/identity-text";
import { describeApiError } from "@/lib/api-error-text";
import { fetchPaperSignalSuggestions, type operatePaperOrder, type PaperSignalSuggestion } from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";

const INPUT_CLASS =
	"h-8 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) disabled:opacity-60";

export const OPERATOR_SNAPSHOT_SOURCE = "operator-snapshot";

export function isOperatorGivenSource(marketSource: string): boolean {
	return marketSource === OPERATOR_SNAPSHOT_SOURCE;
}

export function formatPaperMoney(value: string | number): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return String(value);
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
}

function nextCalendarDate(value: string): string {
	const date = new Date(`${value}T12:00:00Z`);
	date.setUTCDate(date.getUTCDate() + 1);
	return date.toISOString().slice(0, 10);
}

export type OrderDraftPrefill = {
	readonly instrumentId: string;
	readonly side: "buy" | "sell";
	readonly quantity: string;
	readonly close: string;
	readonly prevClose: string;
	readonly sourceSnapshotId: string;
	readonly draftKeySeed: string;
};

export function PaperOrderComposer({
	tradeDate,
	busy,
	governedEtf,
	prefill,
	onSubmit,
}: {
	readonly tradeDate: string;
	readonly busy: boolean;
	readonly governedEtf: boolean;
	readonly prefill: OrderDraftPrefill | null;
	readonly onSubmit: (body: Parameters<typeof operatePaperOrder>[1]) => Promise<void>;
}) {
	const [assetClass, setAssetClass] = useState<"stock" | "etf">("stock");
	const [instrumentId, setInstrumentId] = useState("600519");
	const [exchange, setExchange] = useState<"XSHG" | "XSHE">("XSHG");
	const [side, setSide] = useState<"buy" | "sell">("buy");
	const [orderType, setOrderType] = useState<"market" | "limit">("market");
	const [quantity, setQuantity] = useState("100");
	const [limitPrice, setLimitPrice] = useState("");
	const [close, setClose] = useState("10.00");
	const [prevClose, setPrevClose] = useState("9.90");
	const [settlementDate, setSettlementDate] = useState(() => nextCalendarDate(tradeDate));
	const [sourceSnapshotId, setSourceSnapshotId] = useState(`paper-ui:${tradeDate}:600519`);
	const [draftKey, setDraftKey] = useState<string>(() => crypto.randomUUID());
	const rekeyDraft = () => setDraftKey(crypto.randomUUID());
	const consumedSeeds = useRef<ReadonlySet<string>>(new Set());

	useEffect(() => {
		if (prefill === null) return;
		setInstrumentId(prefill.instrumentId);
		setSide(prefill.side);
		setQuantity(prefill.quantity);
		setClose(prefill.close);
		setPrevClose(prefill.prevClose);
		setSourceSnapshotId(prefill.sourceSnapshotId);
		setDraftKey(
			consumedSeeds.current.has(prefill.draftKeySeed)
				? `${prefill.draftKeySeed}:${crypto.randomUUID()}`
				: prefill.draftKeySeed,
		);
	}, [prefill]);

	async function submit(): Promise<void> {
		const instrument = Number(instrumentId);
		const price = Number(close);
		const previous = Number(prevClose);
		const decisionAt = `${tradeDate}T15:00:00+08:00`;
		try {
			await onSubmit({
				assumption: { assumption_id: "paper-default-v1", reference_price_field: "close", slippage_bps: 1, version: 1 },
				decision_at: decisionAt,
				execution_at: decisionAt,
				idempotency_key: `paper-operate:${draftKey}`,
				instrument_id: instrument,
				market: {
					amount: price * 1_000_000,
					as_of_date: tradeDate,
					avg_volume_20d: 1_000_000,
					close: price,
					dataset_id: assetClass === "stock" ? "stock_daily" : "etf_daily",
					high: price,
					is_suspended: false,
					limit_down: Number((previous * 0.9).toFixed(2)),
					limit_up: Number((previous * 1.1).toFixed(2)),
					low: price,
					observed_at: decisionAt,
					open: price,
					phase: "POST_CLOSE",
					prev_close: previous,
					source: OPERATOR_SNAPSHOT_SOURCE,
					source_snapshot_id: sourceSnapshotId,
					volume: 1_000_000,
				},
				order_id: `paper-order:${draftKey}`,
				order_type: orderType,
				price: orderType === "limit" ? Number(limitPrice) : null,
				quantity: Number(quantity),
				rules: {
					asset_class: assetClass,
					board_segment: assetClass === "stock" ? "main" : "fund",
					commission_rate: 0.0003,
					currency: "CNY",
					exchange,
					lifecycle_state: "listed",
					lot_size: 100,
					min_order_quantity: 1,
					min_commission: 5,
					multiplier: 1,
					price_limit_rate: 0.1,
					settlement_cycle: 1,
					stamp_duty_rate: assetClass === "stock" ? 0.0005 : 0,
					tick_size: 0.01,
					transfer_fee_rate: 0.00001,
				},
				settlement_date: settlementDate,
				side,
				trade_date: tradeDate,
			});
			if (draftKey.startsWith("signal:")) {
				consumedSeeds.current = new Set([...consumedSeeds.current, draftKey]);
			}
			rekeyDraft();
		} catch {
			// Retain draft key on failure for idempotent replay.
		}
	}

	return (
		<section className="space-y-3">
			<header className="border-b border-(--border-subtle) pb-2">
				<div className="flex items-center gap-2">
					<h2 className="text-sm font-semibold text-(--text-primary)">模拟订单</h2>
					<span
						className={`font-data text-[11px] ${governedEtf ? "text-(--text-secondary)" : "text-(--status-warn-fg)"}`}
					>
						{governedEtf ? "ETF 受管交接" : "人工条件模拟"}
					</span>
				</div>
				<p className="mt-1 text-xs leading-5 text-(--text-tertiary)">
					{governedEtf
						? "本会话由 ETF 配置交接链创建，人工条件模拟订单被服务端拒绝（fail-closed）；请回 ETF 配置复盘执行。"
						: "收盘价、昨收、涨跌停、费用规则与行情快照 ID 全部由人工给定，作为撮合的确定输入；Ditto 不读取行情源，成交与账本是模拟撮合产物，未经行情核验。"}
				</p>
			</header>
			<div className="grid gap-2.5 sm:grid-cols-2">
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					资产类型
					<select
						aria-label="Paper 资产类型"
						className={INPUT_CLASS}
						value={assetClass}
						onChange={(event) => {
							const next = event.currentTarget.value as "stock" | "etf";
							setAssetClass(next);
							if (next === "etf" && instrumentId === "600519") {
								setInstrumentId("510300");
								setSourceSnapshotId(`paper-ui:${tradeDate}:510300`);
							}
							rekeyDraft();
						}}
					>
						<option value="stock">A 股个股</option>
						<option value="etf">ETF</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					标的编号
					<input
						aria-label="模拟标的编号"
						className={INPUT_CLASS}
						value={instrumentId}
						onChange={(event) => {
							setInstrumentId(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					交易所
					<select
						aria-label="Paper 交易所"
						className={INPUT_CLASS}
						value={exchange}
						onChange={(event) => {
							setExchange(event.currentTarget.value as "XSHG" | "XSHE");
							rekeyDraft();
						}}
					>
						<option value="XSHG">上海 XSHG</option>
						<option value="XSHE">深圳 XSHE</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					方向
					<select
						aria-label="Paper 方向"
						className={INPUT_CLASS}
						value={side}
						onChange={(event) => {
							setSide(event.currentTarget.value as "buy" | "sell");
							rekeyDraft();
						}}
					>
						<option value="buy">买入</option>
						<option value="sell">卖出</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					订单类型
					<select
						aria-label="Paper 订单类型"
						className={INPUT_CLASS}
						value={orderType}
						onChange={(event) => {
							setOrderType(event.currentTarget.value as "market" | "limit");
							rekeyDraft();
						}}
					>
						<option value="market">市价</option>
						<option value="limit">限价</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					数量
					<input
						aria-label="Paper 数量"
						className={INPUT_CLASS}
						value={quantity}
						onChange={(event) => {
							setQuantity(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				{orderType === "limit" && (
					<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
						限价
						<input
							aria-label="Paper 限价"
							className={INPUT_CLASS}
							value={limitPrice}
							onChange={(event) => {
								setLimitPrice(event.currentTarget.value);
								rekeyDraft();
							}}
						/>
					</label>
				)}
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					收盘 / 参考价
					<input
						aria-label="Paper 收盘价"
						className={INPUT_CLASS}
						value={close}
						onChange={(event) => {
							setClose(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					昨收
					<input
						aria-label="Paper 昨收"
						className={INPUT_CLASS}
						value={prevClose}
						onChange={(event) => {
							setPrevClose(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				<div className="flex flex-col gap-1 text-xs text-(--text-secondary)">
					<span>交收日</span>
					<DittoDateInput
						ariaLabel="Paper 交收日"
						value={settlementDate}
						onChange={(next) => {
							setSettlementDate(next);
							rekeyDraft();
						}}
						className="w-full"
					/>
				</div>
				<label className="flex flex-col gap-1 text-xs text-(--text-secondary) sm:col-span-2">
					行情快照 ID（人工给定）
					<input
						aria-label="Paper 行情快照 ID"
						className={INPUT_CLASS}
						value={sourceSnapshotId}
						onChange={(event) => {
							setSourceSnapshotId(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
			</div>
			<footer className="flex flex-wrap items-center justify-between gap-2 border-t border-(--border-subtle) pt-2.5">
				<span className="text-[11px] text-(--text-tertiary)">
					{assetClass === "stock" ? "A 股 · 卖出印花税" : "ETF · 免印花税"} · 100 股/手 · T+1
				</span>
				<Button
					type="button"
					size="sm"
					disabled={busy || governedEtf || !instrumentId || !quantity || !close || !prevClose}
					onClick={() => void submit()}
				>
					提交模拟订单
				</Button>
			</footer>
		</section>
	);
}

export function PaperSignalSuggestionPanel({
	sessionId,
	tradeDate,
	busy,
	onConfirm,
}: {
	readonly sessionId: string;
	readonly tradeDate: string;
	readonly busy: boolean;
	readonly onConfirm: (suggestion: PaperSignalSuggestion) => void;
}) {
	const [signalDate, setSignalDate] = useState(tradeDate);
	const dateValid = /^\d{4}-\d{2}-\d{2}$/.test(signalDate);
	const suggestionsQuery = useQuery({
		queryKey: tradingKeys.paperSignalSuggestions(sessionId, signalDate),
		queryFn: () => fetchPaperSignalSuggestions(sessionId, signalDate),
		enabled: Boolean(sessionId) && dateValid,
	});
	const data = suggestionsQuery.data;

	return (
		<section className="space-y-2.5 border-b border-(--border-subtle) pb-3">
			<header>
				<div className="flex items-center gap-2">
					<h2 className="text-sm font-semibold text-(--text-primary)">信号建议</h2>
					<span className="text-[11px] text-(--text-secondary)">策略交接回放</span>
				</div>
				<p className="mt-0.5 text-xs text-(--text-tertiary)">
					按信号日回放绑定策略版本信号包，逐笔确认填入草稿后由人工提交。
				</p>
			</header>
			<div className="flex flex-col gap-1 text-xs text-(--text-secondary)">
				<span>信号日</span>
				<DittoDateInput ariaLabel="信号建议信号日" value={signalDate} onChange={setSignalDate} />
			</div>
			{suggestionsQuery.isError ? (
				<div role="alert" className="border-l-2 border-(--status-danger-fg) pl-2.5 text-xs text-(--status-danger-fg)">
					<p>信号建议加载失败，不虚构建议：{describeApiError(suggestionsQuery.error)}</p>
					<Button
						className="mt-1.5"
						type="button"
						size="xs"
						variant="outline"
						onClick={() => void suggestionsQuery.refetch()}
					>
						重试
					</Button>
				</div>
			) : dateValid ? (
				suggestionsQuery.isLoading || !data ? (
					<LoadingSkeleton variant="panel" rows={3} />
				) : (
					<div className="space-y-2 text-xs">
						<p className="break-words text-(--text-secondary)">
							{data.strategy_id} v{data.version} · 信号日 {data.signal_date}
							{data.package_checksum ? (
								<>
									{" "}
									· 包 <IdentityText value={data.package_checksum} />
								</>
							) : (
								""
							)}
						</p>
						{data.package_artifact_id ? (
							<p className="break-all font-data text-[11px] leading-4 text-(--text-tertiary)">
								<IdentityText value={data.package_artifact_id} />
							</p>
						) : null}
						{data.reason === "ok" ? (
							<ul className="divide-y divide-(--border-subtle) border-t border-(--border-subtle)">
								{data.suggestions.map((row) => {
									const confirmable =
										(row.direction === "buy" || row.direction === "sell") &&
										row.sizing_readiness !== "blocked" &&
										row.rounded_quantity !== null &&
										row.rounded_quantity > 0;
									return (
										<li key={row.intent_id} className="space-y-1 py-2">
											<div className="flex flex-wrap items-baseline justify-between gap-2">
												<span className="font-data font-semibold text-(--text-primary)">
													{row.direction === "buy" ? "买入" : row.direction === "sell" ? "卖出" : row.direction}{" "}
													{row.instrument_id}
												</span>
												<span className="font-data text-(--text-secondary)">
													建议 {row.rounded_quantity ?? "—"} 股
													{row.reference_price !== null ? ` · 参考价 ${row.reference_price}` : ""}
												</span>
											</div>
											<div className="flex flex-wrap gap-x-3 text-[11px] text-(--text-tertiary)">
												<span>目标 {(row.target_weight * 100).toFixed(2)}%</span>
												<span>当前 {(row.current_weight * 100).toFixed(2)}%</span>
												<span>Δ {(row.delta_weight * 100).toFixed(2)}%</span>
												{row.cash_impact !== null ? <span>现金 {formatPaperMoney(row.cash_impact + 0)}</span> : null}
												{row.sizing_reason ? <span className="break-all">{row.sizing_reason}</span> : null}
											</div>
											<div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
												<span
													title={row.intent_id}
													className="max-w-44 truncate font-data text-[11px] text-(--text-tertiary)"
												>
													<IdentityText value={row.intent_id} />
												</span>
												<Button
													type="button"
													size="xs"
													variant="outline"
													disabled={busy || !confirmable}
													title={
														confirmable
															? "确认该建议并填入模拟订单草稿"
															: (row.sizing_reason ?? "该建议不可确认（方向、sizing 或数量不满足）")
													}
													onClick={() => onConfirm(row)}
												>
													确认并填入草稿
												</Button>
											</div>
										</li>
									);
								})}
							</ul>
						) : (
							<p className="text-(--text-secondary)">
								{data.reason === "no_rebalance"
									? "信号已回放：目标组合与当前持仓一致，无调仓建议。"
									: data.reason === "package_integrity_invalid"
										? "信号包完整性校验失败，信号不可回放：不虚构建议。"
										: data.reason === "package_ambiguous"
											? "同一策略版本与信号日存在多个有效信号包，需人工复核：不虚构建议。"
											: "该信号日没有可回放的信号包：不虚构建议。"}
							</p>
						)}
					</div>
				)
			) : (
				<p className="text-xs text-(--text-secondary)">信号日不完整，未发起回放：不虚构建议。</p>
			)}
		</section>
	);
}
