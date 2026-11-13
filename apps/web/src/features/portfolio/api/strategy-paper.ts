import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

/**
 * 策略版本 Paper 交接 typed transport（票 775）。
 *
 * 与 ETF 链（etf-allocations.ts）同一模式：直接经 generated types 调端点，
 * 响应身份逐字段对拍，不吞结构化错误。策略列表/版本读取为交接选择的
 * 最小投影，策略工作台的完整能力仍在 features/strategy。
 */

export type StrategyHandoffOption = {
	readonly strategyId: string;
	readonly name: string;
};

export type StrategyVersionOption = {
	readonly version: number;
	readonly state: string;
	readonly reviewOutcome: string;
	readonly createdAt: string;
};

export function strategyVersionEligible(version: StrategyVersionOption): boolean {
	// 合格语义 = 已发布（published 且 review approved）的不可变版本。
	return version.state === "published" && version.reviewOutcome === "approved";
}

export async function fetchStrategyHandoffOptions(): Promise<
	readonly StrategyHandoffOption[]
> {
	const result = await apiClient.get("/api/v1/strategies", {
		params: { query: {} },
	});
	return result.map((strategy) => {
		if (!strategy.strategy_id) throw new Error("策略列表响应身份无效");
		return { strategyId: strategy.strategy_id, name: strategy.name };
	});
}

export async function fetchStrategyVersionOptions(
	strategyId: string,
): Promise<readonly StrategyVersionOption[]> {
	const result = await apiClient.get("/api/v1/strategies/{strategy_id}/versions", {
		params: { path: { strategy_id: strategyId } },
	});
	const versions = new Map<number, StrategyVersionOption>();
	for (const version of result) {
		if (version.strategy_id !== strategyId || !Number.isFinite(version.version)) {
			throw new Error("策略版本响应身份无效");
		}
		if (versions.has(version.version)) {
			throw new Error("策略版本响应存在重复版本号");
		}
		versions.set(version.version, {
			version: version.version,
			state: version.state,
			reviewOutcome: version.review_outcome,
			createdAt: version.created_at,
		});
	}
	return [...versions.values()];
}

export async function authorizeStrategyPaper(
	strategyId: string,
	version: number,
	key: string,
	body: components["schemas"]["StrategyPaperAuthorizeBody"],
): Promise<string> {
	const result = await apiClient.post(
		"/api/v1/strategies/{strategy_id}/versions/{version}/paper-authorizations",
		{
			params: { path: { strategy_id: strategyId, version }, header: { "Idempotency-Key": key } },
			body,
		},
	);
	if (
		result.strategy_id !== strategyId ||
		result.version !== version ||
		!result.authorization_id.startsWith(`strategy:${strategyId}:v${version}:paper:`)
	) {
		throw new Error("策略 Paper 授权响应身份不匹配");
	}
	return result.authorization_id;
}

export async function handoffStrategyPaper(
	strategyId: string,
	version: number,
	key: string,
	body: components["schemas"]["StrategyPaperHandoffBody"],
): Promise<{ accountId: string; sessionId: string; status: string }> {
	const result = await apiClient.post(
		"/api/v1/strategies/{strategy_id}/versions/{version}/paper-handoffs",
		{
			params: { path: { strategy_id: strategyId, version }, header: { "Idempotency-Key": key } },
			body,
		},
	);
	if (
		result.session.account_id !== body.account_id ||
		result.session.session_id !== body.session_id ||
		result.session.strategy_id !== `strategy:${strategyId}:v${version}` ||
		result.session.trade_date !== body.intended_trade_date ||
		result.session.status !== "running"
	) {
		throw new Error("策略 Paper 会话响应身份不匹配");
	}
	return {
		accountId: result.session.account_id,
		sessionId: result.session.session_id,
		status: result.status,
	};
}
