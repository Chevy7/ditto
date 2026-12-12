import { Link, useLocation } from "@tanstack/react-router";
import { type DomainId, getDomainConfig } from "@/features/navigation";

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
 * 36px persistent domain sub-navigation bar.
 * Always visible in Markets / Research / Portfolio / System so every page is
 * reachable in 1–2 clicks with zero orphan routes. Omitted on Today (`/`).
 */
export function DomainSubNav({ activeDomain }: DomainSubNavProps) {
	const { pathname } = useLocation();
	const domain = getDomainConfig(activeDomain);

	if (domain.subNav.length === 0) {
		return null;
	}

	return (
		<nav
			aria-label={`${domain.label}子导航`}
			data-slot="domain-sub-nav"
			className="flex h-(--height-subnav) shrink-0 items-center gap-1 overflow-x-auto border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-3"
		>
			{domain.subNav.map((item) => {
				const active = isSubNavActive(pathname, item.path, item.exact);
				return (
					<Link
						key={item.path}
						to={item.path}
						aria-current={active ? "page" : undefined}
						className={[
							"relative flex h-full shrink-0 items-center px-2.5 text-sm whitespace-nowrap transition-colors",
							active
								? "border-b-2 border-(--brand-accent) font-medium text-(--color-foreground)"
								: "border-b-2 border-transparent text-(--color-foreground-secondary) hover:text-(--color-foreground)",
						].join(" ")}
					>
						{item.label}
					</Link>
				);
			})}
		</nav>
	);
}
