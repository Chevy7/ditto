import * as jestDomMatchers from "@testing-library/jest-dom/matchers";
import { cleanup } from "@testing-library/react";
import { afterEach, beforeAll, expect, vi } from "vitest";
import "./setup-base";

// The matcher-only entry point is workspace-isolation safe: unlike the
// convenience `/vitest` entry point, it does not resolve Vitest from inside
// jest-dom's package directory.
expect.extend(jestDomMatchers);

/* ── IntersectionObserver stub (jsdom lacks native support) ── */

class StubIntersectionObserver implements IntersectionObserver {
	readonly root: Element | null = null;
	readonly rootMargin: string = "";
	readonly thresholds: ReadonlyArray<number> = [];
	readonly scrollMargin: string = "";

	disconnect() {}
	observe() {}
	takeRecords(): IntersectionObserverEntry[] {
		return [];
	}
	unobserve() {}
}

beforeAll(() => {
	vi.stubGlobal("IntersectionObserver", StubIntersectionObserver);
});

afterEach(() => {
	cleanup();
});
