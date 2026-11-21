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


class ChunkAuditError(IngestError):
    """接入前切片审计失败（数值多重集缺失；旧版本切片保持不变）。"""


class NotFoundError(FinragError):
    """资源不存在（文档/会话等）。"""


class AuthenticationError(FinragError):
    """认证失败（口令错误/会话无效/已过期），对外统一 401。"""


class TotpRequiredError(AuthenticationError):
    """账号已启用 TOTP 但请求未携带验证码；登录路由转写为 401 totp_required。"""


class TotpInvalidError(AuthenticationError):
    """TOTP 验证码错误/过期或已被消费（重放）；登录路由转写为 401 invalid_totp。"""


class ValidationError(FinragError):
    """业务参数校验失败（口令策略/角色取值等），对外 400。"""


class FileTooLargeError(ValidationError):
    """上传文件超过大小上限，对外 413。"""


class ConflictError(FinragError):
    """唯一性冲突（用户名重复等），对外 409。"""


class SecretBoxError(FinragError):
    """应用层加密设施失败（密钥非法/密文损坏/解密失败），对外 500 fail-closed。

    抛出方绝不携带密钥/密文原文；调用方只能以固定话术回显。
    """
