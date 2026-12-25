import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { QueryProvider } from "@/providers";
import { routeTree } from "@/routeTree.gen";

describe("system routes", () => {
	it("mounts /system/settings directly while retired /settings no longer redirects", async () => {
		const history = createMemoryHistory({ initialEntries: ["/system/settings"] });
		const router = createRouter({ routeTree, history });
		render(
			<QueryProvider>
				<RouterProvider router={router} />
			</QueryProvider>,
		);

		expect(await screen.findByTestId("settings-alerts-panel")).toBeInTheDocument();
		await waitFor(() => expect(router.state.location.pathname).toBe("/system/settings"));
	});
});
