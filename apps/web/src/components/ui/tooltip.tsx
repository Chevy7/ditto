import { Tooltip as BaseTooltip } from "@base-ui/react/tooltip";
import type * as React from "react";
import { cn } from "@/lib/utils";

function TooltipProvider({
	delay = 350,
	closeDelay = 80,
	...props
}: React.ComponentProps<typeof BaseTooltip.Provider>) {
	return <BaseTooltip.Provider delay={delay} closeDelay={closeDelay} {...props} />;
}

function Tooltip({ ...props }: React.ComponentProps<typeof BaseTooltip.Root>) {
	return <BaseTooltip.Root data-slot="tooltip" {...props} />;
}

function TooltipTrigger({ ...props }: React.ComponentProps<typeof BaseTooltip.Trigger>) {
	return <BaseTooltip.Trigger data-slot="tooltip-trigger" {...props} />;
}

interface TooltipContentProps extends React.ComponentProps<typeof BaseTooltip.Popup> {
	readonly side?: React.ComponentProps<typeof BaseTooltip.Positioner>["side"];
	readonly align?: React.ComponentProps<typeof BaseTooltip.Positioner>["align"];
	readonly sideOffset?: number;
}

function TooltipContent({
	className,
	side = "top",
	align = "center",
	sideOffset = 6,
	children,
	...props
}: TooltipContentProps) {
	return (
		<BaseTooltip.Portal>
			<BaseTooltip.Positioner
				side={side}
				align={align}
				sideOffset={sideOffset}
				collisionPadding={8}
				className="z-(--z-popover)"
			>
				<BaseTooltip.Popup
					data-slot="tooltip-content"
					className={cn(
						"max-w-xs rounded-(--radius-3) border border-(--border-strong) bg-(--surface-overlay) px-2.5 py-1.5 text-xs text-(--text-primary) shadow-(--interaction-popover-shadow)",
						"transition-opacity duration-100 data-[ending-style]:opacity-0 data-[starting-style]:opacity-0",
						className,
					)}
					{...props}
				>
					{children}
				</BaseTooltip.Popup>
			</BaseTooltip.Positioner>
		</BaseTooltip.Portal>
	);
}

export { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger };
