# CI 说明（GitHub Actions + 本地复跑）

本文档覆盖三件事：GitHub Actions 流水线内容、本地如何复跑 CI 同款命令，
以及"门控测试"（默认 skip 的集成/性能测试）的选择器与启用方式。仓库的
托管 CI 只使用 GitHub Actions，不再依赖自托管 git 或 Woodpecker。

## 流水线内容（.github/workflows/ci.yml）

核心步骤：

```yaml
- uses: actions/checkout@v7
- uses: actions/setup-python@v7
  with:
    python-version: ${{ matrix.python-version }}
    cache: pip
    cache-dependency-path: pyproject.toml
- run: python -m pip install -e ".[api,ui,pg,search,queue,minio,dev]"
- run: python -m ruff check src
- run: python -m pytest -q --timeout=300 --cov=finrag_saturn --cov-report=term-missing
```

要点：

- **触发条件**：push 到 `main` 与所有 pull request；带 concurrency，
  同一分支的新提交会取消旧运行。
- **Python 版本**：3.10 / 3.13 矩阵（项目 `requires-python = ">=3.10"`，
  本地开发虚拟环境为 3.13.x）。
- **安装范围**：`pip install -e ".[api,ui,pg,search,queue,minio,dev]"`。
  全部为纯 pip 依赖，不需要任何中间件在运行。`minio` extra 仅为
  `tests/test_storage_minio.py` 的 boto3 两例解除 importorskip；
  不装它只多 2 个 skip，不影响结论。
- **权限**：工作流只申请 `contents: read`，不授予写权限。
- **动作版本**：`actions/checkout` / `actions/setup-python` 固定到 v7 tag
  对应 commit SHA，避免浮动 major tag 被供应链替换。
- **lint 门禁**：CI 只对 `src` 执行 `ruff check src`（当前零违规）；
  `tests/client_e2e/` 仍有历史 E501 等违规，待治理后再扩展门禁。
- **覆盖率**：`pytest-cov` 输出 `finrag_saturn` 的 term-missing 报告，
  当前不设硬阈值（先建立可见基线，再按模块逐步收紧）。
- **单测超时**：`pytest-timeout` 单测 300s，防止死锁拖满 CI 20 分钟上限。
- **不跑 e2e 的原因**：`tests/client_e2e/` 需要（1）本机 Ollama 服务且已
  拉取 `qwen2.5-8k` 模型（问答用例会真实调用大模型）；（2）Windows 语义
  的路径解析栈（docx/xlsx/pdf 解析在 CI 容器内行为可能漂移）。它不是
  "离线自包含"的测试集，放进通用 CI 会在不同 runner 上产生随机红。
  e2e 由本地或专用演示环境执行，命令与隔离护栏见下一节。

README 顶部的 CI badge 指向该工作流。

## 本地复跑

在仓库根目录（直接执行即可：e2e 自管隔离实例与独立 SQLite，绝不触碰在产
容器栈；产物写入同级 `finrag-saturn-local/{data,reports,logs}`，无 local
目录时回退仓库，供 CI 使用）：

```bash
# 与 CI 完全一致的单元测试套件（SQLite 本地栈，无需任何中间件）
.venv/Scripts/python.exe -m pytest -q

# 客户端 e2e（黑盒，自管隔离实例；绝不触碰 127.0.0.1:8010 在产演示）
.venv/Scripts/python.exe tests/client_e2e/run.py

# 变体：
#   --no-live                 跳过在线通道（外部演示不可达时）
#   --live-base http://127.0.0.1:18010
#                             指向受控外部实例（必须 loopback 且非 8010）
#   --e2e-env prod            整包显式按 prod 档跑（默认 dev）
```

e2e 编排器的隔离硬护栏（拒绝生产地址、独立端口/SQLite、强制单机栈环境
变量、主仓库 `.env` 隔离）实现见 `tests/client_e2e/support.py` 顶部注释与
`run.py` 模块 docstring。

档位显式化：整包应用档位（dev/prod）只认 `--e2e-env` 显式传参，**shell
继承的 `FINRAG_E2E_ENV` 一律忽略**并在启动横幅提示——残留环境变量不能
静默把隔离实例翻成 prod 档。护栏本身（拒绝 8010/非 loopback、子进程钉死
单机栈并击落 `FINRAG_ENV_FILE`、auth 限流放宽仅限 e2e 子进程且生产默认
60 不变）由 `tests/test_e2e_guardrails.py` 单测锚定，随 CI 默认套件一起跑。

## 门控测试（默认 skip）说明

`pytest`（`testpaths = ["tests"]`）默认收集所有 `test_*.py`，其中依赖
外部中间件或大数据集的测试统一用环境变量门控——**未设置变量时自动
skip，不算失败**。CI 与本地默认只跑 SQLite/本地栈部分。选择器清单：

| 选择器 | 作用域 | 说明 |
| --- | --- | --- |
| `FINRAG_TEST_PG_DSN` | `test_pg_store.py`、`test_t2_etl.py`、`test_t2c_pg.py`、`test_t2b_engines.py`、`test_t2c_arq.py` | PG 集成测试。**强制指向演练库**：库名必须以 `finrag_t2a` 开头，测试文件内有断言拒绝其他库（防误连生产 `finrag` 库）。示例 `postgresql://finrag@127.0.0.1:5432/finrag_t2a_test` |
| `FINRAG_TEST_QDRANT_URL` | `test_t2b_engines.py` | Qdrant 端点，配合 `FINRAG_TEST_PG_DSN` 一起生效 |
| `FINRAG_TEST_MEILI_URL` + `FINRAG_TEST_MEILI_KEY` | `test_t2b_engines.py` | Meilisearch 端点与 master key（key 只经环境变量传递，绝不写入仓库） |
| `FINRAG_TEST_VALKEY_URL` + `FINRAG_TEST_VALKEY_PASSWORD` | `test_t2c_arq.py` | Valkey/Redis 端点与口令，配合 `FINRAG_TEST_PG_DSN` 一起生效 |
| `FINRAG_PERF_TESTS=1` | `test_chunk_headings.py`、`test_chunk_tokens.py` | 性能门 opt-in（切片性能阈值断言，平时跳过） |
| `FINRAG_CORPUS_DIR` | `test_chunking_corpus.py` | 真实金融语料目录（与仓库同级、不入 git 的 `finrag-saturn-local/corpus/`）。未设置时该文件跳过语料相关用例 |
| （无环境变量） | `test_storage_minio.py` | moto 集成两例由 `pytest.importorskip("moto")` 门控（`dev` extra 自带 moto）；boto3 相关两例 `importorskip("boto3")`，装了 `minio` extra 才跑 |

本地全量（含门控）示例——仅演练环境使用，DSN 一律指向 `finrag_t2a*`：

```bash
FINRAG_TEST_PG_DSN=postgresql://finrag@127.0.0.1:5432/finrag_t2a_test \
FINRAG_TEST_QDRANT_URL=http://127.0.0.1:6333 \
FINRAG_TEST_MEILI_URL=http://127.0.0.1:7700 FINRAG_TEST_MEILI_KEY=<演练key> \
FINRAG_TEST_VALKEY_URL=redis://127.0.0.1:6379/0 FINRAG_TEST_VALKEY_PASSWORD=<演练口令> \
FINRAG_PERF_TESTS=1 \
.venv/Scripts/python.exe -m pytest -q
```

## 期望结果

CI 绿线标准：`python -m pytest -q` 全部通过；skipped 集中在上述门控
选择器（PG/Qdrant/Meili/Valkey/性能门/真实语料），属预期行为，启用
对应环境变量后可在演练环境全部转绿。
