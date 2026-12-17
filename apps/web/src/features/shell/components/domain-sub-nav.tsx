import { Link, useLocation } from "@tanstack/react-router";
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

/**
 * Single-row domain sub-navigation tabs rendered inside the 44px V15 topbar.
 * Clicking any sub-tab clears the navigation drill-down trail. Omitted on Today (`/`).
 */
export function DomainSubNav({ activeDomain }: DomainSubNavProps) {
	const { pathname } = useLocation();
	const clearTrail = useNavigationTrailStore((state) => state.clearTrail);
	const domain = getDomainConfig(activeDomain);

	if (domain.subNav.length === 0) {
		return null;
	}

	return (
		<nav
			aria-label={`${domain.label}子导航`}
			data-slot="domain-sub-nav"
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
						className={[
							"relative flex h-full shrink-0 items-center px-2.5 text-sm whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
							active
								? "border-b-2 border-(--text-primary) font-semibold text-(--text-primary)"
								: "border-b-2 border-transparent font-medium text-(--text-tertiary) hover:text-(--text-primary)",
						].join(" ")}
					>
						{item.label}
					</Link>
				);
			})}
		</nav>
	);
}
