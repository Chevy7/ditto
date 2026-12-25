import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export interface SegmentedOption<T extends string> {
	readonly value: T;
	readonly label: ReactNode;
	readonly badge?: ReactNode;
	readonly disabled?: boolean;
	readonly testId?: string;
	readonly title?: string;
}

export interface SegmentedControlProps<T extends string> {
	readonly options: readonly SegmentedOption<T>[];
	readonly value: T;
	readonly onValueChange: (value: T) => void;
	readonly ariaLabel: string;
	readonly size?: "xs" | "sm";
	readonly className?: string;
	readonly testId?: string;
}

/**
 * V15 hairline segmented control (`2px` precision radius, crisp active contrast,
 * zero rounded-pill clutter, keyboard accessible).
 */
export function SegmentedControl<T extends string>({
	options,
	value,
	onValueChange,
	ariaLabel,
	size = "sm",
	className,
	testId,
}: SegmentedControlProps<T>) {
	return (
		<fieldset
			aria-label={ariaLabel}
			data-slot="segmented-control"
			data-testid={testId}
			className={cn(
				"m-0 inline-flex shrink-0 items-center rounded-(--radius-3) border border-(--border-default) bg-(--surface-canvas) p-0.5",
				className,
			)}
		>
			{options.map((opt) => {
				const active = opt.value === value;
				return (
					<button
						key={opt.value}
						type="button"
						disabled={opt.disabled}
						aria-pressed={active}
						data-active={active ? "true" : undefined}
						data-testid={opt.testId}
						title={opt.title}
						onClick={() => onValueChange(opt.value)}
						className={cn(
							"inline-flex items-center justify-center gap-1 rounded-(--radius-2) font-medium whitespace-nowrap transition-colors",
							"focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-1",
							"disabled:pointer-events-none disabled:opacity-45",
							size === "xs" ? "h-6 px-2 text-xs" : "h-7 px-2.5 text-sm",
							active
								? "bg-(--surface-panel-base) text-(--text-primary) shadow-xs"
								: "text-(--text-secondary) hover:text-(--text-primary)",
						)}
					>
						<span>{opt.label}</span>
						{opt.badge !== undefined && (
							<span className="font-tabular text-xs text-(--text-tertiary)">{opt.badge}</span>
						)}
					</button>
				);
			})}
		</fieldset>
	);
}
