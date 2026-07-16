from __future__ import annotations

import argparse
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ExpectedFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    file: str
    line: int | None = None

    def key(self) -> tuple[str, str, int | None]:
        return self.category, self.file, self.line


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    expected_findings: list[ExpectedFinding] = Field(default_factory=list)


class Prediction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    findings: list[ExpectedFinding] = Field(default_factory=list)


def load_jsonl(path: str, model: type[BaseModel]) -> dict[str, BaseModel]:
    records: dict[str, BaseModel] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = model.model_validate_json(line)
            records[record.id] = record
    return records


def score(cases: dict[str, EvaluationCase], predictions: dict[str, Prediction]) -> dict[str, float | int]:
    true_positive = false_positive = false_negative = 0
    for case_id, case in cases.items():
        expected = {finding.key() for finding in case.expected_findings}
        predicted = {finding.key() for finding in predictions.get(case_id, Prediction(id=case_id)).findings}
        true_positive += len(expected & predicted)
        false_positive += len(predicted - expected)
        false_negative += len(expected - predicted)
    precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 1.0
    recall = true_positive / (true_positive + false_negative) if true_positive + false_negative else 1.0
    return {
        "cases": len(cases),
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "precision": round(precision, 3),
        "recall": round(recall, 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Score AI reviewer predictions against labeled PR cases.")
    parser.add_argument("--cases", default="evaluations/cases.jsonl")
    parser.add_argument("--predictions", required=True)
    args = parser.parse_args()
    cases = load_jsonl(args.cases, EvaluationCase)
    predictions = load_jsonl(args.predictions, Prediction)
    print(json.dumps(score(cases, predictions), ensure_ascii=False, indent=2))
