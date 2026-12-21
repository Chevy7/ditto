import type { ReactNode } from "react";
import { useUIPreferences } from "../stores/ui-preferences-store";
import { GlobalCommandButton } from "./global-command-button";

interface HeaderUtilityBarProps {
	readonly onOpenCommand?: (() => void) | undefined;
	readonly statusSlot?: ReactNode;
}

/**
 * V15 right-side 44px topbar utility cluster, four elements only:
 * 1) executable ⌘K search box
 * 2) alert capsule and 3) QueryClock / 4-Wave health pill (both injected via the `statusSlot`
 *    from workflows/app-shell)
 * 4) inline Mist / Carbon theme pair (T shortcut)
 *
 * Density and market colour live on /system/settings; nothing here is a second copy of them.
 */
export function HeaderUtilityBar({ onOpenCommand, statusSlot }: HeaderUtilityBarProps) {
	const theme = useUIPreferences((state) => state.theme);
	const setTheme = useUIPreferences((state) => state.setTheme);

	return (
		<div className="flex shrink-0 items-center gap-2" data-slot="header-utility-bar">
			<GlobalCommandButton onOpenCommand={onOpenCommand} />
			{statusSlot}
			<fieldset
				aria-label="主题切换"
				data-testid="shell-theme-pair"
				className="m-0 inline-flex items-center rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-0.5"
			>
				{(["mist", "carbon"] as const).map((value) => (
					<button
						key={value}
						type="button"
						data-testid={`theme-pair-${value}`}
						aria-pressed={theme === value}
						title={value === "mist" ? "冰川银雾 (T)" : "纯炭 (T)"}
						onClick={() => setTheme(value)}
						className={[
							"h-[22px] rounded-(--radius-2) px-2 text-xs whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
							theme === value
								? "bg-(--action-primary-bg) font-semibold text-(--action-primary-fg)"
								: "font-medium text-(--text-tertiary) hover:text-(--text-primary)",
						].join(" ")}
					>
						{value === "mist" ? "银雾" : "纯炭"}
					</button>
				))}
			</fieldset>
		</div>
	);
}
