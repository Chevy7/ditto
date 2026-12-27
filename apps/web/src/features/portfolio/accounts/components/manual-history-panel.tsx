import {
	fetchManualAccountHistory,
	isConsolidatedManualAccountId,
	type ManualHistoryQueryIdentity,
	type ManualLedgerRevision,
} from "../../api/manual-accounts";
import { tradingKeys } from "../../api/query-keys";
import { AccountHistoryPanel } from "./account-history-panel";

/** MANUAL variant of the shared history panel: real recorded ledger facts (or virtual ALL_MANUAL read-only aggregate). */
export function ManualHistoryPanel({
	accountId,
	asOf,
	phase = "POST_CLOSE",
	ledgerRevision,
	defaultDataVersionIds = [],
	consolidatedManual,
}: {
	readonly accountId: string;
	readonly asOf: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE";
	readonly ledgerRevision: ManualLedgerRevision;
	readonly defaultDataVersionIds?: readonly string[] | undefined;
	readonly consolidatedManual?: boolean | undefined;
}) {
	const isConsolidated = Boolean(consolidatedManual) || isConsolidatedManualAccountId(accountId);
	return (
		<AccountHistoryPanel
			scopeLabel={isConsolidated ? "全部实盘合并（ALL_MANUAL · 只读）" : "实盘记录（Manual）"}
			scopeNote={`只读重放：账本修订 ${ledgerRevision.event_count} 条事件；价格来自显式保留快照，不回退 latest`}
			asOf={asOf}
			phase={phase}
			ledgerRevision={ledgerRevision}
			defaultDataVersionIds={defaultDataVersionIds}
			queryKeyFor={(identity: ManualHistoryQueryIdentity) => tradingKeys.manualHistory(accountId, identity)}
			fetchHistory={(identity: ManualHistoryQueryIdentity) =>
				fetchManualAccountHistory(accountId, identity, isConsolidated ? { consolidatedManual: true } : undefined)
			}
			comparisonEntry={isConsolidated ? undefined : { kind: "manual", accountId }}
			reviewContext={isConsolidated ? undefined : { accountKind: "manual", accountId }}
		/>
	);
}
