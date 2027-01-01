/**
 * Canonical slope formatting and ETF exclusion labels for Markets views (local-240).
 */

export const SLOPE_R2_UNIT = "20日对数斜率×R²/日";

/**
 * Format 20-day log-slope * R² per day without scientific notation and without
 * misreporting tiny non-zero values as zero.
 */
export function formatSlopeR2(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	if (value === 0) return "0";
	const abs = Math.abs(value);
	const sign = value > 0 ? "+" : "−";
	if (abs < 1e-6) {
		return value > 0 ? "<+0.000001" : ">−0.000001";
	}
	if (abs < 0.01) {
		return `${sign}${abs.toFixed(6)}`;
	}
	return `${sign}${abs.toFixed(4)}`;
}

export const ETF_EXCLUSION_REASON_LABELS: Readonly<Record<string, string>> = {
	non_etf_reit: "非 ETF（REIT）",
	off_exchange_otc: "场外代码 (.OF)",
	non_etf_lof_or_feeder: "LOF/联接基金",
	non_etf_structured: "分级基金",
	non_etf_closed_end: "传统封基",
	orphan_bar_no_master: "无有效主档",
	listing_date_unverified: "上市日待核",
	not_yet_listed: "未上市",
	delisted: "已退市",
	category_unverified: "类别待核",
	stale_quote_date: "旧行情",
	missing_quote: "缺当日行情",
	adj_quarantined: "复权待核",
};

export function formatEtfExclusionReason(code: string): string {
	return ETF_EXCLUSION_REASON_LABELS[code] ?? code;
}

export function formatShortMd(iso: string | null | undefined): string {
	if (!iso) return "—";
	const trimmed = iso.trim();
	const match = /^\d{4}-(\d{2}-\d{2})/.exec(trimmed);
	return match?.[1] ?? trimmed;
}
