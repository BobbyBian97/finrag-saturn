from finrag_saturn.bm25 import BM25Index
from finrag_saturn.tokenization import tokenize


def _index() -> BM25Index:
    return BM25Index(
        [
            (1, "2024年营业收入为100亿元，同比增长20%"),
            (2, "2023年净利润为20亿元，同比下降5%"),
            (3, "公司风险提示：市场波动风险与信用风险"),
        ]
    )


def test_revenue_query_ranks_revenue_chunk_first() -> None:
    results = _index().search(tokenize("营业收入"), 3)
    assert results
    assert results[0][0] == 1


def test_profit_query_ranks_profit_chunk_first() -> None:
    results = _index().search(tokenize("净利润"), 3)
    assert results
    assert results[0][0] == 2


def test_missing_term_returns_empty() -> None:
    assert _index().search(tokenize("人工智能"), 3) == []


def test_limit_is_respected() -> None:
    results = _index().search(tokenize("亿元"), 1)
    assert len(results) == 1


def test_empty_index() -> None:
    index = BM25Index([])
    assert len(index) == 0
    assert index.search(["营收"], 5) == []


def test_tie_is_deterministic_by_chunk_id() -> None:
    index = BM25Index([(5, "营业收入"), (2, "营业收入")])
    results = index.search(tokenize("营业收入"), 2)
    assert [chunk_id for chunk_id, _ in results] == [2, 5]
