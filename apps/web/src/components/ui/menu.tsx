import { Menu as BaseMenu } from "@base-ui/react/menu";
import type * as React from "react";
import { cn } from "@/lib/utils";

function Menu({ ...props }: React.ComponentProps<typeof BaseMenu.Root>) {
	return <BaseMenu.Root data-slot="menu" {...props} />;
}

function MenuTrigger({ ...props }: React.ComponentProps<typeof BaseMenu.Trigger>) {
	return <BaseMenu.Trigger data-slot="menu-trigger" {...props} />;
}

interface MenuContentProps extends React.ComponentProps<typeof BaseMenu.Popup> {
	readonly side?: React.ComponentProps<typeof BaseMenu.Positioner>["side"];
	readonly align?: React.ComponentProps<typeof BaseMenu.Positioner>["align"];
	readonly sideOffset?: number;
}

function MenuContent({
	className,
	side = "bottom",
	align = "end",
	sideOffset = 4,
	children,
	...props
}: MenuContentProps) {
	return (
		<BaseMenu.Portal>
			<BaseMenu.Positioner
				side={side}
				align={align}
				sideOffset={sideOffset}
				collisionPadding={10}
				className="z-(--z-popover)"
			>
				<BaseMenu.Popup
					data-slot="menu-content"
					className={cn(
						"min-w-44 overflow-hidden rounded-(--radius-4) border border-(--border-strong) bg-(--surface-overlay) py-1 text-xs text-(--text-primary) shadow-(--interaction-popover-shadow) focus:outline-none",
						className,
					)}
					{...props}
				>
					{children}
				</BaseMenu.Popup>
			</BaseMenu.Positioner>
		</BaseMenu.Portal>
	);
}

function MenuItem({ className, ...props }: React.ComponentProps<typeof BaseMenu.Item>) {
	return (
		<BaseMenu.Item
			data-slot="menu-item"
			className={cn(
				"flex w-full cursor-pointer items-center justify-between gap-2 px-3 py-1.5 text-left text-xs text-(--text-primary) outline-none transition-colors select-none",
				"data-[highlighted]:bg-(--interaction-hover-subtle-bg) data-[disabled]:pointer-events-none data-[disabled]:opacity-45",
				className,
			)}
			{...props}
		/>
	);
}

function MenuSeparator({ className, ...props }: React.ComponentProps<typeof BaseMenu.Separator>) {
	return (
		<BaseMenu.Separator
			data-slot="menu-separator"
			className={cn("my-1 h-px bg-(--border-subtle)", className)}
			{...props}
		/>
	);
}

export { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger };
