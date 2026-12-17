import { useEffect, useRef, useState } from "react";
import type { Density, MarketRegion, Theme } from "../hooks/use-ui-preferences";
import { useUIPreferences } from "../hooks/use-ui-preferences";

const densityOptions: readonly { readonly value: Density; readonly label: string }[] = [
	{ value: "ultra-compact", label: "极密" },
	{ value: "compact", label: "紧凑" },
	{ value: "standard", label: "标准" },
	{ value: "relaxed", label: "宽松" },
];

const themeOptions: readonly { readonly value: Theme; readonly label: string }[] = [
	{ value: "mist", label: "冰川银雾" },
	{ value: "carbon", label: "纯炭" },
];

const marketRegionOptions: readonly { readonly value: MarketRegion; readonly label: string }[] = [
	{ value: "cn", label: "A 股红涨" },
	{ value: "intl", label: "国际绿涨" },
];

export function ViewPreferencesMenu() {
	const [open, setOpen] = useState(false);
	const containerRef = useRef<HTMLDivElement>(null);
	const triggerRef = useRef<HTMLButtonElement>(null);
	const theme = useUIPreferences((state) => state.theme);
	const density = useUIPreferences((state) => state.density);
	const marketRegion = useUIPreferences((state) => state.marketRegion);
	const setTheme = useUIPreferences((state) => state.setTheme);
	const setDensity = useUIPreferences((state) => state.setDensity);
	const setMarketRegion = useUIPreferences((state) => state.setMarketRegion);

	useEffect(() => {
		if (!open) return;
		function handleKeyDown(event: KeyboardEvent): void {
			if (event.key === "Escape") {
				event.stopPropagation();
				setOpen(false);
				triggerRef.current?.focus();
			}
		}
		function handlePointerDown(event: MouseEvent): void {
			if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
				setOpen(false);
			}
		}
		document.addEventListener("keydown", handleKeyDown);
		document.addEventListener("mousedown", handlePointerDown);
		return () => {
			document.removeEventListener("keydown", handleKeyDown);
			document.removeEventListener("mousedown", handlePointerDown);
		};
	}, [open]);

	return (
		<div ref={containerRef} className="relative" data-slot="view-preferences">
			<button
				ref={triggerRef}
				type="button"
				aria-expanded={open}
				aria-haspopup="menu"
				aria-label="账户与视图偏好"
				data-shell-utility="account"
				onClick={() => setOpen((current) => !current)}
				className="inline-flex h-7 shrink-0 items-center justify-center rounded-(--radius-btn) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 text-xs font-medium whitespace-nowrap text-(--color-foreground-secondary) transition-colors hover:border-(--color-border-strong) hover:text-(--color-foreground)"
			>
				偏好
			</button>
			{open && (
				<div
					role="menu"
					aria-label="账户与视图偏好"
					data-view-preferences-menu=""
					className="absolute right-0 top-[calc(100%+var(--spacing-2))] z-(--z-popover) min-w-60 rounded-(--radius-card) border border-(--color-border-strong) bg-(--color-surface-overlay) p-(--spacing-2) shadow-(--interaction-popover-shadow)"
				>
					<div className="space-y-1">
						<p className="px-1 text-xs font-medium text-(--color-foreground-tertiary)">密度</p>
						<div className="grid grid-cols-4 gap-1">
							{densityOptions.map((option) => (
								<button
									key={option.value}
									type="button"
									role="menuitemradio"
									aria-checked={density === option.value}
									onClick={() => setDensity(option.value)}
									className={[
										"h-7 rounded-(--radius-sm) px-2 text-xs transition-colors",
										density === option.value
											? "border border-(--color-border) bg-(--color-surface-panel-elevated) font-medium text-(--color-foreground)"
											: "text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)",
									].join(" ")}
								>
									{option.label}
								</button>
							))}
						</div>
					</div>
					<div className="mt-2 space-y-1 border-t border-(--color-border-subtle) pt-2">
						<p className="px-1 text-xs font-medium text-(--color-foreground-tertiary)">主题（T 瞬切）</p>
						<div className="grid grid-cols-2 gap-1">
							{themeOptions.map((option) => (
								<button
									key={option.value}
									type="button"
									role="menuitemradio"
									aria-checked={theme === option.value}
									onClick={() => setTheme(option.value)}
									className={[
										"h-7 rounded-(--radius-sm) px-2 text-xs transition-colors",
										theme === option.value
											? "border border-(--color-border) bg-(--color-surface-panel-elevated) font-medium text-(--color-foreground)"
											: "text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)",
									].join(" ")}
								>
									{option.label}
								</button>
							))}
						</div>
					</div>
					<div className="mt-2 space-y-1 border-t border-(--color-border-subtle) pt-2">
						<p className="px-1 text-xs font-medium text-(--color-foreground-tertiary)">行情涨跌色</p>
						<div className="grid grid-cols-2 gap-1">
							{marketRegionOptions.map((option) => (
								<button
									key={option.value}
									type="button"
									role="menuitemradio"
									aria-checked={marketRegion === option.value}
									onClick={() => setMarketRegion(option.value)}
									className={[
										"h-7 rounded-(--radius-sm) px-2 text-xs transition-colors",
										marketRegion === option.value
											? "border border-(--color-border) bg-(--color-surface-panel-elevated) font-medium text-(--color-foreground)"
											: "text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)",
									].join(" ")}
								>
									{option.label}
								</button>
							))}
						</div>
					</div>
				</div>
			)}
		</div>
	);
}
