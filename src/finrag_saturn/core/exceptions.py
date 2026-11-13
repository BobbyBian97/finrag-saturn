"""异常体系：统一继承 FinragError。"""


class FinragError(Exception):
    """FinRAG-Saturn 业务异常基类。"""


class UnsupportedFormatError(FinragError):
    """文档格式不支持（如一期 OFD，FRS-RA-003 4.1）。"""


class NoEvidenceError(FinragError):
    """检索证据不足的内部信号（拒答链路 F-08）。"""


class PermissionDeniedError(FinragError):
    """权限校验失败（F-10）。"""


class ProviderError(FinragError):
    """外部 Provider（LLM/Embedding/存储等）调用失败。"""


class IngestError(FinragError):
    """文档接入失败（加载/解析/索引阶段，状态已记 failed）。"""


class NotFoundError(FinragError):
    """资源不存在（文档/会话等）。"""
