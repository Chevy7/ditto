import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { CommandPalette, type CommandPaletteItem } from "@/components/shell";
import { listStudyDrafts, parseMonthQueryToken, researchWorkspaceKeys } from "@/entities/query-clock";
import { fetchInstrumentCatalog } from "@/features/instruments";
import { DOMAINS, useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore, useUIPreferences } from "@/features/shell";
import { runSystemDoctor, systemDataHealthKeys, triggerSystemRefetch } from "@/features/system";
import { describeApiError } from "@/lib/api-error-text";
import { toPinyinInitials } from "@/lib/pinyin";

const RECENT_VISITS_STORAGE = "ditto.recent-visits.v1";
const MAX_RECENT_VISITS = 6;

interface RecentVisit {
	readonly path: string;
	readonly label: string;
}

const ROUTE_KEYWORDS: Readonly<Record<string, readonly string[]>> = {
	"/": ["today", "home", "jr", "jinri", "g t"],
	"/markets": ["markets", "sc", "shichang", "市场全景", "市场总览", "g m"],
	"/markets/screener": ["screener", "xg", "xuangu", "选股器"],
	"/markets/watchlist": ["watchlist", "zx", "zixuan", "混合自选", "自选清单"],
	"/research": ["research", "yj", "yanjiu"],
	"/research/factors": ["factors", "yz", "yinzi", "g f"],
	"/research/strategies": ["strategies", "cl", "celue", "g s"],
	"/research/backtests": ["backtests", "hc", "huice", "回测记录", "回测对比", "g b"],
	"/portfolio": ["portfolio", "zh", "zuhe", "g p"],
	"/portfolio/signals": ["signals", "xh", "xinhao", "次日信号", "今日信号"],
	"/portfolio/accounts": ["accounts", "model", "paper", "manual", "zb", "zhangben", "三账户"],
	"/portfolio/review": ["review", "fp", "fupan", "深度复盘"],
	"/portfolio/risk": ["risk", "fk", "fengkong", "组合风险"],
	"/system": ["system", "xt", "xitong", "health", "数据与调度", "数据湖运维", "g r"],
	"/system/settings": ["settings", "sz", "shezhi", "偏好设置", "工作台设置"],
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

	const trimmedQuery = queryText.trim();
	const isActionQuery = queryText.trimStart().startsWith(">");
	const matchedMonthQuery = !isActionQuery ? parseMonthQueryToken(trimmedQuery) : null;
	// Pure ASCII letters (e.g. "gzmt" / "payh") are matched client-side against pinyin initials
	// because the backend search parameter matches ticker/name substrings only.
	const isLikelyPinyinQuery = !isActionQuery && /^[a-zA-Z]{2,12}$/u.test(trimmedQuery);
	const serverSearch = !isActionQuery && trimmedQuery && !isLikelyPinyinQuery ? trimmedQuery : undefined;

	const catalogQuery = useQuery({
		queryKey: ["command-palette", "instruments", serverSearch ?? "", isLikelyPinyinQuery ? "pinyin" : "default"],
		queryFn: () =>
			fetchInstrumentCatalog({
				limit: isLikelyPinyinQuery ? 100 : 20,
				...(serverSearch ? { search: serverSearch } : {}),
			}),
		enabled: open && !isActionQuery && !matchedMonthQuery,
		staleTime: 60_000,
	});

	const studyDraftsQuery = useQuery({
		queryKey: researchWorkspaceKeys.studyDrafts({ monthQuery: matchedMonthQuery ?? undefined }),
		queryFn: ({ signal }) => listStudyDrafts(matchedMonthQuery ? { monthQuery: matchedMonthQuery } : undefined, signal),
		enabled: open && !isActionQuery && Boolean(matchedMonthQuery),
		staleTime: 30_000,
	});

	const items = useMemo<CommandPaletteItem[]>(() => {
		const recents = open
			? readRecentVisits().map<CommandPaletteItem>((entry) => ({
					id: `recent-${entry.path}`,
					kind: "recent",
					label: entry.label,
					description: entry.path,
					keywords: [entry.path],
					onSelect: () => {
						useNavigationTrailStore.getState().clearTrail();
						void navigate({ to: entry.path });
					},
				}))
			: [];

		const studyItems: CommandPaletteItem[] = [];
		if (matchedMonthQuery) {
			for (const draft of studyDraftsQuery.data?.drafts ?? []) {
				const allMonths = [
					...new Set([...draft.observation_months, ...(draft.active_month ? [draft.active_month] : [])]),
				];
				const targetMonth = allMonths.includes(matchedMonthQuery)
					? matchedMonthQuery
					: (draft.active_month ?? matchedMonthQuery);
				const shortMonth = targetMonth.slice(2);
				const scopeLabel =
					draft.validation_scope === "failed_only_2of3"
						? "2 / 3"
						: draft.validation_scope === "all_crash_3of3"
							? "3 / 3"
							: draft.validation_scope;
				studyItems.push({
					id: `study-${draft.study_id}-${targetMonth}`,
					kind: "study",
					label: `${draft.preset_key} · ${targetMonth}`,
					badge: scopeLabel,
					description: `研究草稿 ${draft.study_id} · 直达观察月 ${targetMonth}`,
					keywords: [draft.study_id, draft.preset_key, targetMonth, shortMonth, trimmedQuery, ...allMonths],
					onSelect: () => {
						useNavigationTrailStore.getState().clearTrail();
						void navigate({
							to: "/research/factors",
							search: { month: targetMonth, studyId: draft.study_id },
						});
					},
				});
			}
		}

		const instrumentItems = (catalogQuery.data?.items ?? []).map<CommandPaletteItem>((inst) => {
			const pinyin = toPinyinInitials(inst.name);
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
					...(domain.shortcut ? { shortcut: domain.shortcut } : {}),
					keywords: ROUTE_KEYWORDS[domain.path] ?? [domain.path],
					onSelect: () => {
						useNavigationTrailStore.getState().clearTrail();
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
					...(sub.shortcut ? { shortcut: sub.shortcut } : {}),
					keywords: ROUTE_KEYWORDS[sub.path] ?? [sub.path],
					onSelect: () => {
						useNavigationTrailStore.getState().clearTrail();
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
				description: "前往手工账本打开真实成交录入工作台",
				keywords: ["trade", "manual", "chengjiao", "shougong"],
				onSelect: () => {
					void navigate({
						to: "/portfolio/accounts",
						search: { tab: "manual", account_id: undefined, session_id: undefined },
					});
					onActionFeedback("已跳转三账户账本（手工账本），可录入真实手工成交");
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
				description: "向后端发送真实 eq_bars_daily Wave 1 定点重拉请求",
				keywords: ["wave1", "refetch", "bushu"],
				onSelect: () => {
					void triggerSystemRefetch({ dataset_key: "eq_bars_daily", wave: "wave1" })
						.then((receipt) => {
							void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
							if (!receipt.ok) {
								onActionFeedback(`Wave 1 补数失败（${receipt.status}）：${receipt.detail ?? receipt.dataset_key}`);
								return;
							}
							onActionFeedback(`Wave 1 补数完成：${receipt.dataset_key} 写入 ${receipt.rows_written} 行`);
						})
						.catch((err: unknown) => {
							onActionFeedback(`Wave 1 补数失败：${describeApiError(err)}`);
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
				label: `切换银雾/纯炭主题（当前：${theme === "mist" ? "冰川银雾" : "纯炭"}）`,
				description: "切换 V15 冰川银雾（日间默认）与纯炭（夜间）双主题（快捷键 T）",
				keywords: ["theme", "mist", "carbon", "dark", "light", "zhuti", "银雾", "纯炭"],
				onSelect: () => {
					const next = theme === "mist" ? "carbon" : "mist";
					setTheme(next);
					onActionFeedback(`已切换为 ${next === "mist" ? "冰川银雾 (Mist)" : "纯炭 (Carbon)"} 主题`);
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
							if (!receipt.ok) {
								onActionFeedback(
									`系统体检异常：SQLite ${receipt.sqlite_integrity} · Parquet 错误 ${(receipt.parquet_errors ?? []).length} 项`,
								);
								return;
							}
							onActionFeedback(
								`系统体检完成：SQLite ${receipt.sqlite_integrity} · Parquet 检查 ${receipt.parquet_files_checked} 项`,
							);
						})
						.catch((err: unknown) => {
							onActionFeedback(`系统体检失败：${describeApiError(err)}`);
						});
				},
			},
		];

		return [...recents, ...studyItems, ...instrumentItems, ...routeItems, ...actionItems];
	}, [
		catalogQuery.data,
		marketRegion,
		matchedMonthQuery,
		navigate,
		onActionFeedback,
		onOpenClockPopover,
		open,
		queryClient,
		setMarketRegion,
		setTheme,
		stepTradingDay,
		studyDraftsQuery.data,
		theme,
		trimmedQuery,
	]);

	return <CommandPalette open={open} onOpenChange={onOpenChange} items={items} onQueryChange={setQueryText} />;
}
