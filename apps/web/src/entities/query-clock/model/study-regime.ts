export const REGIME_RULE_V1_DISPLAY_OPTIONS = ["急跌", "修复", "上行", "震荡"] as const;
export const UNDETERMINED_REGIME_LABEL = "环境未判定";

const REGIME_DISPLAY_MAP: Readonly<Record<string, string>> = {
	crash: "急跌",
	急跌: "急跌",
	recovery: "修复",
	修复: "修复",
	uptrend: "上行",
	上行: "上行",
	oscillation: "震荡",
	震荡: "震荡",
	undetermined: UNDETERMINED_REGIME_LABEL,
	未判定: UNDETERMINED_REGIME_LABEL,
	环境未判定: UNDETERMINED_REGIME_LABEL,
};

export function toDisplayRegime(raw: string | null | undefined): string {
	if (!raw) return UNDETERMINED_REGIME_LABEL;
	const key = raw.trim().toLowerCase();
	return REGIME_DISPLAY_MAP[key] ?? UNDETERMINED_REGIME_LABEL;
}
