/**
 * Authoritative route coverage audit core (v2 Workstation IA).
 * Compares declared product routes against TanStack Router file routes.
 */

export function normalizeRoute(route) {
	const normalized = route.replace(/\/+$/, "");
	return normalized === "" ? "/" : normalized;
}

export function auditRouteCoverage({
	expectedRoutes,
	actualRoutes,
	allowedNonProductRoutes = [],
	retiredRoutes = [],
}) {
	const expected = new Set(expectedRoutes.map(normalizeRoute));
	const actual = new Set(actualRoutes.map(normalizeRoute));
	const allowed = new Set(allowedNonProductRoutes.map(normalizeRoute));
	const retired = new Set(retiredRoutes.map(normalizeRoute));

	return {
		missingRoutes: [...expected].filter((route) => !actual.has(route)).sort(),
		unexpectedRoutes: [...actual].filter((route) => !expected.has(route) && !allowed.has(route)).sort(),
		retiredRoutesPresent: [...actual].filter((route) => retired.has(route)).sort(),
	};
}
