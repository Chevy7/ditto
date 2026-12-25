import { useCallback, useEffect, useMemo, useState } from "react";
import { type DittoTablePresetId, getDittoTablePreset, isDittoTablePresetId } from "./presets";

export type SortDirection = "asc" | "desc";

export interface DittoTableSortState {
	readonly columnId: string;
	readonly direction: SortDirection;
}

export interface TableColumnPrefs {
	readonly presetId: DittoTablePresetId;
	readonly customVisibleColumns: readonly string[] | null;
	readonly columnOrder: readonly string[];
	readonly sort: DittoTableSortState | null;
	readonly sorts: readonly DittoTableSortState[];
	readonly columnWidths: Readonly<Record<string, number>>;
}

const STORAGE_PREFIX = "ditto.table-prefs.v1.";

function storageKeyFor(tableId: string): string {
	return `${STORAGE_PREFIX}${tableId}`;
}

export function cycleSortState(current: DittoTableSortState | null, columnId: string): DittoTableSortState | null {
	if (!current || current.columnId !== columnId) {
		return { columnId, direction: "asc" };
	}
	if (current.direction === "asc") {
		return { columnId, direction: "desc" };
	}
	return null;
}

export function cycleMultiSortState(
	current: readonly DittoTableSortState[],
	columnId: string,
	multi: boolean,
): readonly DittoTableSortState[] {
	if (!multi) {
		const primary = current.length === 1 ? (current[0] ?? null) : null;
		const next = cycleSortState(primary, columnId);
		return next ? [next] : [];
	}
	const existingIdx = current.findIndex((item) => item.columnId === columnId);
	const existing = existingIdx >= 0 ? current[existingIdx] : undefined;
	if (!existing) {
		return [...current, { columnId, direction: "asc" }];
	}
	if (existing.direction === "asc") {
		return current.map((item, idx) => (idx === existingIdx ? { columnId, direction: "desc" } : item));
	}
	return current.filter((_, idx) => idx !== existingIdx);
}

function defaultPrefs(defaultPreset: DittoTablePresetId, defaultSort: DittoTableSortState | null): TableColumnPrefs {
	return {
		presetId: defaultPreset,
		customVisibleColumns: null,
		columnOrder: [],
		sort: defaultSort,
		sorts: defaultSort ? [defaultSort] : [],
		columnWidths: {},
	};
}

export function loadTableColumnPrefs(
	tableId: string,
	defaultPreset: DittoTablePresetId = "basic_quote",
	defaultSort: DittoTableSortState | null = null,
): TableColumnPrefs {
	if (typeof window === "undefined") {
		return defaultPrefs(defaultPreset, defaultSort);
	}
	try {
		const raw = window.localStorage.getItem(storageKeyFor(tableId));
		if (!raw) return defaultPrefs(defaultPreset, defaultSort);
		const parsed = JSON.parse(raw) as unknown;
		if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
			return defaultPrefs(defaultPreset, defaultSort);
		}
		const record = parsed as Record<string, unknown>;
		const presetId = isDittoTablePresetId(record["presetId"]) ? record["presetId"] : defaultPreset;
		const customRaw = record["customVisibleColumns"];
		const customVisibleColumns =
			Array.isArray(customRaw) && customRaw.every((item) => typeof item === "string")
				? (customRaw as readonly string[])
				: null;
		const orderRaw = record["columnOrder"];
		const columnOrder =
			Array.isArray(orderRaw) && orderRaw.every((item) => typeof item === "string")
				? (orderRaw as readonly string[])
				: [];
		const sortRaw = record["sort"];
		let sort: DittoTableSortState | null = defaultSort;
		if (sortRaw === null) {
			sort = null;
		} else if (
			sortRaw &&
			typeof sortRaw === "object" &&
			typeof (sortRaw as Record<string, unknown>)["columnId"] === "string" &&
			((sortRaw as Record<string, unknown>)["direction"] === "asc" ||
				(sortRaw as Record<string, unknown>)["direction"] === "desc")
		) {
			sort = {
				columnId: (sortRaw as Record<string, unknown>)["columnId"] as string,
				direction: (sortRaw as Record<string, unknown>)["direction"] as SortDirection,
			};
		}
		const sortsRaw = record["sorts"];
		const sorts: DittoTableSortState[] = Array.isArray(sortsRaw)
			? sortsRaw.filter(
					(item): item is DittoTableSortState =>
						Boolean(item) &&
						typeof item === "object" &&
						typeof (item as Record<string, unknown>)["columnId"] === "string" &&
						((item as Record<string, unknown>)["direction"] === "asc" ||
							(item as Record<string, unknown>)["direction"] === "desc"),
				)
			: sort
				? [sort]
				: [];
		const widthsRaw = record["columnWidths"];
		const columnWidths: Record<string, number> = {};
		if (widthsRaw && typeof widthsRaw === "object" && !Array.isArray(widthsRaw)) {
			for (const [colId, val] of Object.entries(widthsRaw as Record<string, unknown>)) {
				if (typeof val === "number" && Number.isFinite(val) && val >= 48 && val <= 800) {
					columnWidths[colId] = Math.round(val);
				}
			}
		}
		return {
			presetId,
			customVisibleColumns,
			columnOrder,
			sort: sorts[0] ?? null,
			sorts,
			columnWidths,
		};
	} catch {
		return defaultPrefs(defaultPreset, defaultSort);
	}
}

export function saveTableColumnPrefs(tableId: string, prefs: TableColumnPrefs): void {
	if (typeof window === "undefined") return;
	try {
		window.localStorage.setItem(storageKeyFor(tableId), JSON.stringify(prefs));
	} catch {
		// Ignore quota or private browsing storage failures.
	}
}

export function resolveVisibleColumnIds(
	allColumnIds: readonly string[],
	alwaysVisibleIds: readonly string[],
	prefs: TableColumnPrefs,
): readonly string[] {
	const available = new Set(allColumnIds);
	const pinned = new Set(alwaysVisibleIds.filter((id) => available.has(id)));

	let chosen: string[];
	if (prefs.customVisibleColumns && prefs.customVisibleColumns.length > 0) {
		chosen = prefs.customVisibleColumns.filter((id) => available.has(id));
	} else {
		const preset = getDittoTablePreset(prefs.presetId);
		const matched = preset.columnIds.filter((id) => available.has(id));
		const nonPinnedMatched = matched.filter((id) => !pinned.has(id));
		chosen = nonPinnedMatched.length > 0 ? matched : [...allColumnIds];
	}

	const ordered: string[] = [];
	const seen = new Set<string>();
	const addUnique = (id: string) => {
		if (!available.has(id) || seen.has(id)) return;
		seen.add(id);
		ordered.push(id);
	};

	// Always keep pinned/sticky columns first.
	for (const id of alwaysVisibleIds) addUnique(id);

	// Respect custom column order when saved.
	const chosenSet = new Set(chosen);
	for (const id of prefs.columnOrder) {
		if (chosenSet.has(id)) addUnique(id);
	}
	for (const id of chosen) {
		addUnique(id);
	}

	return ordered.length > 0 ? ordered : [...allColumnIds];
}

export function useTableColumnPrefs(
	tableId: string,
	defaultPreset: DittoTablePresetId = "basic_quote",
	defaultSort: DittoTableSortState | null = null,
) {
	const defaultSortColumnId = defaultSort?.columnId ?? null;
	const defaultSortDirection = defaultSort?.direction ?? null;
	const stableDefaultSort = useMemo<DittoTableSortState | null>(
		() =>
			defaultSortColumnId && defaultSortDirection
				? { columnId: defaultSortColumnId, direction: defaultSortDirection }
				: null,
		[defaultSortColumnId, defaultSortDirection],
	);

	const [prefs, setPrefs] = useState<TableColumnPrefs>(() =>
		loadTableColumnPrefs(tableId, defaultPreset, stableDefaultSort),
	);

	useEffect(() => {
		setPrefs(loadTableColumnPrefs(tableId, defaultPreset, stableDefaultSort));
	}, [tableId, defaultPreset, stableDefaultSort]);

	const updatePrefs = useCallback(
		(updater: (prev: TableColumnPrefs) => TableColumnPrefs) => {
			setPrefs((prev) => {
				const next = updater(prev);
				saveTableColumnPrefs(tableId, next);
				return next;
			});
		},
		[tableId],
	);

	const setPreset = useCallback(
		(presetId: DittoTablePresetId) => {
			updatePrefs((prev) => ({
				...prev,
				presetId,
				customVisibleColumns: null,
			}));
		},
		[updatePrefs],
	);

	const toggleColumn = useCallback(
		(columnId: string, currentlyVisible: readonly string[]) => {
			updatePrefs((prev) => {
				const base = prev.customVisibleColumns ? [...prev.customVisibleColumns] : [...currentlyVisible];
				const exists = base.includes(columnId);
				const nextVisible = exists ? base.filter((id) => id !== columnId) : [...base, columnId];
				return {
					...prev,
					customVisibleColumns: nextVisible.length > 0 ? nextVisible : base,
				};
			});
		},
		[updatePrefs],
	);

	const moveColumn = useCallback(
		(columnId: string, delta: -1 | 1, orderedNonPinnedIds: readonly string[]) => {
			updatePrefs((prev) => {
				const order = [...orderedNonPinnedIds];
				const idx = order.indexOf(columnId);
				if (idx < 0) return prev;
				const targetIdx = idx + delta;
				if (targetIdx < 0 || targetIdx >= order.length) return prev;
				const [moved] = order.splice(idx, 1);
				if (!moved) return prev;
				order.splice(targetIdx, 0, moved);
				return {
					...prev,
					columnOrder: order,
				};
			});
		},
		[updatePrefs],
	);

	const setSort = useCallback(
		(columnId: string, multi = false) => {
			updatePrefs((prev) => {
				const nextSorts = cycleMultiSortState(prev.sorts, columnId, multi);
				return {
					...prev,
					sorts: nextSorts,
					sort: nextSorts[0] ?? null,
				};
			});
		},
		[updatePrefs],
	);

	const setColumnWidth = useCallback(
		(columnId: string, widthPx: number) => {
			const clamped = Math.max(64, Math.min(560, Math.round(widthPx)));
			updatePrefs((prev) => ({
				...prev,
				columnWidths: {
					...prev.columnWidths,
					[columnId]: clamped,
				},
			}));
		},
		[updatePrefs],
	);

	const resetToPreset = useCallback(() => {
		updatePrefs((prev) => ({
			...prev,
			customVisibleColumns: null,
			columnOrder: [],
			columnWidths: {},
		}));
	}, [updatePrefs]);

	return {
		prefs,
		setPreset,
		toggleColumn,
		moveColumn,
		setSort,
		setColumnWidth,
		resetToPreset,
	};
}
