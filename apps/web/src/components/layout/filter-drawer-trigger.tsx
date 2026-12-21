import type { ButtonHTMLAttributes, ReactNode } from "react";
import { DittoIcon, type DittoIconName } from "@/components/ui/ditto-icon";
import { cn } from "@/lib/utils";

export interface FilterDrawerTriggerProps extends ButtonHTMLAttributes<HTMLButtonElement> {
	readonly label: ReactNode;
	readonly count?: number;
	readonly active?: boolean;
	readonly icon?: DittoIconName;
	readonly testId?: string;
}

/**
 * Compact V15 progressive-disclosure trigger pill for filter/mask/recompute drawers and popovers.
 */
export function FilterDrawerTrigger({
	label,
	count,
	active = false,
	icon = "sliders",
	testId,
	className,
	...props
}: FilterDrawerTriggerProps) {
	return (
		<button
			type="button"
			data-slot="filter-drawer-trigger"
			data-testid={testId}
			aria-expanded={active}
			className={cn(
				"inline-flex h-7 shrink-0 items-center gap-1.5 rounded-(--radius-3) border px-2.5 text-xs font-medium whitespace-nowrap transition-colors",
				"focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2",
				active
					? "border-(--brand-accent) bg-(--interaction-selected-bg) text-(--text-primary)"
					: "border-(--border-default) bg-(--surface-panel-base) text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)",
				className,
			)}
			{...props}
		>
			<DittoIcon name={icon} size={13} className="text-(--text-tertiary)" />
			<span>{label}</span>
			{count !== undefined && count > 0 && (
				<span className="font-tabular text-xs text-(--brand-accent)">({count})</span>
			)}
			<DittoIcon
				name="caret-down"
				size={11}
				className={cn("text-(--text-tertiary) transition-transform duration-150", active && "rotate-180")}
			/>
		</button>
	);
}
