import type { RequestHandler } from "msw";
import { backtestHandlers } from "./backtest";
import { failClosedApiHandler } from "./fail-closed";
import { homeHandlers } from "./home";
import { instrumentsHandlers } from "./instruments";
import { intelligenceHandlers } from "./intelligence";
import { intradayHandlers } from "./intraday";
import { marketsHandlers } from "./markets";
import { portfolioHandlers } from "./portfolio";
import { researchHandlers } from "./research";
import { strategyHandlers } from "./strategy";
import { systemHandlers } from "./system";
import { technicalAnalysisHandlers } from "./technical-analysis";
import { universeHandlers } from "./universes";

export const handlers: RequestHandler[] = [
	...systemHandlers,
	...homeHandlers,
	...marketsHandlers,
	...researchHandlers,
	...portfolioHandlers,
	...instrumentsHandlers,
	...intradayHandlers,
	...backtestHandlers,
	...strategyHandlers,
	...universeHandlers,
	...intelligenceHandlers,
	...technicalAnalysisHandlers,
	failClosedApiHandler,
];
