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
	/** 额外归属于该域的路由前缀（例如 /instruments/$id 归属市场域） */
	readonly extraPathPrefixes?: readonly string[];
	/** 全局跳转快捷键提示（与 keyboard-registry CHORD_ROUTES 单源一致） */
	readonly shortcut?: string;
	/** 36px 常驻域内二级导航项（Today 为空） */
	readonly subNav: readonly DomainSubNavItem[];
}

/** 权威五域与域内二级导航配置（零孤儿路由） */
export const DOMAINS: readonly [Domain, ...Domain[]] = [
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
		extraPathPrefixes: ["/instruments"],
		shortcut: "G M",
		subNav: [
			{ label: "市场全景", path: "/markets", exact: true },
			{ label: "选股器", path: "/markets/screener" },
			{ label: "混合自选", path: "/markets/watchlist" },
			{ label: "事件日历", path: "/markets/calendar" },
		],
	},
	{
		id: "research",
		label: "研究",
		path: "/research",
		subNav: [
			{ label: "因子实验室", path: "/research/factors", shortcut: "G F" },
			{ label: "策略库", path: "/research/strategies", shortcut: "G S" },
			{ label: "回测记录", path: "/research/backtests", shortcut: "G B" },
		],
	},
	{
		id: "portfolio",
		label: "组合",
		path: "/portfolio",
		shortcut: "G P",
		subNav: [
			{ label: "次日信号", path: "/portfolio/signals" },
			{ label: "三账户账本", path: "/portfolio/accounts" },
			{ label: "组合风险", path: "/portfolio/risk" },
			{ label: "深度复盘", path: "/portfolio/review" },
		],
	},
	{
		id: "system",
		label: "系统",
		path: "/system",
		shortcut: "G R",
		subNav: [
			{ label: "数据与调度", path: "/system", exact: true },
			{ label: "偏好设置", path: "/system/settings" },
		],
	},
] as const;

export function getDomainConfig(domainId: DomainId): Domain {
	return DOMAINS.find((d) => d.id === domainId) ?? DOMAINS[0];
}
