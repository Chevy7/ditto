import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { InstrumentAutocomplete, type InstrumentAutocompleteOption } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { sameManualPosting } from "@/entities/account";
import { describeApiError } from "@/lib/api-error-text";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import {
	type AccountPositionSnapshot,
	type ManualAccountEvent,
	type ManualBusinessEventType,
	type ManualEventRequest,
	type ManualFlowPosition,
	uploadManualAttachment,
} from "../../api/manual-accounts";
import type { ManualPostingOutcome } from "../hooks/use-posting-feedback";
import {
	buildManualClockBucketKey,
	fromManualDraftDirection,
	type IncomingManualPlanDraft,
	isManualDraftPopulated,
	MANUAL_DRAFT_TABS,
	type ManualDraftDirection,
	type ManualEventDraftSnapshot,
	type ManualPosting,
	toManualDraftDirection,
	useManualDraftsStore,
} from "../stores/manual-drafts-store";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-(--border-focus)";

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

const PRESET_TAGS = [
	"ICT_FVG",
	"ICT_LiquiditySweep",
	"Wyckoff_Spring",
	"Wyckoff_UTAD",
	"PA_BOS_Retest",
	"违纪_追高",
] as const;

const ALLOWED_EXTENSIONS = new Set(["png", "jpg", "jpeg", "webp", "md"]);
const MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024;
const MAX_ATTACHMENTS = 3;

type EventFormState = ManualEventDraftSnapshot;

function emptyDirectionForm(asOf: string, eventType: ManualBusinessEventType = "buy"): EventFormState {
	return {
		eventType,
		tradeDate: asOf,
		executedAt: "",
		settlementDate: asOf,
		instrument: null,
		quantity: "",
		price: "",
		grossAmount: "",
		fees: "",
		tax: "",
		note: "",
		attachmentRefs: [],
		externalReference: "",
		flowPosition: "",
		plannedEntry: "",
		plannedStop: "",
		plannedTarget: "",
		risk1r: "",
		tags: [],
	};
}

function buildIncomingDraftForm(asOf: string, incoming: IncomingManualPlanDraft): EventFormState {
	return {
		...emptyDirectionForm(asOf, incoming.side),
		instrument: {
			instrumentId: incoming.instrumentId,
			tsCode: incoming.tsCode,
			name: incoming.name,
		},
		quantity: incoming.quantity != null && incoming.quantity > 0 ? String(incoming.quantity) : "",
		price: incoming.price != null && incoming.price > 0 ? String(incoming.price) : "",
		plannedEntry: incoming.price != null && incoming.price > 0 ? String(incoming.price) : "",
		plannedStop: incoming.stop != null && incoming.stop > 0 ? String(incoming.stop) : "",
		plannedTarget: incoming.target != null && incoming.target > 0 ? String(incoming.target) : "",
		note: incoming.note ?? "",
	};
}

function emptyForm(
	asOf: string,
	event?: ManualAccountEvent,
	instrumentOptions: readonly InstrumentAutocompleteOption[] = [],
): EventFormState {
	const replacementType = event?.replacement_event_type ?? event?.event_type;
	const eventType = EVENT_OPTIONS.some((option) => option.value === replacementType)
		? (replacementType as ManualBusinessEventType)
		: "buy";
	const matchedInstrument =
		event?.instrument_id != null
			? (instrumentOptions.find((opt) => opt.instrumentId === event.instrument_id) ?? {
					instrumentId: event.instrument_id,
					...instrumentFallbackLabels(event.instrument_id),
				})
			: null;
	return {
		eventType,
		tradeDate: event?.trade_date ?? asOf,
		executedAt: event?.executed_at ?? "",
		settlementDate: event?.settlement_date ?? asOf,
		instrument: matchedInstrument,
		quantity: event?.quantity ?? "",
		price: event?.price ?? "",
		grossAmount: event?.gross_amount ?? "",
		fees: event?.fees ?? "",
		tax: event?.tax ?? "",
		note: event?.note ?? "",
		attachmentRefs: event?.attachment_refs ?? [],
		externalReference: event?.external_reference ?? "",
		flowPosition: event?.flow_position ?? "",
		plannedEntry: event?.planned_entry ?? "",
		plannedStop: event?.planned_stop ?? "",
		plannedTarget: event?.planned_target ?? "",
		risk1r: event?.risk_1r ?? "",
		tags: event?.tags ?? [],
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

function signedDeltaText(value: number, kind: "money" | "quantity"): string {
	const formatted =
		kind === "money"
			? new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Math.abs(value))
			: quantityText(Math.abs(value));
	return `${value < 0 ? "-" : "+"}${formatted}`;
}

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

function toBody(form: EventFormState, key: string): ManualEventRequest {
	const entry = form.plannedEntry.trim() ? Number(form.plannedEntry) : null;
	const stop = form.plannedStop.trim() ? Number(form.plannedStop) : null;
	const target = form.plannedTarget.trim() ? Number(form.plannedTarget) : null;
	const explicit1r = form.risk1r.trim() ? Number(form.risk1r) : null;
	const derived1r =
		explicit1r !== null && Number.isFinite(explicit1r) && explicit1r > 0
			? explicit1r
			: entry !== null && stop !== null && entry > stop && numberValue(form.quantity) > 0
				? Number(((entry - stop) * numberValue(form.quantity)).toFixed(2))
				: null;

	return {
		actor: "local-user",
		attachment_refs: [...form.attachmentRefs],
		event_type: form.eventType,
		external_reference: form.externalReference.trim() || null,
		fees: form.fees || "0",
		gross_amount: form.grossAmount || "0",
		idempotency_key: key,
		instrument_id: form.instrument?.instrumentId ?? null,
		net_cash: null,
		note: form.note.trim(),
		price: form.price || "0",
		quantity: form.quantity || "0",
		settlement_date: form.settlementDate,
		tax: form.tax || "0",
		trade_date: form.tradeDate,
		...(form.executedAt.trim() ? { executed_at: form.executedAt.trim() } : {}),
		flow_position:
			form.eventType === "deposit" || form.eventType === "withdrawal"
				? (FLOW_POSITION_OPTIONS.find((option) => option.value === form.flowPosition)?.value ?? null)
				: null,
		planned_entry: entry !== null && Number.isFinite(entry) && entry > 0 ? entry : null,
		planned_stop: stop !== null && Number.isFinite(stop) && stop > 0 ? stop : null,
		planned_target: target !== null && Number.isFinite(target) && target > 0 ? target : null,
		risk_1r: derived1r,
		tags: form.tags.length > 0 ? [...form.tags] : null,
	};
}

function usePostingFocus(disabled: boolean, advancedOpen: boolean, expand: (open: boolean) => void) {
	const fieldset = useRef<HTMLFieldSetElement>(null);
	const [rejected, setRejected] = useState<string>();
	useEffect(() => {
		if (!rejected || disabled || !fieldset.current) return;
		// Compare against fields owned by this form. A server pointer is never a selector.
		const target = Array.from(fieldset.current.querySelectorAll<HTMLElement>("[data-posting-field]")).find(
			(node) => node.dataset["postingField"] === rejected,
		);
		if (!target && !advancedOpen) {
			expand(true);
			return;
		}
		const controls = "input:not([type=hidden]),textarea,select,button";
		if (target) (target.matches(controls) ? target : target.querySelector<HTMLElement>(controls))?.focus();
		setRejected(undefined);
	}, [disabled, advancedOpen, expand, rejected]);
	return { fieldset, setRejected };
}

function matchesPostingForm(intent: ManualPosting, current: EventFormState) {
	return sameManualPosting(toBody(intent.form, intent.key), toBody(current, intent.key));
}

function canRestore(intent: ManualPosting): boolean {
	const { form, key, payload } = intent;
	if (
		typeof intent.sourceDate !== "string" ||
		!/^\d{4}-\d{2}-\d{2}$/.test(intent.sourceDate) ||
		typeof key !== "string" ||
		!/^manual-event:[a-f0-9-]{36}$/.test(key) ||
		!form ||
		!EVENT_OPTIONS.some((o) => o.value === form.eventType)
	)
		return false;
	const instrument = form.instrument;
	if (
		instrument !== null &&
		(!instrument ||
			!Number.isSafeInteger(instrument.instrumentId) ||
			typeof instrument.name !== "string" ||
			typeof instrument.tsCode !== "string")
	)
		return false;
	const { attachmentRefs, tags } = form;
	const strings = [
		form.tradeDate,
		form.executedAt,
		form.settlementDate,
		form.quantity,
		form.price,
		form.grossAmount,
		form.fees,
		form.tax,
		form.note,
		form.externalReference,
		form.flowPosition,
		form.plannedEntry,
		form.plannedStop,
		form.plannedTarget,
		form.risk1r,
	];
	return (
		Array.isArray(attachmentRefs) &&
		Array.isArray(tags) &&
		[...strings, ...attachmentRefs, ...tags].every((v) => typeof v === "string") &&
		JSON.stringify(toBody(form, key)) === payload
	);
}

function readFileAsBase64(file: File): Promise<string> {
	return new Promise((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => {
			const raw = String(reader.result ?? "");
			const commaIdx = raw.indexOf(",");
			resolve(commaIdx >= 0 ? raw.slice(commaIdx + 1) : raw);
		};
		reader.onerror = () => reject(new Error("读取本地附件失败"));
		reader.readAsDataURL(file);
	});
}

function Field({
	field,
	label,
	value,
	type = "text",
	hint,
	onChange,
}: {
	readonly field: keyof ManualEventRequest;
	readonly label: string;
	readonly value: string;
	readonly type?: "text" | "date" | "number";
	readonly hint?: string | undefined;
	readonly onChange: (value: string) => void;
}) {
	if (type === "date") {
		return (
			<div data-posting-field={field} className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
				<span>{label}</span>
				<DittoDateInput ariaLabel={label} value={value} onChange={onChange} className="w-full" />
				{hint && <span className="text-xs text-(--color-foreground-secondary)">{hint}</span>}
			</div>
		);
	}
	return (
		<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
			{label}
			<input
				data-posting-field={field}
				aria-label={label}
				className={INPUT_CLASS}
				inputMode={type === "number" ? "decimal" : undefined}
				type="text"
				value={value}
				onChange={(event) => onChange(event.currentTarget.value)}
			/>
			{hint && <span className="text-xs text-(--color-foreground-secondary)">{hint}</span>}
		</label>
	);
}

const OUTFLOW_EVENT_TYPES: readonly ManualBusinessEventType[] = ["sell", "transfer_out"];

export function ManualAccountEventComposer({
	accountId,
	asOf,
	busy,
	isHistoricalReadOnly = false,
	positions,
	instrumentOptions = [],
	isSearchingInstruments = false,
	onRetryInstrumentSearch,
	onInstrumentSearchChange,
	correctionTarget,
	incomingPlanDraft,
	onConsumeIncomingDraft,
	onSubmit,
	onCancelCorrection,
}: {
	readonly accountId?: string | undefined;
	readonly asOf: string;
	readonly busy: boolean;
	readonly isHistoricalReadOnly?: boolean | undefined;
	readonly positions: readonly AccountPositionSnapshot[];
	readonly instrumentOptions?: readonly InstrumentAutocompleteOption[] | undefined;
	readonly isSearchingInstruments?: boolean | undefined;
	readonly onRetryInstrumentSearch?: (() => void) | undefined;
	readonly onInstrumentSearchChange?: ((query: string) => void) | undefined;
	readonly correctionTarget?: ManualAccountEvent | undefined;
	readonly incomingPlanDraft?: IncomingManualPlanDraft | undefined;
	readonly onConsumeIncomingDraft?: (() => void) | undefined;
	readonly onSubmit: (body: ManualEventRequest) => Promise<ManualPostingOutcome>;
	readonly onCancelCorrection?: () => void;
}) {
	const isCorrection = Boolean(correctionTarget);
	const draftAccountKey = accountId ?? "__default__";
	const storageUnprotected = useManualDraftsStore((state) => state.storageUnprotected);
	const savedDraftsForAccount = useManualDraftsStore(
		(state) => state.draftsByScope[buildManualClockBucketKey(draftAccountKey, asOf)],
	);
	const getScopedDraft = useManualDraftsStore((state) => state.getScopedDraft);
	const setStoredDraft = useManualDraftsStore((state) => state.setDraft);
	const clearStoredDraft = useManualDraftsStore((state) => state.clearDraft);

	const [initialPosting] = useState(() =>
		isCorrection || isHistoricalReadOnly ? null : useManualDraftsStore.getState().peekPosting(draftAccountKey),
	);
	const savedPosting = initialPosting?.posting;
	const [pending, setPending] = useState(() => (savedPosting && canRestore(savedPosting) ? savedPosting : null));
	const invalidPosting = Boolean(savedPosting && !canRestore(savedPosting));
	const [submitting, setSubmitting] = useState(false);
	const [confirmed, setConfirmed] = useState<ManualPosting | null>(null);
	const initialBuyReadRef = useRef<ReturnType<typeof getScopedDraft> | null>(null);
	if (initialBuyReadRef.current === null && !correctionTarget) {
		initialBuyReadRef.current = useManualDraftsStore.getState().getScopedDraft(draftAccountKey, "buy", asOf);
	}
	const [staleOriginNotice, setStaleOriginNotice] = useState<string | null>(
		() => initialBuyReadRef.current?.staleOriginNotice ?? null,
	);
	const [form, setForm] = useState<EventFormState>(() => {
		if (correctionTarget) {
			return emptyForm(asOf, correctionTarget, instrumentOptions);
		}
		return (
			(pending?.sourceDate === asOf ? pending.form : undefined) ??
			initialBuyReadRef.current?.draft ??
			emptyForm(asOf, undefined, instrumentOptions)
		);
	});
	const [pendingOverwrite, setPendingOverwrite] = useState<IncomingManualPlanDraft | null>(null);
	const lastHandledIncomingRef = useRef<IncomingManualPlanDraft | undefined>(undefined);
	const [customTagInput, setCustomTagInput] = useState("");
	const [uploadError, setUploadError] = useState<string | null>(null);
	const [uploading, setUploading] = useState(false);
	const [advancedOpen, setAdvancedOpen] = useState(
		() =>
			isCorrection ||
			Boolean(
				incomingPlanDraft?.stop ||
					incomingPlanDraft?.target ||
					correctionTarget?.planned_entry ||
					correctionTarget?.tags?.length,
			),
	);
	const accountIdRef = useRef(accountId);
	accountIdRef.current = accountId;

	const keyPrefix = isCorrection ? "manual-correction" : "manual-event";
	const [newKey, setDraftKey] = useState<string>(() => pending?.key ?? idempotencyKey(keyPrefix));
	const [restoredSourceDate, setRestoredSourceDate] = useState<string | null>(null);
	const reviewingPreviousDay = Boolean(restoredSourceDate && restoredSourceDate !== asOf);
	const matchesPending = pending && matchesPostingForm(pending, form);
	const confirmedKey = confirmed?.key;
	const replay = confirmed && matchesPostingForm(confirmed, form) ? confirmed : null;
	const draftKey = replay?.key ?? newKey;

	const { fieldset, setRejected } = usePostingFocus(busy || submitting, advancedOpen, setAdvancedOpen);

	async function send(body: ManualEventRequest) {
		const result = await onSubmit(body);
		if (typeof result === "object" && result !== null) {
			setRejected(result.rejectedField);
			return "rejected";
		}
		return result;
	}

	async function submit() {
		if (busy || isHistoricalReadOnly || invalidPosting || (pending && !matchesPending)) return;
		const original = pending ?? replay;
		const key = original?.key ?? draftKey;
		const body = toBody(original?.form ?? form, key);
		if (isCorrection) {
			await send(body);
			return;
		}
		const store = useManualDraftsStore.getState();
		const intent = original ?? { sourceDate: asOf, key, form, payload: JSON.stringify(body) };
		if (!store.startPosting(draftAccountKey, intent)) return;
		setSubmitting(true);
		const result = await send(body).finally(() => setSubmitting(false));
		if (result !== "confirmed" && result !== "rejected") {
			setPending(intent);
			return;
		}
		store.endPosting(draftAccountKey, key);
		setPending(null);
		setDraftKey(key);
		if (result === "confirmed") {
			setConfirmed(intent);
			const dir = toManualDraftDirection(form.eventType);
			if (dir) {
				const stored = store.getScopedDraft(draftAccountKey, dir, intent.sourceDate).draft;
				if (stored && matchesPostingForm(intent, stored)) clearStoredDraft(draftAccountKey, dir, intent.sourceDate);
			}
		}
	}

	const persistIfDirectionDraft = (next: EventFormState) => {
		if (isCorrection || isHistoricalReadOnly || reviewingPreviousDay) return;
		const dir = toManualDraftDirection(next.eventType);
		if (dir) {
			if (confirmed && matchesPostingForm(confirmed, next)) {
				const saved = getScopedDraft(draftAccountKey, dir, asOf).draft;
				if (
					saved &&
					(matchesPostingForm(confirmed, saved) || sameManualPosting(toBody(saved, draftKey), toBody(form, draftKey)))
				) {
					clearStoredDraft(draftAccountKey, dir, asOf);
				}
				return;
			}
			setStoredDraft(draftAccountKey, dir, next, asOf);
		}
	};

	const leaveDirection = useCallback(() => {
		const currentDir = toManualDraftDirection(form.eventType);
		if (currentDir && !isHistoricalReadOnly && !reviewingPreviousDay && !matchesPending && confirmedKey !== draftKey) {
			const existing = getScopedDraft(draftAccountKey, currentDir, asOf).draft;
			if (isManualDraftPopulated(form) || isManualDraftPopulated(existing)) {
				setStoredDraft(draftAccountKey, currentDir, form, asOf);
			}
		}
		setRestoredSourceDate(null);
	}, [
		asOf,
		confirmedKey,
		draftAccountKey,
		draftKey,
		form,
		getScopedDraft,
		isHistoricalReadOnly,
		matchesPending,
		reviewingPreviousDay,
		setStoredDraft,
	]);

	const switchEventType = (nextType: ManualBusinessEventType) => {
		if (isCorrection) {
			setForm((current) => ({ ...current, eventType: nextType }));
			setDraftKey(idempotencyKey(keyPrefix));
			return;
		}
		leaveDirection();
		const targetDir = toManualDraftDirection(nextType);
		if (pending?.sourceDate === asOf && pending.form.eventType === nextType) {
			setForm(pending.form);
			setDraftKey(pending.key);
			return;
		}
		if (targetDir) {
			const scoped = useManualDraftsStore.getState().getScopedDraft(draftAccountKey, targetDir, asOf);
			setStaleOriginNotice(scoped.staleOriginNotice);
			setForm(scoped.draft ? { ...scoped.draft, eventType: nextType } : emptyDirectionForm(asOf, nextType));
		} else {
			setForm((current) => ({ ...current, eventType: nextType }));
		}
		setDraftKey(idempotencyKey(keyPrefix));
	};

	const switchDraftTab = (dir: ManualDraftDirection) => {
		switchEventType(fromManualDraftDirection(dir));
	};

	const acceptIncoming = useCallback(
		(incoming: IncomingManualPlanDraft) => {
			leaveDirection();
			const nextForm = buildIncomingDraftForm(asOf, incoming);
			if (!isHistoricalReadOnly) setStoredDraft(draftAccountKey, incoming.side, nextForm, asOf);
			setForm(nextForm);
			if (nextForm.plannedEntry || nextForm.plannedStop || nextForm.plannedTarget) setAdvancedOpen(true);
			setDraftKey(idempotencyKey(keyPrefix));
			setPendingOverwrite(null);
			onConsumeIncomingDraft?.();
		},
		[asOf, draftAccountKey, isHistoricalReadOnly, keyPrefix, leaveDirection, onConsumeIncomingDraft, setStoredDraft],
	);

	// Guard cross-page "建计划草稿" arrival: apply directly if target direction draft is empty;
	// otherwise ask explicit "替换为新标的 / 保留原稿" confirmation (never silently overwrite).
	useEffect(() => {
		if (busy || pending || isCorrection || !incomingPlanDraft || incomingPlanDraft === lastHandledIncomingRef.current)
			return;
		lastHandledIncomingRef.current = incomingPlanDraft;
		const targetDir: ManualDraftDirection = incomingPlanDraft.side;
		const currentDir = toManualDraftDirection(form.eventType);
		const existingTargetDraft =
			currentDir === targetDir && !reviewingPreviousDay && confirmedKey !== draftKey
				? form
				: getScopedDraft(draftAccountKey, targetDir, asOf).draft;
		if (isManualDraftPopulated(existingTargetDraft)) {
			setPendingOverwrite(incomingPlanDraft);
			return;
		}
		acceptIncoming(incomingPlanDraft);
	}, [
		acceptIncoming,
		asOf,
		busy,
		confirmedKey,
		draftAccountKey,
		draftKey,
		form,
		getScopedDraft,
		incomingPlanDraft,
		isCorrection,
		pending,
		reviewingPreviousDay,
	]);

	const change = <K extends keyof EventFormState>(key: K, value: EventFormState[K]) => {
		if (key === "eventType") {
			switchEventType(value as ManualBusinessEventType);
			return;
		}
		const next = { ...form, [key]: value };
		setForm(next);
		persistIfDirectionDraft(next);
		setDraftKey(idempotencyKey(keyPrefix));
	};
	const estimate = useMemo(() => preview(form), [form]);
	const payloadRows = useMemo(
		() => (correctionTarget ? correctionPayloadRows(correctionTarget, form) : []),
		[correctionTarget, form],
	);

	const instrumentNumber = form.instrument?.instrumentId ?? null;
	const instrumentHeld =
		instrumentNumber !== null ? positions.find((position) => position.instrument_id === instrumentNumber) : undefined;
	const availableQuantityText = instrumentHeld?.available_quantity ?? null;
	const availableQuantityDisplay = availableQuantityText === null ? "0" : String(numberValue(availableQuantityText));
	const isOutflow = OUTFLOW_EVENT_TYPES.includes(form.eventType);
	const exceedsAvailable =
		isOutflow &&
		instrumentNumber !== null &&
		numberValue(form.quantity) > 0 &&
		(availableQuantityText === null || numberValue(form.quantity) > numberValue(availableQuantityText));
	const quantityHint =
		isOutflow && instrumentNumber !== null
			? availableQuantityText === null
				? `${form.instrument?.tsCode ?? instrumentNumber} 当前无持仓`
				: `当前可用 ${availableQuantityDisplay}`
			: undefined;

	const isTradeEvent = form.eventType === "buy" || form.eventType === "sell";

	const handleUploadFile = async (file: File | null) => {
		if (!file) return;
		setUploadError(null);
		if (form.attachmentRefs.length >= MAX_ATTACHMENTS) {
			setUploadError(`单笔成交最多挂载 ${MAX_ATTACHMENTS} 份本地轻快照或 Markdown 笔记`);
			return;
		}
		const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
		if (!ALLOWED_EXTENSIONS.has(ext)) {
			setUploadError("仅支持 png / jpg / jpeg / webp / md 本地附件");
			return;
		}
		if (file.size > MAX_ATTACHMENT_BYTES) {
			setUploadError("单份附件体积不得超过 5 MiB");
			return;
		}
		if (!accountId) {
			setUploadError("当前账户未就绪，无法上传附件");
			return;
		}
		const uploadAccountId = accountId;
		setUploading(true);
		try {
			const contentBase64 = await readFileAsBase64(file);
			const saved = await uploadManualAttachment(uploadAccountId, {
				filename: file.name,
				content_base64: contentBase64,
				existing_refs: form.attachmentRefs,
			});
			if (accountIdRef.current !== uploadAccountId) return;
			setForm((current) => ({
				...current,
				attachmentRefs: [...current.attachmentRefs, saved.relative_path],
			}));
			setDraftKey(idempotencyKey(keyPrefix));
		} catch (err) {
			setUploadError(describeApiError(err));
		} finally {
			setUploading(false);
		}
	};

	const addCustomTag = () => {
		const cleaned = customTagInput.trim();
		if (!cleaned || form.tags.includes(cleaned)) return;
		change("tags", [...form.tags, cleaned]);
		setCustomTagInput("");
	};

	return (
		<fieldset
			ref={fieldset}
			disabled={busy || submitting}
			className="min-w-0 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)"
		>
			{invalidPosting && <p role="alert">待核对记录损坏，请先在流水中核实原记录。当前已暂停提交。</p>}
			{pending && (
				<div role="alert" className="border-l-2 border-(--status-warn-fg) bg-(--status-warn-bg) px-3 py-2 text-xs">
					<p>
						回执待核对 · {pending.form.tradeDate} ·{" "}
						{EVENT_OPTIONS.find((o) => o.value === pending.form.eventType)?.label} {pending.form.grossAmount}
					</p>
					{pending.sourceDate !== asOf && <p>这是 {pending.sourceDate} 提交的请求。核对时将保留原交易日期和金额。</p>}
					{matchesPending ? (
						<p>再次提交将使用原请求核对，未查到流水时也不会换键。</p>
					) : (
						<Button
							type="button"
							size="xs"
							variant="outline"
							disabled={busy}
							onClick={() => {
								setRestoredSourceDate(pending.sourceDate);
								setForm(pending.form);
								setDraftKey(pending.key);
							}}
						>
							恢复待核对输入
						</Button>
					)}
				</div>
			)}
			<header className="border-b border-(--color-border-subtle) px-4 py-3 space-y-2">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div>
						<p className="text-sm font-semibold text-(--color-foreground)">
							{isCorrection
								? `更正 ${correctionTarget?.event_id}`
								: "录入账户事件（代码联想 · 1R · 标签 · 本地轻快照）"}
						</p>
						<p className="mt-1 text-xs text-(--color-foreground-secondary)">
							提交前先核对净现金、费用和持仓变化；提交后只可追加冲正或更正。买入 / 卖出 / 转入 / 转出 4
							方向草稿独立保留。
						</p>
					</div>
					{!isCorrection && (
						<div
							role="tablist"
							aria-label="四方向独立草稿切换"
							data-testid="manual-draft-tabs"
							className="inline-flex overflow-hidden rounded-(--radius-3) border border-(--border-subtle)"
						>
							{MANUAL_DRAFT_TABS.map((tab) => {
								const activeDir = toManualDraftDirection(form.eventType);
								const selected = activeDir === tab.id;
								const hasDraft = selected
									? isManualDraftPopulated(form)
									: isManualDraftPopulated(savedDraftsForAccount?.[tab.id]);
								return (
									<button
										key={tab.id}
										type="button"
										role="tab"
										aria-selected={selected}
										data-testid={`manual-draft-tab-${tab.id}`}
										onClick={() => switchDraftTab(tab.id)}
										className={`inline-flex items-center gap-1 px-2.5 py-1 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
											selected
												? "bg-(--interaction-selected-bg) font-semibold text-(--text-primary)"
												: "bg-(--surface-panel-base) text-(--text-secondary) hover:bg-(--surface-hover)"
										}`}
									>
										<span>{tab.label}草稿</span>
										{hasDraft && (
											<span
												aria-hidden="true"
												title={`${tab.label}存在未提交草稿`}
												className="inline-block h-1.5 w-1.5 rounded-full bg-(--brand-accent)"
											/>
										)}
									</button>
								);
							})}
						</div>
					)}
				</div>
				{pendingOverwrite && (
					<div
						role="alert"
						data-testid="manual-draft-overwrite-guard"
						className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--status-warn-fg)/50 bg-(--status-warn-bg) px-3 py-2 text-xs text-(--status-warn-fg)"
					>
						<span>
							当前「{pendingOverwrite.side === "sell" ? "卖出" : "买入"}」方向已有未提交草稿；来自跨页的新标的{" "}
							<strong className="font-data">
								{pendingOverwrite.tsCode} {pendingOverwrite.name}
							</strong>{" "}
							已暂停写入，请选择：
						</span>
						<div className="flex flex-wrap items-center gap-2">
							<Button
								type="button"
								size="sm"
								variant="default"
								data-testid="manual-draft-replace-btn"
								disabled={busy || Boolean(pending)}
								onClick={() => acceptIncoming(pendingOverwrite)}
							>
								替换为新标的
							</Button>
							<Button
								type="button"
								size="sm"
								variant="outline"
								data-testid="manual-draft-keep-btn"
								onClick={() => {
									setPendingOverwrite(null);
									onConsumeIncomingDraft?.();
								}}
							>
								保留原稿
							</Button>
						</div>
					</div>
				)}
			</header>
			{/* Quick 6-Field Primary Entry Grid (sized cleanly for 348px right rail) */}
			<div data-testid="manual-composer-quick-fields" className="grid grid-cols-2 gap-2.5 p-3">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					事件类型
					<select
						data-posting-field="event_type"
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
				<Field
					field="trade_date"
					label="交易日期"
					type="date"
					value={form.tradeDate}
					onChange={(value) => change("tradeDate", value)}
				/>
				<div data-posting-field="instrument_id" className="col-span-2">
					<InstrumentAutocomplete
						label="标的（代码 / 中文名 / 拼音）"
						options={instrumentOptions}
						value={form.instrument}
						isLoading={isSearchingInstruments}
						onRetry={onRetryInstrumentSearch}
						onQueryChange={onInstrumentSearchChange}
						onSelect={(opt) => change("instrument", opt)}
						testId="manual-composer-instrument-autocomplete"
					/>
				</div>
				{form.eventType === "opening_cash" ||
				form.eventType === "deposit" ||
				form.eventType === "withdrawal" ||
				form.eventType === "fee" ||
				form.eventType === "tax" ||
				form.eventType === "interest" ||
				form.eventType === "dividend" ? (
					<>
						<Field
							field="gross_amount"
							label="总额"
							type="number"
							value={form.grossAmount}
							onChange={(value) => change("grossAmount", value)}
						/>
						{form.eventType === "deposit" || form.eventType === "withdrawal" ? (
							<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
								资金流时点
								<select
									data-posting-field="flow_position"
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
						) : (
							<Field
								field="fees"
								label="费用"
								type="number"
								value={form.fees}
								onChange={(value) => change("fees", value)}
							/>
						)}
						<Field field="tax" label="税费" type="number" value={form.tax} onChange={(value) => change("tax", value)} />
					</>
				) : (
					<>
						<Field
							field="quantity"
							label="数量"
							type="number"
							hint={quantityHint}
							value={form.quantity}
							onChange={(value) => change("quantity", value)}
						/>
						<Field
							field="price"
							label="价格"
							type="number"
							value={form.price}
							onChange={(value) => change("price", value)}
						/>
						<Field
							field="fees"
							label="费用"
							type="number"
							value={form.fees}
							onChange={(value) => change("fees", value)}
						/>
					</>
				)}
			</div>

			{/* Collapsible Advanced / 1R / Settlement / Tags / Snapshot Drawer */}
			<div className="hairline-divider border-t px-4 py-2">
				<button
					type="button"
					data-testid="manual-composer-advanced-toggle"
					aria-expanded={advancedOpen}
					onClick={() => setAdvancedOpen((prev) => !prev)}
					className="inline-flex items-center gap-2 text-xs font-medium text-(--text-secondary) hover:text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
				>
					<span className="inline-flex items-center gap-1.5">
						<DittoIcon name={advancedOpen ? "caret-down" : "caret-right"} size={12} />
						{advancedOpen ? "收起高级字段" : "展开高级字段（1R 风险 · 结算 · 税费 · 凭证 · 标签 · 轻快照）"}
					</span>
					{(form.tags.length > 0 || form.attachmentRefs.length > 0 || form.plannedStop || form.executedAt) && (
						<span className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)">
							已填高级项
						</span>
					)}
				</button>

				{advancedOpen && (
					<div data-testid="manual-composer-advanced-drawer" className="mt-3 grid grid-cols-2 gap-2.5 pb-2">
						<Field
							field="settlement_date"
							label="结算日期"
							type="date"
							value={form.settlementDate}
							onChange={(value) => change("settlementDate", value)}
						/>
						{isTradeEvent && (
							<Field
								field="gross_amount"
								label="总额"
								type="number"
								value={form.grossAmount}
								onChange={(value) => change("grossAmount", value)}
							/>
						)}
						{(form.eventType === "deposit" || form.eventType === "withdrawal") && (
							<Field
								field="fees"
								label="费用"
								type="number"
								value={form.fees}
								onChange={(value) => change("fees", value)}
							/>
						)}
						{!(
							form.eventType === "opening_cash" ||
							form.eventType === "deposit" ||
							form.eventType === "withdrawal" ||
							form.eventType === "fee" ||
							form.eventType === "tax" ||
							form.eventType === "interest" ||
							form.eventType === "dividend"
						) && (
							<Field
								field="tax"
								label="税费"
								type="number"
								value={form.tax}
								onChange={(value) => change("tax", value)}
							/>
						)}
						<Field
							field="external_reference"
							label="外部凭证号"
							value={form.externalReference}
							onChange={(value) => change("externalReference", value)}
						/>

						{isTradeEvent && (
							<>
								<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
									成交时刻（选填 HH:MM:SS）
									<input
										data-posting-field="executed_at"
										aria-label="成交时刻（HH:MM:SS）"
										data-testid="manual-event-executed-at"
										className={INPUT_CLASS}
										type="text"
										placeholder="如 10:15:20"
										value={form.executedAt}
										onChange={(event) => change("executedAt", event.currentTarget.value)}
									/>
									<span className="text-xs text-(--color-foreground-tertiary)">
										留空保持原账本哈希不变；当日不可填未来时刻
									</span>
								</label>
								<Field
									field="planned_entry"
									label="计划入场价（1R）"
									type="number"
									value={form.plannedEntry}
									onChange={(value) => change("plannedEntry", value)}
								/>
								<Field
									field="planned_stop"
									label="结构止损价（1R）"
									type="number"
									value={form.plannedStop}
									onChange={(value) => change("plannedStop", value)}
								/>
								<Field
									field="planned_target"
									label="计划目标价（1R）"
									type="number"
									value={form.plannedTarget}
									onChange={(value) => change("plannedTarget", value)}
								/>
								<Field
									field="risk_1r"
									label="初始风险 1R（元，可自动推算）"
									type="number"
									value={form.risk1r}
									onChange={(value) => change("risk1r", value)}
								/>
							</>
						)}

						{/* PA / ICT / Wyckoff / Discipline tags */}
						<div className="col-span-2 space-y-1.5">
							<span className="block text-xs text-(--color-foreground-secondary)">PA / ICT / 威科夫结构与纪律标签</span>
							<div className="flex flex-wrap items-center gap-1.5">
								{PRESET_TAGS.map((tag) => {
									const active = form.tags.includes(tag);
									return (
										<button
											key={tag}
											type="button"
											aria-pressed={active}
											onClick={() => change("tags", active ? form.tags.filter((t) => t !== tag) : [...form.tags, tag])}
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
								{form.tags
									.filter((t) => !(PRESET_TAGS as readonly string[]).includes(t))
									.map((tag) => (
										<button
											key={tag}
											type="button"
											onClick={() =>
												change(
													"tags",
													form.tags.filter((t) => t !== tag),
												)
											}
											className="rounded-(--radius-sm) border border-(--brand-accent) bg-(--brand-accent) px-2 py-0.5 text-xs text-(--brand-accent-fg)"
										>
											{tag} ×
										</button>
									))}
								<div className="inline-flex items-center gap-1">
									<input
										data-posting-field="tags"
										aria-label="新增自定义标签"
										placeholder="自定义标签…"
										value={customTagInput}
										onChange={(e) => setCustomTagInput(e.currentTarget.value)}
										onKeyDown={(e) => {
											if (e.nativeEvent.isComposing || e.keyCode === 229) return;
											if (e.key === "Enter") {
												e.preventDefault();
												addCustomTag();
											}
										}}
										className="w-28 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-0.5 text-xs text-(--color-foreground)"
									/>
									<Button type="button" size="sm" variant="secondary" onClick={addCustomTag}>
										+ 标签
									</Button>
								</div>
							</div>
						</div>

						{/* 1-3 Local light snapshots / Markdown notes (zero SQLite Blob) */}
						<div className="col-span-2 space-y-1.5">
							<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
								<span className="text-(--color-foreground-secondary)">
									本地盘面轻快照 / Markdown 笔记（{form.attachmentRefs.length}/{MAX_ATTACHMENTS} · ≤5MB ·
									png/jpg/webp/md）
								</span>
								<label className="cursor-pointer rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2.5 py-1 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)">
									{uploading ? "上传中…" : "上传本地快照"}
									<input
										data-posting-field="attachment_refs"
										aria-label="上传本地盘面快照"
										type="file"
										accept=".png,.jpg,.jpeg,.webp,.md"
										disabled={uploading || form.attachmentRefs.length >= MAX_ATTACHMENTS}
										className="sr-only"
										onChange={(e) => {
											void handleUploadFile(e.currentTarget.files?.[0] ?? null);
											e.currentTarget.value = "";
										}}
									/>
								</label>
							</div>
							{uploadError && (
								<p role="alert" className="text-xs text-(--risk-critical-fg)">
									{uploadError}
								</p>
							)}
							{form.attachmentRefs.length > 0 && (
								<div className="flex flex-wrap gap-1.5">
									{form.attachmentRefs.map((ref) => (
										<span
											key={ref}
											className="inline-flex items-center gap-1 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2 py-0.5 font-data text-xs text-(--color-foreground)"
										>
											{ref}
											<button
												type="button"
												aria-label={`移除附件 ${ref}`}
												onClick={() =>
													change(
														"attachmentRefs",
														form.attachmentRefs.filter((item) => item !== ref),
													)
												}
												className="text-(--color-foreground-secondary) hover:text-(--color-foreground)"
											>
												×
											</button>
										</span>
									))}
								</div>
							)}
						</div>
					</div>
				)}
			</div>

			{/* Quick Note Strip (always reachable without expanding advanced drawer) */}
			<div className="hairline-divider border-t px-4 py-2.5">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					备注 / 复盘笔记（支持 Markdown）
					<textarea
						data-posting-field="note"
						aria-label="备注"
						className={`${INPUT_CLASS} min-h-14 resize-y font-sans`}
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
								<dt className="text-xs text-(--color-foreground-secondary)">{row.label}</dt>
								<dd className="font-data text-xs tabular-nums text-(--color-foreground)">{row.text}</dd>
							</div>
						))}
					</dl>
					<p className="mt-2 text-xs text-(--color-foreground-secondary)">
						只呈现原事件载荷与替换草稿的字段差值；更正后的余额、成本与收益以提交后服务端账本重建为准。
					</p>
				</div>
			)}
			<div className="flex flex-wrap items-center gap-4 border-t border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-3">
				{isHistoricalReadOnly && (
					<div
						role="status"
						data-testid="manual-composer-historical-lock"
						className="w-full rounded-(--radius-sm) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
					>
						历史快照只读模式下已锁定流水写入；请切回实时时钟后再记账或更正。
					</div>
				)}
				{staleOriginNotice && (
					<div
						role="status"
						data-testid="manual-composer-stale-origin-notice"
						className="w-full rounded-(--radius-sm) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
					>
						{staleOriginNotice}
					</div>
				)}
				{(storageUnprotected || initialPosting?.storageUnprotected) && (
					<div
						role="status"
						data-testid="manual-composer-storage-unprotected"
						className="w-full rounded-(--radius-sm) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
					>
						当前浏览器存储不可用 · 未提交草稿未受保护
					</div>
				)}
				<div>
					<p className="text-xs text-(--color-foreground-secondary)">预计净现金变化</p>
					<p className="font-data text-sm font-semibold text-(--color-foreground)">
						{estimate.netCash > 0 ? "+" : ""}
						{money(estimate.netCash)} CNY
					</p>
				</div>
				<div>
					<p className="text-xs text-(--color-foreground-secondary)">预计持仓变化</p>
					<p className="font-data text-sm font-semibold text-(--color-foreground)">{estimate.positionDelta}</p>
				</div>
				<div className="ml-auto flex gap-2">
					{!isCorrection && confirmedKey === draftKey && !pending && (
						<Button
							type="button"
							size="xs"
							variant="outline"
							onClick={() => {
								setConfirmed(null);
								setDraftKey(idempotencyKey(keyPrefix));
								setRestoredSourceDate(null);
								const dir = toManualDraftDirection(form.eventType);
								if (dir && !isHistoricalReadOnly) setStoredDraft(draftAccountKey, dir, form, asOf);
							}}
						>
							另录同额
						</Button>
					)}
					{isCorrection && (
						<Button type="button" variant="outline" disabled={busy} onClick={onCancelCorrection}>
							取消更正
						</Button>
					)}
					<Button
						type="button"
						data-testid="manual-event-submit-btn"
						disabled={
							busy ||
							uploading ||
							invalidPosting ||
							Boolean(pending && !matchesPending) ||
							isHistoricalReadOnly ||
							!form.tradeDate ||
							!form.settlementDate
						}
						onClick={() => void submit()}
					>
						{isHistoricalReadOnly
							? "历史只读已锁定"
							: busy
								? "提交中…"
								: isCorrection
									? "追加更正事件"
									: "记入不可变流水"}
					</Button>
				</div>
			</div>
		</fieldset>
	);
}
