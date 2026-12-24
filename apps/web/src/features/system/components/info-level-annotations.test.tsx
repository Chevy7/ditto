import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { systemHandlers } from "@/mocks/handlers/system";
import { server } from "@/test/setup-msw";
import { SystemPage } from "./system-page";

function createWrapper() {
	const queryClient = new QueryClient({
		defaultOptions: {
			queries: { retry: false, refetchOnWindowFocus: false },
		},
	});
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
	};
}

beforeEach(() => {
	server.use(...systemHandlers);
});

describe("SystemPage info-level annotations", () => {
	it("annotates L1 watermark matrix and L2 dq_anomalies table on their secondary tabs", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });

		await screen.findByTestId("system-tab-watermarks");
		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		await screen.findByTestId("system-watermarks-table");

		const l1Units = document.querySelectorAll("[data-info-level='l1']");
		const l1UnitNames = Array.from(l1Units).map((el) => el.getAttribute("data-info-unit"));
		expect(l1UnitNames).toEqual(["lake-watermarks"]);

		fireEvent.click(screen.getByTestId("system-tab-dq"));
		await screen.findByTestId("system-anomalies-table");

		const l2Units = document.querySelectorAll("[data-info-level='l2']");
		const l2UnitNames = Array.from(l2Units).map((el) => el.getAttribute("data-info-unit"));
		expect(l2UnitNames).toEqual(["dq-anomalies"]);
	});
});
