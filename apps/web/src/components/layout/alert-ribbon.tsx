import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export interface AlertRibbonProps {
	readonly verdict: ReactNode;
	readonly subtitle?: ReactNode;
	readonly action?: ReactNode;
	readonly tone?: "warn" | "danger" | "accent";
	readonly className?: string;
	readonly testId?: string;
}

/**
 * V15 conditional priority decision banner (e.g. Today cockpit `91px` warm amber ribbon):
 * verdict-first headline + concise supporting facts + single primary charcoal CTA on right.
 */
export function AlertRibbon({ verdict, subtitle, action, tone = "warn", className, testId }: AlertRibbonProps) {
	const toneClass =
		tone === "danger"
			? "border-b-(--status-danger-fg)/30 bg-(--status-danger-bg)"
			: tone === "accent"
				? "border-b-(--brand-accent)/25 bg-(--brand-accent-subtle)"
				: "border-b-(--status-warn-fg)/25 bg-(--status-warn-bg)";

	return (
		<section
			aria-label="优先决策提示"
			data-slot="alert-ribbon"
			data-testid={testId}
			className={cn(
				"flex shrink-0 flex-wrap items-center justify-between gap-4 border-b px-5 py-3.5",
				toneClass,
				className,
			)}
		>
			<div className="min-w-0 flex-1 space-y-1">
				<div className="ditto-verdict text-[20px] leading-snug text-(--text-primary)">{verdict}</div>
				{subtitle !== undefined && (
					<div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-(--text-secondary)">
						{subtitle}
					</div>
				)}
			</div>
			{action !== undefined && <div className="shrink-0">{action}</div>}
		</section>
	);
}
