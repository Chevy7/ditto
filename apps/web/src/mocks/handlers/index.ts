import type { RequestHandler } from "msw";
import { aiHandlers } from "./ai";
import { backtestHandlers } from "./backtest";
import { failClosedApiHandler } from "./fail-closed";
import { homeHandlers } from "./home";
import { instrumentsHandlers } from "./instruments";
import { intelligenceHandlers } from "./intelligence";
import { marketsHandlers } from "./markets";
import { ordersHandlers } from "./orders";
import { portfolioHandlers } from "./portfolio";
import { researchHandlers } from "./research";
import { riskHandlers } from "./risk";
import { selectionHandlers } from "./selection";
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
	...backtestHandlers,
	...strategyHandlers,
	...universeHandlers,
	...intelligenceHandlers,
	...aiHandlers,
	...ordersHandlers,
	...riskHandlers,
	...selectionHandlers,
	...technicalAnalysisHandlers,
	failClosedApiHandler,
];
