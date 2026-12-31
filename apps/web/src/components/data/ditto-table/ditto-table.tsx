import {
	type ColumnDef,
	createSortedRowModel,
	type Row,
	rowSortingFeature,
	tableFeatures,
	useTable,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import type { KeyboardEvent as ReactKeyboardEvent, ReactNode, Ref } from "react";
import { Fragment, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { cn } from "@/lib/utils";
import { DITTO_TABLE_PRESETS, type DittoTablePresetId } from "./presets";
import { type DittoTableSortState, resolveVisibleColumnIds, useTableColumnPrefs } from "./use-table-column-prefs";

export interface DittoTableColumn<T> {
	readonly id: string;
	readonly header: string;
	readonly numeric?: boolean;
	/** Use `Geist Mono` (`font-data`) instead of Tabular Sans (`font-tabular`) for codes/timestamps/DSL. */
	readonly mono?: boolean;
	readonly sortable?: boolean;
	readonly sticky?: boolean;
	readonly alwaysVisible?: boolean;
	readonly widthClass?: string;
	readonly sortKey?: keyof T;
	readonly accessor?: (row: T) => number | string | null | undefined;
	readonly render: (row: T, index: number) => ReactNode;
}

interface DittoTableHandle {
	/** True schedules focus for a matching row in the current sort order. Missing keys leave selection unchanged. */
	focusRow(key: string, mode?: "activate" | "focus-only"): boolean;
}

export interface DittoTableProps<T> {
	readonly ref?: Ref<DittoTableHandle> | undefined;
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
	readonly initialExpandedKey?: string | undefined;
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
const VIRTUAL_OVERSCAN = 10;

const DITTO_TABLE_FEATURES = tableFeatures({
	rowSortingFeature,
	sortedRowModel: createSortedRowModel(),
});
type DittoTableFeatures = typeof DITTO_TABLE_FEATURES;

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

function isNullishSortValue(val: unknown): val is null | undefined {
	return val === null || val === undefined || (typeof val === "number" && !Number.isFinite(val));
}

function isInteractiveElement(target: EventTarget | null): boolean {
	if (!target || typeof target !== "object") return false;
	const el = target as HTMLElement;
	const tag = el.tagName?.toUpperCase();
	if (tag === "BUTTON" || tag === "A" || tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return true;
	const role = el.getAttribute?.("role");
	return role === "button" || role === "link" || role === "checkbox";
}

/**
 * High-density V15 data table powered by `@tanstack/react-table` (`nullsLast` deterministic multi-sort)
 * and `@tanstack/react-virtual` (`ResizeObserver` dynamic row height measurement for 100vh split panes).
 * Preserves full `J/K + Space + Enter` ergonomics, sticky first column shadow, column width persistence,
 * and `sessionStorage` active-row/scroll restoration.
 */
export function DittoTable<T extends object>({
	ref,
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
	initialExpandedKey,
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
	const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<string>>(
		() => new Set(initialExpandedKey ? [initialExpandedKey] : []),
	);
	const [scrollTop, setScrollTop] = useState(() => initialViewState.scrollTop);
	const [liveRowHeightPx, setLiveRowHeightPx] = useState<number>(() => readLiveDensityRowHeightPx(null));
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

	// Build `@tanstack/react-table` column definitions with deterministic `nullsLast` sorting.
	const tanstackColumns = useMemo<ColumnDef<DittoTableFeatures, T, unknown>[]>(
		() =>
			columns.map((col) => ({
				id: col.id,
				header: col.header,
				enableSorting: col.sortable !== false && (Boolean(col.accessor) || col.sortKey !== undefined),
				sortUndefined: "last" as const,
				accessorFn: (row: T) => {
					const raw = col.accessor ? col.accessor(row) : col.sortKey !== undefined ? row[col.sortKey] : null;
					return isNullishSortValue(raw) ? undefined : raw;
				},
				sortFn: (rowA: Row<DittoTableFeatures, T>, rowB: Row<DittoTableFeatures, T>, columnId: string) => {
					const a = rowA.getValue(columnId);
					const b = rowB.getValue(columnId);
					const aNull = isNullishSortValue(a);
					const bNull = isNullishSortValue(b);
					if (aNull && bNull) return 0;
					if (aNull) return 1;
					if (bNull) return -1;
					return compareNonNullValues(a as number | string, b as number | string);
				},
			})),
		[columns],
	);

	const tanstackSorting = useMemo(() => {
		const activeSorts = prefs.sorts.length > 0 ? prefs.sorts : prefs.sort ? [prefs.sort] : [];
		return activeSorts.map((entry) => ({
			id: entry.columnId,
			desc: entry.direction === "desc",
		}));
	}, [prefs.sort, prefs.sorts]);

	const table = useTable({
		features: DITTO_TABLE_FEATURES,
		data: rows as T[],
		columns: tanstackColumns,
		getRowId: (row) => getRowKey(row),
		state: {
			sorting: tanstackSorting,
		},
		manualSorting: false,
	});

	const sortedRows = table.getRowModel().rows.map((r) => r.original);

	const effectiveActiveKey = useMemo(() => {
		if (activeRowKey !== undefined) return activeRowKey;
		if (internalActiveKey && sortedRows.some((row) => getRowKey(row) === internalActiveKey)) {
			return internalActiveKey;
		}
		const first = sortedRows[0];
		return first ? getRowKey(first) : null;
	}, [activeRowKey, internalActiveKey, sortedRows, getRowKey]);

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

	const shouldVirtualize = sortedRows.length > virtualizeThreshold;

	// Track live `--density-row-height` from root data-density attribute.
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
		return () => observer.disconnect();
	}, []);

	// `@tanstack/react-virtual` dynamic row virtualizer (adapts to 100vh split containers + expanded rows).
	const virtualizer = useVirtualizer({
		count: shouldVirtualize ? sortedRows.length : 0,
		getScrollElement: () => scrollContainerRef.current,
		estimateSize: (index) => {
			const row = sortedRows[index];
			if (!row) return liveRowHeightPx;
			const key = getRowKey(row);
			return renderExpandedRow && expandedKeys.has(key)
				? liveRowHeightPx + DEFAULT_EXPANDED_ROW_HEIGHT_PX
				: liveRowHeightPx;
		},
		overscan: VIRTUAL_OVERSCAN,
		initialRect: { width: 800, height: 540 },
		initialOffset: initialViewState.scrollTop,
		enabled: true,
		useFlushSync: false,
		scrollToFn: (offset, _options, instance) => {
			const el = instance.scrollElement;
			if (!el) return;
			el.scrollTop = offset;
			el.dispatchEvent(new Event("scroll"));
		},
		measureElement: (element, _entry, instance) => {
			const rect = element.getBoundingClientRect();
			if (rect.height > 0) return Math.round(rect.height);
			const idx = Number(element.getAttribute("data-index"));
			return Number.isFinite(idx) ? instance.options.estimateSize(idx) : liveRowHeightPx;
		},
		observeElementRect: (instance, cb) => {
			const el = instance.scrollElement;
			if (!el) return undefined;
			const emit = () => {
				const rect = el.getBoundingClientRect();
				const width = rect.width > 0 ? rect.width : el.clientWidth > 0 ? el.clientWidth : 800;
				const height = rect.height > 0 ? rect.height : el.clientHeight > 0 ? el.clientHeight : 540;
				cb({ width, height });
			};
			emit();
			if (typeof ResizeObserver === "undefined") return undefined;
			const observer = new ResizeObserver((entries) => {
				const entry = Array.isArray(entries) ? entries[0] : undefined;
				if (entry?.contentRect && entry.contentRect.height > 0) {
					cb({
						width: entry.contentRect.width > 0 ? entry.contentRect.width : 800,
						height: entry.contentRect.height,
					});
					return;
				}
				emit();
			});
			observer.observe(el);
			return () => observer.disconnect();
		},
	});

	// Re-measure virtualizer when density or expanded rows change.
	const layoutSignature = `${liveRowHeightPx}:${expandedKeys.size}`;
	useEffect(() => {
		if (shouldVirtualize && layoutSignature) {
			virtualizer.measure();
		}
	}, [shouldVirtualize, layoutSignature, virtualizer]);

	// Restore/clamp scroll position on mount or when virtualization toggles.
	const rowCount = sortedRows.length;
	useEffect(() => {
		const container = scrollContainerRef.current;
		if (!shouldVirtualize || rowCount === 0) {
			if (scrollTop !== 0) setScrollTop(0);
			if (container && container.scrollTop !== 0) container.scrollTop = 0;
			if ((virtualizer.scrollOffset ?? 0) !== 0) {
				virtualizer.scrollToOffset(0);
			}
			return;
		}
		const totalSize = virtualizer.getTotalSize();
		const viewportHeight = container?.clientHeight || 540;
		const maxScrollTop = Math.max(0, totalSize - viewportHeight);
		const clampedScroll = Math.min(scrollTop, maxScrollTop);
		if (clampedScroll !== scrollTop) {
			setScrollTop(clampedScroll);
		}
		if (container && Math.abs(container.scrollTop - clampedScroll) > 1) {
			container.scrollTop = clampedScroll;
		}
		if (Math.abs((virtualizer.scrollOffset ?? 0) - clampedScroll) > 1) {
			virtualizer.scrollToOffset(clampedScroll);
		}
	}, [shouldVirtualize, scrollTop, virtualizer, rowCount]);

	useEffect(() => {
		writeTableViewState(tableId, { activeKey: internalActiveKey, scrollTop });
	}, [tableId, internalActiveKey, scrollTop]);

	const activateIndex = useCallback(
		(nextIndex: number, mode: "activate" | "focus-only" = "activate") => {
			if (sortedRows.length === 0) return;
			const clamped = Math.max(0, Math.min(sortedRows.length - 1, nextIndex));
			const row = sortedRows[clamped];
			if (!row) return;
			const key = getRowKey(row);
			if (mode === "activate") {
				setInternalActiveKey(key);
				onActiveRowChange?.(row, clamped);
			}
			if (shouldVirtualize) {
				const container = scrollContainerRef.current;
				const viewportHeight = container?.clientHeight || 540;
				const cached = virtualizer.measurementsCache[clamped];
				const rowTop = cached ? cached.start : clamped * liveRowHeightPx;
				const rowBottom = cached ? cached.end : rowTop + liveRowHeightPx;
				const currentTop = container ? container.scrollTop : scrollTop;
				let nextTop = currentTop;
				if (rowTop < currentTop) {
					nextTop = rowTop;
				} else if (rowBottom > currentTop + viewportHeight) {
					nextTop = Math.max(0, rowBottom - viewportHeight);
				}
				if (nextTop !== currentTop) {
					virtualizer.scrollToOffset(nextTop);
					if (container) {
						container.scrollTop = nextTop;
						container.dispatchEvent(new Event("scroll"));
					}
					setScrollTop(nextTop);
				}
			}
			const focusWhenMounted = (remainingFrames: number) => {
				const el = rowRefs.current.get(key);
				if (el) {
					el.focus({ preventScroll: false });
					return;
				}
				if (remainingFrames > 0) {
					requestAnimationFrame(() => focusWhenMounted(remainingFrames - 1));
				}
			};
			requestAnimationFrame(() => focusWhenMounted(shouldVirtualize ? 3 : 0));
		},
		[sortedRows, getRowKey, onActiveRowChange, shouldVirtualize, virtualizer, liveRowHeightPx, scrollTop],
	);

	useImperativeHandle(
		ref,
		() => ({
			focusRow(key, mode) {
				const index = sortedRows.findIndex((row) => getRowKey(row) === key);
				if (index < 0) return false;
				activateIndex(index, mode);
				return true;
			},
		}),
		[sortedRows, getRowKey, activateIndex],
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
			} else if (renderExpandedRow && !(onEnterRow && expandedKeys.has(key))) {
				toggleExpand(key);
			} else {
				onEnterRow?.(row, rowEl);
			}
		},
		[activeIndex, sortedRows, getRowKey, expandedKeys, onToggleQuickChart, renderExpandedRow, toggleExpand, onEnterRow],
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
		if (
			event.defaultPrevented ||
			event.nativeEvent.isComposing ||
			event.nativeEvent.keyCode === 229 ||
			event.ctrlKey ||
			event.metaKey ||
			event.altKey
		)
			return;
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
			if (renderExpandedRow && !(onEnterRow && expandedKeys.has(getRowKey(row)))) {
				event.preventDefault();
				if (getRowKey(row) !== effectiveActiveKey) activateIndex(index);
				toggleExpand(getRowKey(row));
			} else if (onEnterRow) {
				event.preventDefault();
				onEnterRow(row, event.currentTarget);
			}
		}
	};

	const virtualItems = shouldVirtualize ? virtualizer.getVirtualItems() : [];
	const totalVirtualHeight = shouldVirtualize ? virtualizer.getTotalSize() : 0;
	const topSpacerHeight = shouldVirtualize && virtualItems.length > 0 ? (virtualItems[0]?.start ?? 0) : 0;
	const bottomSpacerHeight =
		shouldVirtualize && virtualItems.length > 0
			? Math.max(0, totalVirtualHeight - (virtualItems[virtualItems.length - 1]?.end ?? totalVirtualHeight))
			: 0;

	const visibleRowEntries = useMemo(() => {
		if (!shouldVirtualize) {
			return sortedRows.map((row, rowIdx) => ({ row, rowIdx }));
		}
		const entries: Array<{ readonly row: T; readonly rowIdx: number }> = [];
		for (const vItem of virtualItems) {
			const row = sortedRows[vItem.index];
			if (row !== undefined) {
				entries.push({ row, rowIdx: vItem.index });
			}
		}
		return entries;
	}, [shouldVirtualize, sortedRows, virtualItems]);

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
									<DittoCheckbox
										checked={checked}
										disabled={pinned}
										ariaLabel={column.header}
										onCheckedChange={() => toggleColumn(column.id, visibleColumnIds)}
										label={column.header}
									/>
									{checked && !pinned && nonPinnedVisible.length > 1 && (
										<span className="inline-flex items-center gap-0.5">
											<button
												type="button"
												aria-label={`前移 ${column.header}`}
												data-testid={`ditto-table-move-left-${column.id}`}
												disabled={orderIdx <= 0}
												onClick={() => moveColumn(column.id, -1, nonPinnedVisible)}
												className="inline-flex size-5 items-center justify-center rounded-xs border border-(--color-border-subtle) text-(--color-foreground-tertiary) hover:text-(--color-foreground) disabled:opacity-40"
											>
												<DittoIcon name="caret-left" size={11} />
											</button>
											<button
												type="button"
												aria-label={`后移 ${column.header}`}
												data-testid={`ditto-table-move-right-${column.id}`}
												disabled={orderIdx < 0 || orderIdx >= nonPinnedVisible.length - 1}
												onClick={() => moveColumn(column.id, 1, nonPinnedVisible)}
												className="inline-flex size-5 items-center justify-center rounded-xs border border-(--color-border-subtle) text-(--color-foreground-tertiary) hover:text-(--color-foreground) disabled:opacity-40"
											>
												<DittoIcon name="caret-right" size={11} />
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
				data-scroll-pane={`table-${tableId}`}
				onScroll={shouldVirtualize ? (event) => setScrollTop(event.currentTarget.scrollTop) : undefined}
				className={cn("min-w-0 overflow-auto", shouldVirtualize ? maxHeightClass : "")}
			>
				<table className="w-full border-collapse text-sm" data-testid={tableTestId} aria-label={tableAriaLabel}>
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
											isStickyFirst
												? "left-0 z-20 border-r border-(--color-border-subtle) shadow-[2px_0_4px_-2px_var(--overlay-8)]"
												: "z-10",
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
												<span
													aria-hidden="true"
													className="inline-flex items-center gap-0.5 font-tabular text-(--color-foreground-tertiary)"
												>
													{prefs.sorts.length > 1 && sortRank >= 0 ? `${sortRank + 1}` : null}
													<DittoIcon
														name={
															ariaSort === "ascending"
																? "caret-up"
																: ariaSort === "descending"
																	? "caret-down"
																	: "caret-up-down"
														}
														size={12}
													/>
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
								{visibleRowEntries.map(({ row, rowIdx }) => {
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
														if (shouldVirtualize && el.getBoundingClientRect().height > 0) {
															virtualizer.measureElement(el);
														}
													} else {
														rowRefs.current.delete(key);
													}
												}}
												data-index={rowIdx}
												tabIndex={isRovingFocus ? 0 : -1}
												data-testid="ditto-table-row"
												data-row-key={key}
												data-expanded={renderExpandedRow ? isExpanded : undefined}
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
																		: "sticky left-0 z-[1] border-r border-(--color-border-subtle) bg-(--color-surface-1) shadow-[2px_0_4px_-2px_var(--overlay-8)] group-hover:bg-(--color-interaction-hover-subtle-bg)"),
																column.numeric
																	? column.mono
																		? "font-data text-right text-(--color-foreground)"
																		: "font-tabular text-right text-(--color-foreground)"
																	: column.mono
																		? "font-data text-left text-(--color-foreground)"
																		: "text-left text-(--color-foreground)",
																column.widthClass,
															)}
														>
															{colIdx === 0 && renderExpandedRow && (
																<button
																	type="button"
																	aria-label={`${isExpanded ? "收起" : "展开"}第 ${rowIdx + 1} 行详情`}
																	aria-expanded={isExpanded}
																	className="mr-1 inline-flex size-6 items-center justify-center rounded align-middle text-(--text-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
																	onClick={() => toggleExpand(key)}
																>
																	<DittoIcon name={isExpanded ? "caret-down" : "caret-right"} size={14} />
																</button>
															)}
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
