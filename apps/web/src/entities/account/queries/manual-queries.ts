import type { QueryClient } from "@tanstack/react-query";
import { CONSOLIDATED_MANUAL_ACCOUNT_ID } from "../api/manual-accounts";
// Stop old callers first, including in-flight first loads with no cached data.
// A failed refresh belongs to its read surface. A committed event stays committed.
export async function refreshManualAccount(client: QueryClient, accountId: string) {
	const affected = [accountId, CONSOLIDATED_MANUAL_ACCOUNT_ID];
	const prefixes = [
		...affected.flatMap((id) => [
			["trading", "manual-account", id],
			["trading", "manual-history", id],
			["account-performance-summary", id],
			["pending-corporate-actions", id],
		]),
		["trading", "manual-accounts"],
		["trading", "history-comparison"],
		["trading", "portfolio-comparison"],
		["signal-plans", "sizing-capital-basis"],
		["portfolio-risk-v2"],
		["today", "summary"],
	];
	await Promise.all(prefixes.map((queryKey) => client.cancelQueries({ queryKey })));
	await Promise.all(prefixes.map((queryKey) => client.invalidateQueries({ queryKey })));
}
