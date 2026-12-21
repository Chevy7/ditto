import { Combobox as BaseCombobox } from "@base-ui/react/combobox";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

export interface ComboboxOption<T extends string = string> {
	readonly value: T;
	readonly label: string;
	readonly meta?: string;
	readonly keywords?: readonly string[];
}

export interface ComboboxProps<T extends string = string> {
	readonly options: readonly ComboboxOption<T>[];
	readonly value: T | null;
	readonly onValueChange: (value: T | null) => void;
	readonly onInputValueChange?: (query: string) => void;
	readonly placeholder?: string;
	readonly emptyText?: string;
	readonly ariaLabel: string;
	readonly testId?: string;
	readonly disabled?: boolean;
	readonly className?: string;
}

/**
 * V15 Combobox built on `@base-ui/react/combobox` with `Positioner` overflow escape,
 * automatic active-option scroll-into-view, and strict keyboard focus ring.
 */
export function Combobox<T extends string = string>({
	options,
	value,
	onValueChange,
	onInputValueChange,
	placeholder = "搜索或选择…",
	emptyText = "无匹配项",
	ariaLabel,
	testId,
	disabled = false,
	className,
}: ComboboxProps<T>) {
	const selectedItem = options.find((opt) => opt.value === value) ?? null;

	return (
		<BaseCombobox.Root<ComboboxOption<T>>
			items={options as ComboboxOption<T>[]}
			value={selectedItem}
			disabled={disabled}
			itemToStringLabel={(item) => item?.label ?? ""}
			itemToStringValue={(item) => item?.value ?? ""}
			onValueChange={(item) => onValueChange(item ? item.value : null)}
			onInputValueChange={(nextQuery) => onInputValueChange?.(nextQuery)}
		>
			<div
				data-slot="combobox"
				className={cn(
					"inline-flex h-7 items-center gap-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2 focus-within:border-(--border-focus)",
					className,
				)}
			>
				<DittoIcon name="search" size={13} className="shrink-0 text-(--text-tertiary)" />
				<BaseCombobox.Input
					aria-label={ariaLabel}
					data-testid={testId}
					placeholder={placeholder}
					className="min-w-0 flex-1 bg-transparent text-xs text-(--text-primary) placeholder:text-(--text-tertiary) focus:outline-none"
				/>
				<BaseCombobox.Trigger
					aria-label={`展开 ${ariaLabel}`}
					className="inline-flex shrink-0 items-center justify-center text-(--text-tertiary) hover:text-(--text-primary)"
				>
					<DittoIcon name="caret-down" size={12} />
				</BaseCombobox.Trigger>
			</div>

			<BaseCombobox.Portal>
				<BaseCombobox.Positioner
					side="bottom"
					align="start"
					sideOffset={4}
					collisionPadding={8}
					className="z-(--z-popover)"
				>
					<BaseCombobox.Popup
						data-slot="combobox-content"
						className="max-h-64 min-w-56 overflow-y-auto rounded-(--radius-4) border border-(--border-strong) bg-(--surface-overlay) py-1 text-xs shadow-(--interaction-popover-shadow) focus:outline-none"
					>
						<BaseCombobox.Empty className="px-3 py-2 text-center text-xs text-(--text-tertiary)">
							{emptyText}
						</BaseCombobox.Empty>
						<BaseCombobox.List>
							{(item: ComboboxOption<T>) => (
								<BaseCombobox.Item
									key={item.value}
									value={item}
									className="flex cursor-pointer items-center justify-between gap-2 px-3 py-1.5 text-left text-xs text-(--text-primary) outline-none data-[highlighted]:bg-(--interaction-hover-subtle-bg) data-[selected]:bg-(--interaction-selected-bg)"
								>
									<span className="truncate font-medium">{item.label}</span>
									{item.meta && <span className="shrink-0 font-data text-xs text-(--text-tertiary)">{item.meta}</span>}
								</BaseCombobox.Item>
							)}
						</BaseCombobox.List>
					</BaseCombobox.Popup>
				</BaseCombobox.Positioner>
			</BaseCombobox.Portal>
		</BaseCombobox.Root>
	);
}
