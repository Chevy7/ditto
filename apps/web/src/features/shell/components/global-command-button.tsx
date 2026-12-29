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
			className="flex h-7 w-[174px] shrink-0 max-xl:w-8 max-xl:justify-center items-center justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs text-(--text-tertiary) transition-colors duration-(--duration-fast) ease-(--ease-detent) hover:border-(--border-strong) hover:text-(--text-primary)"
		>
			<span className="flex min-w-0 items-center gap-1.5 truncate">
				<svg width={13} height={13} viewBox="0 0 20 20" fill="none" aria-hidden="true" className="shrink-0">
					<circle cx="9" cy="9" r="5.5" stroke="currentColor" strokeWidth={2} />
					<path d="M13 13l4 4" stroke="currentColor" strokeWidth={2} strokeLinecap="round" />
				</svg>
				<span className="truncate max-xl:sr-only">搜索标的 / 命令</span>
			</span>
			<kbd className="inline-flex h-[18px] shrink-0 items-center rounded-(--radius-2) bg-(--surface-well) px-1.5 font-data text-meta text-(--text-secondary) max-xl:hidden">
				⌘K
			</kbd>
		</button>
	);
}
