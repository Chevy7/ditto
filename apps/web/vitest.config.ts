import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import { playwright } from "@vitest/browser-playwright";
import { defineConfig } from "vitest/config";

const coverageMode = process.argv.includes("--coverage");

export default defineConfig({
	define: {
		__DITTO_WEB_BUILD_METADATA__: JSON.stringify({
			productVersion: "0.1.0",
			gitSha: "a".repeat(40),
			apiContractVersion: "v1",
			apiContractSha256: "b".repeat(64),
			compatibilityPolicy: {
				schema: "ditto.cohort-compatibility-policy",
				schemaVersion: 1,
				policySha256: "c".repeat(64),
				current: {
					productVersion: "0.1.0",
					gitSha: "a".repeat(40),
					apiContractVersion: "v1",
					apiContractSha256: "b".repeat(64),
				},
				previous: [],
			},
		}),
	},
	resolve: {
		alias: {
			"@": path.resolve(import.meta.dirname, "./src"),
		},
	},
	test: {
		// Instrumentation makes the interaction-heavy governance suites several
		// times slower. Keep ordinary unit feedback at Vitest's strict 5s default,
		// while giving the same assertions a bounded budget under coverage.
		testTimeout: coverageMode ? 30_000 : 5_000,
		projects: [
			{
				extends: true,
				test: {
					name: "unit",
					globals: true,
					environment: "jsdom",
					retry: 0,
					setupFiles: ["./src/test/setup.ts"],
					include: ["src/**/*.test.{ts,tsx}", "src/**/*.type-test.ts"],
					exclude: ["src/**/*.browser.test.{ts,tsx}"],
				},
			},
			{
				extends: true,
				plugins: [tailwindcss()],
				test: {
					name: "browser-ui",
					globals: true,
					retry: 0,
					include: ["src/**/*.browser.test.{ts,tsx}"],
					browser: {
						enabled: true,
						headless: true,
						provider: playwright(),
						instances: [{ browser: "chromium" }],
					},
				},
			},
			{
				extends: true,
				test: {
					name: "scripts",
					globals: true,
					environment: "node",
					retry: 0,
					include: ["scripts/**/*.test.{ts,mjs}"],
				},
			},
		],
		coverage: {
			provider: "v8",
			include: ["src/**/*.{ts,tsx}"],
			exclude: [
				"src/**/*.test.{ts,tsx}",
				"src/**/*.type-test.ts",
				"src/**/*.d.ts",
				"src/api/generated/**",
				"src/test/**",
				"src/main.tsx",
				"src/routeTree.gen.ts",
			],
			reporter: ["text", "json"],
			thresholds: {
				// A ratchet just under the measured level, so coverage cannot regress unnoticed.
				statements: 90,
				branches: 80,
				functions: 88,
				lines: 92,
				"src/api/**/*.{ts,tsx}": { branches: 90 },
				"src/entities/*/api/**/*.{ts,tsx}": { branches: 90 },
				"src/features/*/api.{ts,tsx}": { branches: 90 },
				"src/features/*/api/**/*.{ts,tsx}": { branches: 90 },
				"src/features/portfolio/api/paper-accounts.ts": { branches: 90 },
			},
		},
	},
});
