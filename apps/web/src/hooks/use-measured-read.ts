import { hashKey, type QueryKey, type UseQueryOptions, useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { ApiError } from "@/api/errors";
import { PageAction } from "@/api/operation-result";

/** Measure a foreground read only when this query actually dispatched it.
 * Cached renders have no attempt. Retry stays with this object until recovery. */
export function useMeasuredRead<T, K extends QueryKey>(
	operation: "watchlist" | "instrument",
	options: (beginRead: (signal: AbortSignal) => PageAction) => UseQueryOptions<T, Error, T, K>,
) {
	const active = useRef<{ key: string; action: PageAction } | null>(null);
	const settings = options(begin);
	const key = hashKey(settings.queryKey);
	function begin(signal: AbortSignal) {
		const action = active.current?.key === key ? active.current.action : new PageAction(operation);
		const attempt = { key, action };
		active.current = attempt;
		signal.addEventListener(
			"abort",
			() => {
				if (active.current !== attempt) return;
				action.visible("cancelled", "left");
				active.current = null;
			},
			{ once: true },
		);
		return action;
	}
	const query = useQuery(settings);
	const { status, fetchStatus, dataUpdatedAt, errorUpdatedAt, error, data } = query;
	useEffect(() => {
		if (active.current?.key !== key || fetchStatus !== "idle") return;
		const { action } = active.current;
		if (status === "error" && errorUpdatedAt) {
			if (operation === "instrument" && error instanceof ApiError && error.status === 404) {
				action.visible("expected_missing", "empty");
				active.current = null;
			} else {
				action.visible(
					error?.name === "ApiTimeoutError" ? "timeout" : "unknown",
					data !== undefined ? "partial" : "failed",
				);
			}
		} else if (status === "success" && dataUpdatedAt) {
			const empty = Array.isArray(data) && data.length === 0;
			action.visible(empty ? "empty" : "ready", empty ? "empty" : "usable");
			active.current = null;
		}
	}, [key, operation, status, fetchStatus, dataUpdatedAt, errorUpdatedAt, error, data]);
	function retry() {
		if (active.current?.key === key) active.current.action.retry("user");
		void query.refetch();
	}
	return { query, retry };
}
