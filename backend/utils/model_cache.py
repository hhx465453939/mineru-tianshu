"""模型缓存路径统一管理。

把所有第三方库（ModelScope / HuggingFace / PaddleX / Torch）的模型缓存重定向到
项目内 ``<项目根>/models-offline/``（可通过 ``OFFLINE_MODELS_PATH`` 覆盖），避免污染
用户主目录（C 盘 ``~/.cache``）。

设计要点
--------
- 路径基于 ``__file__`` 动态解析，**不硬编码绝对路径**，整个项目可整体搬迁。
- 仅在 ``import mineru / paddleocr / funasr`` **之前**调用 ``configure_model_cache_env``
  才能生效（这些库在 import / 首次调用时读取缓存环境变量）。
- 使用 ``os.environ.setdefault``：若用户在 ``.env`` 显式设置了同名变量，则尊重用户值。
- 与 MinerU 3.x 的本地模型模式配合：存在 ``models-offline/mineru.json`` 时把
  ``MINERU_TOOLS_CONFIG_JSON`` 指向它，worker 可在本地模型齐全时以 ``local`` 模式运行。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


# MinerU 3.0 Pipeline（PDF-Extract-Kit-1.0）必需子路径（相对仓库根目录）
MINERU_PIPELINE_REQUIRED_SUBPATHS = (
    "models/Layout/PP-DocLayoutV2",
    "models/MFR/unimernet_hf_small_2503",
    "models/MFR/pp_formulanet_plus_m",
    "models/OCR/paddleocr_torch",
)

MODEL_WEIGHT_SUFFIXES = (".safetensors", ".pth", ".bin", ".onnx", ".pt")


def get_project_root(project_root: Optional[Path] = None) -> Path:
    if project_root is not None:
        return Path(project_root).resolve()
    return Path(__file__).resolve().parent.parent.parent


def get_models_offline_root(project_root: Optional[Path] = None) -> Path:
    """返回项目内 ``models-offline`` 的绝对路径。

    优先读取 ``OFFLINE_MODELS_PATH`` 环境变量；相对路径基于项目根解析。
    未设置时默认 ``<项目根>/models-offline``。
    """
    base_root = get_project_root(project_root)
    configured = os.environ.get("OFFLINE_MODELS_PATH", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = base_root / path
        return path.resolve()
    return (base_root / "models-offline").resolve()


def get_mineru_config_path(project_root: Optional[Path] = None) -> Path:
    """MinerU 3.x 本地配置文件路径（models-offline/mineru.json）。"""
    return get_models_offline_root(project_root) / "mineru.json"


def get_paddlex_cache_dir(project_root: Optional[Path] = None) -> Path:
    """PaddleX 3.x 缓存根目录（official_models 的上层）。"""
    env_value = os.environ.get("PADDLE_PDX_CACHE_HOME", "").strip()
    if env_value:
        return Path(env_value).resolve()
    return (get_models_offline_root(project_root) / "paddlex_cache").resolve()


def missing_mineru_pipeline_subpaths(pipeline_root: Path) -> list[str]:
    """返回 PDF-Extract-Kit-1.0 中缺失或尚无权重文件的必需子路径。"""
    root = Path(pipeline_root)
    missing: list[str] = []
    for rel in MINERU_PIPELINE_REQUIRED_SUBPATHS:
        sub = root / rel
        has_weight = False
        if sub.is_dir():
            try:
                has_weight = any(
                    f.is_file() and f.suffix.lower() in MODEL_WEIGHT_SUFFIXES and f.stat().st_size > 0
                    for f in sub.rglob("*")
                )
            except OSError:
                has_weight = False
        if not has_weight:
            missing.append(rel)
    return missing


def is_mineru_pipeline_ready(pipeline_root: Path) -> bool:
    return Path(pipeline_root).is_dir() and not missing_mineru_pipeline_subpaths(pipeline_root)


def is_vlm_model_ready(vlm_root: Path) -> bool:
    root = Path(vlm_root)
    if not root.is_dir():
        return False
    try:
        return any(root.rglob("*.safetensors"))
    except OSError:
        return False


def is_local_mineru_ready(project_root: Optional[Path] = None, require_vlm: bool = False) -> bool:
    """本地 ``models-offline`` 是否已具备可直接以 local 模式运行 MinerU 的模型。"""
    base = get_models_offline_root(project_root)
    if not get_mineru_config_path(project_root).exists():
        return False
    if not is_mineru_pipeline_ready(base / "PDF-Extract-Kit-1.0"):
        return False
    if require_vlm and not is_vlm_model_ready(base / "MinerU2.5-2509-1.2B"):
        return False
    return True


def configure_model_cache_env(project_root: Optional[Path] = None) -> dict[str, str]:
    """把各模型 SDK 的缓存根重定向到项目内 ``models-offline``。

    必须在 ``import mineru`` / ``import funasr`` / ``import paddlex`` 等三方库之前调用。
    会自动创建目标目录。

    Returns:
        ``{env_key: 实际路径}`` 映射，方便调用方记录日志或回显。
    """
    base = get_models_offline_root(project_root)
    paddlex_home = base / "paddlex_cache"
    mappings = {
        # ModelScope：根目录，其下自动生成 hub/
        "MODELSCOPE_CACHE": base / "modelscope",
        # HuggingFace：HF_HOME 是根，HUGGINGFACE_HUB_CACHE 是 hub 缓存
        "HF_HOME": base / "huggingface",
        "HUGGINGFACE_HUB_CACHE": base / "huggingface" / "hub",
        # PaddleX 3.x（PaddleOCR-VL / PaddleOCR 3.x）：official_models 位于该目录下
        "PADDLE_PDX_CACHE_HOME": paddlex_home,
        # PaddleOCR 旧版兼容缓存根
        "PADDLEOCR_HOME": base / "paddleocr",
        # PyTorch 预训练权重缓存
        "TORCH_HOME": base / "torch",
    }
    applied: dict[str, str] = {}
    for key, path in mappings.items():
        Path(path).mkdir(parents=True, exist_ok=True)
        # setdefault：不覆盖用户在 .env 里显式设置的值
        applied[key] = os.environ.setdefault(key, str(path))

    # MinerU 3.x 本地配置（由 download_models.py 生成）；存在则让 SDK 直接读取
    mineru_config = base / "mineru.json"
    if mineru_config.exists():
        applied["MINERU_TOOLS_CONFIG_JSON"] = os.environ.setdefault("MINERU_TOOLS_CONFIG_JSON", str(mineru_config))
    return applied


def get_active_cache_dirs(project_root: Optional[Path] = None) -> dict[str, Path]:
    """返回当前生效的各引擎缓存目录（供模型状态展示与运行时使用）。"""
    base = get_models_offline_root(project_root)
    return {
        "models_offline_root": base,
        # MinerU 主模型：SDK 缓存
        "modelscope_hub": Path(os.environ.get("MODELSCOPE_CACHE", base / "modelscope")) / "hub",
        "hf_hub": Path(os.environ.get("HUGGINGFACE_HUB_CACHE", base / "huggingface" / "hub")),
        # PaddleX / PaddleOCR-VL（预下载与运行时统一到 PADDLE_PDX_CACHE_HOME）
        "paddlex_cache": get_paddlex_cache_dir(project_root),
        "paddlex_official_models": get_paddlex_cache_dir(project_root) / "official_models",
        "paddleocr_models": Path(os.environ.get("PADDLEOCR_HOME", base / "paddleocr")),
        # SenseVoice / Paraformer（预下载与引擎本地优先读取）
        "sensevoice_local": base / "sensevoice",
        "paraformer_local": base / "paraformer",
        # 水印模型
        "watermark_models": base / "watermark_models",
        # MinerU 本地配置文件
        "mineru_config": base / "mineru.json",
    }
