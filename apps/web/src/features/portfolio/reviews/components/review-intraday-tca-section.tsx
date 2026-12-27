import { IntradayTcaCard } from "@/components/data";
import type { IntradayTcaResponse } from "../../api/review-cockpit";

export interface ReviewIntradayTcaSectionProps {
	readonly tca: IntradayTcaResponse;
	readonly onSelectTrade: (tradeId: string, trigger: HTMLButtonElement) => void;
	readonly activeTagFilter?: string | null | undefined;
	readonly highlightedTradeId?: string | null | undefined;
	readonly tradeTagsById?: Readonly<Record<string, readonly string[]>> | undefined;
	readonly onClearTagFilter?: (() => void) | undefined;
	readonly onReturnToTag?: ((tag: string, tradeId: string | null) => void) | undefined;
}

/**
 * Lazy-loaded Intraday T+1 Dual-Caliber TCA panel for /portfolio/review.
 * Kept in its own async chunk so Review initial bundle stays comfortably under budget.
 */
export function ReviewIntradayTcaSection({
	tca,
	onSelectTrade,
	activeTagFilter,
	highlightedTradeId,
	tradeTagsById,
	onClearTagFilter,
	onReturnToTag,
}: ReviewIntradayTcaSectionProps) {
	return (
		<IntradayTcaCard
			tca={tca}
			onSelectTrade={onSelectTrade}
			activeTagFilter={activeTagFilter}
			highlightedTradeId={highlightedTradeId}
			tradeTagsById={tradeTagsById}
			onClearTagFilter={onClearTagFilter}
			onReturnToTag={onReturnToTag}
		/>
	);
}
