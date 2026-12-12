"""Selection workspace DI provider."""

from __future__ import annotations

from collections.abc import Mapping

from dishka import Provider, Scope, provide
from ditto_data.services.metadata_service import MetadataService
from ditto_features.factors.factor_specs import ALL_FACTOR_SPECS
from ditto_features.factors.spec import FactorSpec
from ditto_strategy.industry_rotation.service import IndustryRotationService
from ditto_strategy.industry_rotation.store import (
    IndustryRotationReader,
    IndustryRotationWriter,
)
from ditto_strategy.selection.pipeline import SelectionPipeline
from ditto_strategy.selection.policy_store import (
    SelectionPolicyReader,
    SelectionPolicyWriter,
)
from ditto_strategy.selection.store import SelectionRunReader, SelectionRunWriter

from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.selection.assemble_facts import (
    AssembleSelectionFacts,
)
from ditto_application.processes.selection.create_research_case import (
    CreateResearchCaseFromSelection,
)
from ditto_application.processes.selection.facade import SelectionWorkspaceFacade
from ditto_application.processes.selection.run_industry_and_security_selection import (
    RunIndustryAndSecuritySelection,
)
from ditto_application.processes.strategy.template_handoff import (
    ProposeStrategyTemplateDraft,
)
from ditto_application.queries.historical_universe import HistoricalUniverseQuery
from ditto_application.queries.industry_rotations import IndustryRotationQueryService
from ditto_application.queries.research_cases import ResearchCaseQueryService
from ditto_application.queries.selection_evidence import (
    IndustryRotationEvidenceQueryFacade,
    SelectionRunEvidenceQueryFacade,
)
from ditto_application.queries.selection_factor_catalog import (
    SelectionFactorCatalogQuery,
)
from ditto_application.queries.selection_runs import SelectionRunQueryService
from ditto_application.queries.strategy_templates import StrategyTemplateCatalogQuery
from ditto_application.research_case_contracts import (
    ResearchCaseFactory,
    ResearchCaseReader,
    ResearchCaseRecorder,
)

__all__ = ["AppSelectionProvider"]


class _GovernedFactorRegistry:
    """Serve the governed factor table through the assembly port."""

    def __init__(self, specs: Mapping[str, FactorSpec]) -> None:
        self._specs = specs

    def get(self, factor_id: str) -> FactorSpec | None:
        return self._specs.get(factor_id)


class AppSelectionProvider(Provider):
    """Compose the selection capability behind application-owned contracts."""

    scope = Scope.APP

    @provide
    def run_industry_and_security_selection(
        self,
        rotation_service: IndustryRotationService,
        selection_pipeline: SelectionPipeline,
        rotation_writer: IndustryRotationWriter,
        run_writer: SelectionRunWriter,
        policy_writer: SelectionPolicyWriter,
    ) -> RunIndustryAndSecuritySelection:
        """Bind the cross-plane selection process to strategy ports."""
        return RunIndustryAndSecuritySelection(
            rotation_service=rotation_service,
            selection_pipeline=selection_pipeline,
            rotation_writer=rotation_writer,
            run_writer=run_writer,
            policy_writer=policy_writer,
        )

    @provide
    def selection_workspace_facade(
        self,
        process: RunIndustryAndSecuritySelection,
        lake_market: LakeMarketReader,
    ) -> SelectionWorkspaceFacade:
        """Expose typed create-selection requests to transport adapters."""
        return SelectionWorkspaceFacade(
            process,
            lake_market=lake_market,
        )

    @provide
    def assemble_selection_facts(
        self,
        lake_market: LakeMarketReader,
        metadata: MetadataService,
    ) -> AssembleSelectionFacts:
        """Assemble policy-only selection requests from Lake v2 QueryClock evidence."""
        return AssembleSelectionFacts(
            lake_market=lake_market,
            metadata=metadata,
            factors=_GovernedFactorRegistry(ALL_FACTOR_SPECS),
        )

    @provide
    def create_research_case_from_selection(
        self,
        reader: SelectionRunReader,
        factory: ResearchCaseFactory,
        recorder: ResearchCaseRecorder,
    ) -> CreateResearchCaseFromSelection:
        """Bind Analysis Research Cases to exact persisted SelectionRuns."""
        return CreateResearchCaseFromSelection(reader, factory, recorder)

    @provide
    def research_case_query_service(
        self,
        reader: ResearchCaseReader,
        runs: SelectionRunReader,
    ) -> ResearchCaseQueryService:
        """Expose exact persisted Research Case reads to UI transports."""
        return ResearchCaseQueryService(reader, runs)

    @provide
    def selection_factor_catalog_query(self) -> SelectionFactorCatalogQuery:
        """Serve the assembly-eligible factor catalog for visual screening."""
        return SelectionFactorCatalogQuery(ALL_FACTOR_SPECS)

    @provide
    def selection_run_query_service(
        self,
        reader: SelectionRunReader,
    ) -> SelectionRunQueryService:
        """Expose exact saved SelectionRun reads and comparisons."""
        return SelectionRunQueryService(reader)

    @provide
    def strategy_template_catalog_query(self) -> StrategyTemplateCatalogQuery:
        """Serve the committed research templates for template-first authoring."""
        return StrategyTemplateCatalogQuery()

    @provide
    def propose_strategy_template_draft(
        self,
        run_reader: SelectionRunReader,
        policy_reader: SelectionPolicyReader,
        case_reader: ResearchCaseReader,
    ) -> ProposeStrategyTemplateDraft:
        """Bind exact run/policy/case reads to the template handoff proposal."""
        return ProposeStrategyTemplateDraft(
            run_reader=run_reader,
            policy_reader=policy_reader,
            case_reader=case_reader,
        )

    @provide
    def industry_rotation_query_service(
        self,
        reader: IndustryRotationReader,
    ) -> IndustryRotationQueryService:
        """Expose exact persisted rotation snapshots to UI transports."""
        return IndustryRotationQueryService(reader)

    @provide
    def industry_rotation_evidence_query(
        self,
        reader: IndustryRotationReader,
    ) -> IndustryRotationEvidenceQueryFacade:
        """Bind exact persisted rankings to the Agent-facing application port."""
        return IndustryRotationEvidenceQueryFacade(reader)

    @provide
    def selection_run_evidence_query(
        self,
        reader: SelectionRunReader,
    ) -> SelectionRunEvidenceQueryFacade:
        """Bind exact saved runs to the Agent-facing application port."""
        return SelectionRunEvidenceQueryFacade(reader)

    @provide
    def historical_universe_query(
        self,
        lake_market: LakeMarketReader,
    ) -> HistoricalUniverseQuery:
        """Resolve qualified historical scopes from Lake v2 QueryClock evidence."""
        return HistoricalUniverseQuery(lake_market)
