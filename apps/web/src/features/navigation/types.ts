/** 5 大产品业务域定义与域内常驻二级导航拓扑（Workstation v2）。 */
export type DomainId = "home" | "markets" | "research" | "portfolio" | "system";

export interface DomainSubNavItem {
	readonly label: string;
	readonly path: string;
	/** Optional global G+X chord shortcut matching CHORD_ROUTES. */
	readonly shortcut?: string;
	/** True when active matching should require exact pathname match (e.g. domain index). */
	readonly exact?: boolean;
}

export interface Domain {
	/** 域标识 */
	readonly id: DomainId;
	/** 显示名称 */
	readonly label: string;
	/** 路由前缀 */
	readonly path: string;
	/** 全局跳转快捷键提示（与 keyboard-registry CHORD_ROUTES 单源一致） */
	readonly shortcut?: string;
	/** 36px 常驻域内二级导航项（Today 为空） */
	readonly subNav: readonly DomainSubNavItem[];
}

/** 权威五域与域内二级导航配置（零孤儿路由） */
export const DOMAINS: readonly Domain[] = [
	{
		id: "home",
		label: "今日",
		path: "/",
		shortcut: "G T",
		subNav: [],
	},
	{
		id: "markets",
		label: "市场",
		path: "/markets",
		shortcut: "G M",
		subNav: [
			{ label: "市场总览", path: "/markets", exact: true },
			{ label: "选股器", path: "/markets/screener" },
			{ label: "自选清单", path: "/markets/watchlist" },
			{ label: "A 股目录", path: "/markets/a-shares" },
			{ label: "行业分类", path: "/markets/industries" },
		],
	},
	{
		id: "research",
		label: "研究",
		path: "/research",
		subNav: [
			{ label: "研究总览", path: "/research", exact: true },
			{ label: "因子实验室", path: "/research/factors", shortcut: "G F" },
			{ label: "策略库", path: "/research/strategies", shortcut: "G S" },
			{ label: "回测对比", path: "/research/backtests", shortcut: "G B" },
			{ label: "资产池", path: "/research/universes" },
			{ label: "实验", path: "/research/experiments" },
			{ label: "评审", path: "/research/reviews" },
		],
	},
	{
		id: "portfolio",
		label: "组合",
		path: "/portfolio",
		shortcut: "G P",
		subNav: [
			{ label: "组合总览", path: "/portfolio", exact: true },
			{ label: "Model 目标", path: "/portfolio/model" },
			{ label: "Paper 模拟", path: "/portfolio/paper" },
			{ label: "手工账本", path: "/portfolio/manual" },
			{ label: "今日信号", path: "/portfolio/review", exact: true },
			{ label: "周期复盘", path: "/portfolio/reviews" },
			{ label: "组合风险", path: "/portfolio/risk" },
		],
	},
	{
		id: "system",
		label: "系统",
		path: "/system",
		shortcut: "G R",
		subNav: [
			{ label: "数据湖运维", path: "/system", exact: true },
			{ label: "工作台设置", path: "/system/settings" },
		],
	},
] as const;

export function getDomainConfig(domainId: DomainId): Domain {
	return DOMAINS.find((d) => d.id === domainId) ?? DOMAINS[0]!;
}
