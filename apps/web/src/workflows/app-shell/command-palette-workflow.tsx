import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { CommandPalette, type CommandPaletteItem } from "@/components/shell";
import { fetchInstrumentCatalog } from "@/features/instruments";
import { DOMAINS } from "@/features/navigation";
import { useQueryClockStore, useUIPreferences } from "@/features/shell";
import { runSystemDoctor, systemDataHealthKeys, triggerSystemRefetch } from "@/features/system";

const RECENT_VISITS_STORAGE = "ditto.recent-visits.v1";
const MAX_RECENT_VISITS = 6;

interface RecentVisit {
	readonly path: string;
	readonly label: string;
}

const ROUTE_KEYWORDS: Readonly<Record<string, readonly string[]>> = {
	"/": ["today", "home", "jr", "jinri", "g t"],
	"/markets": ["markets", "sc", "shichang", "g m"],
	"/markets/watchlist": ["watchlist", "zx", "zixuan"],
	"/markets/a-shares": ["ashares", "agu", "ag"],
	"/markets/etf": ["etf", "jijin"],
	"/markets/macro": ["macro", "hg", "hongguan"],
	"/research": ["research", "yj", "yanjiu"],
	"/research/factors": ["factors", "yz", "yinzi", "g f"],
	"/research/strategies": ["strategies", "cl", "celue", "g s"],
	"/research/backtests": ["backtests", "hc", "huice", "g b"],
	"/research/selection": ["selection", "xg", "xuangu"],
	"/portfolio": ["portfolio", "zh", "zuhe", "g p"],
	"/portfolio/risk": ["risk", "fk", "fengkong"],
	"/portfolio/reviews": ["reviews", "fp", "fupan"],
	"/system": ["system", "xt", "xitong", "health", "g r"],
	"/system/settings": ["settings", "sz", "shezhi"],
};

const COMMON_PINYIN_INITIALS: Readonly<Record<string, string>> = {
	贵州茅台: "gzmt",
	宁德时代: "ndsd",
	比亚迪: "byd",
	沪深300ETF: "hs300etf",
	中证500ETF: "zz500etf",
	中国平安: "zgpa",
	招商银行: "zsyh",
};

function readRecentVisits(): RecentVisit[] {
	try {
		const raw = window.localStorage.getItem(RECENT_VISITS_STORAGE);
		if (!raw) return [];
		const parsed = JSON.parse(raw) as unknown;
		if (!Array.isArray(parsed)) return [];
		return parsed.filter(
			(item): item is RecentVisit =>
				typeof item === "object" &&
				item !== null &&
				typeof (item as RecentVisit).path === "string" &&
				typeof (item as RecentVisit).label === "string",
		);
	} catch {
		return [];
	}
}

export function recordRecentVisit(path: string, label: string): void {
	try {
		const existing = readRecentVisits().filter((item) => item.path !== path);
		const next = [{ path, label }, ...existing].slice(0, MAX_RECENT_VISITS);
		window.localStorage.setItem(RECENT_VISITS_STORAGE, JSON.stringify(next));
	} catch {
		// Ignore storage restrictions.
	}
}

export interface CommandPaletteWorkflowProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly onOpenClockPopover: () => void;
	readonly onActionFeedback: (message: string) => void;
}

export function CommandPaletteWorkflow({
	open,
	onOpenChange,
	onOpenClockPopover,
	onActionFeedback,
}: CommandPaletteWorkflowProps) {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const [queryText, setQueryText] = useState("");
	const { theme, setTheme, marketRegion, setMarketRegion } = useUIPreferences();
	const stepTradingDay = useQueryClockStore((state) => state.stepTradingDay);

	const isActionQuery = queryText.trimStart().startsWith(">");
	const catalogQuery = useQuery({
		queryKey: ["command-palette", "instruments", isActionQuery ? "" : queryText.trim()],
		queryFn: () =>
			fetchInstrumentCatalog({
				limit: 20,
				...(queryText.trim() && !isActionQuery ? { search: queryText.trim() } : {}),
			}),
		enabled: open && !isActionQuery,
		staleTime: 60_000,
	});

	const items = useMemo<CommandPaletteItem[]>(() => {
		const recents = readRecentVisits().map<CommandPaletteItem>((entry) => ({
			id: `recent-${entry.path}`,
			kind: "recent",
			label: entry.label,
			description: entry.path,
			keywords: [entry.path],
			onSelect: () => {
				void navigate({ to: entry.path });
			},
		}));

		const instrumentItems = (catalogQuery.data?.items ?? []).map<CommandPaletteItem>((inst) => {
			const pinyin = COMMON_PINYIN_INITIALS[inst.name];
			return {
				id: `instrument-${inst.instrument_id}`,
				kind: "instrument",
				label: `${inst.ticker} ${inst.name}`,
				badge: inst.exchange,
				description: inst.asset_class === "etf" ? "ETF · 打开行情工作台" : "A 股 · 打开行情工作台",
				keywords: [inst.ticker, inst.name, inst.exchange, ...(pinyin ? [pinyin] : [])],
				onSelect: () => {
					const path = `/instruments/${inst.instrument_id}`;
					recordRecentVisit(path, `${inst.ticker} ${inst.name}`);
					void navigate({
						to: "/instruments/$id",
						params: { id: String(inst.instrument_id) },
						search: { tab: "chart" },
					});
				},
			};
		});

		const routeItems: CommandPaletteItem[] = [];
		const seenPaths = new Set<string>();
		for (const domain of DOMAINS) {
			if (!seenPaths.has(domain.path)) {
				seenPaths.add(domain.path);
				routeItems.push({
					id: `route-${domain.id}`,
					kind: "route",
					label: domain.label,
					description: domain.path,
					shortcut: domain.shortcut,
					keywords: ROUTE_KEYWORDS[domain.path] ?? [domain.path],
					onSelect: () => {
						recordRecentVisit(domain.path, domain.label);
						void navigate({ to: domain.path });
					},
				});
			}
			for (const sub of domain.subNav) {
				if (seenPaths.has(sub.path)) continue;
				seenPaths.add(sub.path);
				routeItems.push({
					id: `route-${sub.path}`,
					kind: "route",
					label: `${domain.label} · ${sub.label}`,
					description: sub.path,
					keywords: ROUTE_KEYWORDS[sub.path] ?? [sub.path],
					onSelect: () => {
						recordRecentVisit(sub.path, `${domain.label} · ${sub.label}`);
						void navigate({ to: sub.path });
					},
				});
			}
		}

		const actionItems: CommandPaletteItem[] = [
			{
				id: "action-manual-trade",
				kind: "action",
				label: "录一笔手工成交",
				description: "前往组合工作台打开手工账户记账入口",
				keywords: ["trade", "manual", "chengjiao", "shougong"],
				onSelect: () => {
					void navigate({ to: "/portfolio" });
					onActionFeedback("已跳转组合工作台，可录入真实手工成交");
				},
			},
			{
				id: "action-historical-clock",
				kind: "action",
				label: "切换历史时点",
				description: "打开 QueryClock 历史时间机器选择交易日与盘前/盘后",
				keywords: ["clock", "pit", "history", "shidian"],
				onSelect: () => {
					stepTradingDay(-1);
					onOpenClockPopover();
				},
			},
			{
				id: "action-wave1-refetch",
				kind: "action",
				label: "触发 Wave 1 补数",
				description: "向后端发送真实 equity_daily Wave 1 定点重拉请求",
				keywords: ["wave1", "refetch", "bushu"],
				onSelect: () => {
					void triggerSystemRefetch({ dataset_key: "equity_daily", wave: "wave1" })
						.then((receipt) => {
							void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
							onActionFeedback(`Wave 1 补数完成：${receipt.dataset_key} 写入 ${receipt.rows_written} 行`);
						})
						.catch((err: unknown) => {
							onActionFeedback(`Wave 1 补数失败：${err instanceof Error ? err.message : "未知错误"}`);
						});
				},
			},
			{
				id: "action-new-factor",
				kind: "action",
				label: "新建因子表达式",
				description: "前往研究 · 因子实验室编写表达式",
				keywords: ["factor", "yinzi", "expression"],
				onSelect: () => {
					void navigate({ to: "/research/factors" });
				},
			},
			{
				id: "action-toggle-theme",
				kind: "action",
				label: `切换暗/亮主题（当前：${theme === "dark" ? "暗色" : "亮色"}）`,
				description: "切换 Graphite G 日/夜双主题",
				keywords: ["theme", "dark", "light", "zhuti"],
				onSelect: () => {
					const next = theme === "dark" ? "light" : "dark";
					setTheme(next);
					onActionFeedback(`已切换为 Graphite G ${next === "dark" ? "暗色" : "亮色"}主题`);
				},
			},
			{
				id: "action-toggle-region",
				kind: "action",
				label: `切换红绿涨跌色（当前：${marketRegion === "cn" ? "A股红涨绿跌" : "国际绿涨红跌"}）`,
				description: "切换 A 股（红涨绿跌）与国际（绿涨红跌）市场语义色",
				keywords: ["color", "cn", "intl", "honglv", "zhangdie"],
				onSelect: () => {
					const next = marketRegion === "cn" ? "intl" : "cn";
					setMarketRegion(next);
					onActionFeedback(`已切换为${next === "cn" ? "A 股红涨绿跌" : "国际绿涨红跌"}`);
				},
			},
			{
				id: "action-doctor",
				kind: "action",
				label: "运行系统体检 doctor",
				description: "执行 SQLite 完整性与 Parquet 黄金湖只读体检",
				keywords: ["doctor", "tijian", "health"],
				onSelect: () => {
					void runSystemDoctor()
						.then((receipt) => {
							void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
							onActionFeedback(
								`系统体检完成：SQLite ${receipt.sqlite_integrity} · Parquet 检查 ${receipt.parquet_files_checked} 项`,
							);
						})
						.catch((err: unknown) => {
							onActionFeedback(`系统体检失败：${err instanceof Error ? err.message : "未知错误"}`);
						});
				},
			},
		];

		return [...recents, ...instrumentItems, ...routeItems, ...actionItems];
	}, [
		catalogQuery.data,
		marketRegion,
		navigate,
		onActionFeedback,
		onOpenClockPopover,
		queryClient,
		setMarketRegion,
		setTheme,
		stepTradingDay,
		theme,
	]);

	return <CommandPalette open={open} onOpenChange={onOpenChange} items={items} onQueryChange={setQueryText} />;
}
