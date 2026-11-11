# FinRAG-Saturn

企业级金融检索增强生成（RAG）系统：金融级可信问答——引用溯源 · 拒答机制 · 私有化合规 · 评测体系。

设计依据：`docs/开发架构设计及功能设计书-企业级金融RAG.md`（FRS-RA-003）。
当前阶段：M0 工程骨架（模块 + 接口 + 桩，业务逻辑按里程碑点亮）。

## 安装

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[api,ui,dev]"   # Windows Git Bash
```

## 启动

```bash
# API 服务（健康检查 http://127.0.0.1:8000/healthz）
.venv/Scripts/python.exe -m uvicorn finrag_saturn.api.app:create_app --factory

# 问答端 / 管理端（Streamlit）
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/qa_app.py
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/admin_app.py
```

## 测试与检查

```bash
.venv/Scripts/python.exe -m pytest
.venv/Scripts/python.exe -m ruff check .
```

## 分层规则（FRS-RA-003 3.2）

`ui/` `api/` → `services/` → `core/` → `types/config/exceptions`；`adapters/` 实现 `core/` 的 Protocol。
`core/` 禁止依赖 fastapi/streamlit/pydantic 及 `api/`、`ui/`、`adapters/`（tests/test_layering.py 断言）。

## 文档

| 编号 | 文档 |
| --- | --- |
| FRS-RA-001 | docs/需求调研书-企业级金融RAG.md |
| FRS-RA-002 | docs/业务需求图-企业级金融RAG.md（.drawio 为图形主源） |
| FRS-RA-003 | docs/开发架构设计及功能设计书-企业级金融RAG.md |
