import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export interface HairlineBandProps {
	readonly children: ReactNode;
	readonly className?: string;
	readonly testId?: string;
}

/**
 * V15 seamless 1px hairline metric/figure strip (`border-b border-(--border-subtle)`),
 * zero outer margin, zero rounded card chrome.
 */
export function HairlineBand({ children, className, testId }: HairlineBandProps) {
	return (
		<div
			data-slot="hairline-band"
			data-testid={testId}
			className={cn(
				"hairline-band grid shrink-0 divide-x divide-(--border-subtle) border-b border-(--border-subtle) bg-(--surface-panel-base)",
				className,
			)}
		>
			{children}
		</div>
	);
}

export interface HairlineBandCellProps {
	readonly label?: ReactNode;
	readonly meta?: ReactNode;
	readonly children: ReactNode;
	readonly className?: string;
	readonly testId?: string;
}

export function HairlineBandCell({ label, meta, children, className, testId }: HairlineBandCellProps) {
	return (
		<div
			data-slot="hairline-band-cell"
			data-testid={testId}
			className={cn("flex min-w-0 flex-col justify-between gap-1 px-4 py-3", className)}
		>
			{label !== undefined && (
				<div className="flex items-center justify-between gap-2 text-xs text-(--text-tertiary)">
					<span className="truncate">{label}</span>
					{meta !== undefined && <span className="shrink-0 font-tabular text-xs text-(--text-tertiary)">{meta}</span>}
				</div>
			)}
			{children}
		</div>
	);
}
