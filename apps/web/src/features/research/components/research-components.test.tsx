import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { researchHandlers } from "@/mocks/handlers/research";
import { server } from "@/mocks/server";
import { ExperimentListPage } from "./experiment-list-page";
import { FactorListPage } from "./factor-list-page";
import { ResearchPage } from "./research-page";
import { UniverseListPage } from "./universe-list-page";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({
			to,
			params,
			children,
			className,
		}: {
			readonly to: string;
			readonly params?: Readonly<Record<string, string>>;
			readonly children: ReactNode;
			readonly className?: string;
		}) => (
			<a href={params?.["id"] ? to.replace("$id", params["id"]) : to} className={className}>
				{children}
			</a>
		),
	};
});

function createQueryClient(): QueryClient {
	return new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
}

function createWrapper() {
	const qc = createQueryClient();
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
	};
}

beforeEach(() => server.use(...researchHandlers));

describe("Research route page contract handoffs", () => {
	it("live 模式渲染 frozen R3 research resources", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		render(<ResearchPage />, { wrapper: createWrapper() });

		expect(screen.queryByText(/prototype only/i)).not.toBeInTheDocument();
		await expect(screen.findByRole("region", { name: "因子监控" })).resolves.toBeInTheDocument();
		expect(screen.getByText("近期运行")).toBeInTheDocument();
		expect(screen.getAllByText("审查队列").length).toBeGreaterThanOrEqual(1);
	});

	it("covers ResearchPage route composition", async () => {
		render(<ResearchPage />, { wrapper: createWrapper() });

		await expect(screen.findByRole("region", { name: "因子监控" })).resolves.toBeInTheDocument();
		expect(screen.getByText("近期运行")).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "新建实验" })).toBeInTheDocument();
	});

	it("covers FactorListPage route composition", async () => {
		render(<FactorListPage />, { wrapper: createWrapper() });

		await expect(screen.findByRole("region", { name: "受控因子目录" })).resolves.toBeInTheDocument();
		expect(screen.getByRole("searchbox", { name: "搜索因子" })).toBeInTheDocument();
		expect(screen.getByRole("complementary", { name: "因子详情" })).toBeInTheDocument();
	});

	it("covers ExperimentListPage route composition", () => {
		render(<ExperimentListPage />, { wrapper: createWrapper() });

		expect(screen.getByText("实验队列")).toBeInTheDocument();
		expect(screen.getByText("Experiments")).toBeInTheDocument();
		expect(screen.getByText("Run Detail")).toBeInTheDocument();
	});

	it("covers UniverseListPage route composition", async () => {
		render(<UniverseListPage />, { wrapper: createWrapper() });

		expect(await screen.findByRole("region", { name: "受控股票池目录" })).toBeInTheDocument();
		expect(screen.getByText("股票池目录")).toBeInTheDocument();
		expect(screen.getByText("Universes")).toBeInTheDocument();
		expect(screen.getByRole("complementary", { name: "股票池详情" })).toBeInTheDocument();
	});
});
