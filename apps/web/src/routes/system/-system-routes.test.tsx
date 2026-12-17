import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { QueryProvider } from "@/providers";
import { routeTree } from "@/routeTree.gen";

describe("system routes", () => {
	it("redirects the legacy /settings bookmark to /system/settings and lets Back skip the dead entry", async () => {
		const history = createMemoryHistory({ initialEntries: ["/", "/settings"] });
		const router = createRouter({ routeTree, history });
		render(
			<QueryProvider>
				<RouterProvider router={router} />
			</QueryProvider>,
		);

		expect(await screen.findByTestId("settings-alerts-panel")).toBeInTheDocument();
		expect(router.state.location.pathname).toBe("/system/settings");

		// Back returns to where the bookmark was opened from instead of bouncing off /settings.
		history.back();
		await waitFor(() => expect(router.state.location.pathname).toBe("/"));
	});
});
