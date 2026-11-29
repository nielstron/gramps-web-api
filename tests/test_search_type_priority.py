"""Tests for ordered object-type groups in full-text search."""

import uuid

import pytest

from gramps_webapi.api.search.indexer import SearchIndexer
from gramps_webapi.api.search.text import ObjectRows, tokenize


@pytest.fixture
def indexer(tmp_path):
    """An empty SQLite index of a new tree."""
    indexer = SearchIndexer(
        tree=f"test-{uuid.uuid4().hex}", db_url=f"sqlite:///{tmp_path}/search.db"
    )
    yield indexer
    indexer._delete_all()


def _rows(handle, obj_type, text="Lewis von"):
    docs = [("own", "all", False, " ".join(tokenize(f"{handle} {text}")))]
    return ObjectRows(handle, obj_type, False, 1.0, docs, [])


def test_search_respects_requested_object_type_priority_across_pages(indexer):
    """Requested object types group results in that order before paging."""
    types = ["person", "family", "note", "event", "event", "event", "event"]
    indexer._add_objects(
        [_rows(f"H{index}", object_type) for index, object_type in enumerate(types)]
    )
    object_types = ["event", "person", "family", "note"]

    total, first_page = indexer.search(
        "Lewis von", page=1, pagesize=3, object_types=object_types
    )
    assert total == 7
    assert [hit["object_type"] for hit in first_page] == ["event"] * 3
    assert [hit["rank"] for hit in first_page] == [0, 1, 2]

    total, second_page = indexer.search(
        "Lewis von", page=2, pagesize=3, object_types=object_types
    )
    assert total == 7
    assert [hit["object_type"] for hit in second_page] == [
        "event",
        "person",
        "family",
    ]
    assert [hit["rank"] for hit in second_page] == [3, 4, 5]

    total, third_page = indexer.search(
        "Lewis von", page=3, pagesize=3, object_types=object_types
    )
    assert total == 7
    assert [hit["object_type"] for hit in third_page] == ["note"]

    total, past_end = indexer.search(
        "Lewis von", page=4, pagesize=3, object_types=object_types
    )
    assert total == 7 and past_end == []

    # listing all objects is grouped the same way
    total, listed = indexer.search("*", page=1, pagesize=5, object_types=object_types)
    assert total == 7
    assert [hit["object_type"] for hit in listed] == ["event"] * 4 + ["person"]
