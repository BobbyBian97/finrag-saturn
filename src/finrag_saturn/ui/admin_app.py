"""管理端入口（Streamlit）。骨架：语料/审计/评测页面占位；能力按里程碑点亮。

启动：
    python -m streamlit run src/finrag_saturn/ui/admin_app.py
"""
from __future__ import annotations

import streamlit as st


def main() -> None:
    st.set_page_config(page_title="FinRAG-Saturn 管理端", page_icon="🪐", layout="wide")

    st.title("FinRAG-Saturn · 管理端")
    page = st.sidebar.selectbox(
        "功能", ["文档接入", "语料管理", "索引状态", "审计检索", "评测看板"]
    )
    st.info(
        f"「{page}」页面将在对应里程碑点亮（FRS-RA-003 第 13 章：M1 接入 / M3 治理 / 二期评测）。"
    )


main()
