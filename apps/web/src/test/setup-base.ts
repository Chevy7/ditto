import { beforeEach, vi } from "vitest";
import { installRuntimeConfig } from "@/api/runtime-config";

beforeEach(() => {
	installRuntimeConfig({ schemaVersion: 1, runtime: "mock", apiOrigin: "" }, { production: false });
	vi.stubEnv("VITE_USE_MOCK", "true");
});
