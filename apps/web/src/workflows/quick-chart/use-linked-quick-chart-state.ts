import { useCallback, useState } from "react";
import type { LinkedQuickChartTarget } from "./linked-quick-chart-workflow";

/**
 * 共享联动 K 线分屏抽屉状态控制器。
 * 统一托管触发元素焦点恢复与目标切换，避免各路由重复维护 `quickTarget` 与 `document.activeElement` 样板。
 */
export function useLinkedQuickChartState() {
	const [target, setTarget] = useState<LinkedQuickChartTarget | null>(null);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);

	const openTarget = useCallback((next: LinkedQuickChartTarget) => {
		setReturnFocusEl(document.activeElement instanceof HTMLElement ? document.activeElement : null);
		setTarget(next);
	}, []);

	const close = useCallback(() => {
		setTarget(null);
	}, []);

	return {
		open: target !== null,
		target,
		returnFocusEl,
		openTarget,
		close,
	};
}
