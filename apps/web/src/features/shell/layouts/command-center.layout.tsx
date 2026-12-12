import type { ReactNode } from "react";

interface CommandCenterLayoutProps {
	pulse?: ReactNode;
	main: ReactNode;
	sidebar?: ReactNode;
	/** Whether the sidebar is collapsed */
	sidebarCollapsed?: boolean;
	className?: string;
}

/**
 * CommandCenterLayout — command-center pages (e.g. Today `/`).
 * Desktop (≥1024px): two-column grid (`minmax(0,1fr)` + `--sidebar-width`).
 * Narrow (<1024px / 390px): single-column flow so main content keeps 100% readable width.
 */
export function CommandCenterLayout({ pulse, main, sidebar, sidebarCollapsed, className }: CommandCenterLayoutProps) {
	return (
		<div
			className={[
				"grid w-full grid-sidebar-transition",
				"min-h-full grid-cols-1 grid-rows-[auto_auto_auto]",
				'[grid-template-areas:"pulse""main""sidebar"]',
				"lg:h-full lg:overflow-hidden lg:grid-cols-[minmax(0,1fr)_var(--sidebar-width)] lg:grid-rows-[auto_1fr]",
				'lg:[grid-template-areas:"pulse_pulse""main_sidebar"]',
				className,
			]
				.filter(Boolean)
				.join(" ")}
		>
			{pulse && (
				<div className="min-w-0 [grid-area:pulse]" data-slot="pulse">
					{pulse}
				</div>
			)}
			<div className="min-h-0 min-w-0 [grid-area:main] lg:overflow-y-auto" data-slot="main">
				{main}
			</div>
			{sidebar && (
				<div
					className={[
						"min-h-0 min-w-0 [grid-area:sidebar] lg:overflow-y-auto",
						sidebarCollapsed && "lg:w-(--width-sidebar-collapsed)",
					]
						.filter(Boolean)
						.join(" ")}
					data-slot="sidebar"
				>
					{sidebar}
				</div>
			)}
		</div>
	);
}
