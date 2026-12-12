export { closeReadinessKey, fetchCloseReadiness } from "./api/close-readiness";
export {
	fetchTodaySummary,
	formatCnyAmount,
	formatSignedCny,
	formatSignedPct,
	type HomeAccountOption,
	type MacroSentimentPulseResponse,
	type MarketBreadthResponse,
	parseDecimalNumber,
	resolveHomeAccountId,
	type TodayAccountPnlResponse,
	type TodayHoldingContributionResponse,
	type TodayStrategySignalItem,
	type TodaySummaryRequest,
	type TodaySummaryResponse,
	type WatchlistAlertResponse,
} from "./api/today-summary";
export {
	HomePage,
	type HomePageProps,
	RECENT_RESEARCH_STORAGE_KEY,
	type RecentResearchSnapshot,
	readRecentResearchSnapshot,
	TodayAccountSection,
	TodayContinueRail,
	TodayMacroStrip,
	type TodayQuickChartSlotProps,
	type TodayQuickChartTarget,
} from "./components";
export { todaySummaryKeys, useTodaySummary } from "./hooks";
