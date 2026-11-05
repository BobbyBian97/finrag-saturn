from finrag_saturn.tokenization import normalize_text, tokenize


def test_mixed_finance_text_tokens() -> None:
    tokens = tokenize("2024年营业收入为1,000.5万元，同比增长12.5%。")
    assert "2024" in tokens
    assert "营业" in tokens
    assert "业收" in tokens
    assert "收入" in tokens
    assert "1,000.5" in tokens
    assert "12.5%" in tokens


def test_nfkc_normalization() -> None:
    assert normalize_text("ＡＢＣ１２３") == "abc123"
    assert tokenize("ＡＢＣ１２３") == ["abc123"]


def test_single_cjk_character() -> None:
    assert tokenize("税") == ["税"]


def test_mixed_ascii_and_cjk() -> None:
    tokens = tokenize("A股市场")
    assert "a" in tokens
    assert "股市" in tokens
    assert "市场" in tokens


def test_empty_text() -> None:
    assert tokenize("") == []
