import { IntradayTcaCard } from "@/components/data";
import type { IntradayTcaResponse } from "../api/review-cockpit";

export interface ReviewIntradayTcaSectionProps {
	readonly tca: IntradayTcaResponse;
	readonly onSelectTrade: (tradeId: string) => void;
}

/**
 * Lazy-loaded Intraday T+1 Dual-Caliber TCA panel for /portfolio/review.
 * Kept in its own async chunk so Review initial bundle stays comfortably under budget.
 */
export function ReviewIntradayTcaSection({ tca, onSelectTrade }: ReviewIntradayTcaSectionProps) {
	return <IntradayTcaCard tca={tca} onSelectTrade={onSelectTrade} />;
}
