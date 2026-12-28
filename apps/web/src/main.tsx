import { createRouter, RouterProvider } from "@tanstack/react-router";
import { StrictMode, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { verifyBackendCompatibility } from "@/api/bootstrap";
import { initializeRuntimeConfig } from "@/api/runtime-config";
import { QueryProvider } from "@/providers";
import { runBootstrap } from "./bootstrap-failure";
import { routeTree } from "./routeTree.gen";

import "@/styles/core-fonts.css";
import "@/styles/globals.css";

const router = createRouter({ routeTree });

declare module "@tanstack/react-router" {
	interface Register {
		router: typeof router;
	}
}

function Workstation({ ready }: { readonly ready: () => void }) {
	useEffect(ready, [ready]);
	return (
		<QueryProvider>
			<RouterProvider router={router} />
		</QueryProvider>
	);
}

const root = document.getElementById("root");
if (!root) throw new Error("Missing #root mount element");
void runBootstrap(
	root,
	async (progress, action) => {
		const runtime = await initializeRuntimeConfig({ production: import.meta.env.PROD });
		if (runtime.runtime === "mock") {
			progress("mock_runtime");
			if (!import.meta.env.DEV) throw new Error("mock runtime is unavailable outside development builds");
			const { worker } = await import("@/mocks/browser");
			await worker.start({ onUnhandledRequest: "error" });
			return { versionMismatch: false };
		} else {
			progress("backend_compatibility");
			return verifyBackendCompatibility({ action });
		}
	},
	(ready, onUncaughtError) =>
		createRoot(root, { onUncaughtError }).render(
			<StrictMode>
				<Workstation ready={ready} />
			</StrictMode>,
		),
);
