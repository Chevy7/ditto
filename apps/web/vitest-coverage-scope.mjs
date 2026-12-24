/**
 * Single authoritative coverage include/exclude scope shared by Vitest and
 * apps/web/scripts/verify-web-shards.mjs denominator verification.
 */
export const WEB_COVERAGE_INCLUDE = ["src/**/*.{ts,tsx}"];

export const WEB_COVERAGE_EXCLUDE = [
	"src/**/*.test.{ts,tsx}",
	"src/**/*.type-test.ts",
	"src/**/*.d.ts",
	"src/api/generated/**",
	"src/test/**",
	"src/main.tsx",
	"src/routeTree.gen.ts",
];
