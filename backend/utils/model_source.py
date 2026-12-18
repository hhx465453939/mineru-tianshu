"""模型下载源网络测速与自动选择。

支持三个候选源：
- ``modelscope``  https://www.modelscope.cn
- ``huggingface`` https://huggingface.co（官方）
- ``hf-mirror``   https://hf-mirror.com（国内镜像）

``auto`` 模式会并行探测各源可达性与延迟，选最快的可达源；同时从
huggingface / hf-mirror 中选延迟更低的作为 ``HF_ENDPOINT``。

重要约束：``apply_download_source()`` 必须在 import ``huggingface_hub`` /
``mineru`` 之前调用，才能让 SDK 读取到 ``HF_ENDPOINT`` / ``MINERU_MODEL_SOURCE``。
"""

from __future__ import annotations

import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

DEFAULT_HF_ENDPOINT = "https://hf-mirror.com"
DEFAULT_TIMEOUT = 3.0
PROBE_CACHE_TTL = 600.0  # 秒

# 使用真实模型仓库中的小文件做探测，而不是仅探测首页，
# 避免“首页响应快但实际权重下载被限速/卡住”的误判。
_PROBE_MODEL_FILE = "PaddlePaddle/PaddleOCR-VL-1.5/resolve/main/config.json"

# id -> 元信息；probe_url 用于测速（轻量 GET，读取少量字节）
SOURCES: dict[str, dict[str, str]] = {
    "modelscope": {
        "id": "modelscope",
        "label": "ModelScope",
        "endpoint": "https://www.modelscope.cn",
        "probe_url": "https://www.modelscope.cn",
        "mineru_source": "modelscope",
    },
    "huggingface": {
        "id": "huggingface",
        "label": "HuggingFace",
        "endpoint": "https://huggingface.co",
        "probe_url": f"https://huggingface.co/{_PROBE_MODEL_FILE}",
        "mineru_source": "huggingface",
    },
    "hf-mirror": {
        "id": "hf-mirror",
        "label": "HF-Mirror",
        "endpoint": "https://hf-mirror.com",
        "probe_url": f"https://hf-mirror.com/{_PROBE_MODEL_FILE}",
        "mineru_source": "huggingface",
    },
}

HF_CANDIDATE_IDS = ("huggingface", "hf-mirror")

_SOURCE_ALIASES = {
    "": "auto",
    "auto": "auto",
    "detect": "auto",
    "ms": "modelscope",
    "modelscope": "modelscope",
    "hf": "huggingface",
    "huggingface": "huggingface",
    "hf_hub": "huggingface",
    "hf-mirror": "hf-mirror",
    "hf_mirror": "hf-mirror",
    "hfmirror": "hf-mirror",
    "mirror": "hf-mirror",
}

_PROBE_CACHE: dict[str, object] = {"ts": 0.0, "timeout": None, "results": None}


def normalize_source(value: Optional[str]) -> str:
    """规范化用户/配置传入的源名；未知值抛 ValueError。"""
    key = (value or "").strip().lower()
    if key not in _SOURCE_ALIASES:
        allowed = "auto, modelscope, huggingface, hf-mirror"
        raise ValueError(f"不支持的模型下载源 {value!r}（可选: {allowed}）")
    return _SOURCE_ALIASES[key]


def get_source_info(source_id: str) -> dict[str, str]:
    return dict(SOURCES[source_id])


def _probe_one(source_id: str, timeout: float) -> dict:
    """探测单个源的连通性与延迟（毫秒）。"""
    info = SOURCES[source_id]
    url = info["probe_url"]
    started = time.monotonic()
    try:
        req = urllib.request.Request(
            url,
            method="GET",
            headers={"User-Agent": "mineru-tianshu-source-probe/1.0", "Range": "bytes=0-0"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200) or 200
            resp.read(64)
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        ok = 200 <= status < 400
        return {
            "id": source_id,
            "label": info["label"],
            "endpoint": info["endpoint"],
            "ok": ok,
            "latency_ms": latency_ms if ok else None,
            "error": None if ok else f"HTTP {status}",
        }
    except Exception as exc:  # 网络不可达/超时/证书等，统一记录原因
        return {
            "id": source_id,
            "label": info["label"],
            "endpoint": info["endpoint"],
            "ok": False,
            "latency_ms": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def probe_sources(
    timeout: float = DEFAULT_TIMEOUT,
    probe_fn: Optional[Callable[[str, float], dict]] = None,
) -> list[dict]:
    """并行探测所有候选源，按（可达优先、延迟升序）排序返回。"""
    fn = probe_fn or _probe_one
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        results = list(pool.map(lambda sid: fn(sid, timeout), list(SOURCES.keys())))
    results.sort(key=lambda r: (not r.get("ok"), r.get("latency_ms") if r.get("ok") else 1e18))
    return results


def get_probe_results(
    timeout: float = DEFAULT_TIMEOUT,
    force: bool = False,
    probe_fn: Optional[Callable[[str, float], dict]] = None,
) -> list[dict]:
    """带 TTL 缓存的探测结果；``force=True`` 强制重新探测。"""
    now = time.monotonic()
    cached = _PROBE_CACHE.get("results")
    if (
        not force
        and probe_fn is None
        and isinstance(cached, list)
        and _PROBE_CACHE.get("timeout") == timeout
        and now - float(_PROBE_CACHE.get("ts", 0.0)) < PROBE_CACHE_TTL
    ):
        return [dict(item) for item in cached]

    results = probe_sources(timeout=timeout, probe_fn=probe_fn)
    if probe_fn is None:
        _PROBE_CACHE.update({"ts": now, "timeout": timeout, "results": [dict(r) for r in results]})
    return [dict(r) for r in results]


def _clear_probe_cache() -> None:
    """清空探测缓存（测试/强制刷新用）。"""
    _PROBE_CACHE.update({"ts": 0.0, "timeout": None, "results": None})


def _fastest_hf(results: list[dict]) -> tuple[Optional[str], Optional[str], Optional[float]]:
    """从 huggingface / hf-mirror 的结果中选最快可达者。"""
    ok_hf = [r for r in results if r.get("id") in HF_CANDIDATE_IDS and r.get("ok") and r.get("latency_ms") is not None]
    if not ok_hf:
        return None, None, None
    best = min(ok_hf, key=lambda r: r["latency_ms"])
    return best["id"], SOURCES[best["id"]]["endpoint"], best["latency_ms"]


def resolve_download_source(
    preferred: str = "auto",
    timeout: float = DEFAULT_TIMEOUT,
    force_probe: bool = False,
    always_probe: bool = True,
    probe_fn: Optional[Callable[[str, float], dict]] = None,
) -> dict:
    """解析模型下载源决策。

    Args:
        preferred: auto | modelscope | huggingface | hf-mirror
        timeout: 单源探测超时（秒）
        force_probe: 强制重新探测（忽略缓存）
        always_probe: 即使显式指定源也探测（用于同时确定 HF 官方/镜像中较快的 endpoint）
        probe_fn: 测试注入的探测函数 ``(source_id, timeout) -> dict``

    Returns:
        dict: configured / selected / selected_label / hf_source / hf_endpoint /
              recommended / reason / results
    """
    configured = normalize_source(preferred)
    results: list[dict] = []
    # auto 必须探测；显式源仅在调用方要求展示（always_probe=True，如 API/UI、下载脚本）时探测。
    if configured == "auto" or always_probe:
        results = get_probe_results(timeout=timeout, force=force_probe, probe_fn=probe_fn)

    reachable = [r for r in results if r.get("ok") and r.get("latency_ms") is not None]
    recommended = reachable[0]["id"] if reachable else None
    hf_source, hf_endpoint, hf_latency = _fastest_hf(results)

    if configured == "auto":
        if recommended:
            selected = recommended
            best_ms = reachable[0]["latency_ms"]
            reason = f"自动选择最快可达源：{SOURCES[selected]['label']}（{best_ms:.0f} ms）"
        else:
            selected = "modelscope"
            reason = "所有候选源探测不可达，回退默认 ModelScope"
    else:
        selected = configured
        reason = f"使用显式配置源：{SOURCES[selected]['label']}"

    if selected in ("huggingface", "hf-mirror"):
        hf_source = selected
        hf_endpoint = SOURCES[selected]["endpoint"]
    elif configured == "auto":
        if hf_endpoint is None:
            hf_endpoint = DEFAULT_HF_ENDPOINT
            hf_source = "hf-mirror"
    elif configured == "modelscope":
        if hf_endpoint is None:
            hf_endpoint = DEFAULT_HF_ENDPOINT
            hf_source = "hf-mirror"

    return {
        "configured": configured,
        "selected": selected,
        "selected_label": SOURCES[selected]["label"],
        "recommended": recommended,
        "hf_source": hf_source,
        "hf_endpoint": hf_endpoint or DEFAULT_HF_ENDPOINT,
        "hf_latency_ms": hf_latency,
        "reason": reason,
        "results": results,
    }


def apply_download_source(decision: dict) -> dict[str, str]:
    """把选源决策写入环境变量（必须在导入 huggingface_hub / mineru 之前调用）。

    同时禁用 hf_xet：HF-Mirror 不支持 Xet 存储协议，且国内直连 Xet 易卡住，
    使用传统 HTTP resolve 下载更稳定。

    Returns:
        实际设置的环境变量字典。
    """
    selected = decision.get("selected") or "modelscope"
    hf_endpoint = decision.get("hf_endpoint") or DEFAULT_HF_ENDPOINT
    info = SOURCES.get(selected, SOURCES["modelscope"])

    applied = {
        "MINERU_MODEL_SOURCE": info["mineru_source"],
        "HF_ENDPOINT": hf_endpoint,
        "HF_HUB_DISABLE_XET": "1",
    }
    for key, value in applied.items():
        os.environ[key] = value
    return applied
