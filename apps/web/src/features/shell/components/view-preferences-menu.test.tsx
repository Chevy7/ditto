import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { useUIPreferences } from "../hooks/use-ui-preferences";
import { ViewPreferencesMenu } from "./view-preferences-menu";

describe("ViewPreferencesMenu", () => {
	beforeEach(() => {
		useUIPreferences.setState({
			theme: "mist",
			density: "standard",
			marketRegion: "cn",
			defaultHomeAccount: "",
			sidebarCollapsed: false,
		});
		document.documentElement.setAttribute("data-theme", "mist");
		document.documentElement.removeAttribute("data-density");
		document.documentElement.removeAttribute("data-market-region");
	});

	it("opens view preferences with density, theme, and CN/Intl market region choices", async () => {
		const user = userEvent.setup();
		render(<ViewPreferencesMenu />);

		await user.click(screen.getByRole("button", { name: "账户与视图偏好" }));

		expect(screen.getByRole("menu", { name: "账户与视图偏好" })).toBeInTheDocument();
		expect(screen.getByRole("menuitemradio", { name: "极密" })).toBeInTheDocument();
		expect(screen.getByRole("menuitemradio", { name: "紧凑" })).toBeInTheDocument();
		expect(screen.getByRole("menuitemradio", { name: "标准" })).toHaveAttribute("aria-checked", "true");
		expect(screen.getByRole("menuitemradio", { name: "冰川银雾" })).toHaveAttribute("aria-checked", "true");
		expect(screen.getByRole("menuitemradio", { name: "纯炭" })).toBeInTheDocument();
		expect(screen.getByRole("menuitemradio", { name: "国际绿涨" })).toBeInTheDocument();
	});

	it("updates density, theme, and market region DOM attributes immediately and closes on Escape", async () => {
		const user = userEvent.setup();
		render(<ViewPreferencesMenu />);

		const trigger = screen.getByRole("button", { name: "账户与视图偏好" });
		await user.click(trigger);
		await user.click(screen.getByRole("menuitemradio", { name: "紧凑" }));
		await user.click(screen.getByRole("menuitemradio", { name: "纯炭" }));
		await user.click(screen.getByRole("menuitemradio", { name: "国际绿涨" }));

		expect(document.documentElement).toHaveAttribute("data-density", "compact");
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");
		expect(document.documentElement).toHaveAttribute("data-market-region", "intl");

		await user.keyboard("{Escape}");
		expect(screen.queryByRole("menu", { name: "账户与视图偏好" })).not.toBeInTheDocument();
		expect(trigger).toHaveFocus();
	});
});
