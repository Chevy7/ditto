import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { MacroMiniChart } from "@/components/data/macro-mini-chart";

export const RECENT_RESEARCH_STORAGE_KEY = "ditto.recent-research.v1";

export interface RecentResearchSnapshot {
	readonly title: string;
	readonly kind: "factor" | "backtest" | "review";
	readonly href: string;
	readonly dateRange: string;
	readonly pinnedDate?: string | null;
	readonly baselineLabel: string;
	readonly variantLabel: string;
	readonly dates: readonly string[];
	readonly baselineValues: readonly (number | null)[];
	readonly variantValues: readonly (number | null)[];
}

type SafeContinueRoute =
	| { readonly to: "/research/backtests" }
	| { readonly to: "/research/backtests/$id"; readonly params: { readonly id: string } }
	| { readonly to: "/research/factors" }
	| { readonly to: "/research/reviews" }
	| { readonly to: "/markets" };

function resolveSafeContinueRoute(href: string): SafeContinueRoute {
	const pathname = (href.split("?")[0] ?? "").trim();
	const backtestMatch = /^\/research\/backtests\/([A-Za-z0-9._-]+)$/.exec(pathname);
	if (backtestMatch?.[1]) {
		return { to: "/research/backtests/$id", params: { id: backtestMatch[1] } };
	}
	if (pathname === "/research/factors") return { to: "/research/factors" };
	if (pathname === "/research/reviews") return { to: "/research/reviews" };
	if (pathname === "/markets") return { to: "/markets" };
	return { to: "/research/backtests" };
}

export function saveRecentResearchSnapshot(snapshot: RecentResearchSnapshot): void {
	if (typeof window === "undefined") return;
	try {
		window.localStorage.setItem(RECENT_RESEARCH_STORAGE_KEY, JSON.stringify(snapshot));
	} catch {
		// Ignore quota/privacy-mode storage errors.
	}
}

export function readRecentResearchSnapshot(): RecentResearchSnapshot | null {
	if (typeof window === "undefined") return null;
	try {
		const raw = window.localStorage.getItem(RECENT_RESEARCH_STORAGE_KEY);
		if (!raw) return null;
		const parsed = JSON.parse(raw) as unknown;
		if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
		const rec = parsed as Record<string, unknown>;
		if (
			typeof rec["title"] !== "string" ||
			typeof rec["href"] !== "string" ||
			typeof rec["dateRange"] !== "string" ||
			!Array.isArray(rec["dates"])
		) {
			return null;
		}
		return {
			title: rec["title"],
			kind: rec["kind"] === "factor" || rec["kind"] === "review" ? rec["kind"] : "backtest",
			href: rec["href"],
			dateRange: rec["dateRange"],
			pinnedDate: typeof rec["pinnedDate"] === "string" ? rec["pinnedDate"] : null,
			baselineLabel: typeof rec["baselineLabel"] === "string" ? rec["baselineLabel"] : "基准",
			variantLabel: typeof rec["variantLabel"] === "string" ? rec["variantLabel"] : "变体",
			dates: rec["dates"].filter((item): item is string => typeof item === "string"),
			baselineValues: Array.isArray(rec["baselineValues"])
				? rec["baselineValues"].map((v) => (typeof v === "number" && Number.isFinite(v) ? v : null))
				: [],
			variantValues: Array.isArray(rec["variantValues"])
				? rec["variantValues"].map((v) => (typeof v === "number" && Number.isFinite(v) ? v : null))
				: [],
		};
	} catch {
		return null;
	}
}

export interface TodayContinueRailProps {
	readonly snapshot?: RecentResearchSnapshot | null;
}

export function TodayContinueRail({ snapshot }: TodayContinueRailProps) {
	const resolved = useMemo(() => snapshot ?? readRecentResearchSnapshot(), [snapshot]);
	const continueTarget = useMemo(() => (resolved ? resolveSafeContinueRoute(resolved.href) : null), [resolved]);

	return (
		<aside
			aria-label="继续上次研究"
			data-testid="today-continue-rail"
			data-info-level="l2"
			data-info-unit="today-continue-research"
			className="flex flex-col border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-3 min-[900px]:border-b-0 min-[900px]:border-l min-[900px]:bg-(--color-surface-0)"
		>
			{/* Compact single-row strip on narrow screens (<900px), full column on desktop (>=900px) */}
			<div className="flex flex-wrap items-center justify-between gap-2 min-[900px]:flex-col min-[900px]:items-stretch min-[900px]:gap-3">
				<div className="flex items-center justify-between gap-2">
					<h2 className="text-xs font-semibold text-(--color-foreground)">继续上次研究</h2>
					{resolved && (
						<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-1.5 py-0.5 text-xs text-(--color-foreground-tertiary)">
							{resolved.kind === "factor" ? "因子" : resolved.kind === "review" ? "复盘" : "回测对比"}
						</span>
					)}
				</div>

				{resolved && continueTarget ? (
					<>
						<div className="min-w-0 space-y-1">
							<p className="truncate text-sm font-medium text-(--color-foreground)">{resolved.title}</p>
							<p className="font-data text-xs text-(--color-foreground-tertiary)">
								区间 {resolved.dateRange}
								{resolved.pinnedDate ? ` · 钉住 ${resolved.pinnedDate}` : ""}
							</p>
						</div>

						{resolved.dates.length > 0 && (
							<div className="hidden min-[900px]:block">
								<MacroMiniChart
									title={resolved.title}
									ariaLabel={`${resolved.title} 迷你双曲线预览`}
									dates={resolved.dates}
									height={132}
									series={[
										{
											id: "variant",
											label: resolved.variantLabel,
											values: resolved.variantValues,
											color: "var(--chart-run-1)",
											lineStyle: "solid",
										},
										{
											id: "baseline",
											label: resolved.baselineLabel,
											values: resolved.baselineValues,
											color: "var(--chart-series-neutral)",
											lineStyle: "dashed",
										},
									]}
								/>
							</div>
						)}

						{continueTarget.to === "/research/backtests/$id" ? (
							<Link
								to="/research/backtests/$id"
								params={continueTarget.params}
								className="inline-flex h-8 items-center justify-center rounded-(--radius-sm) bg-(--brand-accent) px-3 text-xs font-medium text-(--brand-accent-fg) transition-colors hover:bg-(--brand-accent-hover)"
							>
								一键续研 →
							</Link>
						) : (
							<Link
								to={continueTarget.to}
								className="inline-flex h-8 items-center justify-center rounded-(--radius-sm) bg-(--brand-accent) px-3 text-xs font-medium text-(--brand-accent-fg) transition-colors hover:bg-(--brand-accent-hover)"
							>
								一键续研 →
							</Link>
						)}
					</>
				) : (
					<div className="flex flex-wrap items-center gap-3 min-[900px]:flex-col min-[900px]:items-stretch">
						<p className="text-xs text-(--color-foreground-tertiary)">
							暂无最近因子或回测对比记录，可从下方冷启动进入研究工作面。
						</p>
						<div className="flex flex-wrap gap-2 min-[900px]:flex-col">
							<Link
								to="/research/factors"
								className="inline-flex h-8 items-center justify-between rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span>因子实验室</span>
								<span className="font-data text-(--color-foreground-tertiary)">G F</span>
							</Link>
							<Link
								to="/research/backtests"
								className="inline-flex h-8 items-center justify-between rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span>回测与对比台</span>
								<span className="font-data text-(--color-foreground-tertiary)">G B</span>
							</Link>
							<Link
								to="/markets"
								className="inline-flex h-8 items-center justify-between rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span>市场全景三视角</span>
								<span className="font-data text-(--color-foreground-tertiary)">G M</span>
							</Link>
						</div>
					</div>
				)}
			</div>
		</aside>
	);
}
