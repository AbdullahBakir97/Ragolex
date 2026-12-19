"""Comparing evaluation runs, breaking them down by kind, and holding them to thresholds."""

import json

import pytest

from ragolex import cli
from ragolex.evaluation.dataset import DatasetError, _case
from ragolex.evaluation.report import below_thresholds, diff_reports

from .test_eval_command import HANDBOOK, embedder  # noqa: F401  (a fixture)


def report(hit_rate, mrr, cases, chunk_size=1000, by_kind=None):
    return {"parameters": {"dataset": "game/v1", "chunk_size": chunk_size, "top_k": 5},
            "metrics": {"hit_rate": hit_rate, "recall": hit_rate, "mrr": mrr,
                        "above_min_score": None, "rejected": None},
            "metrics_by_tag": {"direct": {"hit_rate": hit_rate, "mrr": mrr}},
            "metrics_by_kind": by_kind or {},
            "cases": [{"id": case_id, "question": f"{case_id}?", "answerable": True,
                       "first_relevant_rank": rank} for case_id, rank in cases.items()]}


def test_a_diff_shows_parameters_metrics_groups_and_questions():
    before = report(0.5, 0.25, {"u544": None, "o128": 3, "c61": 1, "l10": 2},
                    by_kind={"decision": {"hit_rate": 0.25, "mrr": 0.1}})
    after = report(0.75, 0.5, {"u544": 1, "o128": 1, "c61": None, "l10": 2}, chunk_size=500,
                   by_kind={"decision": {"hit_rate": 0.75, "mrr": 0.6},
                            "fact": {"hit_rate": 1.0, "mrr": 1.0}})

    diff = diff_reports(before, after)

    assert diff["parameters"] == {"chunk_size": {"before": 1000, "after": 500}}
    assert diff["metrics"]["hit_rate"] == {"before": 0.5, "after": 0.75, "change": 0.25}
    assert "above_min_score" not in diff["metrics"]
    assert diff["by_tag"]["direct"]["mrr"]["change"] == 0.25
    assert list(diff["by_kind"]) == ["decision"]  # "fact" is in one run only
    assert diff["by_kind"]["decision"]["hit_rate"]["change"] == 0.5
    assert [case["id"] for case in diff["found"]] == ["u544"]
    assert [case["id"] for case in diff["lost"]] == ["c61"]
    assert diff["moved"] == [{"id": "o128", "question": "o128?", "before": 3, "after": 1}]


def test_thresholds_name_the_metrics_below_them():
    run = report(0.48, 0.31, {})

    assert below_thresholds(run, {"hit_rate": 0.5, "mrr": 0.3}) == ["hit_rate 48.0% < 50.0%"]
    assert below_thresholds(run, {"hit_rate": 0.4}) == []
    run["metrics"]["mrr"] = None
    assert below_thresholds(run, {"mrr": 0.1}) == ["mrr not measured < 10.0%"]


def test_a_case_may_name_its_kind():
    assert _case({"id": "a", "question": "q?", "kind": "decision"}, set(), "x").kind == "decision"
    assert _case({"id": "a", "question": "q?"}, set(), "x").kind is None
    with pytest.raises(DatasetError, match="'kind' must be a text"):
        _case({"id": "a", "question": "q?", "kind": 3}, set(), "x")


def test_eval_holds_a_run_to_thresholds_and_compares_it(db, embedder, tmp_path,  # noqa: F811
                                                        capsys):
    first = tmp_path / "first.json"
    assert cli.main(["eval", HANDBOOK, "--output", str(first), "--no-record"]) == cli.PASSED
    capsys.readouterr()

    low = cli.main(["eval", HANDBOOK, "--min-hit-rate", "0", "--min-mrr", "0",
                    "--compare-to", str(first), "--no-record"])
    out = capsys.readouterr().out
    high = cli.main(["eval", HANDBOOK, "--min-hit-rate", "1", "--min-mrr", "1",
                     "--no-record"])

    assert low == cli.PASSED
    assert f"Compared with {first}" in out and "hit_rate" in out
    assert high == cli.REGRESSED
    assert "Below the thresholds: hit_rate" in capsys.readouterr().out


def test_eval_diff_compares_two_reports(db, embedder, tmp_path, capsys):  # noqa: F811
    size, structure = tmp_path / "size.json", tmp_path / "structure.json"
    cli.main(["eval", HANDBOOK, "--output", str(size), "--no-record"])
    cli.main(["eval", HANDBOOK, "--chunking", "structure", "--chunk-size", "500",
              "--output", str(structure), "--no-record"])
    capsys.readouterr()
    written = tmp_path / "diff.json"

    assert cli.main(["eval-diff", str(size), str(structure), "--output", str(written)]) == \
        cli.PASSED

    out = capsys.readouterr().out
    assert "chunking: 'size' → 'structure'" in out
    assert "chunk_size: 1000 → 500" in out
    diff = json.loads(written.read_text())
    assert set(diff["metrics"]) >= {"hit_rate", "recall", "mrr"}
    assert json.loads(structure.read_text())["parameters"]["chunking"] == "structure"


def test_eval_diff_refuses_what_is_not_a_report(tmp_path, capsys):
    not_a_report = tmp_path / "x.json"
    not_a_report.write_text("[1]")

    assert cli.main(["eval-diff", str(not_a_report), str(not_a_report)]) == cli.FAILED
    assert "is not a report" in capsys.readouterr().err
    assert cli.main(["eval-diff", str(tmp_path / "missing.json"), str(not_a_report)]) == \
        cli.FAILED
