"use client";

import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import { cva, type VariantProps } from "class-variance-authority";
import type * as React from "react";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

const sheetVariants = cva(
	"fixed z-50 gap-4 border border-(--color-border-subtle) bg-(--color-surface-3) shadow-lg transition ease-in-out",
	{
		variants: {
			side: {
				top: "inset-x-0 top-0 border-b",
				bottom: "inset-x-0 bottom-0 border-t",
				left: "inset-y-0 left-0 h-full w-full max-w-full border-r sm:w-(--width-drawer) sm:max-w-(--width-drawer)",
				right: "inset-y-0 right-0 h-full w-full max-w-full border-l sm:w-(--width-drawer) sm:max-w-(--width-drawer)",
			},
		},
		defaultVariants: {
			side: "right",
		},
	},
);

function Sheet({ ...props }: React.ComponentProps<typeof BaseDialog.Root>) {
	return <BaseDialog.Root data-slot="sheet" {...props} />;
}

function SheetTrigger({ ...props }: React.ComponentProps<typeof BaseDialog.Trigger>) {
	return <BaseDialog.Trigger data-slot="sheet-trigger" {...props} />;
}

function SheetClose({
	className,
	children,
	"aria-label": ariaLabel = "Close",
	...props
}: React.ComponentProps<typeof BaseDialog.Close>) {
	return (
		<BaseDialog.Close
			data-slot="sheet-close"
			aria-label={ariaLabel}
			className={cn(
				"absolute top-4 right-4 flex h-8 w-8 items-center justify-center rounded-(--radius-md)",
				"text-(--color-foreground-tertiary) transition-colors",
				"hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)",
				"focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2",
				className,
			)}
			{...props}
		>
			{children ?? <DittoIcon name="x" size={16} />}
		</BaseDialog.Close>
	);
}

function SheetPortal({ ...props }: React.ComponentProps<typeof BaseDialog.Portal>) {
	return <BaseDialog.Portal data-slot="sheet-portal" {...props} />;
}

function SheetOverlay({ className, ...props }: React.ComponentProps<typeof BaseDialog.Backdrop>) {
	return (
		<BaseDialog.Backdrop
			data-slot="sheet-overlay"
			className={cn(
				"fixed inset-0 z-50 bg-(--color-surface-overlay) opacity-[var(--opacity-overlay)] transition-opacity duration-150",
				"data-[ending-style]:opacity-0 data-[starting-style]:opacity-0",
				className,
			)}
			{...props}
		/>
	);
}

interface SheetContentProps extends React.ComponentProps<typeof BaseDialog.Popup>, VariantProps<typeof sheetVariants> {
	readonly showClose?: boolean;
}

function SheetContent({ side = "right", className, children, showClose = true, ...props }: SheetContentProps) {
	return (
		<SheetPortal>
			<SheetOverlay />
			<BaseDialog.Popup
				data-slot="sheet-content"
				data-side={side}
				className={cn(sheetVariants({ side }), "flex flex-col duration-150", className)}
				{...props}
			>
				{children}
				{showClose && <SheetClose aria-label="Close" />}
			</BaseDialog.Popup>
		</SheetPortal>
	);
}

function SheetHeader({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
	return (
		<div
			data-slot="sheet-header"
			className={cn("flex flex-col space-y-2 text-center sm:text-left", className)}
			{...props}
		/>
	);
}

function SheetFooter({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
	return (
		<div
			data-slot="sheet-footer"
			className={cn("flex flex-col-reverse sm:flex-row sm:justify-end sm:space-x-2", className)}
			{...props}
		/>
	);
}

function SheetTitle({ className, ...props }: React.ComponentProps<typeof BaseDialog.Title>) {
	return (
		<BaseDialog.Title
			data-slot="sheet-title"
			className={cn("text-lg font-semibold leading-none text-(--color-foreground)", className)}
			{...props}
		/>
	);
}

function SheetDescription({ className, ...props }: React.ComponentProps<typeof BaseDialog.Description>) {
	return (
		<BaseDialog.Description
			data-slot="sheet-description"
			className={cn("text-sm text-(--color-foreground-secondary)", className)}
			{...props}
		/>
	);
}

export {
	Sheet,
	SheetClose,
	SheetContent,
	SheetDescription,
	SheetFooter,
	SheetHeader,
	SheetOverlay,
	SheetPortal,
	SheetTitle,
	SheetTrigger,
	sheetVariants,
};
