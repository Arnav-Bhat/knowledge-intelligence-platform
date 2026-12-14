"""Central bounded state machine orchestrator for KIP v2.0."""

from __future__ import annotations

import re
import time
import uuid
from functools import cached_property

from app.core.config import get_capacity_profile
from app.core.demo import is_demo_quota_error
from app.core.exceptions import AppException
from app.services.agents.blocks import HeadingBlock, ParagraphBlock
from app.services.agents.evidence import (
    CalculationLedger,
    EvidenceLedger,
    estimate_tokens,
)
from app.services.agents.models import (
    AgentMode,
    AgentRequest,
    AgentResponse,
    AgentState,
    AgentStatus,
    AggregateDataAction,
    AnalyzeDatasetAction,
    ExecutionMetrics,
    ExecutionProfile,
    FinishAction,
    GroupByAction,
    InspectDatasetAction,
    ListDocumentsAction,
    SearchDocumentAction,
    SearchKnowledgeAction,
)
from app.services.agents.planner import ActionParseError, AgentPlanner
from app.services.agents.policies import (
    AgentBudget,
    StoppingReason,
    normalize_action_signature,
)
from app.services.agents.prompts import build_synthesis_prompt
from app.services.agents.tools import AgentToolRegistry, ToolAuthorizationError
from app.services.agents.tracing import TraceCollector
from app.services.documents.metadata_store import (
    DocumentMetadataStore,
    get_document_metadata_store,
)
from app.services.documents.storage import LocalDocumentStorage, get_document_storage
from app.services.intelligence.cancellation import check_cancelled, progress
from app.services.intelligence.citations import replace_document_ids
from app.services.intelligence.execution import coverage
from app.services.intelligence.intent import Intent, classify, response_format
from app.services.intelligence.outlines import load_outlines, outline_evidence
from app.services.llm.models import LLMMessage, LLMRequest, LLMResponse
from app.services.llm.service import LLMService, get_llm_service
from app.services.retrieval.service import RetrievalService, get_retrieval_service

_SECTION_RE = re.compile(r"^##\s+(.+)$", re.MULTILINE)


def _extract_sections(markdown_text: str) -> dict[str, str]:
    """Extract markdown ## sections into a dictionary."""
    matches = list(_SECTION_RE.finditer(markdown_text))
    if not matches:
        return {}
    sections: dict[str, str] = {}
    for idx, match in enumerate(matches):
        title = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(markdown_text)
        sections[title] = markdown_text[start:end].strip()
    return sections


class AgentOrchestrator:
    """Bounded single-agent orchestrator with explicit state transitions."""

    def __init__(
        self,
        llm_service: LLMService | None = None,
        retrieval_service: RetrievalService | None = None,
        metadata_store: DocumentMetadataStore | None = None,
        document_storage: LocalDocumentStorage | None = None,
        budget: AgentBudget | None = None,
    ) -> None:
        self._llm_override = llm_service
        self._retrieval_override = retrieval_service
        self._metadata = metadata_store or get_document_metadata_store()
        self._storage = document_storage or get_document_storage()
        self._budget = budget or AgentBudget()

    @cached_property
    def _llm(self) -> LLMService:
        return self._llm_override or get_llm_service()

    @cached_property
    def _retrieval(self) -> RetrievalService:
        return self._retrieval_override or get_retrieval_service()

    @cached_property
    def _planner(self) -> AgentPlanner:
        return AgentPlanner(self._llm)

    def run(self, request: AgentRequest, workspace_id: str) -> AgentResponse:
        """Execute a bounded agentic workflow for an authenticated workspace."""
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        t_start = time.perf_counter()
        cap = get_capacity_profile()
        profile = request.profile
        mode = request.mode
        intent = classify(request.task)
        corpus_request = intent.corpus_scope
        if mode == AgentMode.AGENTIC_RESEARCH and not request.analytics_only:
            task = request.task.lower()
            if re.search(r"\b(evidence brief|research brief)\b", task):
                mode = AgentMode.EVIDENCE_BRIEF
            elif intent.kind == Intent.CONTRADICTION:
                mode = AgentMode.CONTRADICTION_ANALYSIS
            elif intent.kind in {Intent.COMPARISON, Intent.RELATIONSHIPS} and (
                request.document_ids or corpus_request
            ):
                mode = AgentMode.MULTI_DOC_COMPARISON
            elif intent.kind == Intent.QUALITY:
                mode = AgentMode.DOCUMENT_ASSESSMENT
            elif intent.kind in {Intent.DOCUMENT, Intent.CORPUS} and (
                request.document_ids or corpus_request
            ):
                mode = AgentMode.DOCUMENT_SUMMARY
            elif corpus_request:
                mode = AgentMode.CORPUS_OVERVIEW
        coverage_mode = mode in {
            AgentMode.CORPUS_OVERVIEW,
            AgentMode.DOCUMENT_SUMMARY,
            AgentMode.MULTI_DOC_COMPARISON,
            AgentMode.CONTRADICTION_ANALYSIS,
            AgentMode.EVIDENCE_BRIEF,
            AgentMode.DOCUMENT_ASSESSMENT,
        }
        assessment = mode == AgentMode.DOCUMENT_ASSESSMENT
        explicit_scope = request.document_ids is not None
        coverage_required = coverage_mode and (
            explicit_scope
            or corpus_request
            or mode
            in {
                AgentMode.CORPUS_OVERVIEW,
                AgentMode.MULTI_DOC_COMPARISON,
                AgentMode.CONTRADICTION_ANALYSIS,
                AgentMode.DOCUMENT_ASSESSMENT,
            }
        )
        direct = mode == AgentMode.FACTUAL_QA or (
            profile == ExecutionProfile.QUICK
            and not coverage_required
            and not re.search(
                r"\b(calculate|sum|mean|average|dataset|correlat\w*|group by)\b",
                request.task,
                re.I,
            )
        )
        if profile == ExecutionProfile.QUICK:
            rounds, retrieval_budget, llm_budget = 1, 1, 2
            evidence_limit, context_chars, output_tokens, seconds, top_k = (
                6,
                4800,
                650,
                32,
                3,
            )
        elif profile == ExecutionProfile.DEEP_RESEARCH:
            rounds, retrieval_budget, llm_budget = 8, 8, 8
            evidence_limit, context_chars, output_tokens, seconds, top_k = (
                40,
                24000,
                3000,
                80,
                5,
            )
        else:
            rounds = self._budget.max_decision_rounds
            retrieval_budget = (
                6 if coverage_required else self._budget.max_retrieval_ops
            )
            llm_budget = self._budget.max_llm_calls
            evidence_limit, context_chars = (
                self._budget.max_evidence_items,
                self._budget.max_context_chars,
            )
            output_tokens, seconds, top_k = (
                self._budget.max_output_tokens,
                self._budget.max_deadline_seconds,
                5,
            )

        if assessment and profile != ExecutionProfile.QUICK:
            evidence_limit = max(evidence_limit, min(48, cap.max_evidence_items))
            context_chars = max(context_chars, evidence_limit * 500)
        deadline = t_start + min(seconds, cap.max_agent_deadline_seconds)
        retrieval_budget = min(retrieval_budget, cap.max_agent_retrievals)
        evidence_limit = min(evidence_limit, cap.max_evidence_items)
        max_context = min(context_chars, cap.max_input_tokens * 3)
        max_rounds = min(request.max_steps or rounds, rounds, cap.max_agent_rounds)
        estimated_input_tokens = 0

        ledger = EvidenceLedger(max_items=evidence_limit, max_context_chars=max_context)
        calc_ledger = CalculationLedger()
        tools = AgentToolRegistry(
            workspace_id=workspace_id,
            retrieval_service=self._retrieval,
            metadata_store=self._metadata,
            ledger=ledger,
            permitted_document_ids=request.document_ids,
            max_observation_chars=self._budget.max_observation_chars,
            document_storage=self._storage,
            calc_ledger=calc_ledger,
            direct_workspace_search=direct and not explicit_scope,
        )
        selected: list[str] = []
        if coverage_required or explicit_scope:
            authorized = tools.authorized_document_ids()
            selected = (
                list(dict.fromkeys(request.document_ids))
                if explicit_scope
                else authorized
            )
            if not set(selected).issubset(authorized):
                raise AppException(
                    "Choose documents available in this workspace.",
                    status_code=404,
                    code="invalid_document_scope",
                )
            if (
                mode
                in {AgentMode.MULTI_DOC_COMPARISON, AgentMode.CONTRADICTION_ANALYSIS}
                and len(selected) < 2
            ):
                raise AppException(
                    "Select at least two ready documents to compare.",
                    status_code=400,
                    code="comparison_requires_two_documents",
                )

        documents = [
            doc
            for doc in self._metadata.list_documents(workspace_id, status=None)
            if not doc.get("status") or doc["status"] not in {"deleted", "deleting"}
        ]
        planned_actions = []
        used_outlines: set[str] = set()
        outlines: dict[str, dict] = {}
        names: dict[str, str] = {}
        progress("collecting_evidence")
        if coverage_required:
            selected_ids = set(selected)
            document_rows = [
                doc for doc in documents if doc["document_id"] in selected_ids
            ]
            outlines = (
                {}
                if profile == ExecutionProfile.QUICK and not assessment
                else load_outlines(workspace_id, document_rows)
            )
            names = {doc["document_id"]: doc["filename"] for doc in document_rows}
            known = [doc_id for doc_id in selected if doc_id in outlines]
            search_limit = min(retrieval_budget, request.max_steps or retrieval_budget)
            outline_limit = request.max_steps or evidence_limit
            if assessment:
                outline_limit = min(
                    outline_limit,
                    evidence_limit - min(search_limit, len(selected) - len(known)),
                )
            for doc_id in known[:outline_limit]:
                if time.perf_counter() >= deadline - 4:
                    break
                excerpts = outline_evidence(doc_id, outlines[doc_id], request.task, 1)
                if assessment:
                    for excerpt in excerpts:
                        excerpt.metadata["document_topics"] = ", ".join(
                            outlines[doc_id].get("topics", [])[:6]
                        )[:100]
                if ledger.add_chunks(excerpts, "document_outline", names):
                    used_outlines.add(doc_id)
            limit = min(retrieval_budget, request.max_steps or retrieval_budget)
            remaining = [doc_id for doc_id in selected if doc_id not in used_outlines]
            capacity = evidence_limit - ledger.count
            per_document = max(
                1, min(top_k, capacity // max(1, min(limit, len(remaining))))
            )
            planned_actions = [
                SearchDocumentAction(
                    tool="search_document",
                    document_id=doc_id,
                    query=request.task[:500],
                    top_k=per_document,
                )
                for doc_id in remaining[: min(limit, capacity)]
            ]
            max_rounds = len(planned_actions)
        elif direct:
            planned_actions = [
                SearchKnowledgeAction(
                    tool="search_knowledge", query=request.task[:500], top_k=top_k
                )
            ]
            max_rounds = 1

        tracer = TraceCollector()

        observations: list[str] = []
        planning_task = request.task
        if request.analytics_only:
            if not explicit_scope or len(selected) != 1:
                raise AppException(
                    "Choose one authorized dataset for this analysis.", status_code=400
                )
            observations.append(
                tools.execute(
                    ListDocumentsAction(tool="list_documents"), "dataset_scope"
                ).observation
            )
            planning_task += (
                "\nUse only read-only analytics actions on the selected dataset. "
                "Calculate before finishing."
            )
        seen_signatures: set[str] = set()
        warnings: list[str] = []
        upstream_status: dict[str, str] = {}

        model_calls = 0
        retrieval_calls = 0
        tool_calls = 0
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        token_usage_available = False

        def _track_usage(resp: LLMResponse) -> None:
            nonlocal \
                prompt_tokens, \
                completion_tokens, \
                total_tokens, \
                token_usage_available
            if resp.usage is not None:
                token_usage_available = True
                prompt_tokens += resp.usage.prompt_tokens or 0
                completion_tokens += resp.usage.completion_tokens or 0
                total_tokens += resp.usage.total_tokens or 0

        tracer.record(
            step=0,
            state=AgentState.INITIALIZE.value,
            event="run_initialized",
            detail=f"mode={request.mode.value}, max_rounds={max_rounds}",
        )

        stopping_reason = StoppingReason.DECISION_BUDGET_EXHAUSTED
        provider_failed = False
        corrective_used = False
        represented: set[str] = set()
        included: set[str] = set()
        cited: set[str] = set()
        examined: set[str] = set(used_outlines)
        attempted: set[str] = set(used_outlines)
        candidate_ids: set[str] = set()
        reasons: dict[str, str] = {}

        for step in range(1, max_rounds + 1):
            check_cancelled()
            if time.perf_counter() >= deadline - 4:
                stopping_reason = StoppingReason.DEADLINE_EXCEEDED
                tracer.record(step, AgentState.SYNTHESIZE.value, "deadline_exceeded")
                break

            # Reserve at least 1 LLM call for final synthesis
            if not planned_actions and model_calls >= llm_budget - 1:
                stopping_reason = StoppingReason.LLM_CALL_BUDGET_EXHAUSTED
                tracer.record(step, AgentState.SYNTHESIZE.value, "llm_budget_reached")
                break

            if planned_actions:
                action = planned_actions[step - 1]
            else:
                # SELECT_ACTION
                try:
                    model_calls += 1
                    action, resp = self._planner.select_action(
                        task=planning_task,
                        mode=mode,
                        observations=[
                            item[:1500] for item in observations[-max_rounds:]
                        ],
                        evidence_count=ledger.count,
                        remaining_retrievals=retrieval_budget - retrieval_calls,
                        max_tokens=450
                        if profile == ExecutionProfile.DEEP_RESEARCH
                        else 300,
                    )
                    _track_usage(resp)
                except ActionParseError as exc:
                    if model_calls < llm_budget - 1:
                        try:
                            model_calls += 1
                            action, resp = self._planner.repair_action(
                                bad_output=exc.raw_output, error_msg=str(exc)
                            )
                            _track_usage(resp)
                        except ActionParseError:
                            stopping_reason = StoppingReason.INVALID_ACTION_LIMIT
                            warnings.append("Planner returned malformed action JSON.")
                            tracer.record(
                                step,
                                AgentState.SELECT_ACTION.value,
                                "invalid_action_rejected",
                            )
                            break
                        except Exception as repair_exc:
                            if is_demo_quota_error(repair_exc):
                                raise
                            provider_failed = True
                            if isinstance(repair_exc, AppException):
                                upstream_status["planner"] = repair_exc.code
                            stopping_reason = StoppingReason.PROVIDER_FAILURE
                            warnings.append(
                                f"Provider error: {type(repair_exc).__name__}"
                            )
                            break
                    else:
                        stopping_reason = StoppingReason.INVALID_ACTION_LIMIT
                        warnings.append("Planner returned malformed action JSON.")
                        break
                except Exception as exc:
                    if is_demo_quota_error(exc):
                        raise
                    provider_failed = True
                    if isinstance(exc, AppException):
                        upstream_status["planner"] = exc.code
                    stopping_reason = StoppingReason.PROVIDER_FAILURE
                    warnings.append(f"Provider error: {type(exc).__name__}")
                    tracer.record(step, AgentState.FAILED.value, "provider_failure")
                    break

            tracer.record(
                step,
                AgentState.SELECT_ACTION.value,
                "action_selected",
                detail=f"tool={action.tool}",
            )

            # VALIDATE_ACTION
            if isinstance(action, FinishAction):
                stopping_reason = StoppingReason.COMPLETED_BY_MODEL
                tracer.record(step, AgentState.VALIDATE_ACTION.value, "finish_selected")
                break

            if request.analytics_only and not isinstance(
                action,
                (
                    AnalyzeDatasetAction,
                    AggregateDataAction,
                    GroupByAction,
                    InspectDatasetAction,
                    ListDocumentsAction,
                ),
            ):
                observations.append("Choose an analytics action for this dataset.")
                continue

            corrective = False
            sig = normalize_action_signature(action)
            if sig in seen_signatures:
                stopping_reason = StoppingReason.DUPLICATE_ACTION_LOOP
                warnings.append(f"Stopped duplicate action loop: {action.tool}")
                tracer.record(
                    step,
                    AgentState.VALIDATE_ACTION.value,
                    "duplicate_action_rejected",
                    detail=f"tool={action.tool}",
                )
                if (
                    corrective_used
                    or not isinstance(
                        action, (SearchKnowledgeAction, SearchDocumentAction)
                    )
                    or retrieval_calls >= retrieval_budget
                ):
                    break
                corrective = corrective_used = True
                alternative = next(
                    (
                        doc_id
                        for doc_id in tools.authorized_document_ids()
                        if doc_id not in attempted
                    ),
                    None,
                )
                if alternative:
                    action = SearchDocumentAction(
                        tool="search_document",
                        document_id=alternative,
                        query=request.task[:500],
                        top_k=action.top_k,
                    )
                else:
                    break
                sig = normalize_action_signature(action)
                if sig in seen_signatures:
                    break
            seen_signatures.add(sig)

            is_retrieval = isinstance(
                action, (SearchKnowledgeAction, SearchDocumentAction)
            )
            if is_retrieval and retrieval_calls >= retrieval_budget:
                stopping_reason = StoppingReason.RETRIEVAL_BUDGET_EXHAUSTED
                tracer.record(
                    step, AgentState.VALIDATE_ACTION.value, "retrieval_budget_reached"
                )
                break

            # EXECUTE_TOOL
            t_tool = time.perf_counter()
            prior_evidence = ledger.count
            if isinstance(action, SearchDocumentAction):
                attempted.add(action.document_id)
                candidate_ids.add(action.document_id)
            elif isinstance(action, SearchKnowledgeAction):
                candidate_ids.update(tools.authorized_document_ids())
            try:
                result = tools.execute(action, action_ref=f"step_{step}_{action.tool}")
            except ToolAuthorizationError as exc:
                warnings.append(str(exc))
                tracer.record(
                    step,
                    AgentState.EXECUTE_TOOL.value,
                    "tool_authorization_rejected",
                    detail=str(exc),
                )
                observations.append(f"Tool rejected: {exc}")
                continue
            except Exception as exc:
                if is_demo_quota_error(exc):
                    raise
                warnings.append(f"Tool execution error: {type(exc).__name__}")
                if isinstance(exc, AppException):
                    upstream_status[action.tool] = exc.code
                if isinstance(action, SearchDocumentAction):
                    reasons[action.document_id] = (
                        "Provider quota prevented the document search."
                        if isinstance(exc, AppException) and exc.status_code == 429
                        else "The document search failed."
                    )
                tracer.record(step, AgentState.EXECUTE_TOOL.value, "tool_error")
                if coverage_required:
                    retrieval_calls += 1
                    continue
                break

            tool_calls += 1
            if result.is_retrieval:
                retrieval_calls += 1
                if isinstance(action, SearchDocumentAction):
                    examined.add(action.document_id)

            if corrective and ledger.count == prior_evidence:
                break
            if corrective:
                stopping_reason = StoppingReason.DECISION_BUDGET_EXHAUSTED
            observations.append(result.observation)
            tracer.record(
                step,
                AgentState.UPDATE_EVIDENCE.value,
                "tool_completed",
                detail=f"tool={action.tool}, ledger_count={ledger.count}",
                duration_ms=(time.perf_counter() - t_tool) * 1000,
                result_count=result.result_count,
            )

        if used_outlines and profile == ExecutionProfile.DEEP_RESEARCH:
            # Add breadth across documents before spending remaining slots on depth.
            for section_rank in (2, 3):
                for doc_id in selected:
                    if (
                        ledger.count >= evidence_limit
                        or time.perf_counter() >= deadline - 4
                    ):
                        break
                    if doc_id in used_outlines:
                        passages = outline_evidence(
                            doc_id, outlines[doc_id], request.task, section_rank
                        )
                        ledger.add_chunks(
                            passages[section_rank - 1 :], "outline_section", names
                        )

        # SYNTHESIZE & VALIDATE_OUTPUT
        progress(
            "validating"
            if request.analytics_only or ledger.count == 0
            else "generating"
        )
        status = AgentStatus.COMPLETE
        report = ""

        if provider_failed:
            status = AgentStatus.FAILED
            report = (
                "Agent execution failed due to an upstream model provider error. "
                "This is not an indication of missing document evidence."
            )
        elif ledger.count == 0 and calc_ledger.count == 0:
            status = AgentStatus.PARTIAL
            if stopping_reason == StoppingReason.COMPLETED_BY_MODEL:
                stopping_reason = StoppingReason.INSUFFICIENT_EVIDENCE
            report = (
                "Insufficient evidence: no authorized document passages matched "
                "the requested task."
            )
        elif request.analytics_only:
            report = f"Completed {calc_ledger.count} validated dataset operation(s)."
            for calculation in calc_ledger.results:
                warnings.extend(calculation.warnings)
            if any(not calculation.is_complete for calculation in calc_ledger.results):
                status = AgentStatus.PARTIAL
        else:
            tracer.record(
                step=max_rounds + 1,
                state=AgentState.SYNTHESIZE.value,
                event="synthesis_started",
                detail=f"evidence_count={ledger.count}",
            )
            context, included = ledger.context_with_ids()
            represented = ledger.document_ids(included)
            calc_ctx = calc_ledger.build_context()[:max_context]
            if calc_ctx:
                context = (
                    f"{context}\n\n=== DETERMINISTIC CALCULATIONS ===\n{calc_ctx}"
                    if context
                    else f"=== DETERMINISTIC CALCULATIONS ===\n{calc_ctx}"
                )
            task = request.task
            format_spec = response_format(task)
            if assessment:
                task += (
                    "\nApply shared criteria across the represented documents. "
                    "Tailor the "
                    "criteria to the request. For interestingness, consider novelty "
                    "and specificity. For usefulness or recommendations, prioritize "
                    "relevance to the user's stated purpose. For overall quality, "
                    "consider clarity and concrete support. Give the chosen readable "
                    "filenames, briefly say what warranted their ratings, and cite "
                    "only the evidence that supports the assessments. Do not rank "
                    "on retrieval score, length, or filename. Ignore internal IDs."
                )
                if set(selected) - represented:
                    task += (
                        " This ranking is provisional. Qualify each choice as based "
                        "on the documents represented here."
                    )
            if format_instruction := format_spec.instruction():
                task += "\n" + format_instruction
            if used_outlines:
                warnings.append(
                    "Corpus synthesis used representative excerpts from some documents."
                )
                task += (
                    "\nTreat excerpts as samples. Qualify findings about a whole "
                    "document, and cite both documents for relationships and conflicts."
                )
            if (
                mode == AgentMode.DOCUMENT_SUMMARY
                and request.summary_style == "individual"
                and coverage_required
            ):
                task += (
                    "\nWrite one distinct subsection per document in the evidence. "
                    "Cite each document in its subsection."
                )
            synth_prompt = build_synthesis_prompt(mode, task, context)
            estimated_input_tokens = estimate_tokens(synth_prompt)
            try:
                model_calls += 1
                synthesis = LLMRequest(
                    messages=[LLMMessage(role="user", content=synth_prompt)],
                    temperature=0.1,
                    max_output_tokens=min(output_tokens, cap.max_output_tokens),
                )
                synth_resp = self._llm.generate(synthesis)
                _track_usage(synth_resp)
                report, cite_warnings, has_valid_cites = ledger.validate_citations(
                    synth_resp.content, included
                )
                if assessment and format_spec.lines:
                    report = "\n".join(
                        line.strip() for line in report.splitlines() if line.strip()
                    )
                if (
                    assessment
                    and model_calls < llm_budget
                    and (
                        not has_valid_cites
                        or (
                            format_spec.lines
                            and len(report.splitlines()) != format_spec.lines
                        )
                    )
                ):
                    check_cancelled()
                    if time.perf_counter() < deadline - 4:
                        try:
                            model_calls += 1
                            revised = self._llm.generate(
                                synthesis.model_copy(
                                    update={
                                        "messages": [
                                            *synthesis.messages,
                                            LLMMessage(
                                                role="assistant", content=report[:5000]
                                            ),
                                            LLMMessage(
                                                role="user",
                                                content=(
                                                    "Revise once. Cite shown evidence. "
                                                    "Honor any line limit. "
                                                    + format_spec.instruction()
                                                ),
                                            ),
                                        ]
                                    }
                                )
                            )
                            _track_usage(revised)
                            revised_report, revised_warnings, revised_cites = (
                                ledger.validate_citations(revised.content, included)
                            )
                            if revised_cites:
                                synth_resp = revised
                                report, cite_warnings, has_valid_cites = (
                                    revised_report,
                                    revised_warnings,
                                    revised_cites,
                                )
                        except AppException as exc:
                            upstream_status["citation_correction"] = exc.code
                if assessment and format_spec.lines:
                    report = "\n".join(
                        line.strip() for line in report.splitlines() if line.strip()
                    )
                    if len(report.splitlines()) != format_spec.lines:
                        status = AgentStatus.PARTIAL
                        warnings.append(
                            "The response could not match the requested line count."
                        )
                report = replace_document_ids(
                    report, {doc["document_id"]: doc["filename"] for doc in documents}
                )
                warnings.extend(cite_warnings)
                cited = ledger.cited_document_ids(synth_resp.content, included)
                if mode in {
                    AgentMode.MULTI_DOC_COMPARISON,
                    AgentMode.CONTRADICTION_ANALYSIS,
                } and not ledger.has_paired_citations(report, included):
                    status = AgentStatus.PARTIAL
                    warnings.append(
                        "No comparison statement cited two distinct documents."
                    )
                if stopping_reason not in (
                    StoppingReason.COMPLETED_BY_MODEL,
                    StoppingReason.DECISION_BUDGET_EXHAUSTED,
                ) or (ledger.count > 0 and not has_valid_cites):
                    status = AgentStatus.PARTIAL
                tracer.record(
                    step=max_rounds + 1,
                    state=AgentState.VALIDATE_OUTPUT.value,
                    event="citation_validation_completed",
                    detail=f"warnings={len(cite_warnings)}",
                )
            except Exception as exc:
                if is_demo_quota_error(exc):
                    raise
                status = AgentStatus.FAILED
                stopping_reason = StoppingReason.PROVIDER_FAILURE
                if isinstance(exc, AppException):
                    upstream_status["synthesis"] = exc.code
                warnings.append(f"Synthesis failed: {type(exc).__name__}")
                report = (
                    "Synthesis failed due to an upstream model provider error. "
                    "Collected evidence is attached."
                )

        assessed = represented if assessment and status != AgentStatus.FAILED else set()
        covered = cited | assessed
        uncovered = (
            [doc for doc in selected if doc not in covered] if coverage_required else []
        )
        if uncovered and status != AgentStatus.FAILED:
            status = AgentStatus.PARTIAL
            if assessment:
                warnings.append(
                    f"The ranking is provisional. Evidence from {len(assessed)} of "
                    f"{len(selected)} selected documents informed this assessment."
                )
            else:
                warnings.append(
                    f"Evidence for {len(selected) - len(uncovered)} of {len(selected)} "
                    "selected documents was cited in the report."
                )
        duration_ms = round((time.perf_counter() - t_start) * 1000, 2)
        tracer.record(
            step=max_rounds + 2,
            state=status.value.upper(),
            event="run_completed",
            detail=f"status={status.value}, reason={stopping_reason.value}",
            duration_ms=duration_ms,
        )

        blocks = []
        if report:
            sections = _extract_sections(report)
            if sections:
                for title, body in sections.items():
                    blocks.append(HeadingBlock(level=2, text=title))
                    if body:
                        blocks.append(ParagraphBlock(text=body[:8000]))
            else:
                blocks.append(ParagraphBlock(text=report[:8000]))
        blocks.extend(calc_ledger.to_blocks())
        if re.search(r"\b(diagram|evidence map|citation map)\b", request.task, re.I):
            diagram = ledger.citation_diagram(report, included)
            if diagram:
                blocks.append(diagram)

        if coverage_required:
            for doc_id in set(selected) - attempted - candidate_ids:
                reasons[doc_id] = (
                    "The run reached its time limit before searching this document."
                    if stopping_reason == StoppingReason.DEADLINE_EXCEEDED
                    else "The run reached its evidence or search budget."
                )
        execution = coverage(
            intent=intent.kind,
            intent_confidence=intent.confidence,
            strategy=(
                "corpus_assessment"
                if assessment
                else "document_outlines"
                if used_outlines
                else "document_analysis"
                if coverage_required
                else mode.value
            ),
            documents=documents,
            selected=selected or tools.authorized_document_ids(),
            attempted=attempted,
            candidates=candidate_ids,
            examined=examined,
            retrieved=ledger.document_ids(),
            represented=represented,
            cited=cited,
            assessed=assessed,
            coverage_required=coverage_required,
            reasons=reasons,
            status=status.value,
            limitations=warnings,
            provider_status=upstream_status,
            execution_id=run_id,
            timings={"duration_ms": duration_ms},
            calculation_ids=[result.calculation_id for result in calc_ledger.results],
        )
        return AgentResponse(
            run_id=run_id,
            mode=mode,
            status=status,
            report=report,
            structured_sections=_extract_sections(report),
            blocks=blocks,
            evidence=ledger.all_items(),
            trace=tracer.events,
            execution_metrics=ExecutionMetrics(
                duration_ms=duration_ms,
                model_calls=model_calls,
                retrieval_calls=retrieval_calls,
                tool_calls=tool_calls,
                evidence_count=ledger.count,
                prompt_tokens=prompt_tokens if token_usage_available else None,
                completion_tokens=completion_tokens if token_usage_available else None,
                total_tokens=total_tokens if token_usage_available else None,
                token_usage_available=token_usage_available,
                estimated_input_tokens=estimated_input_tokens or None,
                profile=request.profile.value,
            ),
            stopping_reason=stopping_reason.value,
            warnings=warnings,
            selected_document_ids=selected,
            examined_document_ids=sorted(represented),
            uncovered_document_ids=uncovered,
            calculations=calc_ledger.results,
            execution=execution,
        )


def get_agent_orchestrator() -> AgentOrchestrator:
    """FastAPI dependency constructing the AgentOrchestrator."""
    return AgentOrchestrator()
