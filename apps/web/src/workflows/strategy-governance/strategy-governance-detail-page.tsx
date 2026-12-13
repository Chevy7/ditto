import type { ReactElement } from "react";
import {
	GovernanceActions,
	StrategyDetailPage,
	type StrategyGovernanceActionsSlotProps,
	type StrategyReviewEvidence,
} from "@/features/strategy";
import { BacktestCreateForm } from "../backtest-catalog/backtest-create-form";

function unavailableEvidence(code: string, message: string): StrategyReviewEvidence {
	return {
		bundleHash: null,
		hardReviewBlocked: true,
		issue: { code, message },
	};
}

/** Validate the strategy version's canonical spec hash before exposing governance mutations. */
export function StrategyReviewGovernanceActions(props: StrategyGovernanceActionsSlotProps): ReactElement {
	const specHash = props.version.specHash;
	let reviewEvidence: StrategyReviewEvidence;

	if (!specHash) {
		reviewEvidence = unavailableEvidence("SPEC_HASH_MISSING", "当前策略版本缺少规范哈希");
	} else if (!/^[0-9a-f]{64}$/u.test(specHash)) {
		reviewEvidence = unavailableEvidence("SPEC_HASH_INVALID", "当前策略版本规范哈希无效");
	} else {
		reviewEvidence = {
			bundleHash: specHash,
			hardReviewBlocked: false,
			issue: null,
		};
	}

	return <GovernanceActions {...props} reviewEvidence={reviewEvidence} />;
}

function renderGovernanceActions(props: StrategyGovernanceActionsSlotProps): ReactElement {
	return <StrategyReviewGovernanceActions {...props} />;
}

function renderBacktestForm(strategyId: string, version: number): ReactElement {
	return <BacktestCreateForm key={strategyId} strategyId={strategyId} version={version} />;
}

/** Route-ready Strategy page whose cross-feature dependencies stay in the workflow layer. */
export function StrategyGovernanceDetailPage({ fromJudgment = "" }: { readonly fromJudgment?: string }): ReactElement {
	return (
		<StrategyDetailPage
			renderGovernanceActions={renderGovernanceActions}
			renderBacktestForm={renderBacktestForm}
			fromJudgment={fromJudgment}
		/>
	);
}
