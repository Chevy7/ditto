import { Popover as BasePopover } from "@base-ui/react/popover";
import type * as React from "react";
import { cn } from "@/lib/utils";

function Popover({ ...props }: React.ComponentProps<typeof BasePopover.Root>) {
	return <BasePopover.Root data-slot="popover" {...props} />;
}

function PopoverTrigger({ ...props }: React.ComponentProps<typeof BasePopover.Trigger>) {
	return <BasePopover.Trigger data-slot="popover-trigger" {...props} />;
}

function PopoverClose({ ...props }: React.ComponentProps<typeof BasePopover.Close>) {
	return <BasePopover.Close data-slot="popover-close" {...props} />;
}

interface PopoverContentProps extends React.ComponentProps<typeof BasePopover.Popup> {
	readonly side?: React.ComponentProps<typeof BasePopover.Positioner>["side"];
	readonly align?: React.ComponentProps<typeof BasePopover.Positioner>["align"];
	readonly sideOffset?: number;
	readonly collisionPadding?: number;
}

function PopoverContent({
	className,
	side = "bottom",
	align = "end",
	sideOffset = 6,
	collisionPadding = 12,
	children,
	...props
}: PopoverContentProps) {
	return (
		<BasePopover.Portal>
			<BasePopover.Positioner
				side={side}
				align={align}
				sideOffset={sideOffset}
				collisionPadding={collisionPadding}
				className="z-(--z-popover)"
			>
				<BasePopover.Popup
					data-slot="popover-content"
					className={cn(
						"max-w-[calc(100vw-24px)] rounded-(--radius-4) border border-(--border-strong) bg-(--surface-overlay) p-3 text-xs text-(--text-primary) shadow-(--interaction-popover-shadow) focus:outline-none",
						"transition-opacity duration-150 data-[ending-style]:opacity-0 data-[starting-style]:opacity-0",
						className,
					)}
					{...props}
				>
					{children}
				</BasePopover.Popup>
			</BasePopover.Positioner>
		</BasePopover.Portal>
	);
}

export { Popover, PopoverClose, PopoverContent, PopoverTrigger };
