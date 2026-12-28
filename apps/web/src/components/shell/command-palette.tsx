import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import { useEffect, useId, useMemo, useRef, useState } from "react";

export type CommandPaletteItemKind = "recent" | "study" | "instrument" | "route" | "action";

export interface CommandPaletteItem {
	readonly id: string;
	readonly kind: CommandPaletteItemKind;
	readonly label: string;
	readonly description?: string;
	readonly badge?: string;
	readonly shortcut?: string;
	/** Additional searchable tokens: ticker, pinyin initials, route path, aliases. */
	readonly keywords?: readonly string[];
	readonly onSelect: () => void;
}

export interface CommandPaletteProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly items: readonly CommandPaletteItem[];
	readonly initialQuery?: string;
	readonly onRetry?: (() => void) | undefined;
	readonly isSearching?: boolean;
	readonly onQueryChange?: (query: string) => void;
	readonly placeholder?: string;
}

const KIND_LABELS: Record<CommandPaletteItemKind, string> = {
	recent: "最近访问",
	study: "研究草稿（按月直达）",
	instrument: "标的",
	route: "页面导航",
	action: "可执行动作",
};

const KIND_ORDER: readonly CommandPaletteItemKind[] = ["recent", "study", "instrument", "route", "action"];

function matchesQuery(item: CommandPaletteItem, normalizedQuery: string): boolean {
	if (!normalizedQuery) return true;
	const haystack = [item.label, item.description ?? "", item.badge ?? "", ...(item.keywords ?? [])]
		.join(" ")
		.toLowerCase();
	const tokens = normalizedQuery.split(/\s+/).filter(Boolean);
	return tokens.every((token) => haystack.includes(token));
}

export function CommandPalette({
	open,
	onOpenChange,
	items,
	initialQuery = "",
	isSearching = false,
	onRetry,
	onQueryChange,
	placeholder = "跳转代码 / 中文名 / 拼音首字母 / 页面，或输入 > 执行动作",
}: CommandPaletteProps) {
	const [query, setQuery] = useState(initialQuery);
	const [composing, setComposing] = useState(false);
	const [activeIndex, setActiveIndex] = useState(-1);
	const inputRef = useRef<HTMLInputElement | null>(null);
	const returnFocusRef = useRef<HTMLElement | null>(null);
	const listboxId = useId();

	const onQueryChangeRef = useRef(onQueryChange);
	onQueryChangeRef.current = onQueryChange;

	useEffect(() => {
		if (open) {
			returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
			setQuery(initialQuery);
			setComposing(false);
			onQueryChangeRef.current?.(initialQuery);
			setActiveIndex(-1);
			requestAnimationFrame(() => {
				inputRef.current?.focus({ preventScroll: true });
			});
		} else if (returnFocusRef.current) {
			const previous = returnFocusRef.current;
			returnFocusRef.current = null;
			if (previous.isConnected) {
				previous.focus({ preventScroll: true });
			}
		}
	}, [open, initialQuery]);

	const isActionMode = query.trimStart().startsWith(">");
	const normalizedQuery = (isActionMode ? query.trimStart().slice(1) : query).trim().toLowerCase();

	const filteredItems = useMemo(() => {
		if (composing) return [];
		const pool = isActionMode ? items.filter((item) => item.kind === "action") : items;
		const matched = pool.filter((item) => matchesQuery(item, normalizedQuery));
		return [...matched].sort((left, right) => KIND_ORDER.indexOf(left.kind) - KIND_ORDER.indexOf(right.kind));
	}, [composing, isActionMode, items, normalizedQuery]);

	// Visually highlight item 0 as the default Enter target when activeIndex === -1 (matching V15).
	const clampedIndex =
		filteredItems.length === 0 ? -1 : activeIndex < 0 ? 0 : Math.min(activeIndex, filteredItems.length - 1);
	const activeOptionId = clampedIndex >= 0 ? `${listboxId}-option-${clampedIndex}` : undefined;

	useEffect(() => {
		if (!open || !activeOptionId) return;
		if (activeIndex < 0) return;
		const el = document.getElementById(activeOptionId);
		if (el && typeof el.scrollIntoView === "function") {
			el.scrollIntoView({ block: "nearest" });
		}
	}, [open, activeIndex, activeOptionId]);

	const handleQueryInput = (nextValue: string) => {
		setQuery(nextValue);
		setActiveIndex(-1);
		if (!composing) onQueryChange?.(nextValue);
	};

	const executeItem = (item: CommandPaletteItem) => {
		onOpenChange(false);
		item.onSelect();
	};

	const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
		if (composing || event.nativeEvent.isComposing || event.keyCode === 229) return;
		if (event.key === "Escape") {
			event.preventDefault();
			event.stopPropagation();
			onOpenChange(false);
			return;
		}
		if (event.key === "ArrowDown") {
			event.preventDefault();
			if (filteredItems.length > 0) {
				setActiveIndex((prev) => (prev < 0 ? 0 : (prev + 1) % filteredItems.length));
			}
			return;
		}
		if (event.key === "ArrowUp") {
			event.preventDefault();
			if (filteredItems.length > 0) {
				setActiveIndex((prev) =>
					prev < 0 ? filteredItems.length - 1 : (prev - 1 + filteredItems.length) % filteredItems.length,
				);
			}
			return;
		}
		if (event.key === "Enter") {
			event.preventDefault();
			event.stopPropagation();
			if (filteredItems.length === 0 || clampedIndex < 0) return;
			const selected = filteredItems[clampedIndex];
			if (selected) {
				executeItem(selected);
			}
		}
	};

	if (!open) return null;

	return (
		<BaseDialog.Root open={open} onOpenChange={(nextOpen) => onOpenChange(nextOpen)}>
			<BaseDialog.Portal>
				<BaseDialog.Backdrop
					data-slot="command-palette-backdrop"
					className="fixed inset-0 z-50 bg-(--surface-modal-backdrop)"
				/>
				<BaseDialog.Popup
					aria-label="命令面板"
					data-testid="command-palette-dialog"
					initialFocus={inputRef}
					finalFocus={returnFocusRef}
					className="fixed top-16 left-1/2 z-50 flex w-[calc(100%-2rem)] max-w-xl -translate-x-1/2 flex-col overflow-hidden rounded-(--radius-4) border border-(--border-strong) bg-(--surface-overlay) shadow-(--interaction-popover-shadow) focus:outline-none"
				>
					<BaseDialog.Title className="sr-only">命令面板</BaseDialog.Title>
					<BaseDialog.Description className="sr-only">
						搜索并跳转标的、页面或输入 &gt; 执行快捷动作
					</BaseDialog.Description>
					<div className="flex items-center gap-2 border-b border-(--color-border) px-3 py-2.5">
						<span
							data-testid="command-palette-mode"
							className="rounded border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-xs text-(--color-foreground-secondary)"
						>
							{isActionMode ? "动作 >" : "跳转"}
						</span>
						<input
							ref={inputRef}
							type="text"
							role="combobox"
							aria-expanded="true"
							aria-controls={listboxId}
							aria-activedescendant={activeOptionId}
							aria-label="搜索命令或标的"
							data-testid="command-palette-input"
							value={query}
							onCompositionStart={() => setComposing(true)}
							onCompositionEnd={(event) => {
								setComposing(false);
								onQueryChange?.(event.currentTarget.value);
							}}
							onChange={(event) => handleQueryInput(event.target.value)}
							onKeyDown={handleKeyDown}
							placeholder={placeholder}
							className="w-full rounded-(--radius-xs) bg-transparent text-sm text-(--color-foreground) placeholder:text-(--color-foreground-tertiary) focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2"
						/>
						<kbd className="rounded border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-xs text-(--color-foreground-tertiary)">
							Esc
						</kbd>
					</div>

					{!composing &&
						(isSearching ? (
							<p role="status" className="px-4 py-2 text-sm">
								正在检索标的…
							</p>
						) : onRetry ? (
							<div role="alert" className="px-4 py-2 text-sm">
								标的检索失败{" "}
								<button type="button" className="underline" onClick={onRetry}>
									重试检索
								</button>
							</div>
						) : null)}
					<div id={listboxId} role="listbox" aria-label="命令列表" className="max-h-96 overflow-y-auto py-1">
						{filteredItems.length === 0 && !composing && !isSearching && !onRetry ? (
							<div
								data-testid="command-palette-empty"
								className="px-4 py-6 text-center text-sm text-(--color-foreground-tertiary)"
							>
								未找到匹配的{isActionMode ? "可执行动作" : "标的、页面或动作"}
							</div>
						) : (
							filteredItems.map((item, index) => {
								const prev = filteredItems[index - 1];
								const showHeader = !prev || prev.kind !== item.kind;
								const isSelected = index === clampedIndex;
								return (
									<div key={item.id}>
										{showHeader && (
											<div className="px-3 pt-2 pb-1 text-xs font-medium text-(--color-foreground-tertiary)">
												{KIND_LABELS[item.kind]}
											</div>
										)}
										<button
											id={`${listboxId}-option-${index}`}
											type="button"
											role="option"
											aria-selected={isSelected}
											data-testid={`command-item-${item.id}`}
											onMouseEnter={() => setActiveIndex(index)}
											onClick={() => executeItem(item)}
											className={`flex w-full items-center justify-between gap-3 px-3 py-2 text-left text-sm transition-colors ${
												isSelected
													? "border-l-2 border-(--brand-accent) bg-(--interaction-selected-bg) text-(--color-foreground)"
													: "border-l-2 border-transparent text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
											}`}
										>
											<div className="min-w-0 flex-1">
												<div className="flex items-center gap-2">
													<span className="truncate font-medium text-(--color-foreground)">{item.label}</span>
													{item.badge && (
														<span className="rounded border border-(--color-border-subtle) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-xs text-(--color-foreground-tertiary)">
															{item.badge}
														</span>
													)}
												</div>
												{item.description && (
													<p className="truncate text-xs text-(--color-foreground-tertiary)">{item.description}</p>
												)}
											</div>
											{item.shortcut && (
												<kbd className="shrink-0 rounded border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-xs text-(--color-foreground-tertiary)">
													{item.shortcut}
												</kbd>
											)}
										</button>
									</div>
								);
							})
						)}
					</div>

					<div className="flex items-center justify-between border-t border-(--color-border-subtle) bg-(--color-surface-1) px-3 py-1.5 text-xs text-(--color-foreground-tertiary)">
						<span>↑/↓ 选择 · Enter 执行 · 输入 &gt; 仅看动作</span>
						<span className="font-data">{filteredItems.length} 项</span>
					</div>
				</BaseDialog.Popup>
			</BaseDialog.Portal>
		</BaseDialog.Root>
	);
}
