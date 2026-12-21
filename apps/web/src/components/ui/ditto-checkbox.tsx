import { Checkbox as BaseCheckbox } from "@base-ui/react/checkbox";
import type { MouseEventHandler, ReactNode } from "react";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

export interface DittoCheckboxProps {
	readonly checked: boolean;
	readonly onCheckedChange: (checked: boolean) => void;
	readonly indeterminate?: boolean;
	readonly disabled?: boolean;
	readonly id?: string;
	readonly ariaLabel?: string;
	readonly title?: string | undefined;
	readonly label?: ReactNode;
	readonly testId?: string;
	readonly className?: string;
	readonly onClick?: MouseEventHandler<HTMLElement>;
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
	title,
	label,
	testId,
	className,
	onClick,
}: DittoCheckboxProps) {
	const resolvedAriaLabel = ariaLabel ?? (typeof label === "string" ? label : undefined);

	if (label !== undefined) {
		return (
			<BaseCheckbox.Root
				id={id}
				checked={checked}
				indeterminate={indeterminate}
				disabled={disabled}
				aria-label={resolvedAriaLabel}
				title={title}
				data-slot="ditto-checkbox"
				data-testid={testId}
				onClick={onClick}
				onCheckedChange={(next) => onCheckedChange(Boolean(next))}
				className={cn(
					"group inline-flex items-center gap-2 text-xs text-(--text-primary) select-none focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2",
					disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer",
					className,
				)}
			>
				<span
					aria-hidden="true"
					className={cn(
						"inline-flex size-3.5 shrink-0 items-center justify-center rounded-(--radius-2) border border-(--border-strong) bg-(--surface-panel-base) text-(--action-primary-fg) transition-colors",
						"group-data-[checked]:border-(--action-primary-bg) group-data-[checked]:bg-(--action-primary-bg)",
						"group-data-[indeterminate]:border-(--brand-accent) group-data-[indeterminate]:bg-(--brand-accent)",
						"group-hover:border-(--text-secondary)",
					)}
				>
					<BaseCheckbox.Indicator className="inline-flex items-center justify-center">
						<DittoIcon name={indeterminate ? "minus" : "check"} size={11} weight="bold" />
					</BaseCheckbox.Indicator>
				</span>
				<span>{label}</span>
			</BaseCheckbox.Root>
		);
	}

	return (
		<BaseCheckbox.Root
			id={id}
			checked={checked}
			indeterminate={indeterminate}
			disabled={disabled}
			aria-label={resolvedAriaLabel}
			title={title}
			data-slot="ditto-checkbox"
			data-testid={testId}
			onClick={onClick}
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
}
