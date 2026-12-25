import * as jestDomMatchers from "@testing-library/jest-dom/matchers";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, beforeAll, expect, vi } from "vitest";
import "./setup-base";

// Keep Vitest's strict 5,000ms single-test timeout untouched while giving
// Testing Library async queries (findBy*/waitFor) 2,500ms instead of 1,000ms so
// cold React.lazy dynamic imports under 2-core CI V8 coverage transform do not
// false-timeout mid-chunk compilation.
configure({ asyncUtilTimeout: 2_500 });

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
