import { create } from "zustand";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { MAX_COMPARE_RUNS, validCompareRunIds } from "@/lib/recent-research";

const storageKey = "ditto.backtest-comparison.v1";
export const comparisonLifetime = "当前标签页会话集合：刷新保留，关闭标签页后结束；未保存到服务端。";

type OrderedPair = readonly [baseline: string, variant: string];
interface Selection {
	readonly runIds: readonly string[];
	// Keep explicit intent even after one side disappears. Never promote a bystander.
	readonly pair: OrderedPair | null;
	readonly pinnedDate: string | null;
}

// Direction survives a missing member. A date belongs to two selected reports only.
function pinForPair(runIds: readonly string[], pair: OrderedPair | null, date: unknown): string | null {
	return typeof date === "string" && isValidIsoCalendarDate(date) && pair?.every((id) => runIds.includes(id))
		? date
		: null;
}

function restore(key: string): Selection & { error: string | null } {
	try {
		const saved: unknown = JSON.parse(sessionStorage.getItem(key) ?? "[]");
		if (validCompareRunIds(saved)) return { runIds: saved, pair: null, pinnedDate: null, error: null };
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
				const pinnedDate = pinForPair(saved.runIds, pair, "pinnedDate" in saved ? saved.pinnedDate : null);
				return { runIds: saved.runIds, pair, pinnedDate, error: null };
			}
		}
	} catch {
		// An unreadable draft is not an empty selection.
	}
	return { runIds: [], pair: null, pinnedDate: null, error: "无法恢复会话对比集合，请重新选择运行。" };
}

function createComparison(key: string) {
	return create<
		Selection & {
			readonly error: string | null;
			readonly setIncluded: (runId: string, included: boolean) => boolean;
			readonly selectPair: (baseline: string, variant: string, pinnedDate?: string | null) => boolean;
		}
	>((set, get) => {
		function persist(runIds: readonly string[], pair: OrderedPair | null, date: string | null) {
			const selection = { runIds, pair, pinnedDate: pinForPair(runIds, pair, date) };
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
			selectPair: (baseline, variant, pinnedDate = null) => {
				const { runIds } = get();
				return baseline !== variant && persist(runIds, [baseline, variant], pinnedDate);
			},
			setIncluded: (runId, included) => {
				const { runIds: previous, pair, pinnedDate } = get();
				if (previous.includes(runId) === included) return true;
				if (included && previous.length >= MAX_COMPARE_RUNS) {
					set({ error: `对比已达 ${MAX_COMPARE_RUNS} 个 run 上限，请先移除一个运行。` });
					return false;
				}
				const runIds = included ? [...previous, runId] : previous.filter((id) => id !== runId);
				return persist(runIds, runIds.length ? pair : null, pinnedDate);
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
