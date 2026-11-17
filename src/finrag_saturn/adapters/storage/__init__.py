"""文件存储适配器：LocalStorage（默认）与 MinioStorage（boto3 延迟导入）。"""
from __future__ import annotations

from finrag_saturn.adapters.storage.local import LocalStorage
from finrag_saturn.adapters.storage.minio import MinioStorage

__all__ = ["LocalStorage", "MinioStorage"]
