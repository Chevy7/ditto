import { QueryClientContext } from "@tanstack/react-query";
import { Link, useLocation } from "@tanstack/react-router";
import { type FocusEvent, useCallback, useContext, useState } from "react";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { useSignalPlansProgress } from "@/entities/account";
import { useQueryClockStore } from "@/entities/query-clock";
import { type DomainId, getDomainConfig, useNavigationTrailStore } from "@/features/navigation";

interface DomainSubNavProps {
	readonly activeDomain: DomainId;
}

function isSubNavActive(pathname: string, itemPath: string, exact?: boolean): boolean {
	if (exact) {
		return pathname === itemPath || pathname === `${itemPath}/`;
	}
	return pathname === itemPath || pathname.startsWith(`${itemPath}/`);
}

function PortfolioSignalsPendingBadge() {
	const live = useQueryClockStore((state) => state.mode === "live");
	return live ? <LivePendingBadge /> : null;
}

function LivePendingBadge() {
	const signalPlansProgress = useSignalPlansProgress({ isReopening: true });
	const pendingSignalCount = signalPlansProgress.plans.filter(
		(plan) => plan.status !== "vetoed" && plan.progress.remaining_shares > 0,
	).length;
	if (
		!signalPlansProgress.query.isSuccess ||
		signalPlansProgress.query.fetchStatus !== "idle" ||
		pendingSignalCount <= 0
	) {
		return null;
	}
	return (
		<span
			data-testid="sub-nav-signals-pending-badge"
			title="全账户跨日有未确认余量的计划，含已停执余量，排除已否决"
			className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-(--brand-accent) px-1 font-tabular text-xs leading-none font-semibold text-(--brand-accent-fg)"
		>
			跨日 {pendingSignalCount}
		</span>
	);
}

function revealTab(tab: HTMLAnchorElement) {
	tab.scrollIntoView({ block: "nearest", inline: "nearest" });
}

function watchTabSizes(nav: HTMLElement | null, measure: (element: HTMLElement) => void) {
	if (!nav || typeof ResizeObserver === "undefined") return;
	// A late count can shift the focused tab without resizing that tab.
	const observer = new ResizeObserver(() => {
		const tab = document.activeElement;
		if (tab instanceof HTMLAnchorElement && nav.contains(tab)) revealTab(tab);
		measure(nav);
	});
	observer.observe(nav);
	for (const tab of nav.children) observer.observe(tab);
	return () => observer.disconnect();
}

/**
 * Single-row domain sub-navigation tabs rendered inside the 44px V15 topbar.
 * Clicking any sub-tab clears the navigation drill-down trail. Omitted on Today (`/`).
 * Shows the cross-day count of non-vetoed plans with unconfirmed shares on `/portfolio/signals` when `> 0`.
 */
export function DomainSubNav({ activeDomain }: DomainSubNavProps) {
	const { pathname } = useLocation();
	const clearTrail = useNavigationTrailStore((state) => state.clearTrail);
	const queryClient = useContext(QueryClientContext);
	const domain = getDomainConfig(activeDomain);
	const [edges, setEdges] = useState({ left: false, right: false });
	const measure = useCallback((nav: HTMLElement) => {
		const left = nav.scrollLeft > 0.5;
		const right = nav.scrollWidth - nav.clientWidth - nav.scrollLeft > 0.5;
		setEdges((prev) => (prev.left === left && prev.right === right ? prev : { left, right }));
	}, []);
	const observe = useCallback((nav: HTMLElement | null) => watchTabSizes(nav, measure), [measure]);

	if (domain.subNav.length === 0) {
		return null;
	}

	return (
		<div className="relative h-full min-w-0">
			{edges.left && (
				<span
					title="向左滚动查看更多导航"
					aria-hidden="true"
					className="pointer-events-none absolute top-1/2 -left-2.5 -translate-y-1/2 text-(--text-primary)"
				>
					<DittoIcon name="caret-left" size={12} weight="bold" />
				</span>
			)}
			<nav
				key={activeDomain}
				ref={observe}
				onScroll={(event) => measure(event.currentTarget)}
				aria-label={`${domain.label}子导航`}
				data-slot="domain-sub-nav"
				aria-description="空间不足时可左右滚动，按 Tab 键逐项切换"
				className="flex h-full min-w-0 items-center gap-1 overflow-x-auto"
			>
				{domain.subNav.map((item) => {
					const active = isSubNavActive(pathname, item.path, item.exact);
					return (
						<Link
							key={item.path}
							to={item.path}
							aria-current={active ? "page" : undefined}
							onClick={clearTrail}
							onFocus={(event: FocusEvent<HTMLAnchorElement>) => revealTab(event.currentTarget)}
							className={[
								"relative flex h-full shrink-0 items-center gap-1.5 px-2.5 max-xl:px-1.5 text-sm whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
								active
									? "border-b-2 border-(--text-primary) font-semibold text-(--text-primary)"
									: "border-b-2 border-transparent font-medium text-(--text-tertiary) hover:text-(--text-primary)",
							].join(" ")}
						>
							<span>{item.label}</span>
							{queryClient !== undefined && item.path === "/portfolio/signals" && <PortfolioSignalsPendingBadge />}
						</Link>
					);
				})}
			</nav>
			{edges.right && (
				<span
					title="向右滚动查看更多导航"
					aria-hidden="true"
					className="pointer-events-none absolute top-1/2 -right-2.5 -translate-y-1/2 text-(--text-primary)"
				>
					<DittoIcon name="caret-right" size={12} weight="bold" />
				</span>
			)}
		</div>
	);
}
