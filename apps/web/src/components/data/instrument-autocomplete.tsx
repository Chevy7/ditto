import { useEffect, useId, useMemo, useRef, useState } from "react";
import { toPinyinInitials } from "@/lib/pinyin";

export interface InstrumentAutocompleteOption {
	readonly instrumentId: number;
	readonly matchedQuery?: string;
	readonly isActive?: boolean;
	readonly tsCode: string;
	readonly name: string;
	readonly exchange?: string | undefined;
	readonly assetClass?: string | undefined;
}

export interface InstrumentAutocompleteProps {
	readonly options: readonly InstrumentAutocompleteOption[];
	readonly value: InstrumentAutocompleteOption | null;
	readonly onSelect: (option: InstrumentAutocompleteOption | null) => void;
	readonly onQueryChange?: ((query: string) => void) | undefined;
	readonly isLoading?: boolean | undefined;
	readonly onRetry?: (() => void) | undefined;
	readonly label?: string | undefined;
	readonly placeholder?: string | undefined;
	readonly disabled?: boolean | undefined;
	readonly testId?: string | undefined;
}

/**
 * Code / Chinese name / Pinyin initials fuzzy instrument combobox.
 * Eliminates manual numeric instrument_id typing across Manual ledger & plans.
 */
export function InstrumentAutocomplete({
	options,
	value,
	onSelect,
	onQueryChange,
	isLoading = false,
	onRetry,
	label = "标的",
	placeholder = "输入代码、中文名或拼音首字母（如 600519 / 茅台 / gzmt）",
	disabled = false,
	testId = "instrument-autocomplete",
}: InstrumentAutocompleteProps) {
	const inputId = useId();
	const listId = useId();
	const committedLabel = value ? `${value.tsCode} ${value.name}` : "";
	const [composing, setComposing] = useState(false);
	const [query, setQuery] = useState(committedLabel);
	const [open, setOpen] = useState(false);
	const [highlightedIndex, setHighlightedIndex] = useState(0);
	const prevValueIdRef = useRef<number | null>(value?.instrumentId ?? null);
	const userClearedRef = useRef(false);
	const blurTimerRef = useRef<number | null>(null);
	const cancelBlurTimer = () => {
		if (blurTimerRef.current !== null) {
			window.clearTimeout(blurTimerRef.current);
			blurTimerRef.current = null;
		}
	};

	useEffect(() => {
		const nextId = value?.instrumentId ?? null;
		if (nextId !== prevValueIdRef.current) {
			prevValueIdRef.current = nextId;
			if (value !== null) {
				setQuery(`${value.tsCode} ${value.name}`);
			} else if (!userClearedRef.current) {
				setQuery("");
			}
		}
		userClearedRef.current = false;
	}, [value]);

	const filtered = useMemo(() => {
		if (composing || isLoading || onRetry) return [];
		const trimmed = query.trim().toLowerCase();
		if (!trimmed) return options.slice(0, 12);
		return options
			.filter((opt) => {
				if (opt.matchedQuery !== undefined) return opt.matchedQuery.toLowerCase() === trimmed;
				const code = opt.tsCode.toLowerCase();
				const name = opt.name.toLowerCase();
				const pinyin = toPinyinInitials(opt.name);
				return (
					code.includes(trimmed) ||
					name.includes(trimmed) ||
					pinyin.includes(trimmed) ||
					`${code} ${name}`.includes(trimmed)
				);
			})
			.slice(0, 12);
	}, [options, query, composing, isLoading, onRetry]);

	const safeIndex = filtered.length > 0 ? Math.min(highlightedIndex, filtered.length - 1) : -1;

	const selectOption = (opt: InstrumentAutocompleteOption) => {
		setQuery(`${opt.tsCode} ${opt.name}`);
		setOpen(false);
		onSelect(opt);
	};

	return (
		<div className="relative" data-testid={testId}>
			<label htmlFor={inputId} className="mb-1 block text-xs text-(--color-foreground-secondary)">
				{label}
			</label>
			<div className="flex items-center gap-1">
				<input
					id={inputId}
					role="combobox"
					aria-expanded={open}
					aria-controls={listId}
					aria-autocomplete="list"
					aria-activedescendant={open && safeIndex >= 0 ? `${listId}-opt-${safeIndex}` : undefined}
					disabled={disabled}
					placeholder={placeholder}
					value={query}
					onFocus={() => {
						cancelBlurTimer();
						setOpen(true);
					}}
					onBlur={() => {
						// Allow option click to settle before closing listbox.
						cancelBlurTimer();
						blurTimerRef.current = window.setTimeout(() => {
							blurTimerRef.current = null;
							setOpen(false);
						}, 120);
					}}
					onCompositionStart={() => setComposing(true)}
					onCompositionEnd={(event) => {
						setComposing(false);
						onQueryChange?.(event.currentTarget.value);
					}}
					onChange={(event) => {
						cancelBlurTimer();
						const next = event.currentTarget.value;
						setQuery(next);
						setOpen(true);
						setHighlightedIndex(0);
						if (!composing) onQueryChange?.(next);
						if (value !== null && next !== committedLabel) {
							userClearedRef.current = true;
							onSelect(null);
						}
					}}
					onKeyDown={(event) => {
						if (composing || event.nativeEvent.isComposing || event.keyCode === 229) return;
						if (event.key === "ArrowDown") {
							event.preventDefault();
							setOpen(true);
							setHighlightedIndex((prev) => (filtered.length === 0 ? 0 : (prev + 1) % filtered.length));
						} else if (event.key === "ArrowUp") {
							event.preventDefault();
							setOpen(true);
							setHighlightedIndex((prev) =>
								filtered.length === 0 ? 0 : (prev - 1 + filtered.length) % filtered.length,
							);
						} else if (event.key === "Enter" && open && safeIndex >= 0) {
							event.preventDefault();
							const picked = filtered[safeIndex];
							if (picked) selectOption(picked);
						} else if (event.key === "Escape") {
							setOpen(false);
						}
					}}
					className="w-full rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
				/>
				{value && !disabled && (
					<button
						type="button"
						aria-label="清除已选标的"
						onClick={() => {
							setQuery("");
							onQueryChange?.("");
							onSelect(null);
						}}
						className="rounded-(--radius-sm) border border-(--color-border-subtle) px-2 py-1.5 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					>
						清除
					</button>
				)}
			</div>

			{open && (
				<div
					id={listId}
					role="listbox"
					className="absolute z-30 mt-1 max-h-56 w-full overflow-y-auto rounded-(--radius-md) border border-(--color-border-primary) bg-(--color-surface-2) p-1 shadow-md"
				>
					{composing ? null : isLoading ? (
						<div className="px-2.5 py-2 text-xs text-(--color-foreground-secondary)">正在检索标的…</div>
					) : onRetry ? (
						<div role="alert" className="px-2.5 py-2 text-xs">
							标的检索失败{" "}
							<button
								type="button"
								className="underline"
								onMouseDown={(event) => event.preventDefault()}
								onClick={onRetry}
							>
								重试检索
							</button>
						</div>
					) : filtered.length === 0 ? (
						<div className="px-2.5 py-2 text-xs text-(--color-foreground-secondary)">
							未匹配到标的，请检查代码或拼音
						</div>
					) : (
						filtered.map((opt, index) => {
							const active = index === safeIndex;
							return (
								<div
									key={opt.instrumentId}
									id={`${listId}-opt-${index}`}
									role="option"
									tabIndex={-1}
									aria-selected={active}
									onMouseDown={(event) => {
										event.preventDefault();
										selectOption(opt);
									}}
									className={`flex cursor-pointer items-center justify-between gap-2 rounded-(--radius-sm) px-2.5 py-1.5 text-xs ${
										active
											? "bg-(--color-interaction-active-bg) text-(--color-foreground)"
											: "text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
									}`}
								>
									<span className="flex items-center gap-2">
										<span className="font-data font-medium">{opt.tsCode}</span>
										<span>{opt.name}</span>
									</span>
									<span className="text-xs text-(--color-foreground-secondary)">
										{opt.assetClass === "etf" ? "ETF" : "A股"}
										{opt.exchange ? ` · ${opt.exchange}` : ""}
										{opt.isActive === false ? " · 已退出" : ""}
									</span>
								</div>
							);
						})
					)}
				</div>
			)}
		</div>
	);
}
