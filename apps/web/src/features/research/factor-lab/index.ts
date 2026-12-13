export {
	type DslCompletionItem,
	type DslErrorLocation,
	extractTokenBeforeCursor,
	loadScratchpadHistory,
	MAX_SCRATCHPAD_ENTRIES,
	matchDslCompletions,
	parseDslErrorLocation,
	pushScratchpadEntry,
	readStrategyBlock2Draft,
	SCRATCHPAD_STORAGE_KEY,
	type ScratchpadEntry,
	STRATEGY_BLOCK2_DRAFT_STORAGE_KEY,
	saveStrategyBlock2Draft,
} from "./dsl-helpers";
export { FactorLabPage, type FactorLabPageProps } from "./factor-lab-page";
export type { FactorQuickChartSelection } from "./factor-quadrant-diagnostics";
