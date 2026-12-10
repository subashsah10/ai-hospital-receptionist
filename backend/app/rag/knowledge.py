"""Loads the approved documents and searches them in Qdrant.

Preparation guides are looked up by id and read word for word, never by
similarity: the wrong guide would be worse than none. They are not indexed.

    python -m app.rag.knowledge      (from backend/; rebuilds the index)
"""

import asyncio
import json
import re
import uuid
from dataclasses import asdict, dataclass
from functools import lru_cache

from fastembed import TextEmbedding
from qdrant_client import AsyncQdrantClient, models

from app.config import ROOT, get_settings

KB = ROOT / "knowledge_base"
COLLECTION = "knowledge"
MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MIN_SCORE = 0.38  # see tests/test_rag.py


@dataclass(frozen=True)
class Doc:
    doc_id: str
    title: str
    text: str
    version: str
    score: float | None = None
    text_hi: str | None = None


def _markdown(name: str) -> list[Doc]:
    raw = (KB / name).read_text(encoding="utf-8")
    version = re.search(r"Version: (\S+)", raw).group(1)
    return [
        Doc(m[1], m[2].strip(), (parts := m[3].strip().split("\nHI: "))[0], version, text_hi=(parts + [None])[1])
        for m in re.finditer(r"^## ([A-Z0-9-]+) (.+)\n((?:(?!^## ).*\n?)+)", raw, re.M)
    ]


@lru_cache
def prep_guides() -> dict[str, Doc]:
    return {d.doc_id: d for d in _markdown("procedure_prep_guides.md")}


@lru_cache
def searchable() -> tuple[Doc, ...]:
    data = json.loads((KB / "departments_and_doctors.json").read_text(encoding="utf-8"))
    depts = [Doc(e["doc_id"], e["title"], e["text"], data["version"]) for e in data["entries"]]
    return (*_markdown("hospital_policies.md"), *_markdown("faqs.md"), *depts)


@lru_cache
def _embedder() -> TextEmbedding:
    return TextEmbedding(MODEL, cache_dir=str(ROOT / ".cache" / "fastembed"))


def _embed(texts: list[str]) -> list[list[float]]:
    return [v.tolist() for v in _embedder().embed(texts)]


class Knowledge:
    def __init__(self, url: str | None = None, collection: str = COLLECTION) -> None:
        self._client = AsyncQdrantClient(url=url or get_settings().qdrant_url, timeout=3)
        self._collection = collection

    async def rebuild(self) -> int:
        docs = searchable()
        vectors = await asyncio.to_thread(_embed, [f"{d.title}. {d.text}" for d in docs])
        if await self._client.collection_exists(self._collection):
            await self._client.delete_collection(self._collection)
        await self._client.create_collection(
            self._collection, vectors_config=models.VectorParams(size=len(vectors[0]), distance=models.Distance.COSINE)
        )
        await self._client.upsert(
            self._collection,
            [
                models.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, d.doc_id)), vector=v, payload=asdict(d))
                for d, v in zip(docs, vectors, strict=True)
            ],
        )
        return len(docs)

    async def search(self, query: str, limit: int = 3, min_score: float = MIN_SCORE) -> list[Doc]:
        """Approved passages above the cutoff. An empty list means "we do not know"."""
        vector = (await asyncio.to_thread(_embed, [query[:300]]))[0]
        hits = await self._client.query_points(
            self._collection, query=vector, limit=limit, score_threshold=min_score
        )
        return [Doc(**{**p.payload, "score": round(p.score, 3)}) for p in hits.points]

    @staticmethod
    async def warm_up() -> None:
        """Load the embedding model now, not during the first caller's question."""
        await asyncio.to_thread(_embed, ["warm up"])

    async def close(self) -> None:
        await self._client.close()


async def main() -> None:
    k = Knowledge()
    print(f"Indexed {await k.rebuild()} approved passages; {len(prep_guides())} preparation guides are read by id.")
    await k.close()


if __name__ == "__main__":
    asyncio.run(main())
