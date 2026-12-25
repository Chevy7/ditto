import { NumberField as BaseNumberField } from "@base-ui/react/number-field";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

export type QuantNumberPreset = "lot" | "equity-price" | "etf-price" | "percent" | "custom";

const PRESET_STEPS: Record<
	Exclude<QuantNumberPreset, "custom">,
	{ readonly step: number; readonly largeStep: number }
> = {
	lot: { step: 100, largeStep: 1000 },
	"equity-price": { step: 0.01, largeStep: 0.1 },
	"etf-price": { step: 0.001, largeStep: 0.01 },
	percent: { step: 0.1, largeStep: 1 },
};

export interface QuantNumberFieldProps {
	readonly value: number | null;
	readonly onValueChange: (value: number | null) => void;
	readonly preset?: QuantNumberPreset;
	readonly step?: number;
	readonly largeStep?: number;
	readonly min?: number;
	readonly max?: number;
	readonly disabled?: boolean;
	readonly breach?: boolean;
	readonly suffix?: string;
	readonly id?: string;
	readonly ariaLabel: string;
	readonly testId?: string;
	readonly showSteppers?: boolean;
	readonly className?: string;
	readonly inputClassName?: string;
	readonly placeholder?: string;
	readonly formatOptions?: Intl.NumberFormatOptions;
}

/**
 * V15 quantitative numeric field powered by `@base-ui/react/number-field`:
 * - Supports A-share 100-share lots, `0.01` stock tick, `0.001` ETF tick
 * - `Shift + ↑/↓` applies 10× step (`largeStep`)
 * - Uses `Geist Mono` (`font-data`) and surfaces warning amber chrome on budget breach
 */
export function QuantNumberField({
	value,
	onValueChange,
	preset = "custom",
	step,
	largeStep,
	min,
	max,
	disabled = false,
	breach = false,
	suffix,
	id,
	ariaLabel,
	testId,
	showSteppers = true,
	className,
	inputClassName,
	placeholder,
	formatOptions,
}: QuantNumberFieldProps) {
	const presetCfg = preset === "custom" ? { step: 1, largeStep: 10 } : PRESET_STEPS[preset];
	const resolvedStep = step ?? presetCfg.step;
	const resolvedLargeStep = largeStep ?? resolvedStep * 10;

	return (
		<BaseNumberField.Root
			value={value}
			onValueChange={(next) => onValueChange(next)}
			step={resolvedStep}
			largeStep={resolvedLargeStep}
			min={min}
			max={max}
			disabled={disabled}
			format={formatOptions}
			className={cn("inline-flex items-center", className)}
		>
			<BaseNumberField.Group
				data-slot="quant-number-field"
				data-breach={breach ? "true" : undefined}
				className={cn(
					"inline-flex h-7 items-center overflow-hidden rounded-(--radius-3) border bg-(--surface-panel-base) transition-[border-color]",
					breach
						? "border-(--status-warn-fg) bg-(--status-warn-bg)"
						: "border-(--border-default) focus-within:border-(--border-focus)",
					disabled && "opacity-50",
				)}
			>
				{showSteppers && (
					<BaseNumberField.Decrement
						aria-label={`减少 ${ariaLabel}`}
						className="inline-flex h-full w-6 shrink-0 items-center justify-center border-r border-(--border-subtle) text-(--text-tertiary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					>
						<DittoIcon name="minus" size={12} />
					</BaseNumberField.Decrement>
				)}
				<BaseNumberField.Input
					id={id}
					aria-label={ariaLabel}
					data-testid={testId}
					placeholder={placeholder}
					className={cn(
						"h-full w-24 min-w-0 bg-transparent px-2 text-right font-data text-sm text-(--text-primary) focus:outline-none",
						breach && "text-(--status-warn-fg) font-semibold",
						inputClassName,
					)}
				/>
				{suffix && <span className="pr-1.5 text-sm text-(--text-tertiary) select-none">{suffix}</span>}
				{showSteppers && (
					<BaseNumberField.Increment
						aria-label={`增加 ${ariaLabel}`}
						className="inline-flex h-full w-6 shrink-0 items-center justify-center border-l border-(--border-subtle) text-(--text-tertiary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					>
						<DittoIcon name="plus" size={12} />
					</BaseNumberField.Increment>
				)}
			</BaseNumberField.Group>
		</BaseNumberField.Root>
	);
}
