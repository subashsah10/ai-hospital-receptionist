"""Needs Qdrant and the local embedding model. Uses its own collection."""

import pytest

from app.rag.knowledge import Knowledge, prep_guides, searchable

KNOWN = {
    "what are the visiting hours": "POL-002", "where can I park": "FAQ-001", "are you open on Sunday": "POL-001",
    "can I pay by UPI": "POL-005", "which floor is cardiology": "FAQ-007", "do you accept insurance": "FAQ-006",
    "where do I collect my report": "POL-006", "पार्किंग कहाँ है": "FAQ-001",
}
UNKNOWN = ["what is the wifi password", "do you do hair transplants", "is there a swimming pool", "who won the cricket match"]


@pytest.fixture
async def kb():
    k = Knowledge(collection="knowledge_test")
    await k.rebuild()
    yield k
    await k.close()


async def test_known_questions_find_their_document_and_unknown_ones_find_nothing(kb):
    for q, doc_id in KNOWN.items():
        assert (await kb.search(q))[0].doc_id == doc_id, q
    for q in UNKNOWN:
        assert await kb.search(q) == [], q


def test_every_document_is_versioned_and_unique():
    docs = [*searchable(), *prep_guides().values()]
    assert len({d.doc_id for d in docs}) == len(docs) == 23
    assert all(d.version and d.text for d in docs) and all(d.text_hi for d in prep_guides().values())
