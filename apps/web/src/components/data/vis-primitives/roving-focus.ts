/**
 * Shared roving-tabindex navigation helper for keyboard-focusable SVG chart marks
 * (`←/→/Home/End`, single Tab stop per chart).
 */
export function resolveRovingChartIndex(currentIndex: number, key: string, itemCount: number): number | null {
	if (itemCount <= 0) return null;
	if (key === "ArrowRight" || key === "ArrowDown") {
		return currentIndex < 0 ? 0 : Math.min(itemCount - 1, currentIndex + 1);
	}
	if (key === "ArrowLeft" || key === "ArrowUp") {
		return currentIndex < 0 ? itemCount - 1 : Math.max(0, currentIndex - 1);
	}
	if (key === "Home") return 0;
	if (key === "End") return itemCount - 1;
	return null;
}
