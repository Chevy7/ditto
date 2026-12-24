import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ObjectHubLayout } from "./object-hub.layout";

function expectGridRoot(container: HTMLElement): HTMLElement {
	const root = container.firstChild as HTMLElement;
	expect(root.className).toContain("grid");
	expect(root.className).toContain("h-full");
	expect(root.className).toContain("w-full");
	expect(root.className).toContain("overflow-hidden");
	return root;
}

describe("ObjectHubLayout", () => {
	it("renders main children", () => {
		render(<ObjectHubLayout main={<span>Main Content</span>} />);
		expect(screen.getByText("Main Content")).toBeInTheDocument();
	});

	it("renders all slots", () => {
		render(
			<ObjectHubLayout
				meta={<span>Meta</span>}
				tabs={<span>Tabs</span>}
				main={<span>Main</span>}
				bottom={<span>Bottom</span>}
			/>,
		);
		expect(screen.getByText("Meta")).toBeInTheDocument();
		expect(screen.getByText("Tabs")).toBeInTheDocument();
		expect(screen.getByText("Main")).toBeInTheDocument();
		expect(screen.getByText("Bottom")).toBeInTheDocument();
	});

	it("omits optional slots when not provided", () => {
		render(<ObjectHubLayout main={<span>Main</span>} />);
		expect(screen.getByText("Main")).toBeInTheDocument();
		expect(screen.queryByText("Meta")).not.toBeInTheDocument();
		expect(screen.queryByText("Tabs")).not.toBeInTheDocument();
		expect(screen.queryByText("Bottom")).not.toBeInTheDocument();
	});

	it("applies grid layout classes", () => {
		const { container } = render(<ObjectHubLayout main={<span>Main</span>} />);
		const root = expectGridRoot(container);
		expect(root.className).toContain("grid-cols-1");
		expect(root.className).toContain("grid-rows-[auto_auto_1fr_auto]");
	});

	it("assigns correct grid-area to each slot", () => {
		const { container } = render(
			<ObjectHubLayout
				meta={<span>Meta</span>}
				tabs={<span>Tabs</span>}
				main={<span>Main</span>}
				bottom={<span>Bottom</span>}
			/>,
		);
		const children = container.querySelectorAll(":scope > div > *");
		const areas = Array.from(children).map((el) => (el as HTMLElement).className);
		expect(areas.some((c) => c.includes("[grid-area:meta]"))).toBe(true);
		expect(areas.some((c) => c.includes("[grid-area:tabs]"))).toBe(true);
		expect(areas.some((c) => c.includes("[grid-area:main]"))).toBe(true);
		expect(areas.some((c) => c.includes("[grid-area:bottom]"))).toBe(true);
	});
});
