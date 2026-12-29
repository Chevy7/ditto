import { useEffect, useState } from "react";
import { createStore } from "zustand";
import { type AccountCatalogEntry, isConsolidatedManualAccountId } from "../../api/manual-accounts";

// Tab-local, never persisted. A plan link supplies its own owner. Only the id travels,
// never the account's drafts, a consolidated account or the id of a Paper account.
export const manualAccountChoice = createStore<string | null | undefined>(() => undefined);

export function useManualAccountChoice(initialId?: string | null, manual = true) {
	const [id, select] = useState(() => (initialId === undefined ? manualAccountChoice.getState() : initialId));
	useEffect(() => {
		manualAccountChoice.setState(manual && !isConsolidatedManualAccountId(id) ? id : null);
	}, [id, manual]);
	return [id, select] as const;
}

export function useManualTarget(
	initialId: string | null | undefined,
	accounts: readonly AccountCatalogEntry[] | undefined,
) {
	const [id, select] = useManualAccountChoice(initialId);
	// Only an untouched, one-account directory has an unambiguous default. Pin it
	// so a later refresh removing it can't turn the next account into a replacement.
	const sole = id === undefined && accounts?.length === 1 ? accounts[0]?.account_id : undefined;
	useEffect(() => {
		if (sole) select(sole);
	}, [sole, select]);
	const requested = id ?? sole;
	const selected = requested ? accounts?.find((account) => account.account_id === requested) : undefined;
	const issue =
		!accounts || selected
			? null
			: requested
				? "原实盘账户已不可用，请重新选择账户。"
				: accounts.length
					? "请先选择实盘账户。"
					: null;
	return { selected, issue, select };
}
