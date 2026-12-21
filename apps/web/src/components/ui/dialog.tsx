"use client";

import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import type * as React from "react";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

function Dialog({ ...props }: React.ComponentProps<typeof BaseDialog.Root>) {
	return <BaseDialog.Root data-slot="dialog" {...props} />;
}

function DialogTrigger({ ...props }: React.ComponentProps<typeof BaseDialog.Trigger>) {
	return <BaseDialog.Trigger data-slot="dialog-trigger" {...props} />;
}

function DialogClose({
	className,
	children,
	"aria-label": ariaLabel = "Close",
	...props
}: React.ComponentProps<typeof BaseDialog.Close>) {
	return (
		<BaseDialog.Close
			data-slot="dialog-close"
			aria-label={ariaLabel}
			className={cn(
				"absolute top-4 right-4 flex h-8 w-8 items-center justify-center rounded-(--radius-md)",
				"text-(--color-foreground-tertiary) transition-colors",
				"hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)",
				"focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2",
				"disabled:pointer-events-none",
				className,
			)}
			{...props}
		>
			{children ?? <DittoIcon name="x" size={16} />}
		</BaseDialog.Close>
	);
}

function DialogPortal({ ...props }: React.ComponentProps<typeof BaseDialog.Portal>) {
	return <BaseDialog.Portal data-slot="dialog-portal" {...props} />;
}

function DialogOverlay({ className, ...props }: React.ComponentProps<typeof BaseDialog.Backdrop>) {
	return (
		<BaseDialog.Backdrop
			data-slot="dialog-overlay"
			className={cn(
				"fixed inset-0 z-50 bg-(--color-surface-overlay) opacity-[var(--opacity-overlay)] transition-opacity duration-150",
				"data-[ending-style]:opacity-0 data-[starting-style]:opacity-0",
				className,
			)}
			{...props}
		/>
	);
}

function DialogContent({ className, children, ...props }: React.ComponentProps<typeof BaseDialog.Popup>) {
	return (
		<DialogPortal>
			<DialogOverlay />
			<BaseDialog.Popup
				data-slot="dialog-content"
				className={cn(
					"fixed top-[50%] left-[50%] z-50 grid w-full max-w-lg translate-x-[-50%] translate-y-[-50%]",
					"gap-4 border border-(--color-border-subtle) bg-(--color-surface-3) p-6 shadow-lg",
					"rounded-(--radius-lg,4px)",
					"transition-all duration-150 data-[ending-style]:opacity-0 data-[starting-style]:opacity-0",
					className,
				)}
				{...props}
			>
				{children}
				<DialogClose aria-label="Close" />
			</BaseDialog.Popup>
		</DialogPortal>
	);
}

function DialogHeader({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
	return (
		<div
			data-slot="dialog-header"
			className={cn("flex flex-col space-y-1.5 text-center sm:text-left", className)}
			{...props}
		/>
	);
}

function DialogFooter({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
	return (
		<div
			data-slot="dialog-footer"
			className={cn("flex flex-col-reverse sm:flex-row sm:justify-end sm:space-x-2", className)}
			{...props}
		/>
	);
}

function DialogTitle({ className, ...props }: React.ComponentProps<typeof BaseDialog.Title>) {
	return (
		<BaseDialog.Title
			data-slot="dialog-title"
			className={cn("text-lg font-semibold leading-none text-(--color-foreground)", className)}
			{...props}
		/>
	);
}

function DialogDescription({ className, ...props }: React.ComponentProps<typeof BaseDialog.Description>) {
	return (
		<BaseDialog.Description
			data-slot="dialog-description"
			className={cn("text-sm text-(--color-foreground-secondary)", className)}
			{...props}
		/>
	);
}

export {
	Dialog,
	DialogClose,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogOverlay,
	DialogPortal,
	DialogTitle,
	DialogTrigger,
};
