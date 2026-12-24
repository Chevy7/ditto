import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DittoCheckbox } from "./ditto-checkbox";
import { DittoIcon, type QuantGlyphName } from "./ditto-icon";
import { IdentityText } from "./identity-text";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "./menu";
import { Popover, PopoverClose, PopoverContent, PopoverTrigger } from "./popover";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "./sheet";

const ALL_QUANT_GLYPHS: readonly QuantGlyphName[] = [
	"decision-plan",
	"decision-live",
	"decision-booked",
	"direction-up",
	"direction-down",
	"vwap-band",
	"vpoc-marker",
	"decision-bracket",
	"sync-lock",
	"stop-bullet",
	"rank-wedge",
	"lot-stack",
];

describe("V15 Base UI & Icon Primitives", () => {
	it("renders all 12 proprietary quantitative SVG glyphs with decorative and accessible modes", () => {
		const { container } = render(
			<div>
				{ALL_QUANT_GLYPHS.map((name) => (
					<DittoIcon key={name} name={name} size={14} />
				))}
				<DittoIcon name="vwap-band" size={16} aria-label="VWAP 均值带" />
				<DittoIcon name="search" size={12} aria-label="搜索" />
				<DittoIcon name="calendar" size={16} />
			</div>,
		);
		for (const name of ALL_QUANT_GLYPHS) {
			expect(container.querySelector(`svg[data-icon="${name}"]`)).not.toBeNull();
		}
		expect(screen.getByRole("img", { name: "VWAP 均值带" })).toBeInTheDocument();
		expect(screen.getByRole("img", { name: "搜索" })).toBeInTheDocument();
	});

	it("handles DittoCheckbox standalone, labeled, indeterminate, and disabled modes", () => {
		const onStandalone = vi.fn();
		const onLabeled = vi.fn();
		render(
			<div>
				<DittoCheckbox checked={false} indeterminate onCheckedChange={onStandalone} ariaLabel="独立勾选" />
				<DittoCheckbox checked={true} onCheckedChange={onLabeled} label="带标签勾选" />
				<DittoCheckbox checked={false} disabled onCheckedChange={onLabeled} label="禁用勾选" />
			</div>,
		);
		fireEvent.click(screen.getByRole("checkbox", { name: "独立勾选" }));
		expect(onStandalone).toHaveBeenCalledWith(true);

		fireEvent.click(screen.getByRole("checkbox", { name: "带标签勾选" }));
		expect(onLabeled).toHaveBeenCalledWith(false);
	});

	it("opens Popover, Menu, and Sheet cleanly", () => {
		const onMenuAction = vi.fn();
		render(
			<div>
				<Popover defaultOpen>
					<PopoverTrigger>打开弹层</PopoverTrigger>
					<PopoverContent>
						<span>弹层内容</span>
						<PopoverClose>关闭弹层</PopoverClose>
					</PopoverContent>
				</Popover>
				<Menu defaultOpen>
					<MenuTrigger>操作菜单</MenuTrigger>
					<MenuContent>
						<MenuItem onClick={onMenuAction}>导出 CSV</MenuItem>
						<MenuSeparator />
						<MenuItem>删除</MenuItem>
					</MenuContent>
				</Menu>
				<Sheet open onOpenChange={() => undefined}>
					<SheetContent>
						<SheetHeader>
							<SheetTitle>侧栏标题</SheetTitle>
							<SheetDescription>侧栏说明</SheetDescription>
						</SheetHeader>
						<IdentityText value="sha256:abcdef0123456789abcdef0123456789" label="sha256:abcd…6789" />
					</SheetContent>
				</Sheet>
			</div>,
		);

		expect(screen.getByText("弹层内容")).toBeInTheDocument();
		fireEvent.click(screen.getByText("导出 CSV"));
		expect(onMenuAction).toHaveBeenCalledTimes(1);
		expect(screen.getByText("侧栏标题")).toBeInTheDocument();
		expect(screen.getByText("侧栏说明")).toBeInTheDocument();
		const idBtn = screen.getByTitle("sha256:abcdef0123456789abcdef0123456789");
		fireEvent.click(idBtn);
		fireEvent.click(screen.getByRole("button", { name: "复制完整标识" }));
	});
});
