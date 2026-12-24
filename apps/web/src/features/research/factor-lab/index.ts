export {
	type DslCompletionItem,
	type DslErrorLocation,
	type DslHighlightKind,
	type DslHighlightToken,
	extractTokenBeforeCursor,
	matchDslCompletions,
	parseDslErrorLocation,
	tokenizeDslExpression,
} from "./dsl-syntax";
export { FactorLabPage, type FactorLabPageProps } from "./factor-lab-page";
export type { FactorQuickChartSelection } from "./factor-quadrant-diagnostics";
export { FactorQuickChartRiskPanel } from "./factor-quick-chart-risk-panel";
export {
	loadScratchpadHistory,
	MAX_SCRATCHPAD_ENTRIES,
	pushScratchpadEntry,
	readStrategyBlock2Draft,
	SCRATCHPAD_STORAGE_KEY,
	type ScratchpadEntry,
	STRATEGY_BLOCK2_DRAFT_STORAGE_KEY,
	saveStrategyBlock2Draft,
} from "./scratchpad-storage";
