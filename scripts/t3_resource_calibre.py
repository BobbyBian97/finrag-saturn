#!/usr/bin/env python3
"""WP-5 资源门三口径采集脚本（只读，stdlib-only，WSL 内以 root 运行）。

用途
----
对全部运行中的 finrag-* 容器（含无 Quadlet 单元的 finrag-minio）按 A1
口径裁定（docs/../../口径-WP-5-资源门-20261121.md）三口径采集内存：

  ① cgroup 含缓存   /sys/fs/cgroup<...>/memory.current（字节，含页缓存，最保守）
  ② 工作集近似      memory.current - memory.stat:inactive_file
                    （**资源门判定口径**：扣除可回收的非活跃页缓存）
  ③ Podman stats    podman stats --no-stream 的 mem_usage
                    （保留原文串 + 按 1000 进制解析为字节；kB/MB/GB=1000 进制，
                     KiB/MiB/GiB=1024 进制）

实现要点
--------
- 容器枚举：podman ps --filter name=<prefix> --format json（默认 prefix=finrag-），
  解析 name/State/Status。
- cgroup 发现（统一路径）：容器 PID 反查 —— podman inspect State.Pid →
  /proc/<pid>/cgroup 的 0:: 行 → /sys/fs/cgroup<路径>；Quadlet 容器的
  /sys/fs/cgroup/system.slice/finrag-<name>.service/ 作为等价校验/回退。
  finrag-minio 无 systemd 单元（落 machine.slice/libpod-*.scope/container），
  必须走 PID 反查。解析方法逐容器记录（pid / systemd / fallback）。
- finrag-xinference 不计入门禁汇总（WP-1 裁定），单列「推理栈」报告；
  但仍出现在每容器明细与 WSL 总量（全部 finrag-* memory.current 之和）。
- 稳态采样：默认 --samples 3 --interval 30（间隔 ≥30s），每轮采全部容器；
  报告保留每轮原始值 + 各指标中位数。
- 汇总（非 xinference 容器）：①②③ 每轮求和 + 求和的中位数，
  字节 / GiB / GB 三单位（1 GiB = 1024^3 = 1073741824；1 GB = 10^9）。
- WSL 总量：/proc/meminfo（MemTotal/MemAvailable）+ free -m 原文
  + 全部 finrag-*（含 xinference）memory.current 之和。
- 门禁对照只报告不判定：gate_working_set = <bytes> (<GiB> GiB) vs 1.6 GiB；
  达标（≤1.6 GiB）或重定基线由 A1 裁定，本脚本不改变门限。
- 只读采集：不启停/重启任何容器与服务，不写任何配置；仅 podman
  ps/inspect/stats + 读 /proc、/sys/fs/cgroup + free。单个容器读取失败
  只记录 error 并继续，不中断整轮。

运行（Windows Git Bash，直接 argv 调用）：
    MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu-22.04 -u root -- python3 \
        /mnt/d/workspace/AI-RAGFinance/finrag-saturn/scripts/t3_resource_calibre.py \
        --samples 3 --interval 30

    注：Git Bash（MSYS）默认会把 /mnt/d/... 参数改写为 Windows 路径前缀导致
    WSL 报「can't open file」，故须前置 MSYS_NO_PATHCONV=1；PowerShell/cmd
    或 WSL 内直接调用则不需要。

输出：默认写仓库 data/t3/resource-calibre-<YYYYMMDD-HHMMSS>.json
（WSL 内即 /mnt/d/workspace/AI-RAGFinance/finrag-saturn/data/t3/）；
--out-dir 可覆盖。stdout 同时打印简明表格与门禁对照。

CLI：--samples（默认 3，≥1）--interval（默认 30，≥0；<30 为非稳态冒烟用）
     --out-dir --prefix（默认 finrag-）
退出码：0 = 采集完成且无读取错误；1 = 完成但存在记录的错误；
        2 = 枚举不到任何容器（fatal）。
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_OUT_DIR = _REPO_ROOT / "data" / "t3"
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_SYSTEMD_SLICE = _CGROUP_ROOT / "system.slice"
_GIB = 1024**3
_GB = 10**9
_GATE_LIMIT_GIB = 1.6
_XINFERENCE_SUFFIX = "xinference"
_RUN_CMD = (
    "MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu-22.04 -u root -- python3 "
    "/mnt/d/workspace/AI-RAGFinance/finrag-saturn/scripts/t3_resource_calibre.py "
    "--samples 3 --interval 30"
)


# ---------------------------------------------------------------- 基础工具
def _run(cmd: list[str], timeout: int = 90) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def _now_local() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _to_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _median(values: list[Any]) -> Any:
    nums = [v for v in values if isinstance(v, (int, float))]
    return statistics.median(nums) if nums else None


def _fmt_bytes(b: Any) -> str:
    """表格用十进制人类可读（与 podman stats 口径习惯一致）。"""
    if not isinstance(b, (int, float)):
        return "-"
    f = float(b)
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if f >= scale:
            return f"{f / scale:.2f}{unit}"
    return f"{int(f)}B"


def _fmt_gib(b: Any) -> str:
    return f"{b / _GIB:.3f} GiB" if isinstance(b, (int, float)) else "-"


def _parse_size_decimal(text: str) -> int | None:
    """'91.48MB' → 字节。kB/MB/GB/TB 按 1000 进制，KiB/MiB/GiB/TiB 按 1024。"""
    m = re.match(r"^\s*([\d.]+)\s*([a-zA-Z]+)\s*$", str(text))
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    table = {
        "B": 1,
        "kB": 1000, "KB": 1000,
        "MB": 1000**2, "GB": 1000**3, "TB": 1000**4,
        "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4,
    }
    factor = table.get(m.group(2))
    if factor is None:
        return None
    return int(round(val * factor))


# ------------------------------------------------------------ podman 只读接口
def _list_containers(prefix: str) -> tuple[list[dict[str, Any]], str | None]:
    rc, out, err = _run(["podman", "ps", "--filter", f"name={prefix}", "--format", "json"])
    if rc != 0:
        return [], (err or f"podman ps rc={rc}").strip()[:200]
    try:
        rows = json.loads(out)
    except json.JSONDecodeError as exc:
        return [], f"podman ps json 解析失败: {exc}"
    containers: list[dict[str, Any]] = []
    for row in rows:
        names = row.get("Names", row.get("names"))
        if isinstance(names, list):
            name = names[0] if names else None
        elif isinstance(names, str):
            name = names.split(",")[0].strip()
        else:
            name = None
        if not name or not name.startswith(prefix):
            continue
        containers.append(
            {
                "name": name,
                "id": row.get("Id") or row.get("ID"),
                "state": row.get("State"),
                "status": row.get("Status"),
            }
        )
    return containers, None


def _podman_stats() -> tuple[dict[str, dict[str, Any]], str | None]:
    """podman stats --no-stream --format json → {name: {mem_usage…}}（只读）。"""
    try:
        rc, out, err = _run(["podman", "stats", "--no-stream", "--format", "json"], timeout=120)
    except subprocess.TimeoutExpired:
        return {}, "podman stats 超时(120s)"
    if rc != 0:
        return {}, (err or f"podman stats rc={rc}").strip()[:200]
    try:
        rows = json.loads(out)
    except json.JSONDecodeError as exc:
        return {}, f"podman stats json 解析失败: {exc}"
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = row.get("name")
        if not name:
            continue
        raw = row.get("mem_usage")
        first = str(raw or "").split("/")[0] if raw else None
        result[name] = {
            "mem_usage_raw": raw,
            "mem_usage_bytes": _parse_size_decimal(first) if first else None,
            "mem_percent": row.get("mem_percent"),
            "pids": _to_int(row.get("pids")),
        }
    return result, None


# ------------------------------------------------------------ cgroup 发现与读取
def _discover_cgroup(name: str) -> dict[str, Any]:
    """优先 PID 反查（统一路径）；systemd Quadlet 单元作为等价校验/回退。"""
    info: dict[str, Any] = {"cgroup_method": "fallback", "cgroup_v2_path": None, "errors": []}
    pid = None
    try:
        rc, out, err = _run(["podman", "inspect", "--format", "{{.State.Pid}}", name])
        if rc == 0:
            pid = _to_int(out)
        else:
            info["errors"].append(f"podman inspect: {(err or '').strip()[:160]}")
    except Exception as exc:  # noqa: BLE001 —— 单容器失败不中断
        info["errors"].append(f"podman inspect: {exc}")
    if pid:
        try:
            rel = None
            for line in (Path("/proc") / str(pid) / "cgroup").read_text().splitlines():
                if line.startswith("0::"):
                    rel = line[3:].strip()
                    break
            if rel:
                cg = _CGROUP_ROOT / rel.lstrip("/")
                if (cg / "memory.current").exists():
                    info["cgroup_method"] = "pid"
                    info["cgroup_v2_path"] = str(cg)
                else:
                    info["errors"].append(f"pid {pid}: cgroup {cg} 无 memory.current")
            else:
                info["errors"].append(f"pid {pid}: /proc/<pid>/cgroup 无 0:: 行")
        except Exception as exc:  # noqa: BLE001
            info["errors"].append(f"读 /proc/{pid}/cgroup: {exc}")
    unit = _SYSTEMD_SLICE / f"{name}.service"
    if unit.exists():
        info["systemd_unit_path"] = str(unit)
        try:
            info["systemd_memory_current_bytes"] = int((unit / "memory.current").read_text().strip())
        except Exception as exc:  # noqa: BLE001
            info["errors"].append(f"systemd 单元读取: {exc}")
        if info["cgroup_method"] == "fallback":
            info["cgroup_method"] = "systemd"
            info["cgroup_v2_path"] = str(unit)
    if info["cgroup_method"] == "fallback":
        info["errors"].append("PID 反查与 systemd 单元均失败，仅保留口径③ podman stats")
    return info


def _read_cgroup_memory(cg_path: str) -> tuple[int | None, int | None, str | None]:
    """读 memory.current 与 memory.stat:inactive_file（字节）。"""
    base = Path(cg_path)
    try:
        current = int((base / "memory.current").read_text().strip())
    except Exception as exc:  # noqa: BLE001
        return None, None, f"memory.current: {exc}"
    try:
        inactive = None
        for line in (base / "memory.stat").read_text().splitlines():
            if line.startswith("inactive_file "):
                inactive = int(line.split()[1])
                break
        if inactive is None:
            return current, None, "memory.stat 无 inactive_file 行"
        return current, inactive, None
    except Exception as exc:  # noqa: BLE001
        return current, None, f"memory.stat: {exc}"


def _read_meminfo() -> dict[str, int | None]:
    out: dict[str, int | None] = {"MemTotal_bytes": None, "MemAvailable_bytes": None}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(("MemTotal:", "MemAvailable:")):
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts:
                    out[f"{key.strip()}_bytes"] = int(parts[0]) * 1024
    except Exception:  # noqa: BLE001
        pass
    return out


def _free_m_raw() -> str:
    try:
        rc, out, _ = _run(["free", "-m"], timeout=30)
        return out.strip() if rc == 0 else "(free -m 不可用)"
    except Exception:  # noqa: BLE001
        return "(free -m 不可用)"


# ------------------------------------------------------------------------- 主流程
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="WP-5 资源门三口径只读采集（cgroup memory.current / 工作集近似 / podman stats）"
    )
    parser.add_argument("--samples", type=int, default=3, help="采样轮数（默认 3，≥1）")
    parser.add_argument("--interval", type=int, default=30, help="轮间隔秒（默认 30，≥0；<30 非稳态）")
    parser.add_argument("--out-dir", default=None, help="JSON 输出目录（默认 仓库 data/t3/）")
    parser.add_argument("--prefix", default="finrag-", help="容器名前缀（默认 finrag-）")
    args = parser.parse_args(argv)
    if args.samples < 1:
        parser.error("--samples 必须 ≥1")
    if args.interval < 0:
        parser.error("--interval 必须 ≥0")
    prefix = args.prefix

    started_local, started_iso = _now_local(), _now_iso()
    t_start = time.monotonic()
    anomalies: list[str] = []
    notes: list[str] = []

    containers, ps_err = _list_containers(prefix)
    if ps_err:
        anomalies.append(f"podman ps: {ps_err}")
    if not containers:
        print(f"[fatal] 枚举不到 {prefix}* 运行容器{('：' + ps_err) if ps_err else ''}", file=sys.stderr)
        return 2

    details: list[dict[str, Any]] = []
    for c in sorted(containers, key=lambda x: x["name"]):
        excluded = c["name"] == f"{prefix}{_XINFERENCE_SUFFIX}"
        cg = _discover_cgroup(c["name"])
        if cg["cgroup_method"] == "pid" and "systemd_unit_path" not in cg:
            notes.append(
                f"{c['name']}: 无 systemd Quadlet 单元（既知事实），经容器 PID 反查 cgroup"
            )
        for e in cg["errors"]:
            anomalies.append(f"{c['name']}: {e}")
        details.append(
            {
                "name": c["name"],
                "id": c["id"],
                "state": c["state"],
                "status": c["status"],
                "excluded_from_gate": excluded,
                "exclusion_reason": (
                    f"推理栈（WP-1 裁定：不计入 {_GATE_LIMIT_GIB} GiB 资源门，单列推理栈报告）"
                    if excluded
                    else None
                ),
                "cgroup_method": cg["cgroup_method"],
                "cgroup_v2_path": cg["cgroup_v2_path"],
                "systemd_unit_path": cg.get("systemd_unit_path"),
                "systemd_memory_current_bytes": cg.get("systemd_memory_current_bytes"),
                "rounds": [],
                "medians": {},
                "errors": list(cg["errors"]),
            }
        )

    rounds: list[dict[str, Any]] = []
    for idx in range(args.samples):
        t0 = time.monotonic()
        ts_local, ts_iso = _now_local(), _now_iso()
        stats_map, stats_err = _podman_stats()
        round_rec: dict[str, Any] = {
            "round": idx + 1,
            "ts_local": ts_local,
            "ts_iso": ts_iso,
            "stats_error": stats_err,
        }
        if stats_err:
            anomalies.append(f"第{idx + 1}轮 podman stats: {stats_err}")

        for c in details:
            rec: dict[str, Any] = {"ts_local": ts_local}
            errs: list[str] = []
            if c["cgroup_v2_path"]:
                current, inactive, cg_err = _read_cgroup_memory(c["cgroup_v2_path"])
                rec["memory_current_bytes"] = current
                rec["inactive_file_bytes"] = inactive
                rec["working_set_bytes"] = (
                    current - inactive if current is not None and inactive is not None else None
                )
                if cg_err:
                    errs.append(cg_err)
            else:
                rec["memory_current_bytes"] = None
                rec["inactive_file_bytes"] = None
                rec["working_set_bytes"] = None
                errs.append("无可用 cgroup 路径（fallback）")
            st = stats_map.get(c["name"])
            if st is not None:
                rec["stats_mem_usage_raw"] = st["mem_usage_raw"]
                rec["stats_mem_usage_bytes"] = st["mem_usage_bytes"]
                rec["stats_mem_percent"] = st["mem_percent"]
                rec["pids"] = st["pids"]
            else:
                rec["stats_mem_usage_raw"] = None
                rec["stats_mem_usage_bytes"] = None
                rec["stats_mem_percent"] = None
                rec["pids"] = None
                errs.append("podman stats 输出无此容器")
            if errs:
                rec["error"] = "; ".join(errs)
                c["errors"].extend(f"第{idx + 1}轮: {e}" for e in errs)
            c["rounds"].append(rec)

        # 每轮汇总：非 xinference ①②③ 求和；全部（含 xinference）memory.current 之和
        gate_summed, gate_missing = [], []
        sums = {"calibre1_current_bytes": 0, "calibre2_working_set_bytes": 0, "calibre3_stats_bytes": 0}
        all_current_sum = 0
        all_current_counted = 0
        for c in details:
            rec = c["rounds"][-1]
            if rec["memory_current_bytes"] is not None:
                all_current_sum += rec["memory_current_bytes"]
                all_current_counted += 1
            if c["excluded_from_gate"]:
                continue
            if (
                rec["memory_current_bytes"] is not None
                and rec["working_set_bytes"] is not None
                and rec["stats_mem_usage_bytes"] is not None
            ):
                sums["calibre1_current_bytes"] += rec["memory_current_bytes"]
                sums["calibre2_working_set_bytes"] += rec["working_set_bytes"]
                sums["calibre3_stats_bytes"] += rec["stats_mem_usage_bytes"]
                gate_summed.append(c["name"])
            else:
                gate_missing.append(c["name"])
        if gate_missing:
            anomalies.append(f"第{idx + 1}轮门禁求和缺失: {', '.join(gate_missing)}")
        round_rec["gate_scope"] = f"{prefix}*（不含 {prefix}{_XINFERENCE_SUFFIX}）"
        round_rec["gate_sum_bytes"] = sums
        round_rec["gate_summed_containers"] = gate_summed
        round_rec["gate_missing_containers"] = gate_missing
        round_rec["wsl"] = {
            **_read_meminfo(),
            "free_m_raw": _free_m_raw(),
            "all_finrag_current_sum_bytes": all_current_sum,
            "all_finrag_current_counted": all_current_counted,
        }
        round_rec["duration_s"] = round(time.monotonic() - t0, 3)
        rounds.append(round_rec)
        if idx < args.samples - 1 and args.interval > 0:
            time.sleep(args.interval)

    # 中位数
    for c in details:
        c["medians"] = {
            "memory_current_bytes": _median([r["memory_current_bytes"] for r in c["rounds"]]),
            "inactive_file_bytes": _median([r["inactive_file_bytes"] for r in c["rounds"]]),
            "working_set_bytes": _median([r["working_set_bytes"] for r in c["rounds"]]),
            "stats_mem_usage_bytes": _median([r["stats_mem_usage_bytes"] for r in c["rounds"]]),
            "pids": _median([r["pids"] for r in c["rounds"]]),
        }

    gate_per_round = {
        "calibre1_current_bytes": [r["gate_sum_bytes"]["calibre1_current_bytes"] for r in rounds],
        "calibre2_working_set_bytes": [r["gate_sum_bytes"]["calibre2_working_set_bytes"] for r in rounds],
        "calibre3_stats_bytes": [r["gate_sum_bytes"]["calibre3_stats_bytes"] for r in rounds],
    }
    gate_median_bytes = {k: _median(v) for k, v in gate_per_round.items()}
    gate_median_gib = {k: (v / _GIB if v is not None else None) for k, v in gate_median_bytes.items()}
    gate_median_gb = {k: (v / _GB if v is not None else None) for k, v in gate_median_bytes.items()}
    ws = gate_median_bytes["calibre2_working_set_bytes"]

    inference = [c for c in details if c["excluded_from_gate"]]
    wsl_median = {
        "MemTotal_bytes": _median([r["wsl"]["MemTotal_bytes"] for r in rounds]),
        "MemAvailable_bytes": _median([r["wsl"]["MemAvailable_bytes"] for r in rounds]),
        "all_finrag_current_sum_bytes": _median(
            [r["wsl"]["all_finrag_current_sum_bytes"] for r in rounds]
        ),
    }

    finished_local, finished_iso = _now_local(), _now_iso()
    total_elapsed = round(time.monotonic() - t_start, 3)

    gate_summary = {
        "scope": f"{prefix}*（不含 {prefix}{_XINFERENCE_SUFFIX}）",
        "note": "每轮对非 xinference 容器求和，再取各轮求和的中位数；单位 1 GiB=1024^3、1 GB=10^9",
        "per_round_sums_bytes": gate_per_round,
        "median_sums_bytes": gate_median_bytes,
        "median_sums_gib": gate_median_gib,
        "median_sums_gb": gate_median_gb,
        "gate_calibre": "② memory.current - inactive_file（工作集近似）",
        "gate_limit_gib": _GATE_LIMIT_GIB,
        "gate_limit_bytes": _GATE_LIMIT_GIB * _GIB,
        "gate_comparison": (
            f"gate_working_set = {int(ws)} bytes ({ws / _GIB:.3f} GiB) vs 1.6 GiB"
            if ws is not None
            else "gate_working_set 不可用（工作集口径缺失）"
        ),
        "verdict_policy": "只报告不判定：② ≤ 1.6 GiB → 达标；否则由 A1 出重定基线记录",
    }
    inference_stack = {
        "name": f"{prefix}{_XINFERENCE_SUFFIX}",
        "note": "推理栈单列（WP-1 裁定不计入门禁）；仍计入每容器明细与 WSL 总量",
        "present": bool(inference),
        "medians": inference[0]["medians"] if inference else None,
        "per_round": [
            {
                "round": r["round"],
                "calibre1_current_bytes": rec["memory_current_bytes"],
                "calibre2_working_set_bytes": rec["working_set_bytes"],
                "calibre3_stats_bytes": rec["stats_mem_usage_bytes"],
                "stats_mem_usage_raw": rec["stats_mem_usage_raw"],
                "pids": rec["pids"],
            }
            for r in rounds
            for c in inference
            if (rec := c["rounds"][r["round"] - 1])
        ]
        if inference
        else [],
    }

    report = {
        "meta": {
            "script": "scripts/t3_resource_calibre.py",
            "purpose": "WP-5 资源门三口径采集（只读；不动任何服务）",
            "run_command": _RUN_CMD,
            "read_only": True,
            "calibre_definitions": {
                "calibre1_current": "cgroup v2 memory.current（含页缓存）",
                "calibre2_working_set": "memory.current - memory.stat:inactive_file（门禁口径）",
                "calibre3_stats": "podman stats mem_usage（原文 + 1000 进制解析字节）",
            },
            "gate_calibre": "calibre2_working_set",
            "xinference_excluded_from_gate": True,
            "units": {"GiB": "1 GiB = 1024^3 = 1073741824 bytes", "GB": "1 GB = 10^9 = 1000000000 bytes"},
            "samples": args.samples,
            "interval_s": args.interval,
            "steady_state": args.samples >= 3 and args.interval >= 30,
            "prefix": prefix,
            "container_count": len(details),
            "started_local": started_local,
            "started_iso": started_iso,
            "finished_local": finished_local,
            "finished_iso": finished_iso,
            "total_elapsed_s": total_elapsed,
        },
        "containers": details,
        "rounds": rounds,
        "gate_summary": gate_summary,
        "inference_stack": inference_stack,
        "wsl_totals": {"per_round": [r["wsl"] for r in rounds], "median": wsl_median},
        "notes": notes,
        "anomalies": anomalies,
    }

    out_dir = Path(args.out_dir) if args.out_dir else _DEFAULT_OUT_DIR
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"resource-calibre-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        print(f"[fatal] 写 JSON 失败: {exc}", file=sys.stderr)
        return 2

    # ------------------------------------------------------------ stdout 简明表格
    print(f"WP-5 资源门三口径采集（samples={args.samples} interval={args.interval}s）"
          f" started {started_local}")
    print(f"{'container':<20}{'①current':>12}{'②working':>12}{'③stats':>12}{'pids':>7}  method")
    for c in details:
        m = c["medians"]
        pids = m["pids"]
        pids_s = str(int(pids)) if isinstance(pids, (int, float)) else "-"
        print(
            f"{c['name']:<20}"
            f"{_fmt_bytes(m['memory_current_bytes']):>12}"
            f"{_fmt_bytes(m['working_set_bytes']):>12}"
            f"{_fmt_bytes(m['stats_mem_usage_bytes']):>12}"
            f"{pids_s:>7}  {c['cgroup_method']}"
        )
    print(f"---- 汇总（中位数；不含 {prefix}{_XINFERENCE_SUFFIX}）----")
    for label, key in (
        ("① memory.current 求和", "calibre1_current_bytes"),
        ("② 工作集求和【门禁口径】", "calibre2_working_set_bytes"),
        ("③ podman stats 求和", "calibre3_stats_bytes"),
    ):
        b = gate_median_bytes[key]
        if b is None:
            print(f"{label:<28}: 不可用")
        else:
            print(f"{label:<28}: {int(b)} bytes ({b / _GIB:.3f} GiB / {b / _GB:.3f} GB)")
    if inference:
        m = inference[0]["medians"]
        print(
            f"推理栈 {inference[0]['name']:<24}: ① {_fmt_bytes(m['memory_current_bytes'])}"
            f"  ② {_fmt_bytes(m['working_set_bytes'])}"
            f"  ③ {_fmt_bytes(m['stats_mem_usage_bytes'])}（单列，不入门）"
        )
    mt, ma, ac = (
        wsl_median["MemTotal_bytes"],
        wsl_median["MemAvailable_bytes"],
        wsl_median["all_finrag_current_sum_bytes"],
    )
    print(
        f"WSL MemTotal {_fmt_gib(mt)} / MemAvailable {_fmt_gib(ma)}；"
        f"全部 {prefix}*（含 xinference）memory.current 之和 {ac} bytes（{_fmt_gib(ac)}）"
    )
    print(gate_summary["gate_comparison"] + "（只报告不判定）")
    print(f"单位：1 GiB=1024^3，1 GB=10^9｜JSON → {out_path}")
    if notes:
        print("notes: " + "; ".join(notes))
    if anomalies:
        print(f"anomalies({len(anomalies)}): " + "; ".join(anomalies[:10]))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
