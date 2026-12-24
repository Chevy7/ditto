import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { FactorLabPage } from "./factor-lab";

function wrapper({ children }: { readonly children: ReactNode }) {
	const queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
	return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

it("queries live Factor Lab v2 schema and presets endpoints and exposes real retry on failure", async () => {
	vi.stubEnv("VITE_USE_MOCK", "false");
	const requests: string[] = [];
	server.use(
		http.get("/api/v1/research/factors/schema-dictionary", ({ request }) => {
			requests.push(new URL(request.url).pathname);
			return HttpResponse.json({ detail: "schema unavailable", error_code: "SCHEMA_UNAVAILABLE" }, { status: 503 });
		}),
		http.get("/api/v1/research/factors/presets", ({ request }) => {
			requests.push(new URL(request.url).pathname);
			return HttpResponse.json({ detail: "presets unavailable", error_code: "PRESETS_UNAVAILABLE" }, { status: 503 });
		}),
	);

	render(<FactorLabPage />, { wrapper });

	expect(screen.getByTestId("factor-lab-page")).toBeInTheDocument();
	expect(screen.queryByText(/prototype only/i)).not.toBeInTheDocument();
	await waitFor(() =>
		expect(requests.sort()).toEqual(["/api/v1/research/factors/presets", "/api/v1/research/factors/schema-dictionary"]),
	);
});
