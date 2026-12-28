import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement, ReactNode } from "react";
import { useState } from "react";

// Domain factories can narrow the source map for their own response.
// The cache passes stable evidence only; a pending or stale result is unknown.
declare module "@tanstack/react-query" {
	interface Register {
		queryMeta: {
			readonly observesDataset?: (dataset: string, evidence: unknown) => boolean;
		};
	}
}

/**
 * Tiered `staleTime` policy for Ditto Workstation:
 * - Historical `QueryClock` fixes the business cutoff. Reopening can observe a correction.
 * - EOD / post-close PIT datasets refresh deterministically after wave completion (5 min).
 * - Live intraday quotes & microstructure stay short-lived (15 sec).
 */
export const QUERY_STALE_TIMES = {
	historicalPitMs: 30 * 60 * 1000,
	eodPitMs: 5 * 60 * 1000,
	defaultMs: 60 * 1000,
	liveEphemeralMs: 15 * 1000,
} as const;

export function getTieredStaleTime(mode: "live" | "historical", tier: "pit" | "ephemeral" = "pit"): number {
	if (mode === "historical") return QUERY_STALE_TIMES.historicalPitMs;
	return tier === "ephemeral" ? QUERY_STALE_TIMES.liveEphemeralMs : QUERY_STALE_TIMES.eodPitMs;
}

export function QueryProvider({ children }: { children: ReactNode }): ReactElement {
	const [queryClient] = useState(
		() =>
			new QueryClient({
				defaultOptions: {
					queries: {
						staleTime: QUERY_STALE_TIMES.defaultMs,
						gcTime: 30 * 60 * 1000,
						retry: 1,
						refetchOnWindowFocus: false,
					},
				},
			}),
	);

	return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}
