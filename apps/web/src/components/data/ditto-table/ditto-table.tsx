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
const FALLBACK_ROW_HEIGHT_PX = 42;
const DEFAULT_EXPANDED_ROW_HEIGHT_PX = 120;
const VIRTUAL_VIEWPORT_HEIGHT_PX = 540;
const VIRTUAL_OVERSCAN = 10;

function parseCssLengthToPx(raw: string, rootFontPx: number): number | null {
	const trimmed = raw.trim();
	if (!trimmed) return null;
	if (trimmed.endsWith("rem")) {
		const num = Number.parseFloat(trimmed.slice(0, -3));
		return Number.isFinite(num) && num > 0 ? Math.round(num * rootFontPx) : null;
	}
	if (trimmed.endsWith("px")) {
		const num = Number.parseFloat(trimmed.slice(0, -2));
		return Number.isFinite(num) && num > 0 ? Math.round(num) : null;
	}
	return null;
}

function readLiveDensityRowHeightPx(el: HTMLElement | null): number {
	if (typeof window === "undefined" || typeof document === "undefined") return FALLBACK_ROW_HEIGHT_PX;
	const root = document.documentElement;
	const rootFontPx = Number.parseFloat(window.getComputedStyle(root).fontSize) || 16;
	const target = el ?? root;
	const rawVar = window.getComputedStyle(target).getPropertyValue("--density-row-height");
	const parsed = parseCssLengthToPx(rawVar, rootFontPx);
	if (parsed !== null) return parsed;
	const density = root.getAttribute("data-density");
	if (density === "ultra-compact") return 28;
	if (density === "compact") return 35;
	if (density === "relaxed") return 50;
	return FALLBACK_ROW_HEIGHT_PX;
}

function findOffsetIndex(offsets: readonly number[], targetPx: number): number {
	let lo = 0;
	let hi = Math.max(0, offsets.length - 2);
	while (lo < hi) {
		const mid = (lo + hi + 1) >> 1;
		if ((offsets[mid] ?? 0) <= targetPx) {
			lo = mid;
		} else {
			hi = mid - 1;
		}
	}
	return lo;
}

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
	maxHeightClass = "min-h-0 flex-1 max-h-[75vh]",
	toolbarExtra,
	className,
	tableTestId,
	tableAriaLabel,
	getRowAttributes,
	getRowClassName,
	tbodyClassName,
}: DittoTableProps<T>) {
	const { prefs, setPreset, toggleColumn, moveColumn, setSort, setColumnWidth, resetToPreset } = useTableColumnPrefs(
		tableId,
		defaultPreset,
		defaultSort,
	);
	const initialViewState = useMemo(() => readTableViewState(tableId), [tableId]);
	const [customizeOpen, setCustomizeOpen] = useState(false);
	const [internalActiveKey, setInternalActiveKey] = useState<string | null>(() => initialViewState.activeKey);
	const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<string>>(() => new Set());
	const [scrollTop, setScrollTop] = useState(() => initialViewState.scrollTop);
	const [liveRowHeightPx, setLiveRowHeightPx] = useState<number>(() => readLiveDensityRowHeightPx(null));
	const [viewportHeightPx, setViewportHeightPx] = useState<number>(VIRTUAL_VIEWPORT_HEIGHT_PX);
	const expandedHeightsRef = useRef(new Map<string, number>());
	const [expandedHeightsVersion, setExpandedHeightsVersion] = useState(0);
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
		const activeSorts = prefs.sorts.length > 0 ? prefs.sorts : prefs.sort ? [prefs.sort] : [];
		if (activeSorts.length === 0) return rows;
		const resolvedSorts = activeSorts
			.map((entry) => {
				const col = columnMap.get(entry.columnId);
				if (!col || (!col.accessor && col.sortKey === undefined)) return null;
				return { col, dir: entry.direction === "asc" ? 1 : -1 };
			})
			.filter((item): item is { col: DittoTableColumn<T>; dir: 1 | -1 } => item !== null);
		if (resolvedSorts.length === 0) return rows;

		const readSortValue = (col: DittoTableColumn<T>, row: T): number | string | null | undefined => {
			if (col.accessor) return col.accessor(row);
			const raw = col.sortKey !== undefined ? row[col.sortKey] : null;
			return typeof raw === "number" || typeof raw === "string" ? raw : null;
		};

		return [...rows].sort((left, right) => {
			for (const { col, dir } of resolvedSorts) {
				const a = readSortValue(col, left);
				const b = readSortValue(col, right);
				const aNull = a === null || a === undefined || (typeof a === "number" && !Number.isFinite(a));
				const bNull = b === null || b === undefined || (typeof b === "number" && !Number.isFinite(b));
				if (aNull && bNull) continue;
				// Null/missing values always sort last in both asc and desc so real values stay visible first.
				if (aNull) return 1;
				if (bNull) return -1;
				const cmp = compareNonNullValues(a, b) * dir;
				if (cmp !== 0) return cmp;
			}
			return 0;
		});
	}, [rows, prefs.sort, prefs.sorts, columnMap]);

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

	// Keep virtualization active even when rows are expanded (variable prefix-sum heights prevent 5000-row DOM freeze).
	const shouldVirtualize = sortedRows.length > virtualizeThreshold;

	// Track live `--density-row-height` and scroll container viewport height dynamically.
	useEffect(() => {
		const syncRowHeight = () => {
			setLiveRowHeightPx(readLiveDensityRowHeightPx(scrollContainerRef.current));
		};
		syncRowHeight();
		const observer = new MutationObserver(syncRowHeight);
		observer.observe(document.documentElement, {
			attributes: true,
			attributeFilter: ["data-density", "style"],
		});
		const container = scrollContainerRef.current;
		let resizeObserver: ResizeObserver | null = null;
		if (container && typeof ResizeObserver !== "undefined") {
			const syncViewport = () => {
				if (container.clientHeight > 0) setViewportHeightPx(container.clientHeight);
			};
			syncViewport();
			resizeObserver = new ResizeObserver(syncViewport);
			resizeObserver.observe(container);
		}
		return () => {
			observer.disconnect();
			resizeObserver?.disconnect();
		};
	}, []);

	// Prefix-sum vertical offsets (row i occupies [rowOffsets[i], rowOffsets[i+1])).
	const rowOffsets = useMemo(() => {
		void expandedHeightsVersion;
		const offsets = new Array<number>(sortedRows.length + 1);
		offsets[0] = 0;
		let acc = 0;
		for (let i = 0; i < sortedRows.length; i += 1) {
			const key = getRowKey(sortedRows[i]!);
			const extra =
				renderExpandedRow && expandedKeys.has(key)
					? (expandedHeightsRef.current.get(key) ?? DEFAULT_EXPANDED_ROW_HEIGHT_PX)
					: 0;
			acc += liveRowHeightPx + extra;
			offsets[i + 1] = acc;
		}
		return offsets;
	}, [sortedRows, getRowKey, expandedKeys, liveRowHeightPx, renderExpandedRow, expandedHeightsVersion]);

	const totalVirtualHeight = rowOffsets[sortedRows.length] ?? 0;

	// Restore persisted scroll offset on mount/tableId change, and clamp/reset whenever row set shrinks or virtualization toggles.
	useEffect(() => {
		const container = scrollContainerRef.current;
		if (!shouldVirtualize) {
			if (scrollTop !== 0) setScrollTop(0);
			if (container && container.scrollTop !== 0) container.scrollTop = 0;
			return;
		}
		const viewportHeight = container?.clientHeight || viewportHeightPx;
		const maxScrollTop = Math.max(0, totalVirtualHeight - viewportHeight);
		const clampedScroll = Math.min(scrollTop, maxScrollTop);
		if (clampedScroll !== scrollTop) {
			setScrollTop(clampedScroll);
		}
		if (container && Math.abs(container.scrollTop - clampedScroll) > 1) {
			container.scrollTop = clampedScroll;
		}
	}, [shouldVirtualize, totalVirtualHeight, viewportHeightPx, scrollTop]);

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
				const viewportHeight = container?.clientHeight || viewportHeightPx;
				const rowTop = rowOffsets[clamped] ?? clamped * liveRowHeightPx;
				const rowBottom = rowOffsets[clamped + 1] ?? rowTop + liveRowHeightPx;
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
		[
			sortedRows,
			getRowKey,
			onActiveRowChange,
			shouldVirtualize,
			scrollTop,
			rowOffsets,
			liveRowHeightPx,
			viewportHeightPx,
		],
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
		if (!shouldVirtualize || sortedRows.length === 0) {
			return {
				startIdx: 0,
				endIdx: sortedRows.length,
				topSpacerHeight: 0,
				bottomSpacerHeight: 0,
			};
		}
		const viewportHeight = scrollContainerRef.current?.clientHeight || viewportHeightPx;
		const firstVisible = findOffsetIndex(rowOffsets, scrollTop);
		const lastVisible = findOffsetIndex(rowOffsets, scrollTop + viewportHeight);
		const start = Math.max(0, firstVisible - VIRTUAL_OVERSCAN);
		const end = Math.min(sortedRows.length, lastVisible + 1 + VIRTUAL_OVERSCAN);
		const topH = rowOffsets[start] ?? 0;
		const endOffset = rowOffsets[end] ?? totalVirtualHeight;
		return {
			startIdx: start,
			endIdx: end,
			topSpacerHeight: topH,
			bottomSpacerHeight: Math.max(0, totalVirtualHeight - endOffset),
		};
	}, [shouldVirtualize, sortedRows.length, scrollTop, rowOffsets, totalVirtualHeight, viewportHeightPx]);

	const beginColumnResize = useCallback(
		(event: React.MouseEvent<HTMLElement>, columnId: string) => {
			event.preventDefault();
			event.stopPropagation();
			const th = event.currentTarget.closest("th");
			const startX = event.clientX;
			const startWidth = prefs.columnWidths[columnId] ?? (th ? th.getBoundingClientRect().width : 120);
			const handleMove = (moveEvent: MouseEvent) => {
				const delta = moveEvent.clientX - startX;
				setColumnWidth(columnId, startWidth + delta);
			};
			const handleUp = () => {
				window.removeEventListener("mousemove", handleMove);
				window.removeEventListener("mouseup", handleUp);
			};
			window.addEventListener("mousemove", handleMove);
			window.addEventListener("mouseup", handleUp);
		},
		[prefs.columnWidths, setColumnWidth],
	);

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
								const sortRank = prefs.sorts.findIndex((entry) => entry.columnId === column.id);
								const sortEntry = sortRank >= 0 ? prefs.sorts[sortRank] : null;
								const ariaSort: "ascending" | "descending" | "none" = !sortEntry
									? "none"
									: sortEntry.direction === "asc"
										? "ascending"
										: "descending";
								const customWidth = prefs.columnWidths[column.id];
								return (
									<th
										key={column.id}
										scope="col"
										aria-sort={canSort ? ariaSort : undefined}
										style={customWidth ? { width: `${customWidth}px`, minWidth: `${customWidth}px` } : undefined}
										className={cn(
											"sticky top-0 relative whitespace-nowrap bg-(--color-surface-strip) px-(--density-cell-padding-x) font-medium text-(--color-foreground-secondary)",
											isStickyFirst ? "left-0 z-20 border-r border-(--color-border-subtle)" : "z-10",
											column.numeric ? "text-right" : "text-left",
											column.widthClass,
										)}
									>
										{canSort ? (
											<button
												type="button"
												title="点击排序；Shift+点击多列组合排序"
												onClick={(event) => setSort(column.id, event.shiftKey)}
												className={cn(
													"inline-flex items-center gap-1 rounded-(--radius-sm) py-0.5 text-xs font-medium text-(--color-foreground-secondary) hover:text-(--color-foreground)",
													column.numeric && "flex-row-reverse",
												)}
											>
												<span>{column.header}</span>
												<span aria-hidden="true" className="font-data text-(--color-foreground-tertiary)">
													{prefs.sorts.length > 1 && sortRank >= 0 ? `${sortRank + 1}` : ""}
													{ariaSort === "ascending" ? "▲" : ariaSort === "descending" ? "▼" : "↕"}
												</span>
											</button>
										) : (
											column.header
										)}
										<hr
											tabIndex={0}
											aria-orientation="vertical"
											aria-label={`拖拽调整列 ${colIdx + 1} 宽度`}
											aria-valuenow={customWidth ?? 120}
											aria-valuemin={64}
											aria-valuemax={560}
											data-testid={`ditto-table-resize-${column.id}`}
											onMouseDown={(event) => beginColumnResize(event, column.id)}
											onKeyDown={(event) => {
												if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
													event.preventDefault();
													const th = event.currentTarget.closest("th");
													const base = prefs.columnWidths[column.id] ?? (th ? th.getBoundingClientRect().width : 120);
													setColumnWidth(column.id, base + (event.key === "ArrowRight" ? 16 : -16));
												}
											}}
											className="m-0 absolute top-0 right-0 bottom-0 h-full w-1.5 cursor-col-resize border-0 bg-transparent hover:bg-(--brand-accent) focus-visible:bg-(--brand-accent)"
										/>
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
													"group h-(--density-row-height) border-b border-(--color-border-subtle) transition-colors hover:bg-(--color-interaction-hover-subtle-bg)",
													rowExtraClass,
												)}
											>
												{visibleColumns.map((column, colIdx) => {
													const isStickyFirst = Boolean(column.sticky || colIdx === 0);
													const customWidth = prefs.columnWidths[column.id];
													return (
														<td
															key={column.id}
															style={
																customWidth ? { width: `${customWidth}px`, minWidth: `${customWidth}px` } : undefined
															}
															className={cn(
																"whitespace-nowrap px-(--density-cell-padding-x) py-(--density-cell-padding-y)",
																isStickyFirst &&
																	(isSelected
																		? "sticky left-0 z-[1] border-r border-(--color-border-subtle) bg-(--interaction-selected-bg) shadow-[inset_2px_0_var(--brand-accent)]"
																		: "sticky left-0 z-[1] border-r border-(--color-border-subtle) bg-(--color-surface-1) group-hover:bg-(--color-interaction-hover-subtle-bg)"),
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
													ref={(el) => {
														if (!el) return;
														const measured = Math.round(el.getBoundingClientRect().height);
														if (measured > 0 && expandedHeightsRef.current.get(key) !== measured) {
															expandedHeightsRef.current.set(key, measured);
															setExpandedHeightsVersion((v) => v + 1);
														}
													}}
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
