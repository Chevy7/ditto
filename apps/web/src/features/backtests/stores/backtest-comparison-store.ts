import { create } from "zustand";
import { MAX_COMPARE_RUNS } from "../lib/multi-run-mapping";

const storageKey = "ditto.backtest-comparison.v1";
export const comparisonLifetime = "当前标签页会话集合：刷新保留，关闭标签页后结束；未保存到服务端。";

type OrderedPair = readonly [baseline: string, variant: string];
interface Selection {
	readonly runIds: readonly string[];
	// Keep explicit intent even after one side disappears. Never promote a bystander.
	readonly pair: OrderedPair | null;
}

function validIds(value: unknown): value is string[] {
	return (
		Array.isArray(value) &&
		value.length <= MAX_COMPARE_RUNS &&
		value.every((id) => typeof id === "string" && id.trim().length > 0) &&
		new Set(value).size === value.length
	);
}

function restore(key: string): Selection & { error: string | null } {
	try {
		const saved: unknown = JSON.parse(sessionStorage.getItem(key) ?? "[]");
		if (validIds(saved)) return { runIds: saved, pair: null, error: null };
		if (
			saved &&
			typeof saved === "object" &&
			"runIds" in saved &&
			validIds(saved.runIds) &&
			saved.runIds.length > 0 &&
			"pair" in saved &&
			validIds(saved.pair) &&
			saved.pair.length === 2
		) {
			const [baseline, variant] = saved.pair;
			if (baseline && variant) return { runIds: saved.runIds, pair: [baseline, variant], error: null };
		}
	} catch {
		// An unreadable draft is not an empty selection.
	}
	return { runIds: [], pair: null, error: "无法恢复会话对比集合，请重新选择运行。" };
}

function createComparison(key: string) {
	return create<
		Selection & {
			readonly error: string | null;
			readonly setIncluded: (runId: string, included: boolean) => boolean;
			readonly selectPair: (baseline: string, variant: string) => boolean;
		}
	>((set, get) => {
		function persist(runIds: readonly string[], pair: OrderedPair | null) {
			try {
				// Commit membership and direction together. Preserve the array form for ordinary collections.
				sessionStorage.setItem(key, JSON.stringify(pair ? { runIds, pair } : runIds));
				set({ runIds, pair, error: null });
				return true;
			} catch {
				set({ error: "无法保存会话对比集合，本次变更未生效。请允许浏览器会话存储后重试。" });
				return false;
			}
		}
		return {
			...restore(key),
			selectPair: (baseline, variant) => {
				const { runIds } = get();
				return baseline !== variant && persist(runIds, [baseline, variant]);
			},
			setIncluded: (runId, included) => {
				const { runIds: previous, pair } = get();
				if (previous.includes(runId) === included) return true;
				if (included && previous.length >= MAX_COMPARE_RUNS) {
					set({ error: `对比已达 ${MAX_COMPARE_RUNS} 个 run 上限，请先移除一个运行。` });
					return false;
				}
				const runIds = included ? [...previous, runId] : previous.filter((id) => id !== runId);
				return persist(runIds, runIds.length ? pair : null);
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
