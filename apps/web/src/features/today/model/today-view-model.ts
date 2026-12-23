import type { DataLineageSummaryViewModel } from "@/components/data";
import { mapDataLineageDtoToViewModel } from "@/entities/query-clock";
import type {
	TodayAccountPnlViewModel,
	TodayHoldingContributionViewModel,
	TodayPendingCorporateActionViewModel,
	TodayStrategySignalItem,
	TodaySummaryResponse,
	WatchlistAlertResponse,
} from "../api/today-summary";
import { adaptTodayAccountPnl, adaptTodayPendingCorporateActions } from "../api/today-summary";

export type TodayHoldingSortMode = "risk" | "pnl";

export interface TodayPriorityDecision {
	readonly verdict: string;
	readonly subtitle: string;
	readonly ctaLabel: string;
	readonly ctaTo: "/portfolio/signals" | "/instruments/$id" | "/system";
	readonly instrumentId?: number;
	readonly tone: "warn" | "danger" | "accent";
}

export interface TodayDashboardViewModel {
	readonly asOfDate: string | null;
	readonly phase: "PRE_OPEN" | "POST_CLOSE";
	readonly dataAvailable: boolean;
	readonly upRatioPct: number | null;
	readonly upCount: number;
	readonly flatCount: number;
	readonly downCount: number;
	readonly validCount: number;
	readonly suspendedCount: number;
	readonly brokenLimitCount: number;
	readonly coreIndices: readonly {
		readonly code: string;
		readonly name: string;
		readonly close: number | null;
		readonly changeRate: number | null;
	}[];
	readonly accountPnl: TodayAccountPnlViewModel | null;
	readonly watchlistAlerts: readonly WatchlistAlertResponse[];
	readonly activeStrategySignals: readonly TodayStrategySignalItem[];
	readonly dataLineageSummary: DataLineageSummaryViewModel | null;
	readonly pendingCorporateActions: readonly TodayPendingCorporateActionViewModel[];
	readonly triggerCount: number;
	readonly priorityDecision: TodayPriorityDecision | null;
}

const ALERT_FLAG_TEXT: Readonly<Record<string, string>> = {
	LIMIT_UP: "涨停",
	LIMIT_DOWN: "跌停",
	LARGE_MOVE_UP: "涨幅 ≥5%",
	LARGE_MOVE_DOWN: "跌幅 ≥5%",
	SUSPENDED: "停牌",
	ADJ_QUARANTINED: "复权隔离",
	SHARE_UNLOCK: "近30日解禁",
	UNLOCK_30D: "近30日解禁",
	INSIDER_REDUCTION: "大股东减持",
	INSIDER_SELL_30D: "大股东减持",
	NO_QUOTE: "行情缺值",
	DQ_ANOMALY: "DQ 异常",
};

export function formatAlertFlagLabel(flag: string): string {
	return ALERT_FLAG_TEXT[flag] ?? flag;
}

export function mapTodaySummaryToViewModel(raw: TodaySummaryResponse): TodayDashboardViewModel {
	const accountPnl = adaptTodayAccountPnl(raw.account_pnl);
	const breadth = raw.market_breadth;
	const watchlistAlerts = raw.watchlist_alerts ?? [];
	const activeStrategySignals = raw.active_strategy_signals ?? [];
	const triggerCount = watchlistAlerts.length + activeStrategySignals.length;
	const upRatioPct = breadth.up_ratio !== null && breadth.up_ratio !== undefined ? breadth.up_ratio * 100 : null;

	// Build conditional top-priority verdict banner (gracefully null when calm)
	let priorityDecision: TodayPriorityDecision | null = null;
	const urgentAlert = watchlistAlerts[0];
	const urgentSignal = activeStrategySignals[0];
	if (accountPnl && !accountPnl.valuationComplete) {
		priorityDecision = {
			verdict: `${accountPnl.missingPriceInstruments.length} 只持仓收盘价缺失，当日估值待补齐`,
			subtitle: `${accountPnl.accountName} · 估值日 ${accountPnl.asOf}`,
			ctaLabel: "前往数据湖核对",
			ctaTo: "/system",
			tone: "warn",
		};
	} else if (urgentSignal) {
		priorityDecision = {
			verdict: `${urgentSignal.strategy_name} 生成 ${urgentSignal.target_count} 项待核对调仓信号`,
			subtitle: `${urgentSignal.signal_date} · ${urgentSignal.summary}`,
			ctaLabel: "核对次日信号",
			ctaTo: "/portfolio/signals",
			tone: "warn",
		};
	} else if (urgentAlert) {
		const flags = (urgentAlert.alert_flags ?? []).map(formatAlertFlagLabel).join(" · ");
		priorityDecision = {
			verdict: `${urgentAlert.name} 触发${flags || "异动提醒"}`,
			subtitle: `${urgentAlert.ticker} · ${urgentAlert.trade_date ?? breadth.trade_date ?? ""}`,
			ctaLabel: "定位标的看图",
			ctaTo: "/instruments/$id",
			instrumentId: urgentAlert.instrument_id,
			tone: "warn",
		};
	}

	return {
		asOfDate: raw.clock?.as_of_date ?? breadth.trade_date ?? null,
		phase: raw.clock?.phase === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE",
		dataAvailable: raw.data_available,
		upRatioPct,
		upCount: breadth.up_count,
		flatCount: breadth.flat_count,
		downCount: breadth.down_count,
		validCount: breadth.valid_count,
		suspendedCount: breadth.suspended_count,
		brokenLimitCount: breadth.broken_limit_count,
		coreIndices: (breadth.core_indices ?? []).map((idx) => ({
			code: idx.index_code,
			name: idx.name,
			close: idx.close ?? null,
			changeRate: idx.change_rate ?? null,
		})),
		accountPnl,
		watchlistAlerts,
		activeStrategySignals,
		dataLineageSummary: mapDataLineageDtoToViewModel(raw.data_lineage_summary),
		pendingCorporateActions: adaptTodayPendingCorporateActions(raw.pending_corporate_actions),
		triggerCount,
		priorityDecision,
	};
}

export function sortTodayContributions(
	items: readonly TodayHoldingContributionViewModel[],
	sortMode: TodayHoldingSortMode,
	alertInstrumentIds: ReadonlySet<number>,
): readonly TodayHoldingContributionViewModel[] {
	return [...items].sort((a, b) => {
		if (sortMode === "risk") {
			const aAlert = alertInstrumentIds.has(a.instrumentId) ? 1 : 0;
			const bAlert = alertInstrumentIds.has(b.instrumentId) ? 1 : 0;
			if (aAlert !== bAlert) return bAlert - aAlert;
			// Prioritize negative PnL drawdowns first when inspecting risk
			if (a.preFeePnl !== b.preFeePnl) return a.preFeePnl - b.preFeePnl;
			return a.instrumentId - b.instrumentId;
		}
		return Math.abs(b.preFeePnl) - Math.abs(a.preFeePnl);
	});
}
