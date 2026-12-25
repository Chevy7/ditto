/**
 * Canonical 4 task-oriented preset column views for DittoTable.
 *
 * Each table instance declares its available columns; selecting a preset
 * displays the intersection of that preset's canonical column IDs (plus any
 * always-visible/sticky identity columns) with the table's registered columns.
 * If none of a preset's specific columns exist on a given table, all table
 * columns stay visible so the table never collapses to an empty column set.
 */
export type DittoTablePresetId = "basic_quote" | "small_cap_risk" | "etf_momentum_flow" | "pa_volume_price";

export interface DittoTablePreset {
	readonly id: DittoTablePresetId;
	readonly label: string;
	readonly description: string;
	readonly columnIds: readonly string[];
}

export const DITTO_TABLE_PRESETS: readonly [DittoTablePreset, ...DittoTablePreset[]] = [
	{
		id: "basic_quote",
		label: "基础行情",
		description: "代码、名称、最新价、涨跌幅、成交额、状态",
		columnIds: ["name", "ticker", "status", "close", "pct_change", "amount", "circ_mv", "trade_date"],
	},
	{
		id: "small_cap_risk",
		label: "小市值排雷",
		description: "总市值、流通市值、PE_TTM、近30日解禁、增减持、复权状态",
		columnIds: [
			"name",
			"ticker",
			"status",
			"total_mv",
			"circ_mv",
			"pe_ttm",
			"unlock_30d",
			"holder_trade_30d",
			"adj_status",
			"pct_change",
			"amount",
		],
	},
	{
		id: "etf_momentum_flow",
		label: "ETF 动量与资金",
		description: "5D/20D/60D/YTD 动量、斜率 R²、波动率、近5日净申赎、折溢价、QDII滞后",
		columnIds: [
			"name",
			"ticker",
			"asset_class_group",
			"close",
			"pct_change",
			"return_5d",
			"return_20d",
			"return_60d",
			"return_ytd",
			"slope_r2_20d",
			"vol_20d",
			"net_flow_5d_cny",
			"nav_premium_rate",
			"nav_lag_days",
			"settlement_cycle",
		],
	},
	{
		id: "pa_volume_price",
		label: "PA 量价强弱",
		description: "相对量、换手率、主力净流、筹码胜率、涨跌停状态",
		columnIds: [
			"name",
			"ticker",
			"status",
			"close",
			"pct_change",
			"amount",
			"relative_volume",
			"turnover_rate",
			"industry_net_flow",
			"net_flow_5d_cny",
			"cyq_winner_rate",
			"limit_status",
			"adj_status",
		],
	},
] as const;

export function getDittoTablePreset(id: DittoTablePresetId): DittoTablePreset {
	return DITTO_TABLE_PRESETS.find((preset) => preset.id === id) ?? DITTO_TABLE_PRESETS[0];
}

export function isDittoTablePresetId(value: unknown): value is DittoTablePresetId {
	return (
		value === "basic_quote" ||
		value === "small_cap_risk" ||
		value === "etf_momentum_flow" ||
		value === "pa_volume_price"
	);
}
