import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import type {
	AccountPositionSnapshot,
	ManualAccountEvent,
	ManualBusinessEventType,
	ManualEventBody,
	ManualFlowPosition,
} from "../api/manual-accounts";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";

const EVENT_OPTIONS: readonly { readonly value: ManualBusinessEventType; readonly label: string }[] = [
	{ value: "opening_cash", label: "期初现金" },
	{ value: "opening_position", label: "期初持仓" },
	{ value: "buy", label: "买入" },
	{ value: "sell", label: "卖出" },
	{ value: "deposit", label: "资金存入" },
	{ value: "withdrawal", label: "资金取出" },
	{ value: "fee", label: "费用" },
	{ value: "tax", label: "税费" },
	{ value: "interest", label: "利息" },
	{ value: "dividend", label: "分红" },
	{ value: "transfer_in", label: "证券转入" },
	{ value: "transfer_out", label: "证券转出" },
	{ value: "split", label: "拆分" },
	{ value: "merge", label: "合并" },
	{ value: "other_corporate_action", label: "其他公司行动" },
];

interface EventFormState {
	readonly eventType: ManualBusinessEventType;
	readonly tradeDate: string;
	readonly settlementDate: string;
	readonly instrumentId: string;
	readonly quantity: string;
	readonly price: string;
	readonly grossAmount: string;
	readonly fees: string;
	readonly tax: string;
	readonly note: string;
	readonly attachmentRefs: string;
	readonly externalReference: string;
	readonly flowPosition: string;
}

function emptyForm(asOf: string, event?: ManualAccountEvent): EventFormState {
	const replacementType = event?.replacement_event_type ?? event?.event_type;
	const eventType = EVENT_OPTIONS.some((option) => option.value === replacementType)
		? (replacementType as ManualBusinessEventType)
		: "buy";
	return {
		eventType,
		tradeDate: event?.trade_date ?? asOf,
		settlementDate: event?.settlement_date ?? asOf,
		instrumentId: event?.instrument_id == null ? "" : String(event.instrument_id),
		quantity: event?.quantity ?? "",
		price: event?.price ?? "",
		grossAmount: event?.gross_amount ?? "",
		fees: event?.fees ?? "",
		tax: event?.tax ?? "",
		note: event?.note ?? "",
		attachmentRefs: event?.attachment_refs.join(", ") ?? "",
		externalReference: event?.external_reference ?? "",
		flowPosition: event?.flow_position ?? "",
	};
}

function numberValue(value: string): number {
	const parsed = Number(value);
	return Number.isFinite(parsed) ? parsed : 0;
}

function money(value: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
}

function quantityText(value: number): string {
	return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 6 }).format(value);
}

/** 更正载荷对比的差值呈现：正负号显式（票 773）。 */
function signedDeltaText(value: number, kind: "money" | "quantity"): string {
	const formatted =
		kind === "money"
			? new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Math.abs(value))
			: quantityText(Math.abs(value));
	return `${value < 0 ? "-" : "+"}${formatted}`;
}

/**
 * 更正载荷对比行（票 773）：原事件载荷 vs 替换事件草稿的逐字段差值。
 * 只是两份载荷的呈现层相减，不重算净现金/余额/收益等金融规则，
 * 更正后的真实影响以提交后服务端账本重建为准。
 */
function correctionPayloadRows(
	target: ManualAccountEvent,
	form: EventFormState,
): readonly { readonly label: string; readonly text: string }[] {
	const fields: readonly {
		readonly label: string;
		readonly before: string;
		readonly after: string;
		readonly kind: "money" | "quantity";
	}[] = [
		{ label: "数量", before: target.quantity, after: form.quantity || "0", kind: "quantity" },
		{ label: "价格", before: target.price, after: form.price || "0", kind: "money" },
		{ label: "总额", before: target.gross_amount, after: form.grossAmount || "0", kind: "money" },
		{ label: "费用", before: target.fees, after: form.fees || "0", kind: "money" },
		{ label: "税费", before: target.tax, after: form.tax || "0", kind: "money" },
	];
	return fields.map(({ label, before, after, kind }) => {
		const format = kind === "money" ? money : quantityText;
		const beforeValue = numberValue(before);
		const afterValue = numberValue(after);
		const delta = afterValue - beforeValue;
		const suffix = delta === 0 ? "" : `（${signedDeltaText(delta, kind)}）`;
		return { label, text: `${format(beforeValue)} → ${format(afterValue)}${suffix}` };
	});
}

function preview(form: EventFormState): { readonly netCash: number; readonly positionDelta: string } {
	const quantity = numberValue(form.quantity);
	const explicitGross = numberValue(form.grossAmount);
	const gross = explicitGross > 0 ? explicitGross : quantity * numberValue(form.price);
	const costs = numberValue(form.fees) + numberValue(form.tax);
	let netCash = 0;
	if (["opening_cash", "deposit", "interest", "dividend", "sell"].includes(form.eventType)) {
		netCash = gross - costs;
	} else if (["withdrawal", "fee", "tax", "buy"].includes(form.eventType)) {
		netCash = -gross - costs;
	}
	if (Object.is(netCash, -0)) netCash = 0;
	let positionDelta = "0";
	// 数量按数值格式化（票 773 视觉门）：服务端规范化串（如 1E+2）不得原样拼接。
	if (quantity > 0 && ["opening_position", "buy", "transfer_in"].includes(form.eventType)) {
		positionDelta = `+${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 6 }).format(quantity)}`;
	}
	if (quantity > 0 && ["sell", "transfer_out"].includes(form.eventType)) {
		positionDelta = `-${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 6 }).format(quantity)}`;
	}
	if (["split", "merge", "other_corporate_action"].includes(form.eventType)) positionDelta = "按公司行动规则";
	return { netCash, positionDelta };
}

const FLOW_POSITION_OPTIONS: readonly { readonly value: ManualFlowPosition; readonly label: string }[] = [
	{ value: "start_of_day", label: "开盘前" },
	{ value: "end_of_day", label: "收盘后" },
	{ value: "intraday", label: "盘中" },
];

function idempotencyKey(prefix: string): string {
	return `${prefix}:${crypto.randomUUID()}`;
}

function toBody(form: EventFormState, key: string): ManualEventBody {
	return {
		actor: "local-user",
		attachment_refs: form.attachmentRefs
			.split(",")
			.map((value) => value.trim())
			.filter(Boolean),
		event_type: form.eventType,
		external_reference: form.externalReference.trim() || null,
		fees: form.fees || "0",
		gross_amount: form.grossAmount || "0",
		idempotency_key: key,
		instrument_id: form.instrumentId ? Number(form.instrumentId) : null,
		net_cash: null,
		note: form.note.trim(),
		price: form.price || "0",
		quantity: form.quantity || "0",
		settlement_date: form.settlementDate,
		tax: form.tax || "0",
		trade_date: form.tradeDate,
		flow_position:
			form.eventType === "deposit" || form.eventType === "withdrawal"
				? (FLOW_POSITION_OPTIONS.find((option) => option.value === form.flowPosition)?.value ?? null)
				: null,
	};
}

function Field({
	label,
	value,
	type = "text",
	hint,
	onChange,
}: {
	readonly label: string;
	readonly value: string;
	readonly type?: "text" | "date" | "number";
	readonly hint?: string | undefined;
	readonly onChange: (value: string) => void;
}) {
	return (
		<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
			{label}
			<input
				aria-label={label}
				className={INPUT_CLASS}
				inputMode={type === "number" ? "decimal" : undefined}
				type={type === "number" ? "text" : type}
				value={value}
				onChange={(event) => onChange(event.currentTarget.value)}
			/>
			{hint && <span className="text-[11px] text-(--color-foreground-tertiary)">{hint}</span>}
		</label>
	);
}

/** 会减少可用持仓的事件类型：与账本按 available_quantity 拒绝的口径一致（票 770）。 */
const OUTFLOW_EVENT_TYPES: readonly ManualBusinessEventType[] = ["sell", "transfer_out"];

export function ManualAccountEventComposer({
	asOf,
	busy,
	positions,
	correctionTarget,
	onSubmit,
	onCancelCorrection,
}: {
	readonly asOf: string;
	readonly busy: boolean;
	/** 当前账本快照持仓：卖出/转出前核对可用数量，服务端重建仍是最终裁决。 */
	readonly positions: readonly AccountPositionSnapshot[];
	readonly correctionTarget?: ManualAccountEvent | undefined;
	readonly onSubmit: (body: ManualEventBody) => Promise<void> | void;
	readonly onCancelCorrection?: () => void;
}) {
	const [form, setForm] = useState<EventFormState>(() => emptyForm(asOf, correctionTarget));
	const isCorrection = Boolean(correctionTarget);
	const keyPrefix = isCorrection ? "manual-correction" : "manual-event";
	// 幂等键绑定草稿：同一份未修改的草稿重试复用同一键，服务端精确重放，
	// 响应丢失后的重试或重复点击不会重复入账；修改任一字段即视为新草稿换新键，
	// 避免同键不同载荷撞服务端 payload 冲突（票 770）。
	const [draftKey, setDraftKey] = useState<string>(() => idempotencyKey(keyPrefix));
	const change = <K extends keyof EventFormState>(key: K, value: EventFormState[K]) => {
		setForm((current) => ({ ...current, [key]: value }));
		setDraftKey(idempotencyKey(keyPrefix));
	};
	const estimate = useMemo(() => preview(form), [form]);
	const payloadRows = useMemo(
		// 逐字段差值：原事件载荷 vs 当前草稿，呈现层相减（票 773）。
		() => (correctionTarget ? correctionPayloadRows(correctionTarget, form) : []),
		[correctionTarget, form],
	);

	// 卖出/转出可用数量核对：无持仓时如实提示，超量时警告但不拦提交，账本为准（票 770）。
	const instrumentNumber = form.instrumentId.trim() === "" ? null : Number(form.instrumentId.trim());
	const instrumentHeld =
		instrumentNumber !== null && Number.isFinite(instrumentNumber)
			? positions.find((position) => position.instrument_id === instrumentNumber)
			: undefined;
	const availableQuantityText = instrumentHeld?.available_quantity ?? null;
	// 账本数量字符串是规范化科学计数（如 2E+2）；对用户以数值呈现（票 770）。
	const availableQuantityDisplay = availableQuantityText === null ? "0" : String(numberValue(availableQuantityText));
	const isOutflow = OUTFLOW_EVENT_TYPES.includes(form.eventType);
	const exceedsAvailable =
		isOutflow &&
		instrumentNumber !== null &&
		Number.isFinite(instrumentNumber) &&
		numberValue(form.quantity) > 0 &&
		(availableQuantityText === null || numberValue(form.quantity) > numberValue(availableQuantityText));
	const quantityHint =
		isOutflow && instrumentNumber !== null && Number.isFinite(instrumentNumber)
			? availableQuantityText === null
				? `Instrument ${form.instrumentId.trim()} 当前无持仓`
				: `当前可用 ${availableQuantityDisplay}`
			: undefined;

	return (
		<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)">
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<p className="text-sm font-semibold text-(--color-foreground)">
					{isCorrection ? `更正 ${correctionTarget?.event_id}` : "录入账户事件"}
				</p>
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
					提交前先核对净现金、费用和持仓变化；提交后只可追加冲正或更正。
				</p>
			</header>
			<div className="grid gap-3 p-4 sm:grid-cols-2 xl:grid-cols-4">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					事件类型
					<select
						aria-label="事件类型"
						className={INPUT_CLASS}
						value={form.eventType}
						onChange={(event) => change("eventType", event.currentTarget.value as ManualBusinessEventType)}
					>
						{EVENT_OPTIONS.map((option) => (
							<option key={option.value} value={option.value}>
								{option.label}
							</option>
						))}
					</select>
				</label>
				<Field label="交易日期" type="date" value={form.tradeDate} onChange={(value) => change("tradeDate", value)} />
				<Field
					label="结算日期"
					type="date"
					value={form.settlementDate}
					onChange={(value) => change("settlementDate", value)}
				/>
				<Field
					label="Instrument ID"
					type="number"
					value={form.instrumentId}
					onChange={(value) => change("instrumentId", value)}
				/>
				<Field
					label="数量"
					type="number"
					hint={quantityHint}
					value={form.quantity}
					onChange={(value) => change("quantity", value)}
				/>
				<Field label="价格" type="number" value={form.price} onChange={(value) => change("price", value)} />
				<Field label="总额" type="number" value={form.grossAmount} onChange={(value) => change("grossAmount", value)} />
				<Field label="费用" type="number" value={form.fees} onChange={(value) => change("fees", value)} />
				<Field label="税费" type="number" value={form.tax} onChange={(value) => change("tax", value)} />
				<Field
					label="外部凭证号"
					value={form.externalReference}
					onChange={(value) => change("externalReference", value)}
				/>
				{(form.eventType === "deposit" || form.eventType === "withdrawal") && (
					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						资金流时点
						<select
							aria-label="资金流时点"
							className={INPUT_CLASS}
							value={form.flowPosition}
							onChange={(event) => change("flowPosition", event.currentTarget.value)}
						>
							<option value="">未声明（该日收益留空）</option>
							{FLOW_POSITION_OPTIONS.map((option) => (
								<option key={option.value} value={option.value}>
									{option.label}
								</option>
							))}
						</select>
					</label>
				)}
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary) sm:col-span-2">
					附件引用（逗号分隔）
					<input
						aria-label="附件引用（逗号分隔）"
						className={INPUT_CLASS}
						value={form.attachmentRefs}
						onChange={(event) => change("attachmentRefs", event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary) sm:col-span-2 xl:col-span-4">
					备注
					<textarea
						aria-label="备注"
						className={`${INPUT_CLASS} min-h-16 resize-y font-sans`}
						value={form.note}
						onChange={(event) => change("note", event.currentTarget.value)}
					/>
				</label>
			</div>
			{exceedsAvailable && (
				<p
					role="alert"
					className="border-t border-(--color-border-subtle) bg-(--color-risk-warning-bg) px-4 py-2 text-xs text-(--color-risk-warning-fg)"
				>
					数量 {form.quantity.trim()} 超过可用 {availableQuantityDisplay}；这只是提交前核对，
					服务端账本重建仍会拒绝超量卖出。
				</p>
			)}
			{isCorrection && payloadRows.length > 0 && (
				<div className="border-t border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-3">
					<p className="text-xs font-semibold text-(--color-foreground)">更正载荷对比（字段差值，非余额影响）</p>
					<dl className="mt-2 grid gap-2 sm:grid-cols-3 xl:grid-cols-5">
						{payloadRows.map((row) => (
							<div key={row.label}>
								<dt className="text-[11px] text-(--color-foreground-tertiary)">{row.label}</dt>
								<dd className="font-data text-xs tabular-nums text-(--color-foreground)">{row.text}</dd>
							</div>
						))}
					</dl>
					<p className="mt-2 text-[11px] leading-5 text-(--color-foreground-tertiary)">
						只呈现原事件载荷与替换草稿的字段差值；更正后的余额、成本与收益以提交后服务端账本重建为准。
					</p>
				</div>
			)}
			<div className="flex flex-wrap items-center gap-4 border-t border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-3">
				<div>
					<p className="text-[11px] text-(--color-foreground-tertiary)">预计净现金变化</p>
					<p className="font-data text-sm font-semibold text-(--color-foreground)">
						{estimate.netCash > 0 ? "+" : ""}
						{money(estimate.netCash)} CNY
					</p>
				</div>
				<div>
					<p className="text-[11px] text-(--color-foreground-tertiary)">预计持仓变化</p>
					<p className="font-data text-sm font-semibold text-(--color-foreground)">{estimate.positionDelta}</p>
				</div>
				<div className="ml-auto flex gap-2">
					{isCorrection && (
						<Button type="button" variant="outline" disabled={busy} onClick={onCancelCorrection}>
							取消更正
						</Button>
					)}
					<Button
						type="button"
						disabled={busy || !form.tradeDate || !form.settlementDate}
						onClick={() => void onSubmit(toBody(form, draftKey))}
					>
						{busy ? "提交中…" : isCorrection ? "追加更正事件" : "记入不可变流水"}
					</Button>
				</div>
			</div>
			<p className="border-t border-(--color-border-subtle) px-4 py-2 text-[11px] text-(--color-foreground-tertiary)">
				未修改的草稿重试会复用同一幂等键，服务端精确重放，不会重复入账。备注和附件引用只进入本地账户账本，默认不提供给云模型。
			</p>
		</section>
	);
}
