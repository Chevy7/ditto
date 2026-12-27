import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { type ManualFillDraft, PRESET_TRADE_TAGS } from "../model/signals-view-model";

const INPUT_CLASS =
	"rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface SignalsManualFillPanelProps {
	readonly fillDraft: ManualFillDraft;
	readonly fillDeviation: {
		readonly qtyDelta: number | null;
		readonly priceDelta: number | null;
		readonly priceDeltaPct: number | null;
	} | null;
	readonly isHistoricalReadOnly: boolean;
	readonly isSubmitting: boolean;
	readonly onUpdateDraft: (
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
	) => void;
	readonly onClose: () => void;
	readonly onSubmit: (draft: ManualFillDraft) => void;
}

/**
 * Hairline Manual Fill Recording Form carrying 1R single-source snapshot,
 * planned-vs-actual deviation checks, and strict target-account isolation.
 */
export function SignalsManualFillPanel({
	fillDraft,
	fillDeviation,
	isHistoricalReadOnly,
	isSubmitting,
	onUpdateDraft,
	onClose,
	onSubmit,
}: SignalsManualFillPanelProps) {
	const tick = fillDraft.row.price_increment;
	const decimals = tick === 0.001 ? 3 : tick === 0.01 ? 2 : undefined;
	return (
		<section
			aria-label="记入实盘成交"
			data-testid="signal-manual-fill-panel"
			className="space-y-3 border-t-2 border-(--brand-accent) bg-(--surface-panel-base) p-3.5 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="text-sm font-semibold text-(--text-primary)">
						记入实盘成交 · {fillDraft.row.ticker} {fillDraft.row.name}（{fillDraft.side === "sell" ? "卖出" : "买入"}）
					</h2>
					<span
						data-testid="signal-fill-target-account"
						className="rounded-(--radius-2) border border-(--chart-combo-manual)/50 bg-(--surface-canvas) px-2 py-0.5 font-medium text-(--chart-combo-manual)"
					>
						目标实盘账户：Manual · {fillDraft.accountName}
					</span>
					{fillDraft.row.direction === "hold" && (
						<select
							aria-label="持有调仓方向"
							value={fillDraft.side}
							onChange={(e) => onUpdateDraft({ side: e.currentTarget.value as "buy" | "sell" })}
							className={INPUT_CLASS}
						>
							<option value="buy">加仓买入</option>
							<option value="sell">减仓卖出</option>
						</select>
					)}
				</div>
				<span className="font-data text-(--text-tertiary)">signal_id: {fillDraft.row.signal_id}</span>
			</div>

			<div className="grid divide-y divide-(--border-subtle) border-y border-(--border-subtle) bg-(--surface-canvas) lg:grid-cols-2 lg:divide-x lg:divide-y-0">
				<div data-testid="signal-fill-planned-summary" className="p-2.5">
					<div className="font-medium text-(--text-primary)">原计划 1R 方案（来自试算器）</div>
					<div className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1 font-data tabular-nums text-(--text-secondary)">
						<span>计划股数：{fillDraft.plannedQuantity.toLocaleString("zh-CN")} 股</span>
						<span>
							计划入场：¥
							{decimals === undefined
								? fillDraft.plannedEntrySnapshot
								: fillDraft.plannedEntrySnapshot.toFixed(decimals)}
						</span>
						<span>计划止损：¥{fillDraft.plannedStop || "—"}</span>
						<span>计划目标：¥{fillDraft.plannedTarget || "—"}</span>
						<span>
							计划 1R：
							{fillDraft.plannedRisk1rSnapshot === null ? "—" : `¥${fillDraft.plannedRisk1rSnapshot.toFixed(2)}`}
						</span>
						<span>信号日：{fillDraft.signalDate}</span>
					</div>
				</div>
				<div data-testid="signal-fill-deviation" className="p-2.5">
					<div className="font-medium text-(--text-primary)">实际成交偏差核对</div>
					<div className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1 font-data tabular-nums text-(--text-secondary)">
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
								? `${fillDeviation.priceDelta >= 0 ? "+" : ""}${fillDeviation.priceDelta.toFixed(decimals ?? 3)} (${fillDeviation.priceDeltaPct >= 0 ? "+" : ""}${fillDeviation.priceDeltaPct.toFixed(2)}%)`
								: "—"}
						</span>
						<span>实盘成交日：{fillDraft.tradeDate || "—"}</span>
						<span>实盘费用：¥{fillDraft.fees || "0.00"}</span>
					</div>
				</div>
			</div>

			<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
				<label className="grid gap-1 text-(--text-secondary)">
					实际成交股数
					<input
						aria-label="实盘成交股数"
						type="number"
						value={fillDraft.quantity}
						onChange={(e) => onUpdateDraft({ quantity: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					实际成交价格
					<input
						aria-label="实盘成交价"
						type="number"
						step={tick ?? "any"}
						value={fillDraft.price}
						onChange={(e) => onUpdateDraft({ price: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					实际手续费（元）
					<input
						aria-label="实际手续费"
						type="number"
						step="0.01"
						min="0"
						value={fillDraft.fees}
						onChange={(e) => onUpdateDraft({ fees: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
				<div className="grid gap-1 text-(--text-secondary)">
					<span>实际成交日期</span>
					<DittoDateInput
						ariaLabel="实际成交日期"
						value={fillDraft.tradeDate}
						onChange={(next) => onUpdateDraft({ tradeDate: next })}
					/>
				</div>
				<label className="grid gap-1 text-(--text-secondary)">
					成交时刻（HH:MM:SS）
					<input
						aria-label="成交时刻"
						data-testid="signal-fill-executed-at"
						type="text"
						placeholder="10:15:20"
						value={fillDraft.executedAt}
						onChange={(e) => onUpdateDraft({ executedAt: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
			</div>

			<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
				<label className="grid gap-1 text-(--text-secondary)">
					计划入场价
					<input
						aria-label="计划入场价"
						type="number"
						step={tick ?? "any"}
						value={fillDraft.plannedEntry}
						onChange={(e) => onUpdateDraft({ plannedEntry: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					结构止损价
					<input
						aria-label="结构止损价"
						type="number"
						step="any"
						value={fillDraft.plannedStop}
						onChange={(e) => onUpdateDraft({ plannedStop: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					计划目标价
					<input
						aria-label="计划目标价"
						type="number"
						step={tick ?? "any"}
						value={fillDraft.plannedTarget}
						onChange={(e) => onUpdateDraft({ plannedTarget: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					初始风险 1R（元）
					<input
						aria-label="初始风险 1R"
						type="number"
						step="10"
						value={fillDraft.risk1r}
						onChange={(e) => onUpdateDraft({ risk1r: e.currentTarget.value })}
						className={INPUT_CLASS}
					/>
				</label>
			</div>

			<div className="flex flex-wrap items-center gap-1.5">
				<span className="text-(--text-tertiary)">PA/ICT/威科夫标签：</span>
				{PRESET_TRADE_TAGS.map((tag) => {
					const active = fillDraft.tags.includes(tag);
					return (
						<button
							key={tag}
							type="button"
							aria-pressed={active}
							onClick={() =>
								onUpdateDraft({
									tags: active ? fillDraft.tags.filter((t) => t !== tag) : [...fillDraft.tags, tag],
								})
							}
							className={`rounded-(--radius-2) border px-2 py-0.5 text-xs ${
								active
									? "border-(--brand-accent) bg-(--brand-accent) text-(--brand-accent-fg)"
									: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
							}`}
						>
							{tag}
						</button>
					);
				})}
			</div>

			<div className="flex flex-wrap items-center justify-between gap-2 border-t border-(--border-subtle) pt-2">
				<span className="text-(--text-secondary)">
					即将写入账户：<strong className="text-(--chart-combo-manual)">Manual · {fillDraft.accountName}</strong>
				</span>
				<div className="flex items-center gap-2">
					<Button size="sm" variant="secondary" onClick={onClose}>
						取消
					</Button>
					<Button
						size="sm"
						variant="default"
						disabled={isSubmitting || isHistoricalReadOnly}
						onClick={() => onSubmit(fillDraft)}
						data-testid="signal-fill-submit"
					>
						{isSubmitting ? "写入账本中…" : `确认写入「${fillDraft.accountName}」账本`}
					</Button>
				</div>
			</div>
		</section>
	);
}
