import { Link } from "@tanstack/react-router";
import { DOMAINS, DomainIcon, type DomainId, useNavigationTrailStore } from "@/features/navigation";

interface DomainNavRailProps {
	readonly activeDomain: DomainId;
	readonly onOpenCommand?: (() => void) | undefined;
}

/**
 * V15 52px five-domain vertical left rail (`grid-row: 1 / 4; grid-column: 1`).
 * Hosts the achromatic D brand mark, 5 primary domains with 2.5px active hairline,
 * and bottom ⌘K quick trigger. Clicking any domain clears the navigation trail.
 */
export function DomainNavRail({ activeDomain, onOpenCommand }: DomainNavRailProps) {
	const clearTrail = useNavigationTrailStore((state) => state.clearTrail);

	return (
		<aside
			data-slot="rail"
			data-testid="domain-nav-rail"
			aria-label="域导航栏"
			className="relative col-start-1 row-span-3 z-(--z-rail) flex w-(--width-rail) shrink-0 flex-col items-center gap-1 border-r border-(--border-subtle) bg-(--surface-chrome) py-2 select-none"
		>
			<Link
				to="/"
				aria-label="Ditto 首页"
				onClick={clearTrail}
				className="mb-2 grid h-[30px] w-[30px] shrink-0 place-items-center rounded-(--radius-3) bg-(--action-primary-bg) font-heading text-md font-semibold text-(--action-primary-fg) transition-colors duration-(--duration-fast) ease-(--ease-detent) hover:bg-(--action-primary-hover)"
			>
				D
			</Link>

			<nav aria-label="主导航" className="flex flex-col items-center gap-1">
				{DOMAINS.map((domain) => {
					const active = domain.id === activeDomain;
					return (
						<Link
							key={domain.id}
							to={domain.path}
							aria-current={active ? "page" : undefined}
							data-domain-nav={domain.id}
							onClick={clearTrail}
							title={domain.shortcut ? `${domain.label} (${domain.shortcut})` : domain.label}
							className={[
								"relative flex min-h-[44px] w-[42px] flex-col items-center justify-center gap-1 rounded-(--radius-3) px-0.5 py-1 transition-colors duration-(--duration-fast) ease-(--ease-detent)",
								active
									? "font-semibold text-(--text-primary) before:absolute before:top-2 before:bottom-2 before:-left-[5px] before:w-[2.5px] before:bg-(--text-primary) before:content-['']"
									: "text-(--text-tertiary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)",
							].join(" ")}
						>
							<DomainIcon domainId={domain.id} active={active} />
							<span className="text-xs leading-none">{domain.label}</span>
						</Link>
					);
				})}
			</nav>

			<div className="flex-1" />

			<button
				type="button"
				aria-label="打开命令面板"
				title="打开全局命令面板 (⌘K)"
				onClick={onOpenCommand}
				className="grid h-7 w-9 place-items-center rounded-(--radius-3) font-data text-xs text-(--text-tertiary) transition-colors duration-(--duration-fast) ease-(--ease-detent) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
			>
				⌘K
			</button>
		</aside>
	);
}
