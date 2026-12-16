import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CatalogLayout } from "./catalog.layout";
import { ObjectHubLayout } from "./object-hub.layout";
import { OpsConsoleLayout } from "./ops-console.layout";

function expectGridRoot(container: HTMLElement): HTMLElement {
	const root = container.firstChild as HTMLElement;
	expect(root.className).toContain("grid");
	expect(root.className).toContain("h-full");
	expect(root.className).toContain("w-full");
	expect(root.className).toContain("overflow-hidden");
	return root;
}

describe("CatalogLayout", () => {
	it("renders main children", () => {
		render(<CatalogLayout main={<span>Main Content</span>} />);
		expect(screen.getByText("Main Content")).toBeInTheDocument();
	});

	it("renders all slots", () => {
		render(<CatalogLayout toolbar={<span>Toolbar</span>} main={<span>Main</span>} detail={<span>Detail</span>} />);
		expect(screen.getByText("Toolbar")).toBeInTheDocument();
		expect(screen.getByText("Main")).toBeInTheDocument();
		expect(screen.getByText("Detail")).toBeInTheDocument();
	});

	it("omits optional slots when not provided", () => {
		render(<CatalogLayout main={<span>Main</span>} />);
		expect(screen.getByText("Main")).toBeInTheDocument();
		expect(screen.queryByText("Toolbar")).not.toBeInTheDocument();
		expect(screen.queryByText("Detail")).not.toBeInTheDocument();
	});

	it("applies responsive grid layout classes", () => {
		const { container } = render(<CatalogLayout main={<span>Main</span>} />);
		const root = container.firstChild as HTMLElement;
		expect(root.className).toContain("grid");
		expect(root.className).toContain("grid-cols-1");
		expect(root.className).toContain("lg:grid-cols-[minmax(0,1fr)_var(--width-catalog-detail)]");
		expect(root.className).toContain("lg:grid-rows-[auto_1fr]");
	});

	it("assigns correct grid-area to each slot (main maps to table)", () => {
		const { container } = render(
			<CatalogLayout toolbar={<span>Toolbar</span>} main={<span>Main</span>} detail={<span>Detail</span>} />,
		);
		const children = container.querySelectorAll(":scope > div > *");
		const areas = Array.from(children).map((el) => (el as HTMLElement).className);
		expect(areas.some((c) => c.includes("[grid-area:toolbar]"))).toBe(true);
		expect(areas.some((c) => c.includes("[grid-area:main]"))).toBe(true);
		expect(areas.some((c) => c.includes("[grid-area:detail]"))).toBe(true);
	});
});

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

describe("OpsConsoleLayout", () => {
	it("renders main children", () => {
		render(<OpsConsoleLayout main={<span>Main Content</span>} />);
		expect(screen.getByText("Main Content")).toBeInTheDocument();
	});

	it("renders all slots", () => {
		render(<OpsConsoleLayout health={<span>Health</span>} main={<span>Main</span>} detail={<span>Detail</span>} />);
		expect(screen.getByText("Health")).toBeInTheDocument();
		expect(screen.getByText("Main")).toBeInTheDocument();
		expect(screen.getByText("Detail")).toBeInTheDocument();
	});

	it("omits optional slots when not provided", () => {
		render(<OpsConsoleLayout main={<span>Main</span>} />);
		expect(screen.getByText("Main")).toBeInTheDocument();
		expect(screen.queryByText("Health")).not.toBeInTheDocument();
		expect(screen.queryByText("Detail")).not.toBeInTheDocument();
	});

	it("applies single-column grid when detail is not provided", () => {
		const { container } = render(<OpsConsoleLayout main={<span>Main</span>} />);
		const root = expectGridRoot(container);
		expect(root.className).toContain("grid-cols-[1fr]");
		expect(root.className).toContain("grid-rows-[auto_1fr]");
	});

	it("applies a desktop detail column and collapses it below 900px", () => {
		const { container } = render(<OpsConsoleLayout main={<span>Main</span>} detail={<span>Detail</span>} />);
		const root = expectGridRoot(container);
		expect(root.className).toContain("grid-cols-[1fr]");
		expect(root.className).toContain("min-[900px]:grid-cols-[1fr_var(--width-ops-detail)]");
		expect(root.className).toContain("grid-rows-[auto_1fr]");
		expect(container.querySelector("[data-slot='detail']")).toHaveClass("hidden", "min-[900px]:block");
	});

	it("assigns correct grid-area to each slot", () => {
		const { container } = render(
			<OpsConsoleLayout health={<span>Health</span>} main={<span>Main</span>} detail={<span>Detail</span>} />,
		);
		const children = container.querySelectorAll(":scope > div > *");
		const areas = Array.from(children).map((el) => (el as HTMLElement).className);
		expect(areas.some((c) => c.includes("[grid-area:health]"))).toBe(true);
		expect(areas.some((c) => c.includes("[grid-area:main]"))).toBe(true);
		expect(areas.some((c) => c.includes("[grid-area:detail]"))).toBe(true);
	});
});
