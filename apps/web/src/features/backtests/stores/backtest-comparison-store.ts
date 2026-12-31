import { create } from "zustand";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { MAX_COMPARE_RUNS, validCompareRunIds } from "@/lib/recent-research";

const storageKey = "ditto.backtest-comparison.v1";
export const comparisonLifetime = "当前标签页会话集合：刷新保留，关闭标签页后结束；未保存到服务端。";

type OrderedPair = readonly [baseline: string, variant: string];
export type ComparisonInterval = { readonly from: string; readonly to: string };
export type SelectComparisonPair = (
	baseline: string,
	variant: string,
	pinnedDate?: string | null,
	interval?: ComparisonInterval,
) => boolean;
interface Selection {
	readonly runIds: readonly string[];
	// Keep explicit intent even after one side disappears. Never promote a bystander.
	readonly pair: OrderedPair | null;
	readonly pinnedDate: string | null;
	readonly interval: ComparisonInterval | null;
}

function isBoundary(value: unknown): value is string {
	return typeof value === "string" && (value === "" || isValidIsoCalendarDate(value));
}

// Direction survives a missing member. Dates belong to the two selected reports only.
function selectionForPair(
	runIds: readonly string[],
	pair: OrderedPair | null,
	date: unknown,
	interval: unknown,
): Selection {
	if (!pair?.every((id) => runIds.includes(id))) return { runIds, pair, pinnedDate: null, interval: null };
	const pinnedDate = typeof date === "string" && isValidIsoCalendarDate(date) ? date : null;
	// A single committed boundary is a valid draft. Never turn a corrupt pair of dates into a one-sided window.
	if (
		interval &&
		typeof interval === "object" &&
		"from" in interval &&
		isBoundary(interval.from) &&
		"to" in interval &&
		isBoundary(interval.to) &&
		(interval.from || interval.to)
	) {
		return { runIds, pair, pinnedDate, interval: { from: interval.from, to: interval.to } };
	}
	return { runIds, pair, pinnedDate, interval: null };
}

function restore(key: string): Selection & { error: string | null } {
	try {
		const saved: unknown = JSON.parse(sessionStorage.getItem(key) ?? "[]");
		if (validCompareRunIds(saved)) return { runIds: saved, pair: null, pinnedDate: null, interval: null, error: null };
		if (
			saved &&
			typeof saved === "object" &&
			"runIds" in saved &&
			validCompareRunIds(saved.runIds) &&
			saved.runIds.length > 0 &&
			"pair" in saved &&
			validCompareRunIds(saved.pair) &&
			saved.pair.length === 2
		) {
			const [baseline, variant] = saved.pair;
			if (baseline && variant) {
				const pair: OrderedPair = [baseline, variant];
				const interval = "interval" in saved ? saved.interval : null;
				const selection = selectionForPair(
					saved.runIds,
					pair,
					"pinnedDate" in saved ? saved.pinnedDate : null,
					interval,
				);
				const error = interval !== null && !selection.interval ? "会话对比区间未恢复，请重新核对日期。" : null;
				return { ...selection, error };
			}
		}
	} catch {
		// An unreadable draft is not an empty selection.
	}
	return { runIds: [], pair: null, pinnedDate: null, interval: null, error: "无法恢复会话对比集合，请重新选择运行。" };
}

function createComparison(key: string) {
	return create<
		Selection & {
			readonly error: string | null;
			readonly setIncluded: (runId: string, included: boolean) => boolean;
			readonly selectPair: SelectComparisonPair;
		}
	>((set, get) => {
		function persist(
			runIds: readonly string[],
			pair: OrderedPair | null,
			date: string | null,
			interval: ComparisonInterval | null,
		) {
			const selection = selectionForPair(runIds, pair, date, interval);
			try {
				sessionStorage.setItem(key, JSON.stringify(pair ? selection : runIds));
				set({ ...selection, error: null });
				return true;
			} catch {
				set({ error: "无法保存会话对比集合，本次变更未生效。请允许浏览器会话存储后重试。" });
				return false;
			}
		}
		return {
			...restore(key),
			selectPair: (baseline, variant, pinnedDate = null, interval) => {
				const current = get();
				const sameReports = current.pair?.includes(baseline) && current.pair.includes(variant);
				return (
					baseline !== variant &&
					persist(current.runIds, [baseline, variant], pinnedDate, interval ?? (sameReports ? current.interval : null))
				);
			},
			setIncluded: (runId, included) => {
				const { runIds: previous, pair, pinnedDate, interval } = get();
				if (previous.includes(runId) === included) return true;
				if (included && previous.length >= MAX_COMPARE_RUNS) {
					set({ error: `对比已达 ${MAX_COMPARE_RUNS} 个 run 上限，请先移除一个运行。` });
					return false;
				}
				const runIds = included ? [...previous, runId] : previous.filter((id) => id !== runId);
				return persist(runIds, runIds.length ? pair : null, pinnedDate, interval);
			},
		};
	});
}

export const useBacktestComparison = createComparison(storageKey);
export const useBacktestComparisonStore = useBacktestComparison;

// Only one snapshot can be active per tab. Remounts reconstruct older selections
// from the isolated session draft without retaining an unbounded store registry.
let snapshot: { key: string; store: typeof useBacktestComparison } | undefined;
export function comparisonStoreFor(clock: string | null) {
	if (!clock) return useBacktestComparison;
	const key = `${storageKey}.reports.${clock}`;
	if (snapshot?.key !== key) snapshot = { key, store: createComparison(key) };
	return snapshot.store;
}
