import { diagnosticRequestId } from "@/api/errors";
import { type PaperAutoFollowResponse, paperBindingTarget } from "../../api/paper-accounts";

export type StrategyDirectory = "ready" | "loading" | { readonly error: unknown; readonly retry: () => void };

export function bindingView(saved: PaperAutoFollowResponse) {
	const target = saved.strategy_id;
	const enabled = saved.auto_follow;
	const priceMode = saved.price_mode;
	const slippage = saved.slippage_bps;
	return {
		target,
		enabled,
		priceMode,
		slippage,
		label: `${target ?? "无策略"} · ${enabled ? "已启用" : "已暂停"} · ${priceMode === "next_open" ? "次日开盘价" : "次日成交均价"} · ${slippage} bps`,
	};
}

export function bindingMatches(receipt: PaperAutoFollowResponse, saved: ReturnType<typeof bindingView>) {
	return (
		receipt.strategy_id === saved.target &&
		receipt.auto_follow === saved.enabled &&
		receipt.price_mode === saved.priceMode &&
		receipt.slippage_bps === saved.slippage
	);
}

export function targetView(
	id: string,
	strategies: readonly { readonly strategyId: string }[],
	directory: StrategyDirectory,
	portfolios: { readonly items: readonly { readonly portfolioId: string }[]; readonly ready: boolean },
) {
	const target = paperBindingTarget(id);
	const portfolio = target.strategy_portfolio_id;
	const known =
		portfolio === null
			? strategies.some((option) => option.strategyId === id)
			: portfolios.items.some((option) => option.portfolioId === portfolio);
	const ready = portfolio === null ? directory === "ready" : portfolios.ready;
	return {
		target,
		available: known && ready,
		unlisted: id && !known ? `${id}（${ready ? "当前不可用，请重选" : "目标待核实"}）` : null,
	};
}

export function bindingReference(error: unknown) {
	const id = diagnosticRequestId(error);
	return id ? ` 请求 ID ${id}` : "";
}
