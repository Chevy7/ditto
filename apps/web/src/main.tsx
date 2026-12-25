import { createRouter, RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { verifyBackendCompatibility } from "@/api/bootstrap";
import { initializeRuntimeConfig } from "@/api/runtime-config";
import { QueryProvider } from "@/providers";
import {
	type BootstrapStage,
	BootstrapStageFailure,
	diagnosticFromBootstrapFailure,
	renderBootstrapFailure,
} from "./bootstrap-failure";
import { routeTree } from "./routeTree.gen";

import "@/styles/core-fonts.css";
import "@/styles/globals.css";

const router = createRouter({ routeTree });

declare module "@tanstack/react-router" {
	interface Register {
		router: typeof router;
	}
}

async function bootstrap(): Promise<void> {
	let stage: BootstrapStage = "runtime_config";
	try {
		const runtime = await initializeRuntimeConfig({ production: import.meta.env.PROD });
		if (runtime.runtime === "mock") {
			stage = "mock_runtime";
			if (!import.meta.env.DEV) throw new Error("mock runtime is unavailable outside development builds");
			const { worker } = await import("@/mocks/browser");
			await worker.start({ onUnhandledRequest: "error" });
		} else {
			stage = "backend_compatibility";
			await verifyBackendCompatibility();
		}
		stage = "application_render";
		const rootElement = document.getElementById("root");
		if (!rootElement) {
			throw new Error("Missing #root mount element");
		}
		createRoot(rootElement).render(
			<StrictMode>
				<QueryProvider>
					<RouterProvider router={router} />
				</QueryProvider>
			</StrictMode>,
		);
	} catch (error) {
		throw new BootstrapStageFailure(stage, error);
	}
}

function failClosed(error: unknown): void {
	renderBootstrapFailure(document.getElementById("root"), diagnosticFromBootstrapFailure(error));
}

void bootstrap().catch(failClosed);
