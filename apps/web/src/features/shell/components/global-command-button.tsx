interface GlobalCommandButtonProps {
	readonly onOpenCommand?: (() => void) | undefined;
}

export function GlobalCommandButton({ onOpenCommand }: GlobalCommandButtonProps) {
	return (
		<button
			type="button"
			aria-label="打开全局命令"
			title="打开全局命令面板 (⌘K)"
			data-search-scope="global"
			data-shell-utility="command"
			onClick={onOpenCommand}
			className="flex h-7 items-center gap-1.5 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 text-xs text-(--color-foreground-secondary) transition-colors hover:border-(--color-border) hover:text-(--color-foreground)"
		>
			<svg width={14} height={14} viewBox="0 0 20 20" fill="none" aria-hidden="true">
				<circle cx="9" cy="9" r="5.5" stroke="currentColor" strokeWidth={2} />
				<path d="M13 13l4 4" stroke="currentColor" strokeWidth={2} strokeLinecap="round" />
			</svg>
			<span className="hidden sm:inline">命令</span>
			<kbd className="rounded-(--radius-2) border border-(--color-border-subtle) bg-(--color-surface-muted) px-1 font-data text-xs text-(--color-foreground-tertiary)">
				⌘K
			</kbd>
		</button>
	);
}
