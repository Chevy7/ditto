import { DittoIcon, type DittoIconName } from "@/components/ui/ditto-icon";
import type { DomainId } from "../types";

const DOMAIN_ICON_MAP: Record<DomainId, DittoIconName> = {
	home: "house",
	markets: "chart-line-up",
	research: "flask",
	portfolio: "squares",
	system: "gear",
};

interface DomainIconProps {
	readonly domainId: DomainId;
	readonly active?: boolean;
}

/**
 * Renders a primary navigation icon at integer-aligned `18×18` via `<DittoIcon />`:
 * `regular` when inactive, `fill` when active (eliminates 20→18px subpixel blur).
 */
export function DomainIcon({ domainId, active = false }: DomainIconProps) {
	return <DittoIcon name={DOMAIN_ICON_MAP[domainId]} size={18} weight={active ? "fill" : "regular"} />;
}
