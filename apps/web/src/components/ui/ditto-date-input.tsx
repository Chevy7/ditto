import { useEffect, useState } from "react";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/u;

function isValidIsoDate(raw: string): boolean {
	if (!ISO_DATE_RE.test(raw)) return false;
	const [y, m, d] = raw.split("-").map(Number);
	if (!y || !m || !d) return false;
	const dt = new Date(Date.UTC(y, m - 1, d));
	return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

export interface DittoDateInputProps {
	readonly value: string;
	readonly onChange: (value: string) => void;
	/** Incomplete drafts do not change the committed value. Callers can suspend actions until commit. */
	readonly onDraftReadyChange?: ((ready: boolean) => void) | undefined;
	readonly min?: string | undefined;
	readonly max?: string | undefined;
	readonly id?: string | undefined;
	readonly ariaLabel: string;
	readonly testId?: string | undefined;
	readonly disabled?: boolean | undefined;
	readonly placeholder?: string | undefined;
	readonly className?: string | undefined;
}

/**
 * V15 deterministic ISO `YYYY-MM-DD` date input (zero locale-dependent US `mm/dd/yyyy` native widgets).
 * Uses `Geist Mono` (`font-data`), validates calendar dates on commit/blur, and honors `min`/`max` bounds.
 */
export function DittoDateInput({
	value,
	onChange,
	onDraftReadyChange,
	min,
	max,
	id,
	ariaLabel,
	testId,
	disabled = false,
	placeholder = "YYYY-MM-DD",
	className,
}: DittoDateInputProps) {
	// Only uncommitted text needs local state. A calendar can also resolve an edit to the previous day.
	const [edit, setEdit] = useState<{ origin: string; text: string; invalid: boolean } | null>(null);
	const pending = edit?.origin === value ? edit : null;
	const draft = pending?.text ?? value;
	const invalid = pending?.invalid ?? false;

	useEffect(() => {
		if (edit && edit.origin !== value) {
			setEdit(null);
			onDraftReadyChange?.(true);
		}
	}, [edit, value, onDraftReadyChange]);

	const commit = (raw: string) => {
		const trimmed = raw.trim();
		if (!trimmed) {
			setEdit({ origin: value, text: "", invalid: false });
			onChange("");
			onDraftReadyChange?.(true);
			return;
		}
		if (!isValidIsoDate(trimmed)) {
			setEdit({ origin: value, text: raw, invalid: true });
			onDraftReadyChange?.(false);
			return;
		}
		let bounded = trimmed;
		if (min && isValidIsoDate(min) && bounded < min) bounded = min;
		if (max && isValidIsoDate(max) && bounded > max) bounded = max;
		setEdit(null);
		onChange(bounded);
		onDraftReadyChange?.(true);
	};

	return (
		<div
			data-slot="ditto-date-input"
			className={cn(
				"inline-flex h-7 items-center gap-1.5 rounded-(--radius-3) border bg-(--surface-panel-base) px-2 transition-[border-color]",
				invalid ? "border-(--status-danger-fg)" : "border-(--border-default) focus-within:border-(--border-focus)",
				disabled && "opacity-50",
				className,
			)}
		>
			<DittoIcon name="calendar" size={13} className="shrink-0 text-(--text-tertiary)" />
			<input
				id={id}
				type="text"
				inputMode="numeric"
				maxLength={10}
				value={draft}
				disabled={disabled}
				aria-label={ariaLabel}
				aria-invalid={invalid || undefined}
				data-testid={testId}
				placeholder={placeholder}
				onInput={(event) => {
					// React skips onChange when a user replaces a selected date with the same text.
					if (draft === value && event.currentTarget.value === value && isValidIsoDate(value)) commit(value);
				}}
				onChange={(event) => {
					const next = event.currentTarget.value;
					if (next === "" || isValidIsoDate(next)) {
						commit(next);
					} else {
						setEdit({ origin: value, text: next, invalid: false });
						onDraftReadyChange?.(false);
					}
				}}
				onBlur={() => {
					// A focus change must not submit the current value as a new date selection.
					if (draft !== value) commit(draft);
				}}
				onKeyDown={(event) => {
					if (event.key === "Enter") {
						commit(draft);
					}
				}}
				className="w-[6.5rem] min-w-0 bg-transparent font-data text-sm text-(--text-primary) focus:outline-none"
			/>
		</div>
	);
}
