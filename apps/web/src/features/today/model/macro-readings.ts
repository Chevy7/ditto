import { yieldEvidence } from "@/entities/query-clock";
import { formatCnyCompact, formatPct } from "@/lib/format-market";
import type { MacroSentimentPulseResponse } from "../api/today-summary";

function formatLiquidityTrillion(bnUsd: number | null | undefined): string {
	if (bnUsd === null || bnUsd === undefined || !Number.isFinite(bnUsd)) return "—";
	return `$${(bnUsd / 1000).toFixed(2)}T`;
}

function yieldLabel({ label, notice }: ReturnType<typeof yieldEvidence>) {
	return `${label}10Y${notice ? ` · ${notice}` : ""}`;
}

export function macroReadings(pulse: MacroSentimentPulseResponse) {
	const china = yieldEvidence(pulse.cn_yield);
	const us = yieldEvidence(pulse.us_yield);
	const chinaLabel = yieldLabel(china);
	const usLabel = yieldLabel(us);

	const metrics = [
		{ label: chinaLabel, value: formatPct(pulse.cn_10y_yield) },
		{ label: usLabel, value: formatPct(pulse.us_10y_yield) },
		{ label: "CSI300 ERP", value: formatPct(pulse.csi300_erp) },
		{ label: "美联储净流动性", value: formatLiquidityTrillion(pulse.fed_net_liquidity_bn_usd) },
		{ label: "A股成交额", value: formatCnyCompact(pulse.a_share_turnover_cny) },
		{ label: "涨跌停比", value: `${pulse.limit_up_count} / ${pulse.limit_down_count}` },
	] as const;

	return {
		metrics,
		dates: `ERP 估值日 ${pulse.csi300_valuation_date ?? "待核"} · 利率日 ${pulse.erp_yield_date ?? "待核"} · 美联储净流动性 ${pulse.fed_liquidity_date ?? "日期待核"}`,
		china: china.evidence,
		us: us.evidence,
	};
}
