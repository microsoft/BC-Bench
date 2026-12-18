import json
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from bcbench.dataset.codereview import ArticleId, CodeReviewEntry


class _SuiteDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_ids: tuple[str, ...] = Field(min_length=1)
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    verified_articles: frozenset[ArticleId] = frozenset()


_SuiteName = Annotated[str, Field(pattern=r"^(canary|functional|quality)-v[1-9][0-9]*$")]
_MANIFEST = TypeAdapter(dict[_SuiteName, _SuiteDefinition])
_ROW = TypeAdapter(dict[str, JsonValue])


def _content_sha256(rows: list[JsonValue]) -> str:
    # Hash the source rows, not defaults added by a particular version of the entry model.
    return sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class ReviewSuite(BaseModel):
    model_config = ConfigDict(frozen=True)

    scope: Literal["suite"] = "suite"
    name: str
    instance_ids: tuple[str, ...]
    task_set_id: str
    content_sha256: str
    recall_defined: bool
    article_effect_eligible: bool

    @classmethod
    def export(cls, name: str, dataset_path: Path, output: Path) -> Self:
        suite, data = cls.resolve(name, dataset_path)
        output.mkdir(parents=True, exist_ok=False)
        (output / "codereview.jsonl").write_bytes(data)
        (output / "review_suite.json").write_bytes((suite.model_dump_json(indent=2) + "\n").encode())
        return suite

    @classmethod
    def resolve(cls, name: str, dataset_path: Path) -> tuple[Self, bytes]:
        manifest = dataset_path.with_name("codereview-suites.json")
        suites = _MANIFEST.validate_json(manifest.read_bytes())
        suite, separator, article = name.partition(":")
        definition = suites.get(suite)
        if definition is None or (separator and (not suite.startswith("functional-") or not article)):
            raise ValueError(f"Unknown or empty code-review suite: {name!r}")
        ids = definition.instance_ids
        if len(set(ids)) != len(ids):
            raise ValueError(f"Duplicate entry in {suite}")

        rows: dict[str, JsonValue] = {}
        by_id: dict[str, CodeReviewEntry] = {}
        for line in dataset_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row: dict[str, JsonValue] = _ROW.validate_json(line)
            entry = CodeReviewEntry.model_validate(row)
            if entry.instance_id in by_id:
                raise ValueError(f"Duplicate instance ID in the code-review dataset: {entry.instance_id}")
            by_id[entry.instance_id] = entry
            rows[entry.instance_id] = row
        if missing := set(ids) - by_id.keys():
            raise ValueError(f"Missing entries in {suite}: {sorted(missing)}")
        digest = _content_sha256([rows[key] for key in ids])
        if digest != definition.content_sha256:
            raise ValueError(f"Content changed for {suite}; create a new suite version (observed SHA-256: {digest})")

        for verified in definition.verified_articles:
            positive = any(verified in comment.articles for key in ids for comment in by_id[key].expected_comments)
            clean = any(verified in by_id[key].metadata.articles and not by_id[key].expected_comments and not by_id[key].ignored_comments for key in ids)
            if not positive or not clean:
                raise ValueError(f"Verified article {verified} needs both a positive and a clean control in {suite}")

        selected: tuple[str, ...] = tuple(key for key in ids if not article or article in by_id[key].declared_articles())
        if not selected:
            raise ValueError(f"No entries for article {article!r} in {suite}")
        selected_rows = [rows[key] for key in selected]
        selection = cls(
            name=name,
            instance_ids=selected,
            task_set_id=sha256(json.dumps(sorted(selected)).encode()).hexdigest(),
            content_sha256=_content_sha256(selected_rows) if article else digest,
            recall_defined=any(by_id[key].expected_comments for key in selected),
            article_effect_eligible=article in definition.verified_articles,
        )
        data = "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in selected_rows)
        return selection, data.encode()
