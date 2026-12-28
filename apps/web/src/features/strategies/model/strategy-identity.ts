import { confirmedPaperBinding, type StrategyLifecycleState, type StrategySpecResponse } from "../api/strategy";

export const STRATEGY_STATE_NAMES: Readonly<Record<StrategyLifecycleState, string>> = {
	draft: "草稿",
	active: "已激活",
	archived: "已归档",
};

function hasDirectoryIdentity(spec: StrategySpecResponse) {
	return (
		typeof spec?.strategy_id === "string" &&
		!!spec.strategy_id.trim() &&
		typeof spec.name === "string" &&
		!!spec.name.trim() &&
		Number.isSafeInteger(spec.version) &&
		spec.version > 0
	);
}

function option(spec: StrategySpecResponse) {
	return { strategyId: spec.strategy_id, name: spec.name, version: spec.version };
}

export function portfolioMemberOptions(specs: readonly StrategySpecResponse[]) {
	return specs
		.filter((spec) => hasDirectoryIdentity(spec) && spec.state === "active")
		.map((spec) => ({
			...option(spec),
			topK: spec.alpha.top_k,
			enterRank: spec.allocation.enter_rank,
			exitRank: spec.allocation.exit_rank,
		}));
}

/** Only a newer draft can hide an older signal producer in the latest directory. */
export function paperDirectory(specs: readonly StrategySpecResponse[] | undefined) {
	const rows = (specs ?? []).filter(
		(spec) => hasDirectoryIdentity(spec) && (spec.state === "draft" || spec.state === "active"),
	);
	return {
		needsActive: rows.some((spec) => spec.state === "draft" && spec.version > 1),
		onboarding: rows.map(option),
		follow: rows.filter((spec) => spec.state === "active").map(option),
	};
}

export function priceRule(mode: StrategySpecResponse["paper_price_mode"]) {
	return mode === "next_open" ? "次日开盘" : "次日 VWAP";
}

export function paperFollowView(spec: StrategySpecResponse) {
	const row = confirmedPaperBinding(spec);
	const binding = row && {
		accountId: row.account_id,
		accountName: row.account_name,
		accountCreated: row.account_created,
		initialCash: row.initial_cash,
		autoFollow: row.auto_follow,
		priceMode: row.price_mode,
		nextSignalDate: row.next_signal_date,
		reboundFromStrategyName: row.rebound_from_strategy_name,
	};
	if (binding) {
		return { binding, label: binding.autoFollow ? `已开启（${priceRule(binding.priceMode)}）` : "已关闭" };
	}
	if (spec.state === "draft") {
		return {
			binding,
			label: spec.auto_follow_paper ? `草稿偏好 · ${priceRule(spec.paper_price_mode)}` : "草稿偏好 · 关闭",
		};
	}
	return { binding, label: spec.state === "archived" ? "已归档" : "未核实跟跑绑定" };
}
