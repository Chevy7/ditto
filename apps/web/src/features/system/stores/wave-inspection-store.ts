import { create } from "zustand";
import type { WaveHealthSummary } from "../api/system";

// Tab-local, independent of server cache eviction. Never an action date.
type Inspection = Pick<WaveHealthSummary, "wave" | "expected_business_date" | "schedule_time_shanghai">;
export const useWaveTarget = create<Inspection | null>(() => null);
