"""问答端入口（Streamlit）。骨架：页面结构 + 免责声明；问答能力 M2 点亮。

启动：
    python -m streamlit run src/finrag_saturn/ui/qa_app.py
"""
from __future__ import annotations

import streamlit as st

from finrag_saturn.config import Settings


def main() -> None:
    st.set_page_config(page_title="FinRAG-Saturn 问答", page_icon="🪐", layout="centered")
    settings = Settings.from_env()

    st.title("FinRAG-Saturn · 金融知识问答")
    st.caption("深空金环 · 金融级可信问答（引用溯源 · 拒答机制 · 私有化合规）")
    st.info(settings.disclaimer_text)

    if prompt := st.chat_input("请输入您的问题"):
        st.warning(f"问答能力将在 M2（问答纵切）里程碑点亮。收到的问题：{prompt}")


main()
