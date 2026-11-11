"""评测用例（F-12，二期）：标注集、回归运行与指标看板。"""
from __future__ import annotations


class EvalService:
    def run(self, case_set_id: str) -> str:
        """发起评测运行，返回 run_id。二期实现。"""
        raise NotImplementedError("二期实现（FRS-RA-003 第 13 章）")
