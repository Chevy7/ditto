import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type MarketsCalendarResponse = components["schemas"]["MarketsCalendarResponse"];
export type CalendarEventItemResponse = components["schemas"]["CalendarEventItemResponse"];
export type CalendarPlanProgressResponse = components["schemas"]["CalendarPlanProgressResponse"];
export type CalendarCustomEventResponse = components["schemas"]["CalendarCustomEventResponse"];
export type CreateCalendarCustomEventRequest = components["schemas"]["CreateCalendarCustomEventRequest"];
export type UpdateCalendarCustomEventRequest = components["schemas"]["UpdateCalendarCustomEventRequest"];
export type DeleteCalendarCustomEventResponse = components["schemas"]["DeleteCalendarCustomEventResponse"];

export interface FetchMarketsCalendarParams {
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate?: string | undefined;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly accountId?: string | undefined;
	readonly category?: string | undefined;
	readonly holdingsOnly?: boolean | undefined;
}

export const marketsCalendarKeys = {
	all: ["markets-calendar"] as const,
	range: (params: FetchMarketsCalendarParams) => [...marketsCalendarKeys.all, "range", params] as const,
};

export async function fetchMarketsCalendar(params: FetchMarketsCalendarParams): Promise<MarketsCalendarResponse> {
	return apiClient.get("/api/v1/markets/calendar", {
		params: {
			query: {
				start_date: params.startDate,
				end_date: params.endDate,
				...(params.asOfDate ? { as_of_date: params.asOfDate } : {}),
				...(params.phase ? { phase: params.phase } : {}),
				...(params.accountId ? { account_id: params.accountId } : {}),
				...(params.category ? { category: [params.category] } : {}),
				...(params.holdingsOnly !== undefined ? { holdings_only: params.holdingsOnly } : {}),
			},
		},
	});
}

export async function createCalendarCustomEvent(
	body: CreateCalendarCustomEventRequest,
): Promise<CalendarCustomEventResponse> {
	return apiClient.post("/api/v1/markets/calendar/events", { body });
}

export type UpdateCalendarCustomEventInput = Omit<UpdateCalendarCustomEventRequest, "clear_instrument_id"> & {
	readonly clear_instrument_id?: boolean;
};

export async function updateCalendarCustomEvent(
	eventId: string,
	body: UpdateCalendarCustomEventInput,
): Promise<CalendarCustomEventResponse> {
	return apiClient.put("/api/v1/markets/calendar/events/{event_id}", {
		params: { path: { event_id: eventId } },
		body: { clear_instrument_id: false, ...body },
	});
}

export async function deleteCalendarCustomEvent(eventId: string): Promise<DeleteCalendarCustomEventResponse> {
	return apiClient.delete("/api/v1/markets/calendar/events/{event_id}", {
		params: { path: { event_id: eventId } },
	});
}
