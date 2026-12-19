from timeguard.retrieval.scope import scope

DOCS = [
    {"id": "d_old", "company": "3M", "published_at": "2019-02-06", "doc_period": 2018},
    {"id": "d_future", "company": "3M", "published_at": "2019-02-07", "doc_period": 2018},
    {"id": "d_missing", "company": "3M", "published_at": None, "doc_period": 2018},
]


def test_iso_as_of_excludes_future_and_missing():
    plan = scope("What were 3M's FY2018 sales as of 2019-02-06?", DOCS)
    assert plan["as_of"] == "2019-02-06"
    assert plan["document_ids"] == ["d_old"]
