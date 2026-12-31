import { create } from "zustand";
import type { WaveHealthSummary } from "../api/system";
import type { WaveAttempt } from "../model/wave-evidence";

// Tab-local, independent of server cache eviction. Never an action date.
type Inspection = Pick<WaveHealthSummary, "wave" | "expected_business_date" | "schedule_time_shanghai">;
export const useWaveTargetStore = create<Inspection | null>(() => null);

export function rememberWave({ wave, schedule_time_shanghai, expected_business_date }: Inspection) {
	useWaveTargetStore.setState({ wave, schedule_time_shanghai, expected_business_date: expected_business_date ?? null });
}

// A lost manual receipt outlives its banner and the page that sent the request.
export const useUnconfirmedWaveStore = create<readonly WaveAttempt[]>(() => []);
