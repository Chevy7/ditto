import type { KeyboardEvent as ReactKeyboardEvent, ReactNode } from "react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { cn } from "@/lib/utils";
import { DITTO_TABLE_PRESETS, type DittoTablePresetId } from "./presets";
import { type DittoTableSortState, resolveVisibleColumnIds, useTableColumnPrefs } from "./use-table-column-prefs";

export interface DittoTableColumn<T> {
	readonly id: string;
	readonly header: string;
	readonly numeric?: boolean;
	readonly sortable?: boolean;
	readonly sticky?: boolean;
	readonly alwaysVisible?: boolean;
	readonly widthClass?: string;
	readonly sortKey?: keyof T;
	readonly accessor?: (row: T) => number | string | null | undefined;
	readonly render: (row: T, index: number) => ReactNode;
}

export interface DittoTableProps<T> {
	readonly tableId: string;
	readonly caption: string;
	readonly rows: readonly T[];
	readonly columns: readonly DittoTableColumn<T>[];
	readonly getRowKey: (row: T) => string;
	readonly defaultPreset?: DittoTablePresetId;
	readonly defaultSort?: DittoTableSortState | null;
	readonly showPresetBar?: boolean;
	readonly availablePresets?: readonly DittoTablePresetId[];
	readonly emptyMessage?: string;
	readonly activeRowKey?: string | null;
	readonly onActiveRowChange?: (row: T, index: number) => void;
	readonly onToggleQuickChart?: (row: T, rowElement: HTMLElement | null) => void;
	readonly onEnterRow?: (row: T, rowElement: HTMLElement | null) => void;
	readonly renderExpandedRow?: (row: T) => ReactNode;
	readonly enableGlobalKeys?: boolean;
	readonly virtualizeThreshold?: number;
	readonly maxHeightClass?: string;
	readonly toolbarExtra?: ReactNode;
	readonly className?: string;
	readonly tableTestId?: string;
	readonly tableAriaLabel?: string;
	readonly getRowAttributes?: (row: T) => Readonly<Record<string, string | boolean | undefined>>;
	readonly getRowClassName?: (row: T) => string | undefined;
	readonly tbodyClassName?: string;
}

const DEFAULT_VIRTUALIZE_THRESHOLD = 80;
const ESTIMATED_ROW_HEIGHT_PX = 36;
const VIRTUAL_VIEWPORT_HEIGHT_PX = 540;
const VIRTUAL_OVERSCAN = 10;

const TABLE_VIEW_STATE_PREFIX = "ditto.table-view.v1.";

interface PersistedTableViewState {
	readonly activeKey: string | null;
	readonly scrollTop: number;
}

function readTableViewState(tableId: string): PersistedTableViewState {
	if (typeof window === "undefined") return { activeKey: null, scrollTop: 0 };
	try {
		const raw = window.sessionStorage.getItem(`${TABLE_VIEW_STATE_PREFIX}${tableId}`);
		if (!raw) return { activeKey: null, scrollTop: 0 };
		const parsed = JSON.parse(raw) as Record<string, unknown>;
		return {
			activeKey: typeof parsed["activeKey"] === "string" ? parsed["activeKey"] : null,
			scrollTop:
				typeof parsed["scrollTop"] === "number" && Number.isFinite(parsed["scrollTop"]) && parsed["scrollTop"] >= 0
					? parsed["scrollTop"]
					: 0,
		};
	} catch {
		return { activeKey: null, scrollTop: 0 };
	}
}

function writeTableViewState(tableId: string, state: PersistedTableViewState): void {
	if (typeof window === "undefined") return;
	try {
		window.sessionStorage.setItem(`${TABLE_VIEW_STATE_PREFIX}${tableId}`, JSON.stringify(state));
	} catch {
		// Ignore quota/privacy-mode errors.
	}
}

function compareNonNullValues(a: number | string, b: number | string): number {
	if (typeof a === "number" && typeof b === "number") {
		return a - b;
	}
	return String(a).localeCompare(String(b), "zh-Hans-CN", { numeric: true });
}

function isInteractiveElement(target: EventTarget | null): boolean {
	if (!target || typeof target !== "object") return false;
	const el = target as HTMLElement;
	const tag = el.tagName?.toUpperCase();
	if (tag === "BUTTON" || tag === "A" || tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return true;
	const role = el.getAttribute?.("role");
	return role === "button" || role === "link" || role === "checkbox";
}

export function DittoTable<T>({
	tableId,
	caption,
	rows,
	columns,
	getRowKey,
	defaultPreset = "basic_quote",
	defaultSort = null,
	showPresetBar = false,
	availablePresets,
	emptyMessage = "暂无数据",
	activeRowKey,
	onActiveRowChange,
	onToggleQuickChart,
	onEnterRow,
	renderExpandedRow,
	enableGlobalKeys = false,
	virtualizeThreshold = DEFAULT_VIRTUALIZE_THRESHOLD,
	maxHeightClass = "max-h-[34rem]",
	toolbarExtra,
	className,
	tableTestId,
	tableAriaLabel,
	getRowAttributes,
	getRowClassName,
	tbodyClassName,
}: DittoTableProps<T>) {
	const { prefs, setPreset, toggleColumn, moveColumn, setSort, resetToPreset } = useTableColumnPrefs(
		tableId,
		defaultPreset,
		defaultSort,
	);
	const initialViewState = useMemo(() => readTableViewState(tableId), [tableId]);
	const [customizeOpen, setCustomizeOpen] = useState(false);
	const [internalActiveKey, setInternalActiveKey] = useState<string | null>(() => initialViewState.activeKey);
	const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<string>>(() => new Set());
	const [scrollTop, setScrollTop] = useState(() => initialViewState.scrollTop);
	const scrollContainerRef = useRef<HTMLDivElement | null>(null);
	const rowRefs = useRef(new Map<string, HTMLTableRowElement>());

	const allColumnIds = useMemo(() => columns.map((c) => c.id), [columns]);
	const alwaysVisibleIds = useMemo(
		() => columns.filter((c) => c.sticky || c.alwaysVisible).map((c) => c.id),
		[columns],
	);
	const visibleColumnIds = useMemo(
		() => (showPresetBar ? resolveVisibleColumnIds(allColumnIds, alwaysVisibleIds, prefs) : allColumnIds),
		[showPresetBar, allColumnIds, alwaysVisibleIds, prefs],
	);
	const columnMap = useMemo(() => new Map(columns.map((c) => [c.id, c])), [columns]);
	const visibleColumns = useMemo(
		() =>
			visibleColumnIds.map((id) => columnMap.get(id)).filter((col): col is DittoTableColumn<T> => col !== undefined),
		[visibleColumnIds, columnMap],
	);

	const sortedRows = useMemo(() => {
		const sort = prefs.sort;
		if (!sort) return rows;
		const sortCol = columnMap.get(sort.columnId);
		if (!sortCol?.accessor && sortCol?.sortKey === undefined) return rows;
		const accessor = sortCol.accessor;
		const sortKey = sortCol.sortKey;
		const readSortValue = (row: T): number | string | null | undefined => {
			if (accessor) return accessor(row);
			const raw = sortKey !== undefined ? row[sortKey] : null;
			return typeof raw === "number" || typeof raw === "string" ? raw : null;
		};
		const dir = sort.direction === "asc" ? 1 : -1;
		return [...rows].sort((left, right) => {
			const a = readSortValue(left);
			const b = readSortValue(right);
			const aNull = a === null || a === undefined || (typeof a === "number" && !Number.isFinite(a));
			const bNull = b === null || b === undefined || (typeof b === "number" && !Number.isFinite(b));
			if (aNull && bNull) return 0;
			// Null/missing values always sort last in both asc and desc so real values stay visible first.
			if (aNull) return 1;
			if (bNull) return -1;
			return compareNonNullValues(a, b) * dir;
		});
	}, [rows, prefs.sort, columnMap]);

	const effectiveActiveKey = useMemo(() => {
		if (activeRowKey !== undefined) return activeRowKey;
		if (internalActiveKey && sortedRows.some((row) => getRowKey(row) === internalActiveKey)) {
			return internalActiveKey;
		}
		const first = sortedRows[0];
		return first ? getRowKey(first) : null;
	}, [activeRowKey, internalActiveKey, sortedRows, getRowKey]);

	// Roving tabindex fallback: even when controlled activeRowKey is null or stale after a page/tab switch,
	// row 0 must keep tabIndex={0} so keyboard users can always Tab into the table.
	const rovingFocusKey = useMemo(() => {
		if (effectiveActiveKey !== null && sortedRows.some((row) => getRowKey(row) === effectiveActiveKey)) {
			return effectiveActiveKey;
		}
		const first = sortedRows[0];
		return first ? getRowKey(first) : null;
	}, [effectiveActiveKey, sortedRows, getRowKey]);

	const activeIndex = useMemo(() => {
		if (!effectiveActiveKey) return -1;
		return sortedRows.findIndex((row) => getRowKey(row) === effectiveActiveKey);
	}, [effectiveActiveKey, sortedRows, getRowKey]);

	const shouldVirtualize = sortedRows.length > virtualizeThreshold && expandedKeys.size === 0;

	// Restore persisted scroll offset on mount/tableId change, and clamp/reset whenever row set shrinks or virtualization toggles.
	useEffect(() => {
		const container = scrollContainerRef.current;
		if (!shouldVirtualize) {
			if (scrollTop !== 0) setScrollTop(0);
			if (container && container.scrollTop !== 0) container.scrollTop = 0;
			return;
		}
		const viewportHeight = container?.clientHeight || VIRTUAL_VIEWPORT_HEIGHT_PX;
		const maxScrollTop = Math.max(0, sortedRows.length * ESTIMATED_ROW_HEIGHT_PX - viewportHeight);
		const clampedScroll = Math.min(scrollTop, maxScrollTop);
		if (clampedScroll !== scrollTop) {
			setScrollTop(clampedScroll);
		}
		if (container && Math.abs(container.scrollTop - clampedScroll) > 1) {
			container.scrollTop = clampedScroll;
		}
	}, [shouldVirtualize, sortedRows.length, scrollTop]);

	// Persist active row and scroll position per tableId for Back-navigation restoration.
	useEffect(() => {
		writeTableViewState(tableId, { activeKey: internalActiveKey, scrollTop });
	}, [tableId, internalActiveKey, scrollTop]);

	const activateIndex = useCallback(
		(nextIndex: number) => {
			if (sortedRows.length === 0) return;
			const clamped = Math.max(0, Math.min(sortedRows.length - 1, nextIndex));
			const row = sortedRows[clamped];
			if (!row) return;
			const key = getRowKey(row);
			setInternalActiveKey(key);
			onActiveRowChange?.(row, clamped);
			if (shouldVirtualize) {
				const container = scrollContainerRef.current;
				const viewportHeight = container?.clientHeight || VIRTUAL_VIEWPORT_HEIGHT_PX;
				const rowTop = clamped * ESTIMATED_ROW_HEIGHT_PX;
				const rowBottom = rowTop + ESTIMATED_ROW_HEIGHT_PX;
				const currentTop = container ? container.scrollTop : scrollTop;
				let nextTop = currentTop;
				if (rowTop < currentTop) {
					nextTop = rowTop;
				} else if (rowBottom > currentTop + viewportHeight) {
					nextTop = Math.max(0, rowBottom - viewportHeight);
				}
				if (nextTop !== currentTop) {
					if (container) container.scrollTop = nextTop;
					setScrollTop(nextTop);
				}
			}
			requestAnimationFrame(() => {
				const el = rowRefs.current.get(key);
				el?.focus({ preventScroll: false });
			});
		},
		[sortedRows, getRowKey, onActiveRowChange, shouldVirtualize, scrollTop],
	);

	const toggleExpand = useCallback((rowKey: string) => {
		setExpandedKeys((prev) => {
			const next = new Set(prev);
			if (next.has(rowKey)) {
				next.delete(rowKey);
			} else {
				next.add(rowKey);
			}
			return next;
		});
	}, []);

	const triggerActiveAction = useCallback(
		(kind: "space" | "enter") => {
			if (activeIndex < 0) return;
			const row = sortedRows[activeIndex];
			if (!row) return;
			const key = getRowKey(row);
			const rowEl = rowRefs.current.get(key) ?? null;
			if (kind === "space") {
				onToggleQuickChart?.(row, rowEl);
			} else if (renderExpandedRow) {
				toggleExpand(key);
			} else {
				onEnterRow?.(row, rowEl);
			}
		},
		[activeIndex, sortedRows, getRowKey, onToggleQuickChart, renderExpandedRow, toggleExpand, onEnterRow],
	);

	useEffect(() => {
		if (!enableGlobalKeys) return;
		return attachGlobalShortcuts({
			onListKey: (key) => {
				if (key === "j") {
					activateIndex(activeIndex < 0 ? 0 : activeIndex + 1);
				} else if (key === "k") {
					activateIndex(activeIndex < 0 ? 0 : activeIndex - 1);
				} else if (key === "space") {
					triggerActiveAction("space");
				} else if (key === "enter") {
					triggerActiveAction("enter");
				}
			},
		});
	}, [enableGlobalKeys, activateIndex, activeIndex, triggerActiveAction]);

	const handleRowKeyDown = (event: ReactKeyboardEvent<HTMLTableRowElement>, row: T, index: number) => {
		const lower = event.key.toLowerCase();
		if (lower === "j" || event.key === "ArrowDown") {
			event.preventDefault();
			activateIndex(index + 1);
			return;
		}
		if (lower === "k" || event.key === "ArrowUp") {
			event.preventDefault();
			activateIndex(index - 1);
			return;
		}
		if (event.key === " " || event.key === "Spacebar") {
			if (isInteractiveElement(event.target)) return;
			if (onToggleQuickChart) {
				event.preventDefault();
				onToggleQuickChart(row, event.currentTarget);
			}
			return;
		}
		if (event.key === "Enter") {
			if (isInteractiveElement(event.target)) return;
			if (renderExpandedRow) {
				event.preventDefault();
				toggleExpand(getRowKey(row));
			} else if (onEnterRow) {
				event.preventDefault();
				onEnterRow(row, event.currentTarget);
			}
		}
	};

	const { startIdx, endIdx, topSpacerHeight, bottomSpacerHeight } = useMemo(() => {
		if (!shouldVirtualize) {
			return {
				startIdx: 0,
				endIdx: sortedRows.length,
				topSpacerHeight: 0,
				bottomSpacerHeight: 0,
			};
		}
		const viewportHeight = scrollContainerRef.current?.clientHeight || VIRTUAL_VIEWPORT_HEIGHT_PX;
		const visibleCount = Math.ceil(viewportHeight / ESTIMATED_ROW_HEIGHT_PX);
		const maxStart = Math.max(0, sortedRows.length - visibleCount);
		const rawStart = Math.floor(scrollTop / ESTIMATED_ROW_HEIGHT_PX) - VIRTUAL_OVERSCAN;
		const start = Math.max(0, Math.min(maxStart, rawStart));
		const end = Math.min(sortedRows.length, start + visibleCount + VIRTUAL_OVERSCAN * 2);
		return {
			startIdx: start,
			endIdx: end,
			topSpacerHeight: start * ESTIMATED_ROW_HEIGHT_PX,
			bottomSpacerHeight: Math.max(0, (sortedRows.length - end) * ESTIMATED_ROW_HEIGHT_PX),
		};
	}, [shouldVirtualize, sortedRows.length, scrollTop]);

	const renderedRows = useMemo(() => sortedRows.slice(startIdx, endIdx), [sortedRows, startIdx, endIdx]);
	const presetsToShow = useMemo(
		() =>
			availablePresets
				? DITTO_TABLE_PRESETS.filter((preset) => availablePresets.includes(preset.id))
				: DITTO_TABLE_PRESETS,
		[availablePresets],
	);

	return (
		<div data-slot="ditto-table" data-table-id={tableId} className={cn("flex min-w-0 flex-col", className)}>
			{(showPresetBar || toolbarExtra) && (
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) px-3 py-2">
					{showPresetBar ? (
						<fieldset className="m-0 flex flex-wrap items-center gap-1.5 border-0 p-0" aria-label="列视图预设">
							{presetsToShow.map((preset) => {
								const active = prefs.presetId === preset.id && prefs.customVisibleColumns === null;
								return (
									<button
										key={preset.id}
										type="button"
										aria-pressed={prefs.presetId === preset.id}
										data-testid={`ditto-table-preset-${preset.id}`}
										title={preset.description}
										onClick={() => setPreset(preset.id)}
										className={cn(
											"rounded-(--radius-sm) border px-2 py-1 text-xs transition-colors",
											active || prefs.presetId === preset.id
												? "border-(--brand-accent) bg-(--interaction-selected-bg) font-medium text-(--color-foreground)"
												: "border-(--color-border-subtle) bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)",
										)}
									>
										{preset.label}
									</button>
								);
							})}
							<button
								type="button"
								data-testid="ditto-table-customize-columns"
								aria-expanded={customizeOpen}
								onClick={() => setCustomizeOpen((prev) => !prev)}
								className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								自定义列 ({visibleColumns.length}/{columns.length})
							</button>
						</fieldset>
					) : (
						<div />
					)}
					{toolbarExtra && <div className="flex flex-wrap items-center gap-2">{toolbarExtra}</div>}
				</div>
			)}

			{customizeOpen && showPresetBar && (
				<div
					data-testid="ditto-table-column-picker"
					className="flex flex-wrap items-center gap-3 border-b border-(--color-border-subtle) bg-(--color-surface-muted) px-3 py-2 text-xs"
				>
					{(() => {
						const nonPinnedVisible = visibleColumnIds.filter((id) => !alwaysVisibleIds.includes(id));
						const orderedColumns = [...visibleColumns, ...columns.filter((col) => !visibleColumnIds.includes(col.id))];
						return orderedColumns.map((column) => {
							const pinned = Boolean(column.sticky || column.alwaysVisible);
							const checked = visibleColumnIds.includes(column.id);
							const orderIdx = nonPinnedVisible.indexOf(column.id);
							return (
								<div key={column.id} className="inline-flex items-center gap-1">
									<label className="inline-flex items-center gap-1.5 text-(--color-foreground-secondary)">
										<input
											type="checkbox"
											checked={checked}
											disabled={pinned}
											onChange={() => toggleColumn(column.id, visibleColumnIds)}
										/>
										<span>{column.header}</span>
									</label>
									{checked && !pinned && nonPinnedVisible.length > 1 && (
										<span className="inline-flex items-center gap-0.5">
											<button
												type="button"
												aria-label={`前移 ${column.header}`}
												data-testid={`ditto-table-move-left-${column.id}`}
												disabled={orderIdx <= 0}
												onClick={() => moveColumn(column.id, -1, nonPinnedVisible)}
												className="rounded-xs border border-(--color-border-subtle) px-1 text-(--color-foreground-tertiary) hover:text-(--color-foreground) disabled:opacity-40"
											>
												←
											</button>
											<button
												type="button"
												aria-label={`后移 ${column.header}`}
												data-testid={`ditto-table-move-right-${column.id}`}
												disabled={orderIdx < 0 || orderIdx >= nonPinnedVisible.length - 1}
												onClick={() => moveColumn(column.id, 1, nonPinnedVisible)}
												className="rounded-xs border border-(--color-border-subtle) px-1 text-(--color-foreground-tertiary) hover:text-(--color-foreground) disabled:opacity-40"
											>
												→
											</button>
										</span>
									)}
								</div>
							);
						});
					})()}
					<button
						type="button"
						data-testid="ditto-table-reset-columns"
						onClick={resetToPreset}
						className="ml-auto text-xs text-(--text-link) underline underline-offset-2"
					>
						恢复预设列
					</button>
				</div>
			)}

			<div
				ref={scrollContainerRef}
				onScroll={shouldVirtualize ? (event) => setScrollTop(event.currentTarget.scrollTop) : undefined}
				className={cn("min-w-0 overflow-auto", shouldVirtualize ? maxHeightClass : "")}
			>
				<table className="w-full border-collapse text-xs" data-testid={tableTestId} aria-label={tableAriaLabel}>
					<caption className="sr-only">{caption}</caption>
					<thead>
						<tr className="h-(--density-header-height) border-b border-(--color-border) bg-(--color-surface-strip)">
							{visibleColumns.map((column, colIdx) => {
								const isStickyFirst = Boolean(column.sticky || colIdx === 0);
								const canSort = column.sortable !== false && (Boolean(column.accessor) || column.sortKey !== undefined);
								const isSorted = prefs.sort?.columnId === column.id;
								const ariaSort: "ascending" | "descending" | "none" = !isSorted
									? "none"
									: prefs.sort?.direction === "asc"
										? "ascending"
										: "descending";
								return (
									<th
										key={column.id}
										scope="col"
										aria-sort={canSort ? ariaSort : undefined}
										className={cn(
											"sticky top-0 whitespace-nowrap bg-(--color-surface-strip) px-(--density-cell-padding-x) font-medium text-(--color-foreground-secondary)",
											isStickyFirst ? "left-0 z-20 border-r border-(--color-border-subtle)" : "z-10",
											column.numeric ? "text-right" : "text-left",
											column.widthClass,
										)}
									>
										{canSort ? (
											<button
												type="button"
												onClick={() => setSort(column.id)}
												className={cn(
													"inline-flex items-center gap-1 rounded-(--radius-sm) py-0.5 text-xs font-medium text-(--color-foreground-secondary) hover:text-(--color-foreground)",
													column.numeric && "flex-row-reverse",
												)}
											>
												<span>{column.header}</span>
												<span aria-hidden="true" className="font-data text-(--color-foreground-tertiary)">
													{ariaSort === "ascending" ? "▲" : ariaSort === "descending" ? "▼" : "↕"}
												</span>
											</button>
										) : (
											column.header
										)}
									</th>
								);
							})}
						</tr>
					</thead>
					<tbody className={tbodyClassName}>
						{sortedRows.length === 0 ? (
							<tr>
								<td
									colSpan={visibleColumns.length}
									className="px-4 py-8 text-center text-sm text-(--color-foreground-tertiary)"
								>
									{emptyMessage}
								</td>
							</tr>
						) : (
							<>
								{topSpacerHeight > 0 && (
									<tr data-virtual-spacer="top">
										<td colSpan={visibleColumns.length} style={{ height: `${topSpacerHeight}px` }} />
									</tr>
								)}
								{renderedRows.map((row, offset) => {
									const rowIdx = startIdx + offset;
									const key = getRowKey(row);
									const isSelected = key === effectiveActiveKey;
									const isRovingFocus = key === rovingFocusKey;
									const isExpanded = expandedKeys.has(key);
									const rowAttrs = getRowAttributes ? getRowAttributes(row) : undefined;
									const rowExtraClass = getRowClassName ? getRowClassName(row) : undefined;
									return (
										<Fragment key={key}>
											<tr
												ref={(el) => {
													if (el) {
														rowRefs.current.set(key, el);
													} else {
														rowRefs.current.delete(key);
													}
												}}
												tabIndex={isRovingFocus ? 0 : -1}
												data-testid="ditto-table-row"
												data-row-key={key}
												data-selected={isSelected ? "true" : undefined}
												{...rowAttrs}
												onClick={() => {
													setInternalActiveKey(key);
													onActiveRowChange?.(row, rowIdx);
												}}
												onKeyDown={(event) => handleRowKeyDown(event, row, rowIdx)}
												className={cn(
													"h-(--density-row-height) border-b border-(--color-border-subtle) transition-colors hover:bg-(--color-interaction-hover-subtle-bg)",
													rowExtraClass,
												)}
											>
												{visibleColumns.map((column, colIdx) => {
													const isStickyFirst = Boolean(column.sticky || colIdx === 0);
													return (
														<td
															key={column.id}
															className={cn(
																"whitespace-nowrap px-(--density-cell-padding-x) py-(--density-cell-padding-y)",
																isStickyFirst &&
																	"sticky left-0 z-[1] border-r border-(--color-border-subtle) bg-(--color-surface-1)",
																column.numeric
																	? "font-data text-right text-(--color-foreground)"
																	: "text-left text-(--color-foreground)",
																column.widthClass,
															)}
														>
															{column.render(row, rowIdx)}
														</td>
													);
												})}
											</tr>
											{isExpanded && renderExpandedRow && (
												<tr
													data-testid="ditto-table-expanded-row"
													className="border-b border-(--color-border-subtle) bg-(--color-surface-muted)"
												>
													<td colSpan={visibleColumns.length} className="px-4 py-3">
														{renderExpandedRow(row)}
													</td>
												</tr>
											)}
										</Fragment>
									);
								})}
								{bottomSpacerHeight > 0 && (
									<tr data-virtual-spacer="bottom">
										<td colSpan={visibleColumns.length} style={{ height: `${bottomSpacerHeight}px` }} />
									</tr>
								)}
							</>
						)}
					</tbody>
				</table>
			</div>
		</div>
	);
}
