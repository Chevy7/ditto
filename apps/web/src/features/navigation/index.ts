export { DomainIcon } from "./components/domain-icon";
export {
	captureScrollTopByPane,
	consumeHistoryReturn,
	type PushTrailFrameInput,
	restoreTrailFrameDom,
	returnThroughHistory,
	type TrailFrame,
	useNavigationTrailStore,
} from "./stores/trail-store";
export type { Domain, DomainId, DomainSubNavItem } from "./types";
export { DOMAINS, getDomainConfig } from "./types";
