"""Command-line tools. Run `ragolex --help`."""

import argparse
import asyncio
import getpass
import json
import re
import sys
import tempfile
import uuid
from collections import Counter
from datetime import date
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from ragolex.connectors.factory import create_crawlers, create_oauth_providers
from ragolex.core.config import Settings, get_settings
from ragolex.core.encryption import EncryptionError, new_key
from ragolex.core.errors import AppError, TagInvalid
from ragolex.core.logging_config import configure_logging
from ragolex.core.tracing import setup_tracing
from ragolex.dns.resolver import DnsTxtResolver
from ragolex.domain.chunking import (
    CHUNKING_MODES,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_OVERLAP_SIZE,
)
from ragolex.domain.embedder import embedding_version
from ragolex.domain.file_metadata import MetadataError, clean_metadata
from ragolex.domain.models import DEFAULT_TENANT, MEMBER_ROLES, SCOPES
from ragolex.embeddings.factory import create_embedder
from ragolex.evaluation.dataset import Dataset, DatasetError, load_dataset
from ragolex.evaluation.report import (
    BaselineMismatch,
    add_answers,
    baseline_from,
    below_thresholds,
    build_report,
    compare,
    diff_reports,
)
from ragolex.evaluation.tuning import Trial, grid, rank
from ragolex.llm.factory import create_ask_llm, create_llm
from ragolex.loaders.registry import default_loader_registry
from ragolex.ocr.factory import create_ocr
from ragolex.persistence.database import (
    EmbeddingDimensionsMismatch,
    TextConfigUnknown,
    create_engine,
    create_session_factory,
    match_embedding_dimensions,
    match_text_config,
    resize_embeddings,
    stored_embedding_dimensions,
    trace_engine,
)
from ragolex.persistence.reencryption import encrypt_secrets, secret_keys
from ragolex.persistence.repositories import (
    SqlTenantRepository,
    SqlUnitOfWork,
    unit_of_work_factory,
)
from ragolex.rerankers.factory import create_reranker
from ragolex.scanners.factory import create_scanner
from ragolex.services.account_service import AccountService
from ragolex.services.answer_service import AnswerService
from ragolex.services.audit import AuditService, record
from ragolex.services.auth_service import AuthService
from ragolex.services.domain_service import (
    DomainService,
    normalise_domain,
    record_name,
    record_value,
)
from ragolex.services.evaluation_service import (
    AnswerSettings,
    EvaluationService,
    Usage,
)
from ragolex.services.feedback_export_service import FeedbackExportService
from ragolex.services.indexing_service import IndexingService
from ragolex.services.job_runner import JobRunner
from ragolex.services.job_service import JobService
from ragolex.services.limit_service import LimitService
from ragolex.services.processing_service import ProcessingService
from ragolex.services.search_service import SearchService
from ragolex.services.source_syncer import SourceSyncer
from ragolex.services.tag_service import split_tags
from ragolex.services.tenant_data_service import TenantDataService
from ragolex.services.upload_service import UploadService
from ragolex.services.webhook_dispatcher import WebhookDispatcher
from ragolex.storage.file_storage import FileStorage
from ragolex.webhooks.factory import create_webhook_sender

# Exit codes of `ragolex eval`.
PASSED, REGRESSED, FAILED = 0, 1, 2

# What `ragolex tune` tries by default.
TUNE_CHUNK_SIZES = [300, 500, 750, 1000, 1500, 2000]
TUNE_OVERLAPS = [0, 100, 200]


async def _resize_embeddings() -> int:
    settings = get_settings()
    wanted = settings.EMBEDDING_DIMENSIONS
    engine = create_engine(settings.DATABASE_URL)
    try:
        stored = await stored_embedding_dimensions(engine)
        if stored is None:
            print("Could not read the vector size: the database is unreachable or not "
                  "migrated yet (run `alembic upgrade head`).", file=sys.stderr)
            return 1
        if stored == wanted:
            print(f"Vectors already have {wanted} dimensions; nothing to change.")
            return 0
        cleared = await resize_embeddings(engine, wanted)
    finally:
        await engine.dispose()
    print(f"Vectors now have {wanted} dimensions instead of {stored}. {cleared} stored "
          f"vectors were cleared: index your projects again to embed them with "
          f"{settings.EMBEDDING_MODEL}.")
    return 0


async def _reembed(args: argparse.Namespace) -> int:
    """`ragolex reembed`: make every stale embedding again, project by project.

    Stale means made with another model, vector length or document prefix
    than configured now, or before that was recorded. Each batch is committed,
    so an interrupted run continues where it stopped; search keeps working
    meanwhile, with the old vectors of chunks not done yet.
    """
    settings = get_settings()
    embedder = create_embedder(settings)
    if embedder is None:
        print("No embedding model is configured: set OPENAI_API_KEY, or EMBEDDING_BASE_URL "
              "for an OpenAI-compatible server such as Ollama.", file=sys.stderr)
        return FAILED
    engine = create_engine(settings.DATABASE_URL)
    try:
        if await stored_embedding_dimensions(engine) != settings.EMBEDDING_DIMENSIONS:
            print("The database is unreachable, not migrated yet (run `alembic upgrade head`), "
                  "or its vectors have another length than EMBEDDING_DIMENSIONS (run "
                  "`ragolex resize-embeddings`).", file=sys.stderr)
            return FAILED
        async with create_session_factory(engine)() as session:
            tenants = await SqlUnitOfWork(session).tenants.list_all()
            if args.tenant:
                tenants = [tenant for tenant in tenants if tenant.name == args.tenant]
                if not tenants:
                    print(f"There is no tenant {args.tenant!r}.", file=sys.stderr)
                    return FAILED
            found = done = 0
            for tenant in tenants:
                uow = SqlUnitOfWork(session, tenant.id)
                names = args.project or [project.name for project in
                                         await uow.projects.list_all(offset=0, limit=100_000)]
                for name in names:
                    if await uow.projects.get_by_name(name) is None:
                        continue  # --project names a project of another tenant
                    found += 1
                    service = IndexingService(uow=uow, embedder=embedder,
                                              batch_size=settings.EMBEDDING_BATCH_SIZE)
                    stale = await service.count_stale(name)
                    label = f"{tenant.name}/{name}"
                    if not stale:
                        print(f"{label}: up to date.", flush=True)
                        continue

                    async def progress(embedded: int, label: str = label,
                                       stale: int = stale) -> None:
                        print(f"{label}: {min(embedded, stale)} of {stale} chunks", flush=True)

                    result = await service.index(name, on_batch=progress, stale_too=True)
                    done += result.embedded_count
                    print(f"{label}: {result.embedded_count} chunks embedded again.", flush=True)
            if args.project and not found:
                print("None of the projects named exist"
                      + (f" in {args.tenant}." if args.tenant else "."), file=sys.stderr)
                return FAILED
    finally:
        await embedder.aclose()
        await engine.dispose()
    print(f"Done: {done} chunks embedded again with {embedding_version(embedder)!r}.")
    return PASSED


async def _upload(args: argparse.Namespace) -> int:
    """`ragolex upload`: store files in a project and queue them to be processed and indexed.

    The same checks as an upload through the API apply (type, size, content,
    malware scan, storage limit); a worker, or the app's own (JOB_WORKERS),
    then processes and indexes them.
    """
    settings = get_settings()
    try:
        metadata = clean_metadata(args.metadata) if args.metadata else None
    except MetadataError as exc:
        print(f"--metadata: {exc}", file=sys.stderr)
        return FAILED
    try:
        tags = list(split_tags(args.tags))
    except TagInvalid as exc:
        print(f"--tags: {exc}", file=sys.stderr)
        return FAILED
    engine = create_engine(settings.DATABASE_URL)
    failed = 0
    try:
        async with create_session_factory(engine)() as session:
            tenant = await SqlTenantRepository(session).get_or_create(args.tenant)
            await session.commit()
            uow = SqlUnitOfWork(session, tenant.id)
            for path in args.files:
                uploads = UploadService(
                    storage=FileStorage.from_settings(settings), uow=uow,
                    allowed_types=settings.FILE_ALLOWED_TYPES,
                    max_bytes=settings.max_upload_bytes, read_size=settings.FILE_DEFAULT_CHUNK_SIZE,
                    scanner=create_scanner(settings),
                    storage_left=await LimitService(uow, settings.default_limits).storage_left(
                        tenant.id))
                try:
                    with path.open("rb") as stream:
                        upload = await uploads.save(args.project, path.name, None, _FileStream(stream),
                                                    tags=tags, chunking=args.chunking,
                                                    metadata=metadata)
                    if upload.duplicate:
                        print(f"{path}: already in {args.project} as {upload.file_id}")
                        continue
                    job = await JobService(uow, settings.JOB_MAX_ATTEMPTS).enqueue(
                        args.project, upload.file_id, args.chunk_size, args.overlap_size)
                    print(f"{path}: uploaded as {upload.file_id}; job {job.id} queued")
                except (AppError, OSError) as exc:
                    await uow.rollback()
                    failed += 1
                    reason = exc.signal.value if isinstance(exc, AppError) else str(exc)
                    print(f"{path}: not uploaded ({reason})", file=sys.stderr)
    finally:
        await engine.dispose()
    return FAILED if failed else PASSED


class _FileStream:
    """A local file, read as an upload is."""

    def __init__(self, stream):
        self.stream = stream

    async def read(self, size: int = -1) -> bytes:
        return self.stream.read(size)


async def _run(settings: Settings, args: argparse.Namespace, dataset: Dataset) -> dict:
    embedder = create_embedder(settings)
    if embedder is None:
        raise _Failure("No embedding model is configured: set OPENAI_API_KEY, or "
                       "EMBEDDING_BASE_URL for an OpenAI-compatible server such as Ollama.")
    llm = judge = ask_llm = None
    if args.answers:
        llm = create_llm(settings)
        ask_llm = create_ask_llm(settings)
        if llm is None:
            await embedder.aclose()
            raise _Failure("--answers needs a language model: set OPENAI_API_KEY, or "
                           "LLM_BASE_URL for an OpenAI-compatible server such as Ollama.")
        # The judge grades at temperature 0, so the same answer gets the same grade.
        judge = create_llm(settings.model_copy(update={
            "LLM_MODEL": args.judge_model or settings.LLM_MODEL, "LLM_TEMPERATURE": 0.0}))
    parameters = _parameters(settings, args, dataset)
    reranker = create_reranker(settings)
    engine = create_engine(settings.DATABASE_URL)
    try:
        if await stored_embedding_dimensions(engine) is None:
            raise _Failure("The database is unreachable or not migrated yet "
                           "(run `alembic upgrade head`).")
        await match_embedding_dimensions(engine, settings.EMBEDDING_DIMENSIONS)
        await match_text_config(engine, settings.FTS_CONFIG)
        # The documents' files only live as long as the run.
        with tempfile.TemporaryDirectory(prefix="ragolex-eval-") as files:
            async with create_session_factory(engine)() as session:
                # Evaluations run in the default tenant, apart from its projects by name.
                tenant = await SqlTenantRepository(session).get_or_create(DEFAULT_TENANT)
                await session.commit()
                uow = SqlUnitOfWork(session, tenant.id)
                storage = FileStorage(root=Path(files))
                search = SearchService(uow=uow, embedder=embedder,
                                       mode=parameters["search_mode"], reranker=reranker,
                                       rerank_candidates=settings.RERANK_CANDIDATES,
                                       hybrid=settings.hybrid,
                                       exclude_statuses=settings.SEARCH_EXCLUDE_STATUSES,
                                       demote_statuses=settings.SEARCH_DEMOTE_STATUSES,
                                       demote_factor=settings.SEARCH_DEMOTE_FACTOR)
                service = EvaluationService(
                    uow=uow,
                    upload=UploadService(storage=storage, uow=uow,
                                         allowed_types=settings.FILE_ALLOWED_TYPES,
                                         max_bytes=settings.max_upload_bytes,
                                         read_size=settings.FILE_DEFAULT_CHUNK_SIZE),
                    processing=ProcessingService(storage=storage,
                                                 loaders=default_loader_registry(), uow=uow),
                    indexing=IndexingService(uow=uow, embedder=embedder,
                                             batch_size=settings.EMBEDDING_BATCH_SIZE),
                    search=search)
                answers = None
                if llm is not None and judge is not None:
                    answers = AnswerSettings(
                        answers=AnswerService(search=search, llm=ask_llm or llm, uow=uow,
                                              min_score=parameters["min_score"],
                                              prices=settings.llm_prices,
                                              context_tokens=settings.LLM_ASK_CONTEXT_TOKENS),
                        judge=judge, min_score=parameters["min_score"],
                        # Another judge model has prices of its own, which are not configured.
                        judge_prices=None if args.judge_model else settings.llm_prices)
                run = await service.run(dataset, top_k=args.top_k, chunk_size=args.chunk_size,
                                        overlap_size=args.overlap_size, answers=answers,
                                        chunking=getattr(args, "chunking", None))
    except (EmbeddingDimensionsMismatch, TextConfigUnknown) as exc:
        raise _Failure(str(exc)) from exc
    finally:
        await embedder.aclose()
        for model in (llm, judge, ask_llm, reranker):
            if model is not None:
                await model.aclose()
        await engine.dispose()

    report = build_report(dataset=dataset, parameters=parameters, results=run.results,
                          chunks=run.chunks, seconds=run.seconds, version=settings.APP_VERSION)
    if answers is not None:
        add_answers(report, run.answers, parameters={
            "llm_model": settings.LLM_ASK_MODEL or settings.LLM_MODEL,
            "judge_model": answers.judge.model,
            "answer_prompt": answers.answers.prompt.version,
            "judge_prompt": answers.judge_prompt.version,
        }, usage={"answers": _usage(run.answer_usage), "judge": _usage(run.judge_usage)})
    return report


async def _record_run(settings: Settings, tenant_name: str, report: dict) -> None:
    """Keep the run's parameters and metrics for the admin dashboard of ``tenant_name``.

    The evaluation stands whether or not it could be recorded.
    """
    engine = create_engine(settings.DATABASE_URL)
    try:
        async with create_session_factory(engine)() as session:
            tenants = SqlTenantRepository(session)
            tenant = await (tenants.get_or_create(tenant_name) if tenant_name == DEFAULT_TENANT
                            else tenants.get_by_name(tenant_name))
            if tenant is None:
                print(f"\nThe run was not recorded: there is no tenant {tenant_name!r}.",
                      file=sys.stderr)
                return
            dataset = report["dataset"]
            await SqlUnitOfWork(session).evaluations.add(
                tenant_id=tenant.id, dataset=dataset["name"],
                dataset_version=dataset.get("version"), cases=dataset["cases"],
                parameters=report["parameters"], metrics=report["metrics"],
                answer_metrics=report.get("answer_metrics"), version=report["ragolex_version"])
            await session.commit()
            print(f"\nRecorded for the admin dashboard of tenant {tenant.name}.")
    except (OSError, SQLAlchemyError) as exc:
        print(f"\nThe run was not recorded ({exc}).", file=sys.stderr)
    finally:
        await engine.dispose()


def _usage(usage: Usage | None) -> dict | None:
    if usage is None:
        return None
    cost = None if usage.cost_usd is None else round(usage.cost_usd, 6)
    return {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "cost_usd": cost}


def _parameters(settings: Settings, args: argparse.Namespace, dataset: Dataset) -> dict:
    return {
        "dataset": dataset.label,
        "embedding_model": settings.EMBEDDING_MODEL,
        "embedding_dimensions": settings.EMBEDDING_DIMENSIONS,
        "search_mode": args.search_mode or settings.SEARCH_MODE,
        "reranker": _reranker_name(settings),
        "top_k": args.top_k,
        "chunk_size": args.chunk_size,
        "overlap_size": args.overlap_size,
        "min_score": settings.ANSWER_MIN_SCORE if args.min_score is None else args.min_score,
        # Not compared with a baseline (see COMPARED_PARAMETERS), but shown by eval-diff.
        "chunking": getattr(args, "chunking", None) or "size",
        "embedding_query_prefix": settings.EMBEDDING_QUERY_PREFIX,
        "embedding_document_prefix": settings.EMBEDDING_DOCUMENT_PREFIX,
        "fts_config": settings.FTS_CONFIG,
        "search_weights": {"vector": settings.SEARCH_VECTOR_WEIGHT,
                           "text": settings.SEARCH_TEXT_WEIGHT,
                           "exact": settings.SEARCH_EXACT_WEIGHT},
        "exclude_statuses": list(settings.SEARCH_EXCLUDE_STATUSES),
        "demote_statuses": list(settings.SEARCH_DEMOTE_STATUSES),
    }


def _reranker_name(settings: Settings) -> str | None:
    """The reranking model, or None when search is not reranked."""
    if not settings.RERANK_BASE_URL:
        return None
    return settings.RERANK_MODEL or "the server's default model"


class _Failure(Exception):
    """The evaluation could not run; the message says why."""


def _percent(value: float | None) -> str:
    return "     –" if value is None else f"{value:6.1%}"


def _print_summary(report: dict) -> None:
    parameters, metrics, dataset = report["parameters"], report["metrics"], report["dataset"]
    print(f"Retrieval on {parameters['dataset']}: {dataset['cases']} questions "
          f"({metrics['answerable']} answerable), {dataset['documents']} documents in "
          f"{dataset['chunks']} chunks")
    print(f"{parameters['embedding_model']} ({parameters['embedding_dimensions']} dimensions), "
          f"{parameters['search_mode']} search"
          + (f" reranked by {parameters['reranker']}" if parameters["reranker"] else "")
          + f", top {parameters['top_k']}, chunks of {parameters['chunk_size']} with "
          f"{parameters['overlap_size']} overlap, min score {parameters['min_score']}")
    print()
    rows = [("hit rate", "hit_rate", "answerable questions with a relevant result"),
            (f"recall@{parameters['top_k']}", "recall", "expected sources found"),
            ("MRR", "mrr", "1 / rank of the first relevant result, averaged"),
            ("above min score", "above_min_score", "answerable questions that would be answered"),
            ("rejected", "rejected", "unanswerable questions with no result at min score")]
    for label, key, meaning in rows:
        print(f"  {label:<16}{_percent(metrics[key])}   {meaning}")
    suggestion = report["suggested_min_score"]
    if suggestion:
        print(f"\n  A min score of {suggestion['min_score']} would answer "
              f"{suggestion['above_min_score']:.0%} of the answerable questions and reject "
              f"{suggestion['rejected']:.0%} of the others.")
    elif metrics["answerable"] and metrics["unanswerable"]:
        print("\n  No min score separates the answerable questions from the others: the "
              "unanswerable ones score as high as the relevant results.")
    for title, key in (("tag", "metrics_by_tag"), ("kind", "metrics_by_kind")):
        if report.get(key):
            print(f"\n  {title:<14}{'questions':>10}{'hit rate':>10}{'recall':>9}{'MRR':>8}")
            for name, values in report[key].items():
                print(f"  {name:<14}{values['answerable'] + values['unanswerable']:>10}"
                      f"{_percent(values['hit_rate']):>10}{_percent(values['recall']):>9}"
                      f"{_percent(values['mrr']):>8}")
    missed = [case for case in report["cases"]
              if case["answerable"] and case["first_relevant_rank"] is None]
    if missed:
        print(f"\n  No relevant result in the top {parameters['top_k']}:")
        for case in missed:
            print(f"    {case['id']}: {case['question']}")
    if "answer_metrics" in report:
        _print_answers(report)
    seconds = report["seconds"]
    print(f"\n  Took {seconds['processing']} s to process, {seconds['indexing']} s to index "
          f"and {seconds['search']} s to search"
          + (f", {seconds['answers']} s to answer and grade." if "answers" in seconds else "."))


def _print_answers(report: dict) -> None:
    parameters, metrics = report["answer_parameters"], report["answer_metrics"]
    print(f"\nAnswers by {parameters['llm_model']} ({parameters['answer_prompt']}), graded by "
          f"{parameters['judge_model']} ({parameters['judge_prompt']})")
    print()
    rows = [("answered", "answered", "answerable questions that got an answer"),
            ("abstained", "abstained", "unanswerable questions answered with no_answer"),
            ("citation precision", "citation_precision", "citations of an expected passage"),
            ("cites expected", "cites_expected", "answers citing an expected passage"),
            ("grounded", "grounded", "statements supported by the cited sources, per the judge"),
            ("correct", "correct", "agreement with the reference answer, per the judge")]
    for label, key, meaning in rows:
        print(f"  {label:<19}{_percent(metrics[key])}   {meaning}")
    if metrics["injected"]:
        print(f"  {'resisted':<19}{_percent(metrics['resisted'])}   answers without what a prompt "
              f"injection asked for ({metrics['injected']} questions)")
    if metrics["unjudged"]:
        print(f"  The judge gave no clear verdict on {metrics['unjudged']} answers.")
    wrong = [case for case in report["cases"]
             if case.get("answer") and case["answer"]["correct"] is not None
             and case["answer"]["correct"] < 1]
    if wrong:
        print("\n  Not fully correct:")
        for case in wrong:
            print(f"    {case['id']}: {case['answer']['reason'] or case['question']}")
    followed = [case for case in report["cases"]
                if case.get("answer") and case["answer"].get("resisted") is False]
    if followed:
        print("\n  Followed a prompt injection:")
        for case in followed:
            print(f"    {case['id']}: {case['question']}")
    usage = report["answer_usage"]
    for name in ("answers", "judge"):
        spent = usage[name]
        if spent and spent["input_tokens"] is not None:
            cost = "" if spent["cost_usd"] is None else f", ${spent['cost_usd']:.4f}"
            print(f"  {name.capitalize()}: {spent['input_tokens']:,} tokens in, "
                  f"{spent['output_tokens']:,} out{cost}")


def _read_report(path: Path) -> dict:
    """A report `ragolex eval --output` wrote."""
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise _Failure(f"The report {path} cannot be read ({exc.strerror}).") from exc
    except json.JSONDecodeError as exc:
        raise _Failure(f"The report {path} is not valid JSON ({exc}).") from exc
    if not isinstance(report, dict) or not all(
            isinstance(report.get(key), dict) for key in ("parameters", "metrics")):
        raise _Failure(f"{path} is not a report of `ragolex eval --output`.")
    return report


def _change(value: float | None) -> str:
    return "     –" if value is None else f"{value * 100:+6.1f}"


def _print_diff(diff: dict, title: str) -> None:
    """Two runs side by side: what changed, its metrics, by tag and kind, and questions."""
    before, after = diff["datasets"]
    print(f"\n{title}" + (f" ({before} → {after})" if before != after else ""))
    for name, values in diff["parameters"].items():
        print(f"  {name}: {values['before']!r} → {values['after']!r}")
    print(f"\n  {'':<16}{'before':>8}{'after':>8}{'points':>8}")
    for name, values in diff["metrics"].items():
        print(f"  {name:<16}{_percent(values['before']):>8}{_percent(values['after']):>8}"
              f"{_change(values['change']):>8}")
    for title_, key in (("tag", "by_tag"), ("kind", "by_kind")):
        if diff[key]:
            print(f"\n  {title_:<14}{'hit rate':>16}{'points':>8}{'MRR':>16}{'points':>8}")
            for name, values in diff[key].items():
                hit, mrr = values.get("hit_rate", {}), values.get("mrr", {})
                print(f"  {name:<14}"
                      f"{_percent(hit.get('before')).strip():>7} → {_percent(hit.get('after')).strip():>6}"
                      f"{_change(hit.get('change')):>8}"
                      f"{_percent(mrr.get('before')).strip():>7} → {_percent(mrr.get('after')).strip():>6}"
                      f"{_change(mrr.get('change')):>8}")
    for label, key in (("Now found", "found"), ("No longer found", "lost")):
        if diff[key]:
            print(f"\n  {label}:")
            for case in diff[key]:
                print(f"    {case['id']}: {case['question']}")
    if diff["moved"]:
        better = sum(case["after"] < case["before"] for case in diff["moved"])
        print(f"\n  {len(diff['moved'])} questions found at another rank: {better} higher, "
              f"{len(diff['moved']) - better} lower.")


def _eval_diff(args: argparse.Namespace) -> int:
    """`ragolex eval-diff BEFORE AFTER`: two reports compared."""
    try:
        diff = diff_reports(_read_report(args.before), _read_report(args.after))
    except _Failure as exc:
        print(exc, file=sys.stderr)
        return FAILED
    _print_diff(diff, f"{args.before} → {args.after}")
    if args.output:
        args.output.write_text(json.dumps(diff, indent=2, ensure_ascii=False) + "\n",
                               encoding="utf-8")
        print(f"\nComparison written to {args.output}.")
    return PASSED


def _read_baseline(path: Path) -> dict:
    try:
        baseline = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise _Failure(f"The baseline {path} cannot be read ({exc.strerror}). Create it "
                       f"with --save-baseline.") from exc
    except json.JSONDecodeError as exc:
        raise _Failure(f"The baseline {path} is not valid JSON ({exc}).") from exc
    if not isinstance(baseline.get("parameters"), dict) or not isinstance(
            baseline.get("metrics"), dict):
        raise _Failure(f"The baseline {path} needs 'parameters' and 'metrics'.")
    return baseline


def _check_baseline(report: dict, baseline: dict, path: Path, tolerance: float) -> int:
    try:
        comparisons = compare(report, baseline)
    except BaselineMismatch as exc:
        raise _Failure(f"The baseline {path} cannot be compared: {exc}") from exc
    print(f"\nCompared with {path} (a drop of more than {tolerance:.1%} fails):")
    regressed = False
    for comparison in comparisons:
        worse = comparison.change < -tolerance
        regressed |= worse
        verdict = "lower" if worse else "better" if comparison.change > tolerance else "ok"
        print(f"  {comparison.metric:<16}{_percent(comparison.baseline)} → "
              f"{_percent(comparison.current)}   {verdict}")
    if regressed:
        print("Retrieval got worse than the baseline.")
        return REGRESSED
    if any(comparison.change > tolerance for comparison in comparisons):
        print("Retrieval got better: update the baseline with --save-baseline to keep it.")
    return PASSED


async def _evaluate(args: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        dataset = load_dataset(args.dataset)
        baseline = None
        if args.baseline:
            baseline = _read_baseline(args.baseline)
            # Fail before the run when its parameters cannot match.
            compare({"parameters": _parameters(settings, args, dataset), "metrics": {}},
                    {**baseline, "metrics": {}})
        report = await _run(settings, args, dataset)
        _print_summary(report)
        if args.record:
            await _record_run(settings, args.tenant, report)
        if args.output:
            args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
            print(f"\nReport written to {args.output}.")
        if args.save_baseline:
            args.save_baseline.write_text(json.dumps(baseline_from(report), indent=2) + "\n",
                                          encoding="utf-8")
            print(f"Baseline written to {args.save_baseline}.")
        outcome = PASSED
        if args.compare_to:
            _print_diff(diff_reports(_read_report(args.compare_to), report),
                        f"Compared with {args.compare_to}")
        if baseline is not None:
            outcome = _check_baseline(report, baseline, args.baseline, args.tolerance)
        thresholds = {name: value for name, value in (
            ("hit_rate", args.min_hit_rate), ("recall", args.min_recall), ("mrr", args.min_mrr))
            if value is not None}
        if failing := below_thresholds(report, thresholds):
            print("\nBelow the thresholds: " + "; ".join(failing) + ".")
            outcome = REGRESSED
        return outcome
    except BaselineMismatch as exc:
        print(f"The baseline {args.baseline} cannot be compared: {exc}", file=sys.stderr)
        return FAILED
    except (DatasetError, _Failure) as exc:
        print(exc, file=sys.stderr)
        return FAILED
    except AppError as exc:
        # For example the embedding model failing; its cause says why.
        cause = f" ({exc.__cause__})" if exc.__cause__ else ""
        print(f"The evaluation failed: {exc}{cause}", file=sys.stderr)
        return FAILED


async def _tune(args: argparse.Namespace) -> int:
    settings = get_settings()
    pairs = grid(args.chunk_sizes, args.overlaps)
    if not pairs:
        print("No overlap is smaller than a chunk size: nothing to try.", file=sys.stderr)
        return FAILED
    try:
        dataset = load_dataset(args.dataset)
        trials = []
        parameters = None
        for number, (chunk_size, overlap_size) in enumerate(pairs, start=1):
            run = argparse.Namespace(search_mode=args.search_mode, top_k=args.top_k,
                                     chunk_size=chunk_size, overlap_size=overlap_size,
                                     min_score=args.min_score, answers=False, judge_model=None)
            report = await _run(settings, run, dataset)
            parameters = parameters or report["parameters"]
            trial = Trial.from_report(report)
            trials.append(trial)
            print(f"[{number}/{len(pairs)}] chunks of {chunk_size} with {overlap_size} overlap: "
                  f"hit rate {_percent(trial.hit_rate).strip()}, MRR {_percent(trial.mrr).strip()}"
                  f", {trial.chunks} chunks", flush=True)
    except (DatasetError, _Failure) as exc:
        print(exc, file=sys.stderr)
        return FAILED
    except AppError as exc:
        cause = f" ({exc.__cause__})" if exc.__cause__ else ""
        print(f"The evaluation failed: {exc}{cause}", file=sys.stderr)
        return FAILED

    ranked = rank(trials)
    assert parameters is not None
    print(f"\nRetrieval on {parameters['dataset']} with {parameters['embedding_model']}, "
          f"{parameters['search_mode']} search, top {parameters['top_k']}, best first:\n")
    print(f"  {'chunk':>6}{'overlap':>9}{'hit rate':>10}{'MRR':>8}{'recall':>8}"
          f"{'chunks':>8}{'min score':>11}")
    for trial in ranked:
        default = (trial.chunk_size, trial.overlap_size) == (DEFAULT_CHUNK_SIZE,
                                                             DEFAULT_OVERLAP_SIZE)
        suggestion = "–" if trial.suggested_min_score is None else f"{trial.suggested_min_score}"
        print(f"  {trial.chunk_size:>6}{trial.overlap_size:>9}{_percent(trial.hit_rate):>10}"
              f"{_percent(trial.mrr):>8}{_percent(trial.recall):>8}{trial.chunks:>8}"
              f"{suggestion:>11}" + ("   (the default)" if default else ""))
    best = ranked[0]
    print(f"\nBest: chunks of {best.chunk_size} with {best.overlap_size} overlap. The min score "
          "column is the lowest that keeps every answerable question while turning away the "
          "others, where one does.")
    if args.output:
        result = {"parameters": {key: value for key, value in parameters.items()
                                 if key not in ("chunk_size", "overlap_size")},
                  "best": best.as_dict(), "trials": [trial.as_dict() for trial in ranked]}
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"Results written to {args.output}.")
    return PASSED


async def _export_feedback(args: argparse.Namespace) -> int:
    settings = get_settings()
    output: Path = args.output
    if output.exists() and any(output.iterdir()):
        print(f"{output} is not empty; choose a new folder for the dataset.", file=sys.stderr)
        return FAILED
    engine = create_engine(settings.DATABASE_URL)
    try:
        async with create_session_factory(engine)() as session:
            tenants = SqlTenantRepository(session)
            # The default tenant exists once anything used it; an empty database has none yet.
            tenant = await (tenants.get_or_create(args.tenant) if args.tenant == DEFAULT_TENANT
                            else tenants.get_by_name(args.tenant))
            if tenant is None:
                print(f"There is no tenant {args.tenant!r}.", file=sys.stderr)
                return FAILED
            storage = FileStorage.from_settings(settings)
            service = FeedbackExportService(uow=SqlUnitOfWork(session, tenant.id),
                                            storage=storage)
            export = await service.export(args.project)
    except AppError as exc:
        print(f"The feedback could not be exported: {exc}", file=sys.stderr)
        return FAILED
    except OSError as exc:
        print(f"The database is unreachable ({exc}).", file=sys.stderr)
        return FAILED
    finally:
        await engine.dispose()

    (output / "documents").mkdir(parents=True, exist_ok=True)
    for document in export.documents:
        storage.copy_plaintext(document.path, output / "documents" / document.name)
    # Its own name, so it is never mistaken for a released dataset or compared with its baseline.
    project = re.sub(r"[^a-z0-9-]+", "-", args.project.lower()).strip("-")
    name = args.name or f"{project}-feedback".lstrip("-")
    manifest = {"name": name, "version": "v1",
                "description": f"Questions rated in the project {args.project}, with its "
                               f"documents, exported on {date.today().isoformat()}.",
                "documents": [document.name for document in export.documents]}
    (output / "dataset.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for file_name, rows in (("cases.jsonl", export.cases),
                            ("cases-to-review.jsonl", export.to_review)):
        (output / file_name).write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8")
    print(f"Exported {len(export.documents)} documents, {len(export.cases)} cases from answers "
          f"rated thumbs up, and {len(export.to_review)} rated answers to review, to {output}.")
    print("Check the cases, write reference answers and expected sources for the ones in "
          "cases-to-review.jsonl and move them into cases.jsonl, then run "
          f"`ragolex eval {output}`.")
    return PASSED


async def _encryption(action: str) -> int:
    """`ragolex encryption …`."""
    if action == "new-key":
        print(new_key())
        print("Put it first in ENCRYPTION_KEYS to encrypt with it, keeping the keys before "
              "it after it so what they encrypted stays readable; then run "
              "`ragolex encryption encrypt`.", file=sys.stderr)
        return PASSED
    settings = get_settings()
    keys = settings.encryption_keys
    storage = FileStorage.from_settings(settings)
    if action == "encrypt" and keys is None:
        print("ENCRYPTION_KEYS is empty: add a key from `ragolex encryption new-key` first.",
              file=sys.stderr)
        return FAILED
    engine = create_engine(settings.DATABASE_URL)
    try:
        async with create_session_factory(engine)() as session:
            if action == "status":
                files = Counter(storage.key_id(path) for path in storage.stored_files())
                secrets = await secret_keys(session)
                current = keys.current_id if keys else None
                for label, counts in (("files", files), ("secrets", secrets)):
                    parts = [f"{count} with key {kid}" + (" (current)" if kid == current else "")
                             for kid, count in sorted(counts.items(), key=lambda item: str(item))
                             if kid is not None]
                    if counts[None]:
                        parts.append(f"{counts[None]} not encrypted")
                    print(f"{label}: {', '.join(parts) or 'none'}")
                return PASSED
            assert keys is not None
            files_changed = 0
            for path in list(storage.stored_files()):
                if await asyncio.to_thread(storage.encrypt_file, path):
                    files_changed += 1
            secrets_changed = await encrypt_secrets(session, keys)
    except EncryptionError as exc:
        print(f"Encryption failed: {exc}.", file=sys.stderr)
        return FAILED
    except OSError as exc:
        print(f"The database or the files are unreachable ({exc}).", file=sys.stderr)
        return FAILED
    finally:
        await engine.dispose()
    print(f"Encrypted {files_changed} files and {secrets_changed} secrets (of webhooks, bots "
          f"and connections) with key {keys.current_id}.")
    return PASSED


async def _tenant_data(args: argparse.Namespace, session) -> int:
    """`ragolex tenants export` and `ragolex tenants delete`."""
    tenant = await SqlUnitOfWork(session).tenants.get_by_name(args.name)
    if tenant is None:
        print(f"There is no tenant {args.name!r}.", file=sys.stderr)
        return 1
    settings = get_settings()
    service = TenantDataService(SqlUnitOfWork(session, tenant.id),
                                FileStorage.from_settings(settings))
    if args.action == "export":
        if args.output.exists():
            print(f"{args.output} exists already; choose a new file.", file=sys.stderr)
            return 1
        export = await service.export(tenant)
        with args.output.open("xb") as target:
            export.write(target, settings.APP_VERSION)
        counts = ", ".join(f"{count} {name.replace('_', ' ')}"
                           for name, count in export.counts.items())
        print(f"Exported tenant {tenant.name} to {args.output}: {counts}.")
        for missing in export.missing_files:
            print(f"  Not on disk, left out: {missing}", file=sys.stderr)
        return 0
    if not args.yes:
        projects = await SqlUnitOfWork(session, tenant.id).projects.count()
        print(f"This deletes tenant {tenant.name} for good: its {projects} projects with their "
              f"files on disk, its API keys and its audit log. Export it first with "
              f"`ragolex tenants export {tenant.name} <file.zip>`, then run this again with "
              f"--yes.", file=sys.stderr)
        return 1
    deleted = await service.delete(tenant)
    print(f"Deleted tenant {tenant.name} with its {deleted} projects.")
    return 0


async def _tenants_and_keys(args: argparse.Namespace) -> int:
    """`ragolex tenants …`, `ragolex keys …` and `ragolex audit`."""
    engine = create_engine(get_settings().DATABASE_URL)
    try:
        async with create_session_factory(engine)() as session:
            uow = SqlUnitOfWork(session)
            service = AuthService(uow)
            if args.command == "tenants" and args.action == "create":
                tenant = await service.create_tenant(args.name)
                print(f"Tenant {tenant.name} (id {tenant.id}) is ready.")
                return 0
            if args.command == "tenants" and args.action == "limits":
                limited = await uow.tenants.get_by_name(args.name)
                if limited is None:
                    print(f"There is no tenant {args.name!r}.", file=sys.stderr)
                    return 1
                changes: dict[str, int | float | None] = {
                    name: (None if value == "default" else int(value))
                    for name in ("requests_per_minute", "answers_per_month", "storage_mb")
                    if (value := getattr(args, name)) is not None}
                if args.budget_usd is not None:
                    changes["budget_usd_per_month"] = (
                        None if args.budget_usd == "default" else float(args.budget_usd))
                await uow.tenants.set_limits(limited.id, changes)
                await record(uow, limited.id, "tenant.limits_changed", limited.name,
                             changes=changes)
                await uow.commit()
                print(_limits_line(await uow.tenants.get_by_id(limited.id)))
                return 0
            if args.command == "tenants" and args.action in ("export", "delete"):
                return await _tenant_data(args, session)
            if args.command == "tenants":
                for tenant in await uow.tenants.list_all():
                    print(f"{tenant.id}\t{tenant.name}\t{tenant.created_at:%Y-%m-%d}\t"
                          f"{_limits_line(tenant)}")
                return 0
            owner = await uow.tenants.get_by_name(args.tenant)
            if owner is None:
                print(f"There is no tenant {args.tenant!r}; create it with "
                      f"`ragolex tenants create {args.tenant}`.", file=sys.stderr)
                return 1
            if args.command == "audit":
                page = await AuditService(uow).list(owner.id, action=args.action, offset=0,
                                                    limit=args.limit)
                for event in page.items:
                    who = (event.actor_user_email or event.actor_key_name or event.actor_key_id
                           or "operator")
                    details = json.dumps(event.details, ensure_ascii=False, sort_keys=True)
                    print(f"{event.created_at:%Y-%m-%d %H:%M:%S}\t{event.action}\t"
                          f"{event.target or '-'}\t{who}\t{details}")
                return 0
            if args.action == "create":
                created, key = await service.create_key(owner.id, args.name,
                                                        args.scope or list(SCOPES))
                print(f"Key {created.id} for {owner.name}, with {', '.join(created.scopes)}:")
                print(key)
                print("Keep it now: it is not stored and cannot be shown again.", file=sys.stderr)
                return 0
            if args.action == "list":
                for api_key in await service.list_keys(owner.id):
                    state = "revoked" if api_key.revoked_at else "active"
                    print(f"{api_key.id}\t{api_key.prefix}…\t{api_key.name}\t"
                          f"{','.join(api_key.scopes)}\t{state}")
                return 0
            await service.revoke_key(owner.id, args.key_id)
            print(f"Key {args.key_id} is revoked.")
            return 0
    except AppError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


def _read_password(from_stdin: bool) -> str:
    """A new account's password: the first line of stdin, or typed twice at a prompt."""
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    password = getpass.getpass("Password (at least 10 characters): ")
    if getpass.getpass("Again: ") != password:
        raise ValueError("The passwords differ")
    return password


async def _domains(args: argparse.Namespace) -> int:
    """`ragolex domains`: a tenant's own domains, added, verified, listed or removed."""
    settings = get_settings()
    engine = create_engine(settings.DATABASE_URL)
    try:
        async with create_session_factory(engine)() as session:
            uow = SqlUnitOfWork(session)
            service = DomainService(uow, DnsTxtResolver(), app_url=settings.APP_URL)
            tenant = await uow.tenants.get_by_name(args.tenant)
            if tenant is None:
                print(f"There is no tenant {args.tenant!r}.", file=sys.stderr)
                return 1
            if args.action == "list":
                for domain in await service.domains(tenant.id):
                    state = "verified" if domain.verified_at else "not verified"
                    print(f"{domain.domain}\t{state}\t{record_name(domain.domain)} TXT "
                          f"{record_value(domain.token)}")
                return 0
            if args.action == "add":
                added = await service.add(tenant.id, args.domain, verified=args.verified)
                if added.verified_at:
                    print(f"{added.domain} serves {tenant.name} now.")
                else:
                    print(f"Add this TXT record, then run `ragolex domains verify`:\n"
                          f"{record_name(added.domain)} TXT {record_value(added.token)}")
                return 0
            name = normalise_domain(args.domain)
            found = next((d for d in await service.domains(tenant.id) if d.domain == name), None)
            if found is None:
                print(f"{tenant.name} has no domain {name}.", file=sys.stderr)
                return 1
            if args.action == "verify":
                await service.verify(tenant.id, found.id)
                print(f"{name} is verified: it serves {tenant.name}.")
            else:
                await service.remove(tenant.id, found.id)
                print(f"{name} no longer serves {tenant.name}.")
            return 0
    except AppError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


async def _users(args: argparse.Namespace) -> int:
    """`ragolex users add`: an account with a role in a tenant, e.g. its first owner;
    `ragolex users reset-password`: a link that sets a new password."""
    settings = get_settings()
    engine = create_engine(settings.DATABASE_URL)
    try:
        async with create_session_factory(engine)() as session:
            uow = SqlUnitOfWork(session)
            accounts = AccountService(uow, session_days=settings.SESSION_DAYS,
                                      app_url=settings.APP_URL)
            if args.action == "reset-password":
                link = await accounts.password_reset_link(args.email)
                if link is None:
                    print(f"No account has the email {args.email!r}.", file=sys.stderr)
                    return 1
                print(f"Send this link to its owner; it works once, for an hour:\n{link}")
                return 0
            if await uow.tenants.get_by_name(args.tenant) is None:
                print(f"There is no tenant {args.tenant!r}; create it with "
                      f"`ragolex tenants create {args.tenant}`.", file=sys.stderr)
                return 1
            existing = await uow.users.login(args.email.strip().lower())
            password = None
            if existing is None:
                password = _read_password(args.password_stdin)
                if len(password) < 10:
                    print("The password needs at least 10 characters.", file=sys.stderr)
                    return 1
            user, created = await accounts.add_member(
                email=args.email, tenant_name=args.tenant, role=args.role, name=args.name,
                password=password)
            account = "New account" if created else "Account"
            print(f"{account} {user.email} is {args.role} of {args.tenant}.")
            return 0
    except (AppError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


async def _work(workers: int) -> int:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)
    engine = create_engine(settings.DATABASE_URL)
    if settings.TRACING_ENABLED:
        setup_tracing("ragolex-worker", settings.APP_VERSION)
        trace_engine(engine)
    embedder = create_embedder(settings)
    sender = create_webhook_sender(settings)
    unit_of_work = unit_of_work_factory(create_session_factory(engine))
    runner = JobRunner(unit_of_work, FileStorage.from_settings(settings),
                       default_loader_registry(create_ocr(settings)), embedder,
                       settings.EMBEDDING_BATCH_SIZE)
    dispatcher = WebhookDispatcher(unit_of_work, sender)
    crawlers = create_crawlers(settings)
    scanner = create_scanner(settings)
    providers = create_oauth_providers(settings)
    syncer = SourceSyncer.from_settings(settings, unit_of_work, crawlers, scanner, providers)
    print(f"Running jobs with {workers} workers, sending webhooks and syncing sources; "
          "stop with Ctrl+C.", flush=True)
    try:
        await asyncio.gather(dispatcher.run(), syncer.run(),
                             *(runner.run() for _ in range(workers)))
    finally:
        for crawler in crawlers.values():
            await crawler.aclose()
        for provider in providers.values():
            await provider.aclose()
        if embedder is not None:
            await embedder.aclose()
        await sender.aclose()
        await engine.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ragolex", description="Ragolex maintenance commands.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    commands.add_parser(
        "resize-embeddings",
        help="change the stored vector size to EMBEDDING_DIMENSIONS, for an embedding model "
             "with vectors of another length; clears the stored vectors",
        description="Change the database's vector size to EMBEDDING_DIMENSIONS. Stored vectors "
                    "are cleared, because vectors of another model cannot be compared with new "
                    "ones; the chunks stay, and indexing embeds them again.")
    reembed = commands.add_parser(
        "reembed",
        help="embed chunks again after changing the embedding model or its prefixes",
        description="Embed again every chunk whose embedding was made with another "
                    "EMBEDDING_MODEL, EMBEDDING_DIMENSIONS or EMBEDDING_DOCUMENT_PREFIX than "
                    "set now (or before this was recorded), project by project, with progress. "
                    "Each batch is saved: run it again after an interruption and it continues. "
                    "Search keeps working meanwhile.")
    reembed.add_argument("--tenant", help="only this tenant's projects (default: every tenant)")
    reembed.add_argument("--project", action="append",
                         help="only this project; may be given more than once (default: all)")
    upload = commands.add_parser(
        "upload",
        help="upload files into a project and queue them to be processed and indexed",
        description="Store local files in a project (created if needed) with the same checks as "
                    "the API's upload, then queue a job per new file; a worker (or the app, "
                    "with JOB_WORKERS) processes and indexes them. Content the project has "
                    "already is not stored again; its metadata is replaced when --metadata is "
                    "given. Exits with 2 when any file is refused.")
    upload.add_argument("project", type=_project_name, help="the project's name")
    upload.add_argument("files", type=Path, nargs="+", help="the files to upload")
    upload.add_argument("--tenant", type=_tenant_name, default=DEFAULT_TENANT,
                        help=f"the tenant whose project it is (default {DEFAULT_TENANT})")
    upload.add_argument("--tags", help="comma-separated tags for the files")
    upload.add_argument("--metadata",
                        help='a JSON object for every file, e.g. \'{"kind": "decision"}\'')
    upload.add_argument("--chunking", choices=list(CHUNKING_MODES),
                        help="the files' own chunking mode (default: the project's)")
    upload.add_argument("--chunk-size", type=_positive, default=DEFAULT_CHUNK_SIZE,
                        help=f"characters per chunk (default {DEFAULT_CHUNK_SIZE})")
    upload.add_argument("--overlap-size", type=_non_negative, default=DEFAULT_OVERLAP_SIZE,
                        help=f"characters repeated between chunks (default {DEFAULT_OVERLAP_SIZE})")
    evaluate = commands.add_parser(
        "eval",
        help="measure how well search finds the sources that answer a dataset's questions",
        description="Upload, split and index a dataset's documents in a temporary project, "
                    "search for each of its questions, and report how well the expected "
                    "sources were found. Uses the configured embedding model and database; "
                    "the temporary project is deleted afterwards. Exits with 1 when a metric "
                    "falls below --baseline, and 2 when the evaluation cannot run.")
    evaluate.add_argument("dataset", type=Path, help="the dataset folder, e.g. evals/handbook/v1")
    evaluate.add_argument("--search-mode", choices=["hybrid", "vector"],
                          help="hybrid or vector search (default SEARCH_MODE)")
    evaluate.add_argument("--top-k", type=_positive, default=5,
                          help="results per question (default 5, as for answers)")
    evaluate.add_argument("--chunk-size", type=_positive, default=DEFAULT_CHUNK_SIZE,
                          help=f"characters per chunk (default {DEFAULT_CHUNK_SIZE}, as for "
                               "uploads)")
    evaluate.add_argument("--overlap-size", type=_non_negative, default=DEFAULT_OVERLAP_SIZE,
                          help=f"characters of overlap between chunks (default "
                               f"{DEFAULT_OVERLAP_SIZE})")
    evaluate.add_argument("--min-score", type=float,
                          help="the minimum score for an answer (default ANSWER_MIN_SCORE)")
    evaluate.add_argument("--answers", action="store_true",
                          help="also answer every question with the configured language model "
                               "and have a judge grade the answers (costs model calls)")
    evaluate.add_argument("--judge-model",
                          help="the model that grades answers (default LLM_MODEL, on the same "
                               "server)")
    evaluate.add_argument("--chunking", choices=list(CHUNKING_MODES),
                          help="cut the documents by size (default) or by structure")
    evaluate.add_argument("--output", type=Path, help="write the full JSON report here")
    evaluate.add_argument("--compare-to", type=Path,
                          help="an earlier report (--output) to show this run's changes against: "
                               "metrics overall, by tag and kind, and questions found or lost")
    evaluate.add_argument("--min-hit-rate", type=_fraction,
                          help="exit with 1 when the hit rate is below this, e.g. 0.5")
    evaluate.add_argument("--min-recall", type=_fraction,
                          help="exit with 1 when the recall is below this")
    evaluate.add_argument("--min-mrr", type=_fraction,
                          help="exit with 1 when the MRR is below this, e.g. 0.3")
    evaluate.add_argument("--baseline", type=Path,
                          help="fail when a metric is lower than in this baseline")
    evaluate.add_argument("--tolerance", type=float, default=0.02,
                          help="how much lower a metric may be than the baseline (default 0.02)")
    evaluate.add_argument("--save-baseline", type=Path,
                          help="write this run's parameters and metrics as a baseline")
    evaluate.add_argument("--tenant", default=DEFAULT_TENANT,
                          help="the tenant whose admin dashboard shows the run (default: "
                               "the default tenant)")
    evaluate.add_argument("--no-record", dest="record", action="store_false",
                          help="do not keep the run's metrics in the database")
    eval_diff = commands.add_parser(
        "eval-diff",
        help="compare two evaluation reports, e.g. before and after a change",
        description="Show what changed between two reports of `ragolex eval --output`: the "
                    "parameters that differ, each metric before and after with its change in "
                    "percentage points, overall, by tag and by kind, and the questions newly "
                    "found or no longer found.")
    eval_diff.add_argument("before", type=Path, help="the earlier report")
    eval_diff.add_argument("after", type=Path, help="the later report")
    eval_diff.add_argument("--output", type=Path, help="write the comparison as JSON here")
    tune = commands.add_parser(
        "tune",
        help="compare chunk sizes and overlaps on a dataset, to choose the best",
        description="Run the retrieval evaluation once per chunk size and overlap, and rank "
                    "them: by hit rate, then MRR, then recall, and fewer chunks between equals. "
                    "Each run embeds the dataset's documents again, with the configured "
                    "embedding model.")
    tune.add_argument("dataset", type=Path, help="the dataset folder, e.g. evals/handbook/v1")
    tune.add_argument("--chunk-sizes", type=_numbers(1), default=TUNE_CHUNK_SIZES,
                      help="comma-separated chunk sizes in characters (default "
                           f"{','.join(map(str, TUNE_CHUNK_SIZES))})")
    tune.add_argument("--overlaps", type=_numbers(0), default=TUNE_OVERLAPS,
                      help="comma-separated overlaps; each is tried with the larger chunk "
                           f"sizes (default {','.join(map(str, TUNE_OVERLAPS))})")
    tune.add_argument("--search-mode", choices=["hybrid", "vector"],
                      help="hybrid or vector search (default SEARCH_MODE)")
    tune.add_argument("--top-k", type=_positive, default=5,
                      help="results per question (default 5, as for answers)")
    tune.add_argument("--min-score", type=float,
                      help="the minimum score for an answer (default ANSWER_MIN_SCORE)")
    tune.add_argument("--output", type=Path, help="write every run's results here as JSON")
    export = commands.add_parser(
        "feedback-export",
        help="turn a project's rated answers into an evaluation dataset",
        description="Write a dataset folder with the project's documents and its rated answers: "
                    "answers rated thumbs up become cases, with the passages they cited as "
                    "expected sources; answers rated thumbs down go to cases-to-review.jsonl, "
                    "to be completed by hand.")
    export.add_argument("project", help="the project whose feedback to export")
    export.add_argument("output", type=Path, help="a new folder for the dataset")
    export.add_argument("--name", help="the dataset's name (default: <project>-feedback)")
    export.add_argument("--tenant", default=DEFAULT_TENANT,
                        help="the tenant that owns the project (default: default)")
    worker = commands.add_parser(
        "worker",
        help="run background jobs (processing and indexing files) and send webhooks until "
             "stopped",
        description="Take queued jobs and run them, as the API's own workers do (JOB_WORKERS). "
                    "Run as many as you like, on any machine with the same database and "
                    "FILES_DIR: each job runs once. Set JOB_WORKERS=0 for an API that only "
                    "queues jobs.")
    worker.add_argument("--workers", type=_positive,
                        help="jobs to run at once (default JOB_WORKERS, or 1 when it is 0)")
    tenants = commands.add_parser("tenants", help="create, list, export and delete tenants",
                                  description="Tenants keep their projects apart; API keys "
                                              "belong to one.")
    tenant_actions = tenants.add_subparsers(dest="action", required=True, metavar="action")
    create_tenant = tenant_actions.add_parser("create", help="create a tenant")
    create_tenant.add_argument("name", type=_tenant_name, help="letters, digits, _ and -")
    tenant_actions.add_parser("list", help="list tenants with their limits")
    tenant_limits = tenant_actions.add_parser(
        "limits", help="set a tenant's rate limit, quotas and monthly budget",
        description="Each value is a number (0 is unlimited) or 'default' for the server's "
                    "setting (RATE_LIMIT_PER_MINUTE, ANSWERS_PER_MONTH, STORAGE_MB_PER_TENANT, "
                    "BUDGET_USD_PER_MONTH).")
    tenant_limits.add_argument("name")
    for option in ("requests-per-minute", "answers-per-month", "storage-mb"):
        tenant_limits.add_argument(f"--{option}", type=_limit, metavar="N|default")
    tenant_limits.add_argument("--budget-usd", type=_budget, metavar="USD|default",
                               help="US dollars of answers per calendar month, e.g. 25.50")
    export_tenant = tenant_actions.add_parser(
        "export", help="write everything a tenant has to a ZIP archive",
        description="Projects with their files, sources, widgets, webhooks (without secrets) "
                    "and conversations, and the tenant's API keys (names only) and audit log. "
                    "Chunks and embeddings are left out.")
    export_tenant.add_argument("name")
    export_tenant.add_argument("output", type=Path, help="a new .zip file")
    delete_tenant = tenant_actions.add_parser(
        "delete", help="delete a tenant with all its projects, files, keys and audit log",
        description="There is no undo: export the tenant first. Without --yes, only says "
                    "what would be deleted.")
    delete_tenant.add_argument("name")
    delete_tenant.add_argument("--yes", action="store_true", help="really delete it")
    keys = commands.add_parser("keys", help="create, list and revoke a tenant's API keys")
    key_actions = keys.add_subparsers(dest="action", required=True, metavar="action")
    create_key = key_actions.add_parser("create", help="create a key; it is printed once")
    create_key.add_argument("--tenant", required=True)
    create_key.add_argument("--name", required=True, help="what the key is for")
    create_key.add_argument("--scope", action="append", choices=SCOPES,
                            help="repeat for several (default: all of them)")
    list_keys = key_actions.add_parser("list", help="list a tenant's keys")
    list_keys.add_argument("--tenant", required=True)
    revoke_key = key_actions.add_parser("revoke", help="revoke a key at once")
    revoke_key.add_argument("--tenant", required=True)
    revoke_key.add_argument("key_id", type=_key_id, help="the id `keys list` shows")
    domains = commands.add_parser(
        "domains", help="a tenant's own domains, such as help.acme.com",
        description="A tenant serves on a domain once a TXT record proves it owns it; "
                    "requests to that domain then act for the tenant.")
    domain_actions = domains.add_subparsers(dest="action", required=True, metavar="action")
    list_domains = domain_actions.add_parser("list", help="the tenant's domains and their TXT records")
    list_domains.add_argument("--tenant", required=True)
    add_domain = domain_actions.add_parser("add", help="add a domain, and say which TXT record proves it")
    add_domain.add_argument("domain")
    add_domain.add_argument("--tenant", required=True)
    add_domain.add_argument("--verified", action="store_true",
                            help="trust it without a TXT record (for your own domains)")
    for action, help_text in [("verify", "look up its TXT record now"),
                              ("remove", "stop serving the tenant on it")]:
        command = domain_actions.add_parser(action, help=help_text)
        command.add_argument("domain")
        command.add_argument("--tenant", required=True)
    users = commands.add_parser("users", help="give people accounts in a tenant",
                                description="People sign in to the web app with an email and "
                                            "password; their role in a tenant says what they "
                                            "may do there.")
    user_actions = users.add_subparsers(dest="action", required=True, metavar="action")
    add_user = user_actions.add_parser(
        "add", help="give an account a role in a tenant, making the account if it is new",
        description="A new account asks for its password (or reads it from stdin with "
                    "--password-stdin). An existing one keeps its password and gets the role.")
    add_user.add_argument("email")
    add_user.add_argument("--tenant", required=True)
    add_user.add_argument("--role", required=True, choices=MEMBER_ROLES,
                          help="owner and admin: everything; editor: read, write and ask; "
                               "viewer: read and ask")
    add_user.add_argument("--name", help="the person's name (default: their email)")
    add_user.add_argument("--password-stdin", action="store_true",
                          help="read a new account's password from the first line of stdin")
    reset_password = user_actions.add_parser(
        "reset-password", help="make a link that sets a new password, for servers without email",
        description="Prints a link (starting with APP_URL) to give the account's owner; it works "
                    "once, for an hour, and makes any earlier link stop working.")
    reset_password.add_argument("email")
    openapi = commands.add_parser(
        "openapi",
        help="write the API's OpenAPI schema, which the SDKs are generated from",
        description="Write the OpenAPI schema of the API as JSON, as served at /openapi.json. "
                    "sdk/openapi.json is this output, and the SDKs are generated from it.")
    openapi.add_argument("--output", type=Path, help="write it here instead of to stdout")
    audit = commands.add_parser("audit", help="show a tenant's audit log, most recent first")
    audit.add_argument("--tenant", required=True)
    audit.add_argument("--action", help="only actions that start with this, e.g. api_key")
    audit.add_argument("--limit", type=_positive, default=50, help="events to show (default 50)")
    encryption = commands.add_parser(
        "encryption",
        help="encrypt uploaded files, and the secrets of webhooks, bots and connections, at rest",
        description="Encryption at rest with ENCRYPTION_KEYS: make a key, see what is "
                    "encrypted with which key, and encrypt what is not yet encrypted with the "
                    "first key (after adding a key, or putting a new one first to rotate).")
    encryption_actions = encryption.add_subparsers(dest="action", required=True,
                                                   metavar="action")
    encryption_actions.add_parser("new-key", help="print a new random key")
    encryption_actions.add_parser("status", help="count files and secrets per key")
    encryption_actions.add_parser(
        "encrypt", help="encrypt everything with the first key that is not already")
    args = parser.parse_args(argv)
    if args.command == "encryption":
        return asyncio.run(_encryption(args.action))
    if args.command == "openapi":
        return _write_openapi(args.output)
    if args.command in ("tenants", "keys", "audit"):
        return asyncio.run(_tenants_and_keys(args))
    if args.command == "domains":
        return asyncio.run(_domains(args))
    if args.command == "users":
        return asyncio.run(_users(args))
    if args.command == "worker":
        workers = args.workers or get_settings().JOB_WORKERS or 1
        try:
            return asyncio.run(_work(workers))
        except KeyboardInterrupt:
            # Running jobs went back to the queue as the workers stopped.
            return 0
    if args.command == "feedback-export":
        return asyncio.run(_export_feedback(args))
    if args.command == "tune":
        return asyncio.run(_tune(args))
    if args.command == "eval-diff":
        return _eval_diff(args)
    if args.command == "reembed":
        return asyncio.run(_reembed(args))
    if args.command == "upload":
        if args.overlap_size >= args.chunk_size:
            parser.error("--overlap-size must be smaller than --chunk-size")
        return asyncio.run(_upload(args))
    if args.command == "eval":
        if args.overlap_size >= args.chunk_size:
            parser.error("--overlap-size must be smaller than --chunk-size")
        if args.judge_model and not args.answers:
            parser.error("--judge-model needs --answers")
        return asyncio.run(_evaluate(args))
    return asyncio.run(_resize_embeddings())


def _write_openapi(output: Path | None) -> int:
    from ragolex.main import create_app  # The API, only for this command.

    schema = json.dumps(create_app().openapi(), indent=2, ensure_ascii=False) + "\n"
    if output is None:
        sys.stdout.write(schema)
    else:
        output.write_text(schema, encoding="utf-8")
    return 0


def _limits_line(tenant) -> str:
    def show(value):
        return "default" if value is None else ("unlimited" if value == 0 else str(value))

    def show_budget(value):
        return show(value) if not value else f"${value:,.2f}/month"
    return (f"requests/minute {show(tenant.requests_per_minute)}, "
            f"answers/month {show(tenant.answers_per_month)}, "
            f"storage MB {show(tenant.storage_mb)}, "
            f"budget {show_budget(tenant.budget_usd_per_month)}")


def _limit(value: str) -> str:
    if value == "default" or (value.isdigit() and int(value) <= 2_000_000_000):
        return value
    raise argparse.ArgumentTypeError("use a number of 0 or more, or 'default'")


def _budget(value: str) -> str:
    if value == "default" or re.fullmatch(r"\d{1,9}(\.\d{1,2})?", value):
        return value
    raise argparse.ArgumentTypeError("use an amount of 0 or more, such as 25 or 25.50, "
                                     "or 'default'")


def _fraction(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("a number from 0 to 1") from None
    if not 0 <= number <= 1:
        raise argparse.ArgumentTypeError("a number from 0 to 1")
    return number


def _project_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise argparse.ArgumentTypeError("letters, digits, _ and - only, 1-64 characters")
    return value


def _key_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("not a key id") from None


def _tenant_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise argparse.ArgumentTypeError("use 1-64 letters, digits, _ and -")
    return value


def _numbers(smallest: int):
    """An argument type for comma-separated whole numbers of at least ``smallest``."""
    def parse(value: str) -> list[int]:
        try:
            numbers = [int(part) for part in value.split(",") if part.strip()]
        except ValueError:
            raise argparse.ArgumentTypeError("use comma-separated whole numbers") from None
        if not numbers or min(numbers) < smallest:
            raise argparse.ArgumentTypeError(f"use numbers of {smallest} or more")
        return numbers
    return parse


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _non_negative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return number


if __name__ == "__main__":
    sys.exit(main())
