import type { ReactNode } from "react";

interface CatalogLayoutProps {
	toolbar?: ReactNode;
	main: ReactNode;
	detail?: ReactNode;
	className?: string;
}

/**
 * CatalogLayout — /markets/screener, /markets/watchlist, /portfolio/review.
 * Stacks vertically on <1024px/390px; splits main + detail rail on desktop.
 */
export function CatalogLayout({ toolbar, main, detail, className }: CatalogLayoutProps) {
	return (
		<div
			className={[
				"grid w-full",
				"min-h-full grid-cols-1 grid-rows-[auto_auto_auto]",
				'[grid-template-areas:"toolbar""main""detail"]',
				"lg:h-full lg:overflow-hidden lg:grid-cols-[minmax(0,1fr)_var(--width-catalog-detail)] lg:grid-rows-[auto_1fr]",
				'lg:[grid-template-areas:"toolbar_toolbar""main_detail"]',
				className,
			]
				.filter(Boolean)
				.join(" ")}
		>
			{toolbar && (
				<div className="min-h-0 min-w-0 [grid-area:toolbar]" data-slot="toolbar">
					{toolbar}
				</div>
			)}
			<div
				className="min-h-0 min-w-0 [grid-area:main] lg:overflow-y-auto"
				data-slot="main"
				data-scroll-pane="catalog-main"
			>
				{main}
			</div>
			{detail && (
				<div
					className="min-h-0 min-w-0 [grid-area:detail] lg:overflow-y-auto"
					data-slot="detail"
					data-scroll-pane="catalog-detail"
				>
					{detail}
				</div>
			)}
		</div>
	);
}
