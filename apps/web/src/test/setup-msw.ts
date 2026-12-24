import { afterAll, afterEach, beforeAll } from "vitest";
import { resetN3abMockState } from "@/mocks/handlers/workbench-fixtures";
import { server } from "@/mocks/server";

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));

afterEach(() => {
	resetN3abMockState();
	server.resetHandlers();
});

afterAll(() => server.close());

export { server };
