# CI 说明（Woodpecker + 本地复跑）

本文档覆盖四件事：本地如何复跑 CI 同款命令、GitHub Actions 镜像流水线、
Woodpecker 流水线如何接入自托管 git（git.ai-bong.cn），以及"门控测试"
（默认 skip 的集成/性能测试）的选择器与启用方式。

## 流水线内容（.woodpecker.yml）

```yaml
steps:
  - name: install
    image: python:3.13
    commands:
      - python -m pip install --no-cache-dir -U pip
      - python -m pip install --no-cache-dir -e ".[api,ui,pg,search,queue,minio,dev]"
  - name: unit-tests
    image: python:3.13
    commands:
      - python -m pytest -q
```

要点：

- **Python 版本**：`python:3.13`（项目 `requires-python = ">=3.10"`，本地
  开发虚拟环境为 3.13.x）。
- **安装范围**：`pip install -e ".[api,ui,pg,search,queue,minio,dev]"`。
  全部为纯 pip 依赖，不需要任何中间件在运行。`minio` extra 仅为
  `tests/test_storage_minio.py` 的 boto3 两例解除 importorskip；
  不装它只多 2 个 skip，不影响结论。
- **lint 门禁**：`ruff` 暂不进 CI——当前基线有 312 个历史遗留违规
  （`E/F/I/UP` 规则，主要是行宽/导入排序），开箱即红没有意义。待治理
  分支清零后再把 `ruff check src tests` 加为独立 step。
- **不跑 e2e 的原因**：`tests/client_e2e/` 需要（1）本机 Ollama 服务且已
  拉取 `qwen2.5-8k` 模型（问答用例会真实调用大模型）；（2）Windows 语义
  的路径解析栈（docx/xlsx/pdf 解析在 CI 容器内行为可能漂移）。它不是
  "离线自包含"的测试集，放进通用 CI 会在不同 runner 上产生随机红。
  e2e 由本地或专用演示环境执行，命令与隔离护栏见下一节。

## 本地复跑

在仓库根目录（建议在 git worktree 中执行，避免与在产演示共用 `.env`）：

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

## GitHub Actions（github.com）

公开镜像仓库使用 `.github/workflows/ci.yml`，默认套件与 Woodpecker 保持一致：
Python 3.10 / 3.13 矩阵，安装 `.[api,ui,pg,search,queue,minio,dev]` 后执行
`python -m pytest -q`。只在 push 到 `main` 与 PR 时触发，带 concurrency
取消旧运行；同样不启用 ruff 门禁（原因见上）。README 顶部的 CI badge
指向该工作流。

## Woodpecker 接入（自托管 git.ai-bong.cn）

自托管 git 走 smart-HTTP + cgit 浏览界面，没有 Gitea/GitLab 的 webhook
体系，Woodpecker 的 forge 集成（push 事件自动触发）用不上。两种落地方式：

### 方式 A：woodpepper-cli 手动/定时触发（推荐，零改造）

在一台常驻机器（可以是腾讯云服务器）上：

```bash
# 1. 安装服务端与 CLI（Docker 最省事）
docker run -d --name woodpecker-server -p 8000:8000 \
  -v /srv/woodpecker:/var/lib/woodpecker \
  woodpeckerci/woodpecker-server
docker run -d --name woodpecker-agent \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -e WOODPECKER_SERVER=woodpecker-server:9000 \
  woodpeckerci/woodpecker-agent

# 2. 克隆仓库后本地/远程触发流水线
git clone https://git.ai-bong.cn/<owner>/finrag-saturn.git && cd finrag-saturn
woodpecker-cli run --repo local        # 按 .woodpecker.yml 起容器跑
```

配合 cron / 计划任务定期 `git pull && woodpecker-cli run`，即可获得准持续
的 CI；提交哈希会打进流水线元数据，报告可追溯。

### 方式 B：给仓库补一个 Gitea 兼容镜像（全自动 webhook）

若后续需要 push 即触发：在服务器上用 Gitea 建一个镜像仓库（mirror 仓库
指向自托管 git），Woodpecker 标准对接 Gitea forge，push 事件自动拉起
`.woodpecker.yml`。`finrag-saturn` 侧无需任何代码改动。

无论哪种方式，runner 需可访问公网 PyPI（拉 `python:3.13` 镜像与依赖包）；
预计单次流水线 5～8 分钟（安装约 4 分钟 + 测试约 1 分钟）。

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
| `FINRAG_CORPUS_DIR` | `test_chunking_corpus.py` | 真实金融语料目录（与仓库同级、不入 git 的 `docs/测试资料/`）。未设置时该文件跳过语料相关用例 |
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
