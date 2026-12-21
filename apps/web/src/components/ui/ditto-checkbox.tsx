import { Checkbox as BaseCheckbox } from "@base-ui/react/checkbox";
import type * as React from "react";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

export interface DittoCheckboxProps {
	readonly checked: boolean;
	readonly onCheckedChange: (checked: boolean) => void;
	readonly indeterminate?: boolean;
	readonly disabled?: boolean;
	readonly id?: string;
	readonly ariaLabel?: string;
	readonly label?: React.ReactNode;
	readonly testId?: string;
	readonly className?: string;
}

/**
 * V15 hairline checkbox (`14×14px`, `2px` radius, `1px` `--border-strong`) powered by `@base-ui/react/checkbox`.
 * Permanently eliminates browser-native bright-blue `<input type="checkbox">`.
 */
export function DittoCheckbox({
	checked,
	onCheckedChange,
	indeterminate = false,
	disabled = false,
	id,
	ariaLabel,
	label,
	testId,
	className,
}: DittoCheckboxProps) {
	const box = (
		<BaseCheckbox.Root
			id={id}
			checked={checked}
			indeterminate={indeterminate}
			disabled={disabled}
			aria-label={ariaLabel}
			data-slot="ditto-checkbox"
			data-testid={testId}
			onCheckedChange={(next) => onCheckedChange(Boolean(next))}
			className={cn(
				"inline-flex size-3.5 shrink-0 items-center justify-center rounded-(--radius-2) border border-(--border-strong) bg-(--surface-panel-base) text-(--action-primary-fg) transition-colors",
				"data-[checked]:border-(--action-primary-bg) data-[checked]:bg-(--action-primary-bg)",
				"data-[indeterminate]:border-(--brand-accent) data-[indeterminate]:bg-(--brand-accent)",
				"hover:border-(--text-secondary) focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2",
				"disabled:pointer-events-none disabled:opacity-45",
				className,
			)}
		>
			<BaseCheckbox.Indicator className="inline-flex items-center justify-center">
				<DittoIcon name={indeterminate ? "minus" : "check"} size={11} weight="bold" />
			</BaseCheckbox.Indicator>
		</BaseCheckbox.Root>
	);

	if (label !== undefined) {
		return (
			<span
				className={cn(
					"inline-flex items-center gap-2 text-xs text-(--text-primary) select-none",
					disabled && "opacity-50",
				)}
			>
				{box}
				<button
					type="button"
					tabIndex={-1}
					disabled={disabled}
					onClick={() => {
						if (!disabled) onCheckedChange(!checked);
					}}
					className="m-0 border-0 bg-transparent p-0 text-left text-xs text-inherit disabled:cursor-not-allowed"
				>
					{label}
				</button>
			</span>
		);
	}

	return box;
}
