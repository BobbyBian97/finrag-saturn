"""FinRAG-Saturn：企业级金融检索增强生成系统。

分层（FRS-RA-003 第 3 章）::

    ui/ api/  →  services/  →  core/  →  types/config/exceptions
                          ↘ adapters/ ↗（实现 core 定义的 Protocol）

core 为框架无关的纯 Python 核心域；adapters 承接可替换外部能力（NF-08）。
"""

__version__ = "0.2.0"
