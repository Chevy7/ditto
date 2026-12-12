import { Link, useMatches, useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { DOMAINS, DomainIcon, type DomainId } from "@/features/navigation";
import { HeaderUtilityBar } from "./header-utility-bar";
import { SHELL_HEADER_EXTENSION_ID } from "./shell-header-extension";

interface RouterWithStaticTitles {
	readonly routesById?: Readonly<
		Record<string, { readonly options?: { readonly staticData?: { readonly title?: string } } }>
	>;
	readonly routeTree?: {
		readonly children?: readonly {
			readonly id?: string;
			readonly options?: { readonly staticData?: { readonly title?: string } };
		}[];
	};
}

function resolveTitle(matches: readonly { routeId?: string }[], router: RouterWithStaticTitles): string | undefined {
	for (let i = matches.length - 1; i >= 0; i--) {
		const routeId = matches[i]?.routeId;
		if (!routeId) continue;
		const route =
			router.routesById?.[routeId] ?? router.routeTree?.children?.find((candidate) => candidate.id === routeId);
		const title = route?.options?.staticData?.title;
		if (title) return title;
	}
	return undefined;
}

interface ShellHeaderProps {
	readonly activeDomain?: DomainId;
	readonly onOpenCommand?: (() => void) | undefined;
	readonly clockPill?: ReactNode;
}

/**
 * ShellHeader — Single-row 48px flat Graphite G global top bar.
 * Brand mark + horizontal five-domain navigation (今日 · 市场 · 研究 · 组合 · 系统)
 * + route header extension portal + three real right-side utilities.
 */
export function ShellHeader({ activeDomain = "home", onOpenCommand, clockPill }: ShellHeaderProps) {
	const matches = useMatches();
	const router = useRouter() as unknown as RouterWithStaticTitles;
	const title = resolveTitle(matches, router);

	return (
		<header
			data-slot="header"
			className="relative z-10 flex min-h-(--height-header) shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-(--color-border-subtle) bg-(--color-surface-app) px-3 py-1"
		>
			<Link
				to="/"
				aria-label="Ditto 首页"
				className="flex shrink-0 items-center gap-1.5 rounded-(--radius-sm) px-1 py-0.5 text-sm font-semibold text-(--color-foreground)"
			>
				<span aria-hidden="true" className="inline-block h-2 w-2 rounded-xs bg-(--brand-accent)" />
				<span>Ditto</span>
			</Link>

			<nav aria-label="主导航" className="flex items-center gap-0.5 overflow-x-auto">
				{DOMAINS.map((domain) => {
					const active = domain.id === activeDomain;
					return (
						<Link
							key={domain.id}
							to={domain.path}
							aria-current={active ? "page" : undefined}
							data-domain-nav={domain.id}
							className={[
								"flex h-10 shrink-0 items-center gap-1.5 border-b-2 px-2.5 text-sm whitespace-nowrap transition-colors",
								active
									? "border-(--brand-accent) font-medium text-(--color-foreground)"
									: "border-transparent text-(--color-foreground-secondary) hover:text-(--color-foreground)",
							].join(" ")}
						>
							<DomainIcon domainId={domain.id} active={active} />
							<span>{domain.label}</span>
						</Link>
					);
				})}
			</nav>

			{title && (
				<h1 className="sr-only" data-slot="route-title">
					{title}
				</h1>
			)}

			<div id={SHELL_HEADER_EXTENSION_ID} className="flex min-w-0 flex-1 items-center justify-end gap-2" />

			<HeaderUtilityBar onOpenCommand={onOpenCommand} clockPill={clockPill} />
		</header>
	);
}
