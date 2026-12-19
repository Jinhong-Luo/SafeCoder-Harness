from timeguard.retrieval.scope import intersect_scope, scope

DOCS = [
    {"id": "m_2018", "company": "3M", "published_at": "2019-02-07", "doc_period": 2018},
    {"id": "m_2022", "company": "3M", "published_at": "2023-02-08", "doc_period": 2022},
    {"id": "m_empty", "company": "3M", "published_at": "", "doc_period": 2021},
    {"id": "cvs_2020", "company": "CVS Health", "published_at": "2021-02-16", "doc_period": 2020},
]


def test_day_before_and_same_day_boundary():
    before = scope("3M sales", DOCS, as_of="2019-02-06")
    assert before["document_ids"] == []
    exact = scope("3M sales", DOCS, as_of="2019-02-07")
    assert exact["document_ids"] == ["m_2018"]


def test_english_and_chinese_cutoff_formats():
    en = scope("CVS revenue as of February 15, 2021", DOCS)
    assert en["as_of"] == "2021-02-15"
    assert en["document_ids"] == []
    cn = scope("截至2021年2月16日CVS营收", DOCS)
    assert cn["as_of"] == "2021-02-16"
    assert cn["document_ids"] == ["cvs_2020"]


def test_explicit_as_of_and_question_date_use_earliest():
    plan = scope("3M sales as of 2024-01-01", DOCS, as_of="2020-01-01")
    assert plan["as_of"] == "2020-01-01"
    assert plan["document_ids"] == ["m_2018"]


def test_intersect_scope_preserves_empty():
    assert intersect_scope([], ["m_2018"]) == []
    assert intersect_scope(["m_2018"], None) == ["m_2018"]
