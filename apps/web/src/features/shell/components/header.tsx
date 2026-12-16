import { useMatches, useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { type DomainId, useNavigationTrailStore } from "@/features/navigation";
import { DomainSubNav } from "./domain-sub-nav";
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
	readonly onPopTrail?: (() => void) | undefined;
}

/**
 * ShellHeader — V15 single-row 44px architectural top sub-bar (`grid-row: 1; grid-column: 2`).
 * Merges domain sub-tabs (or Today label), optional trail back chip, route extension portal,
 * and right-side utility controls into one compact row saving 40px vertical space on 1366×768.
 */
export function ShellHeader({ activeDomain = "home", onOpenCommand, clockPill, onPopTrail }: ShellHeaderProps) {
	const matches = useMatches();
	const router = useRouter() as unknown as RouterWithStaticTitles;
	const title = resolveTitle(matches, router);
	const topTrailFrame = useNavigationTrailStore((state) => state.frames.at(-1) ?? null);

	return (
		<header
			data-slot="header"
			className="relative col-start-2 row-start-1 z-(--z-header) flex h-(--height-topbar) min-w-0 shrink-0 items-center justify-between gap-3 border-b border-(--border-subtle) bg-(--surface-chrome) px-4"
		>
			<div className="flex h-full min-w-0 items-center gap-2">
				{topTrailFrame && (
					<button
						type="button"
						data-testid="shell-trail-back"
						onClick={onPopTrail}
						title={`按 Esc 返回 ${topTrailFrame.label}`}
						className="inline-flex h-7 shrink-0 items-center gap-1 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs font-medium text-(--text-secondary) transition-colors duration-(--duration-fast) ease-(--ease-detent) hover:border-(--border-strong) hover:text-(--text-primary)"
					>
						<span aria-hidden="true">←</span>
						<span className="max-w-28 truncate">{topTrailFrame.label}</span>
						<kbd className="font-data text-xs text-(--text-tertiary)">Esc</kbd>
					</button>
				)}

				{activeDomain === "home" ? (
					<span
						data-testid="today-subtab"
						className="flex h-full shrink-0 items-center border-b-2 border-(--text-primary) px-2 text-sm font-semibold text-(--text-primary) whitespace-nowrap"
					>
						今日驾驶舱
					</span>
				) : (
					<DomainSubNav activeDomain={activeDomain} />
				)}
			</div>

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
