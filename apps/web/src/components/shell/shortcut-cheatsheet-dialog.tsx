import { Dialog as DialogPrimitive } from "radix-ui";
import { useEffect, useRef } from "react";
import { SHORTCUT_GROUPS, type ShortcutGroup } from "@/lib/keyboard-registry";

export interface ShortcutCheatsheetDialogProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly groups?: readonly ShortcutGroup[];
}

export function ShortcutCheatsheetDialog({
	open,
	onOpenChange,
	groups = SHORTCUT_GROUPS,
}: ShortcutCheatsheetDialogProps) {
	const closeButtonRef = useRef<HTMLButtonElement | null>(null);
	const returnFocusRef = useRef<HTMLElement | null>(null);

	useEffect(() => {
		if (open) {
			returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
			requestAnimationFrame(() => {
				closeButtonRef.current?.focus();
			});
		} else if (returnFocusRef.current) {
			const previous = returnFocusRef.current;
			returnFocusRef.current = null;
			if (previous.isConnected) {
				previous.focus();
			}
		}
	}, [open]);

	if (!open) return null;

	return (
		<DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
			<DialogPrimitive.Portal>
				<DialogPrimitive.Overlay
					data-slot="shortcut-cheatsheet-backdrop"
					className="fixed inset-0 z-(--z-modal) bg-(--surface-modal-backdrop)"
				/>
				<DialogPrimitive.Content
					aria-label="快捷键速查"
					data-testid="shortcut-cheatsheet-dialog"
					onOpenAutoFocus={(event) => {
						event.preventDefault();
						closeButtonRef.current?.focus();
					}}
					onCloseAutoFocus={(event) => {
						event.preventDefault();
						const previous = returnFocusRef.current;
						if (previous?.isConnected) {
							previous.focus();
						}
					}}
					onEscapeKeyDown={(event) => {
						event.stopPropagation();
					}}
					className="fixed top-1/2 left-1/2 z-(--z-modal) flex max-h-[85vh] w-[calc(100%-2rem)] max-w-2xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-(--radius-card) border border-(--color-border-strong) bg-(--color-surface-modal) shadow-(--interaction-popover-shadow) focus:outline-none"
				>
					<div className="flex items-center justify-between border-b border-(--color-border) px-4 py-3">
						<div>
							<DialogPrimitive.Title className="text-base font-semibold text-(--color-foreground)">
								全站快捷键速查
							</DialogPrimitive.Title>
							<DialogPrimitive.Description className="text-xs text-(--color-foreground-tertiary)">
								输入框聚焦时自动抑制单键快捷键，保留 ⌘K / ⌘Enter / Esc
							</DialogPrimitive.Description>
						</div>
						<button
							ref={closeButtonRef}
							type="button"
							aria-label="关闭快捷键速查"
							data-testid="shortcut-cheatsheet-close"
							onClick={() => onOpenChange(false)}
							className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
						>
							关闭 (Esc)
						</button>
					</div>

					<div className="grid grid-cols-1 gap-4 overflow-y-auto p-4 md:grid-cols-2">
						{groups.map((group) => (
							<section
								key={group.title}
								aria-label={group.title}
								className="rounded-md border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
							>
								<h3 className="mb-2 text-xs font-semibold text-(--color-foreground-secondary)">{group.title}</h3>
								<ul className="space-y-1.5">
									{group.items.map((item) => (
										<li
											key={`${group.title}-${item.label}`}
											className="flex items-center justify-between gap-2 text-xs"
										>
											<span className="text-(--color-foreground-secondary)">{item.label}</span>
											<span className="flex shrink-0 items-center gap-1">
												{item.keys.map((keyLabel) => (
													<kbd
														key={keyLabel}
														className="rounded border border-(--color-border) bg-(--color-surface-2) px-1.5 py-0.5 font-data text-xs text-(--color-foreground)"
													>
														{keyLabel}
													</kbd>
												))}
											</span>
										</li>
									))}
								</ul>
							</section>
						))}
					</div>
				</DialogPrimitive.Content>
			</DialogPrimitive.Portal>
		</DialogPrimitive.Root>
	);
}
