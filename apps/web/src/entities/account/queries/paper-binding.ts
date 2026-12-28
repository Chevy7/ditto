const strategies = ["strategies-v3"] as const;
const autoFollow = ["paper-auto-follow"] as const;
export const paperBindingKeys = {
	strategies,
	portfolios: ["strategy-portfolios"] as const,
	autoFollow,
	lists: [...strategies, "list"] as const,
	details: [...strategies, "detail"] as const,
	accounts: ["trading", "paper-accounts"] as const,
	settings: (accountId: string) => [...autoFollow, accountId] as const,
};
