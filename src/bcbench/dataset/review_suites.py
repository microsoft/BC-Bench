from hashlib import sha256
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, TypeAdapter

from bcbench.dataset.codereview import CodeReviewEntry


class ReviewSuite(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    instance_ids: tuple[str, ...]
    content_sha256: str

    @classmethod
    def resolve(cls, name: str, dataset_path: Path) -> Self:
        manifest = dataset_path.with_name("codereview-suites.json")
        suites = TypeAdapter(dict[str, list[str]]).validate_json(manifest.read_bytes())
        suite, separator, article = name.partition(":")
        ids = suites.get(suite)
        if not suite or not ids or (separator and (not suite.startswith("functional-") or not article)):
            raise ValueError(f"Unknown or empty code-review suite: {name!r}")
        if len(set(ids)) != len(ids):
            raise ValueError(f"Duplicate entry in {suite}")

        entries: list[CodeReviewEntry] = CodeReviewEntry.load(dataset_path)
        by_id = {entry.instance_id: entry for entry in entries}
        if len(by_id) != len(entries):
            raise ValueError("Duplicate instance ID in the code-review dataset")
        if missing := set(ids) - by_id.keys():
            raise ValueError(f"Missing entries in {suite}: {sorted(missing)}")

        selected: tuple[str, ...] = tuple(key for key in ids if not article or article in by_id[key].declared_articles())
        if not selected:
            raise ValueError(f"No entries for article {article!r} in {suite}")
        content = "\n".join(by_id[key].model_dump_json() for key in selected)
        return cls(name=name, instance_ids=selected, content_sha256=sha256(content.encode()).hexdigest())
