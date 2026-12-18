#!/usr/bin/env python3
"""
模型预下载脚本 - Tianshu (Runtime Auto-Download for Paddle + Pre-download for others)

策略说明:
1. MinerU / YOLO / Audio / PaddleOCR-VL 模型: 使用此脚本预先下载到项目内 models-offline 目录。
2. 其他普通 PaddleOCR / PaddleX 模型: 设置为 auto_download，由引擎在运行时自动下载到
   models-offline/paddlex_cache/official_models。
3. 下载前会探测网络环境（ModelScope / HuggingFace 官方 / HF-Mirror），
   自动选择最快的可达源（`--source auto`，也可显式指定）。
4. 配置文件生成:
   - 在模型目录生成 mineru.json（MinerU 3.0 新格式），本地源码模式写入绝对路径，
     Docker 容器模式（输出目录为 /app/models 或 TIANSHU_CONTAINER_MODE=1）保留 /app/models 路径。
   - 配置文件格式: {"models-dir": {"pipeline": "<仓库根>", "vlm": "<仓库根>"}, "config_version": "1.3.1"}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from loguru import logger

# 允许从任意目录执行本脚本（如项目根目录 Python backend/download_models.py）
_BACKEND_DIR = Path(__file__).resolve().parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from utils.model_cache import (  # noqa: E402
    configure_model_cache_env,
    get_mineru_config_path,
    get_models_offline_root,
    missing_mineru_pipeline_subpaths,
)

# 配置日志
logger.remove()
logger.add(
    sys.stdout,
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

# 模型配置清单（下载脚本与 API / 前端共用同一份定义）
# MinerU 3.0.9 Pipeline 实际使用的子路径（来自 mineru.utils.enum_class.ModelPath）。
# 仅下载这些路径，避免把仓库里历史遗留的 UniMERNet 等数 GB 权重一并拉下来。
MINERU_PIPELINE_ALLOW_PATTERNS = [
    "models/Layout/PP-DocLayoutV2",
    "models/Layout/PP-DocLayoutV2/*",
    "models/MFR/unimernet_hf_small_2503",
    "models/MFR/unimernet_hf_small_2503/*",
    "models/MFR/pp_formulanet_plus_m",
    "models/MFR/pp_formulanet_plus_m/*",
    "models/OCR/paddleocr_torch",
    "models/OCR/paddleocr_torch/*",
    "models/TabRec/SlanetPlus",
    "models/TabRec/SlanetPlus/*",
    "models/TabRec/UnetStructure",
    "models/TabRec/UnetStructure/*",
    "models/TabCls/paddle_table_cls",
    "models/TabCls/paddle_table_cls/*",
    "models/OriCls/paddle_orientation_classification",
    "models/OriCls/paddle_orientation_classification/*",
]

MODEL_ENTRIES = {
    # -------------------------------------------------------------------------
    # 1. MinerU 核心模型 (需要预下载)
    # -------------------------------------------------------------------------
    "mineru_pipeline": {
        "name": "MinerU Pipeline (PDF-Extract-Kit)",
        "source": "modelscope",
        "model_id": "OpenDataLab/PDF-Extract-Kit-1.0",
        "hf_repo_id": "opendatalab/PDF-Extract-Kit-1.0",
        "target_dir": "PDF-Extract-Kit-1.0",
        "allow_patterns": MINERU_PIPELINE_ALLOW_PATTERNS,
        "description": "PDF OCR / Layout / Formula models（pipeline 与 hybrid 基础）",
        "required": True,
        "verify": "mineru_pipeline",
    },
    "mineru_vlm": {
        "name": "MinerU 2.5 VLM (1.2B)",
        "source": "modelscope",
        "model_id": "OpenDataLab/MinerU2.5-2509-1.2B",
        "hf_repo_id": "opendatalab/MinerU2.5-2509-1.2B",
        "target_dir": "MinerU2.5-2509-1.2B",
        "description": "Vision Language Model（vlm-auto-engine / hybrid-auto-engine）",
        "required": True,
        "verify": "safetensors",
    },
    # -------------------------------------------------------------------------
    # 2. PaddleX / PaddleOCR-VL 模型
    # -------------------------------------------------------------------------
    "paddleocr_vl_1_5": {
        "name": "PaddleOCR-VL-1.5-0.9B",
        "source": "huggingface",
        "model_id": "PaddlePaddle/PaddleOCR-VL-1.5",
        "repo_id": "PaddlePaddle/PaddleOCR-VL-1.5",
        "hf_repo_id": "PaddlePaddle/PaddleOCR-VL-1.5",
        "target_dir": "paddlex_cache/official_models/PaddleOCR-VL-1.5-0.9B",
        "description": "PaddleOCR-VL 1.5 多模态文档解析模型（PaddleX 本地推理 / vLLM）",
        "required": True,
        "verify": "safetensors",
    },
    "paddleocr_vl_0_9": {
        "name": "PaddleOCR-VL-0.9B",
        "source": "huggingface",
        "model_id": "PaddlePaddle/PaddleOCR-VL",
        "repo_id": "PaddlePaddle/PaddleOCR-VL",
        "hf_repo_id": "PaddlePaddle/PaddleOCR-VL",
        "target_dir": "paddlex_cache/official_models/PaddleOCR-VL-0.9B",
        "description": "PaddleOCR-VL 0.9B 旧版模型（可选）",
        "required": False,
        "verify": "safetensors",
    },
    # --- 其他 PaddleX 模型：运行时由 PaddleX 自动下载到项目内 paddlex_cache ---
    "pp_doclayout_v3": {"name": "PP-DocLayoutV3", "auto_download": True, "required": False},
    "pp_doclayout_v2": {"name": "PP-DocLayoutV2", "auto_download": True, "required": False},
    "pp_doclayout_plus_l": {"name": "PP-DocLayout_plus-L", "auto_download": True, "required": False},
    "pp_docblocklayout": {"name": "PP-DocBlockLayout", "auto_download": True, "required": False},
    "pp_lcnet_doc_ori": {"name": "PP-LCNet_x1_0_doc_ori", "auto_download": True, "required": False},
    "pp_lcnet_textline_ori": {"name": "PP-LCNet_x1_0_textline_ori", "auto_download": True, "required": False},
    "pp_lcnet_x0_25_textline_ori": {"name": "PP-LCNet_x0_25_textline_ori", "auto_download": True, "required": False},
    "uvdoc": {"name": "UVDoc (Doc Unwarping)", "auto_download": True, "required": False},
    "pp_ocrv5_det": {"name": "PP-OCRv5_mobile_det", "auto_download": True, "required": False},
    "pp_ocrv5_rec": {"name": "PP-OCRv5_mobile_rec", "auto_download": True, "required": False},
    "pp_ocrv5_server_rec": {"name": "PP-OCRv5_server_rec", "auto_download": True, "required": False},
    "pp_ocrv4_server_seal_det": {"name": "PP-OCRv4_server_seal_det", "auto_download": True, "required": False},
    "eslav_pp_ocrv5_mobile_rec": {"name": "eslav_PP-OCRv5_mobile_rec", "auto_download": True, "required": False},
    "korean_pp_ocrv5_mobile_rec": {"name": "korean_PP-OCRv5_mobile_rec", "auto_download": True, "required": False},
    "latin_pp_ocrv5_mobile_rec": {"name": "latin_PP-OCRv5_mobile_rec", "auto_download": True, "required": False},
    "pp_formulanet": {"name": "PP-FormulaNet_plus-L", "auto_download": True, "required": False},
    "pp_lcnet_table_cls": {"name": "PP-LCNet_x1_0_table_cls", "auto_download": True, "required": False},
    "pp_chart2table": {"name": "PP-Chart2Table", "auto_download": True, "required": False},
    "slanext_wired": {"name": "SLANeXt_wired", "auto_download": True, "required": False},
    "slanet_plus": {"name": "SLANet_plus", "auto_download": True, "required": False},
    "rtdetr_wired": {"name": "RT-DETR-L_wired_table_cell_det", "auto_download": True, "required": False},
    "rtdetr_wireless": {"name": "RT-DETR-L_wireless_table_cell_det", "auto_download": True, "required": False},
    # -------------------------------------------------------------------------
    # 3. 其他模型 (需要预下载)
    # -------------------------------------------------------------------------
    "sensevoice": {
        "name": "SenseVoice Audio Recognition",
        "source": "modelscope",
        "model_id": "iic/SenseVoiceSmall",
        "hf_repo_id": "FunAudioLLM/SenseVoiceSmall",
        "target_dir": "sensevoice/iic/SenseVoiceSmall",
        "description": "Multi-language speech recognition model",
        "required": True,
        "verify": "pt",
    },
    "paraformer": {
        "name": "Paraformer Speaker Diarization",
        "source": "modelscope",
        "model_id": "iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
        "target_dir": "paraformer/iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
        "description": "Speaker diarization and VAD model",
        "required": False,
        "verify": "pt",
    },
    "yolo11": {
        "name": "YOLO11x Watermark Detection",
        "source": "huggingface",
        "repo_id": "corzent/yolo11x_watermark_detection",
        "hf_repo_id": "corzent/yolo11x_watermark_detection",
        "filename": "best.pt",
        "target_dir": "watermark_models",
        "description": "Watermark detection model",
        "required": False,
        "verify": "yolo",
    },
    "lama": {
        "name": "LaMa Watermark Inpainting",
        "auto_download": True,
        "description": "Will be downloaded by simple_lama_inpainting on first use",
        "required": False,
    },
}

# 兼容旧变量名
MODELS = MODEL_ENTRIES

# 历史/简写别名 → 标准 key
MODEL_ALIASES = {
    "mineru": "mineru_pipeline",
    "mineru_pipeline": "mineru_pipeline",
    "mineru_vlm": "mineru_vlm",
    "paddleocr": "paddleocr_vl_1_5",
    "paddleocr_vl": "paddleocr_vl_1_5",
    "paddleocr_vl_1_5": "paddleocr_vl_1_5",
    "paddleocr_vl_0_9": "paddleocr_vl_0_9",
    "sensevoice": "sensevoice",
    "paraformer": "paraformer",
    "yolo11": "yolo11",
    "lama": "lama",
}

# 需要状态展示 / 预下载的主模型（非 auto_download）
PRIMARY_MODEL_KEYS = [key for key, cfg in MODEL_ENTRIES.items() if not cfg.get("auto_download")]


def normalize_model_keys(selected: Optional[str]) -> list[str]:
    """把逗号分隔的模型列表（支持别名）规范化为标准 key 列表。

    Raises:
        ValueError: 含未知模型名。
    """
    if not selected or not str(selected).strip():
        return list(PRIMARY_MODEL_KEYS)

    keys: list[str] = []
    unknown: list[str] = []
    for raw in str(selected).split(","):
        token = raw.strip().lower()
        if not token:
            continue
        key = MODEL_ALIASES.get(token)
        if key is None and token in MODEL_ENTRIES:
            key = token
        if key is None:
            unknown.append(raw.strip())
        elif key not in keys:
            keys.append(key)
    if unknown:
        raise ValueError(f"未知的模型名: {', '.join(unknown)}（可选: {', '.join(PRIMARY_MODEL_KEYS)}）")
    return keys


# 模型就绪检查（与 API Server 共用）


def _has_any_file(path: Path) -> bool:
    try:
        return path.is_dir() and any(path.iterdir())
    except OSError:
        return False


WEIGHT_SUFFIXES = (".safetensors", ".pth", ".bin", ".onnx", ".pt")


def _has_weight_file(path: Path) -> bool:
    """目录下是否存在非空权重文件（用于避免仅配置/临时目录就误判就绪）。"""
    if not path.is_dir():
        return False
    try:
        return any(
            f.is_file() and f.suffix.lower() in WEIGHT_SUFFIXES and f.stat().st_size > 0 for f in path.rglob("*")
        )
    except OSError:
        return False


def verify_model_files(path: str | Path, model_name: str) -> bool:
    """验证模型文件是否完整（按模型类型校验关键文件/子路径）。"""
    path_obj = Path(path)
    if not path_obj.exists():
        return False

    config = MODEL_ENTRIES.get(model_name, {})
    verify_kind = config.get("verify", "")

    if verify_kind == "mineru_pipeline":
        missing = missing_mineru_pipeline_subpaths(path_obj)
        if missing:
            logger.warning("    ⚠️  缺少 MinerU 3.0 必需子路径/权重:")
            for rel in missing:
                logger.warning(f"        - {rel}")
            return False
        return True

    if verify_kind == "safetensors":
        if not any(path_obj.rglob("*.safetensors")):
            logger.warning(f"    ⚠️  No safetensors found in {path}")
            return False
        return True

    if verify_kind == "pt":
        if not any(f.stat().st_size > 0 for f in path_obj.rglob("*.pt")):
            logger.warning(f"    ⚠️  No .pt model weight found in {path}")
            return False
        return True

    if verify_kind == "yolo":
        if path_obj.is_file():
            return path_obj.stat().st_size > 0 and path_obj.suffix == ".pt"
        return any(f.stat().st_size > 0 for f in path_obj.rglob("*.pt"))

    return _has_any_file(path_obj)


def get_directory_size(path: Path) -> float:
    path_obj = Path(path)
    if not path_obj.exists():
        return 0.0
    if path_obj.is_file():
        return round(path_obj.stat().st_size / (1024 * 1024), 2)
    return round(sum(f.stat().st_size for f in path_obj.rglob("*") if f.is_file()) / (1024 * 1024), 2)


def check_model_exists(output_path: str | Path, config: dict, name: str) -> tuple[bool, str]:
    """检查某个模型是否已在 output_path 下下载完整。Returns (ready, reason)。"""
    target_dir = Path(output_path) / config["target_dir"]
    verify_kind = config.get("verify", "")

    if config.get("filename"):
        direct = target_dir / config["filename"]
        if direct.exists() and direct.stat().st_size > 0:
            return True, "File found"
        if verify_kind == "yolo":
            alt_pts = [p for p in target_dir.glob("*.pt") if p.stat().st_size > 0]
            if alt_pts:
                return True, f"File found: {alt_pts[0].name}"
        return False, f"缺少文件 {config['filename']}"

    if not target_dir.exists():
        return False, "目录不存在"

    if verify_kind == "mineru_pipeline":
        missing = missing_mineru_pipeline_subpaths(target_dir)
        if missing:
            return False, f"缺少 MinerU 3.0 必需子路径/权重: {', '.join(missing)}"

    if not _has_any_file(target_dir):
        return False, "目录为空"

    if verify_kind == "safetensors" and not any(f.stat().st_size > 0 for f in target_dir.rglob("*.safetensors")):
        return False, "缺少 safetensors 权重"
    if verify_kind == "pt" and not any(f.stat().st_size > 0 for f in target_dir.rglob("*.pt")):
        return False, "缺少 .pt 权重"
    if verify_kind == "yolo" and not any(f.stat().st_size > 0 for f in target_dir.rglob("*.pt")):
        return False, "缺少 .pt 权重"

    return True, "已缓存"


def is_model_ready(output_root: str | Path, key: str) -> tuple[bool, str]:
    """公共就绪检测入口（API Server / download_models 共用）。"""
    model_key = MODEL_ALIASES.get(str(key).strip().lower(), str(key).strip())
    config = MODEL_ENTRIES.get(model_key)
    if config is None:
        return False, f"未知模型: {key}"
    if config.get("auto_download"):
        return True, "运行时自动下载"
    return check_model_exists(output_root, config, model_key)


# 下载函数（务必在调用前完成 configure_model_cache_env / apply_download_source）


def download_from_huggingface(
    repo_id: str,
    target_dir: Path,
    filename: Optional[str] = None,
    endpoint: Optional[str] = None,
    allow_patterns: Optional[list[str]] = None,
):
    """从 HuggingFace（或 HF-Mirror）下载到指定目录。"""
    try:
        hf_endpoint = endpoint or os.environ.get("HF_ENDPOINT", "https://hf-mirror.com")
        # ensure set before SDK 读取（调用方通常已提前设置，这里再兜底）
        os.environ["HF_ENDPOINT"] = hf_endpoint

        from huggingface_hub import hf_hub_download, snapshot_download

        if filename:
            logger.info(f"    Downloading file: {filename} (endpoint={hf_endpoint})")
            try:
                return hf_hub_download(
                    repo_id=repo_id,
                    filename=filename,
                    local_dir=str(target_dir),
                    endpoint=hf_endpoint,
                )
            except TypeError:
                return hf_hub_download(repo_id=repo_id, filename=filename, local_dir=str(target_dir))
        logger.info(f"    Downloading repository: {repo_id} (endpoint={hf_endpoint})")
        if allow_patterns:
            logger.info(f"    Only fetching {len(allow_patterns)} required path patterns")
        kwargs = {"repo_id": repo_id, "local_dir": str(target_dir)}
        if allow_patterns:
            kwargs["allow_patterns"] = allow_patterns
        try:
            return snapshot_download(endpoint=hf_endpoint, **kwargs)
        except TypeError:
            return snapshot_download(**kwargs)
    except Exception as e:
        logger.error(f"    ❌ Download failed: {e}")
        return None


def download_from_modelscope(model_id: str, target_dir: Path, allow_patterns: Optional[list[str]] = None):
    """从 ModelScope 下载到指定目录。"""
    try:
        from modelscope import snapshot_download

        logger.info(f"    Downloading from ModelScope: {model_id}")
        if allow_patterns:
            logger.info(f"    Only fetching {len(allow_patterns)} required path patterns")
        kwargs = {"local_dir": str(target_dir), "revision": "master"}
        if allow_patterns:
            kwargs["allow_patterns"] = allow_patterns
        try:
            return snapshot_download(model_id, **kwargs)
        except TypeError:
            # 旧版 SDK 不支持 allow_patterns / revision 组合时回退
            kwargs.pop("allow_patterns", None)
            try:
                return snapshot_download(model_id, **kwargs)
            except TypeError:
                kwargs.pop("revision", None)
                return snapshot_download(model_id, **kwargs)
    except Exception as e:
        logger.error(f"    ❌ Download failed: {e}")
        return None


# mineru.json 生成


def is_container_models_dir(output_dir: str | Path) -> bool:
    normalized = str(output_dir).replace("\\", "/").rstrip("/")
    return normalized == "/app/models" or os.environ.get("TIANSHU_CONTAINER_MODE", "").strip() == "1"


def generate_mineru_json(output_dir: str | Path) -> Path:
    """
    生成 mineru.json (MinerU 3.0 新格式)

    本地源码模式写入实际绝对路径（PDF-Extract-Kit 仓库根目录，不含 /models 子目录，
    与 MinerU 3.0.9 `model_init.py` 拼接 `models/...` 的约定一致）。
    容器模式保留 /app/models/... 路径供 docker-entrypoint.sh 分发。
    """
    config_path = Path(output_dir) / "mineru.json"
    if is_container_models_dir(output_dir):
        pipeline_root = "/app/models/PDF-Extract-Kit-1.0"
        vlm_root = "/app/models/MinerU2.5-2509-1.2B"
    else:
        root = Path(output_dir).resolve()
        pipeline_root = str(root / "PDF-Extract-Kit-1.0")
        vlm_root = str(root / "MinerU2.5-2509-1.2B")

    config = {
        "models-dir": {"pipeline": pipeline_root, "vlm": vlm_root},
        "config_version": "1.3.1",
    }
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=4)
        logger.success(f"✅ mineru.json created at: {config_path}")
        logger.info(f"    -> pipeline: {pipeline_root}")
        logger.info(f"    -> vlm:      {vlm_root}")
    except Exception as e:
        logger.error(f"❌ Failed to create mineru.json: {e}")
    return config_path


# 主程序


def _decide_entry_download_source(entry: dict, decision: dict) -> tuple[str, Optional[str], Optional[str]]:
    """返回 (kind, identifier, endpoint)：kind ∈ modelscope | huggingface | None。"""
    preferred = decision.get("configured", "auto")
    results = {r["id"]: r for r in decision.get("results", []) if isinstance(r, dict) and "id" in r}
    modelscope_result = results.get("modelscope") or {}
    modelscope_ok = bool(modelscope_result.get("ok", preferred == "modelscope"))
    hf_endpoint = decision.get("hf_endpoint")
    hf_id = entry.get("hf_repo_id") or entry.get("repo_id")
    ms_id = entry.get("model_id")

    if preferred in ("huggingface", "hf-mirror"):
        if hf_id:
            return "huggingface", hf_id, hf_endpoint
        return "modelscope", ms_id, None

    if preferred == "modelscope":
        if ms_id:
            return "modelscope", ms_id, None
        return "huggingface", hf_id, hf_endpoint

    # auto：ModelScope 可达且该模型在 ModelScope 有等价仓库时优先走 ModelScope；
    # 否则回退 HuggingFace / HF-Mirror 选中的 endpoint。
    if ms_id and modelscope_ok:
        return "modelscope", ms_id, None
    if hf_id:
        return "huggingface", hf_id, hf_endpoint
    return "modelscope", ms_id, None


def main(
    output_dir: Optional[str] = None,
    selected_models: Optional[str] = None,
    force: bool = False,
    source: Optional[str] = None,
    probe_only: bool = False,
    timeout: float = 3.0,
) -> int:
    from utils.model_source import apply_download_source, normalize_source, resolve_download_source

    # 尽早重定向缓存并选定下载源（必须在 import huggingface_hub / modelscope / mineru 之前）
    configure_model_cache_env()
    preferred = normalize_source(source or os.getenv("MODEL_DOWNLOAD_SOURCE", "auto"))
    decision = resolve_download_source(
        preferred,
        timeout=timeout,
        force_probe=True,
        always_probe=True,
    )
    applied_env = apply_download_source(decision)

    if probe_only:
        print(
            json.dumps(
                {
                    "checked_at": datetime.now().isoformat(),
                    "configured": preferred,
                    "decision": decision,
                    "applied_env": applied_env,
                    "models_offline_root": str(get_models_offline_root()),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    logger.info("=" * 60)
    logger.info("🚀 Tianshu Model Download Script (Source-Probed)")
    logger.info("=" * 60)
    logger.info(f"🌐 Download source: {decision['selected']} ({decision['reason']})")
    logger.info(f"   HF endpoint: {decision.get('hf_endpoint')}")
    for item in decision.get("results", []):
        status = f"{item['latency_ms']} ms" if item.get("ok") else f"unreachable ({item.get('error')})"
        logger.info(f"   - {item['label']}: {status}")

    output_path = Path(output_dir).resolve() if output_dir else get_models_offline_root()
    output_path.mkdir(parents=True, exist_ok=True)
    logger.info(f"📁 Output directory (Project-local models dir): {output_path}")

    try:
        selected_keys = normalize_model_keys(selected_models)
    except ValueError as exc:
        logger.error(f"❌ {exc}")
        return 2

    manifest = {
        "created": datetime.now().isoformat(),
        "platform": sys.platform,
        "output_dir": str(output_path),
        "source": decision,
        "models": {},
        "total_size_mb": 0,
    }
    total_dl, total_skip, total_fail = 0, 0, 0

    for name in selected_keys:
        config = MODEL_ENTRIES[name]
        logger.info(f"📦 [{name.upper()}] {config['name']}")

        try:
            if config.get("auto_download"):
                logger.info(f"    ℹ️  {name} will be auto-downloaded by runtime engine")
                logger.info(f"        Target: {config.get('description', 'Cache directory')}")
                manifest["models"][name] = {"status": "auto_download"}
                continue

            target = output_path / config["target_dir"]

            if not force:
                exists, reason = check_model_exists(output_path, config, name)
                if exists:
                    size_mb = get_directory_size(target)
                    logger.info(f"    ✅ Already exists ({size_mb:.1f} MB) - {reason}")
                    logger.info(f"    📂 Path: {target}")
                    manifest["models"][name] = {
                        "status": "exists",
                        "path": str(target),
                        "size_mb": size_mb,
                        "reason": reason,
                    }
                    manifest["total_size_mb"] = round(manifest["total_size_mb"] + size_mb, 2)
                    total_skip += 1
                    logger.info("")
                    continue

            kind, identifier, endpoint = _decide_entry_download_source(config, decision)
            allow_patterns = config.get("allow_patterns")
            logger.info(
                f"    ⬇️  Downloading to {config['target_dir']} via {kind}" + (f" ({endpoint})" if endpoint else "")
            )
            path = None
            if kind == "huggingface" and identifier:
                path = download_from_huggingface(
                    identifier,
                    target,
                    config.get("filename"),
                    endpoint=endpoint,
                    allow_patterns=allow_patterns,
                )
            elif kind == "modelscope" and identifier:
                path = download_from_modelscope(identifier, target, allow_patterns=allow_patterns)

            if path and verify_model_files(path, name):
                size_mb = get_directory_size(Path(path))
                manifest["models"][name] = {
                    "status": "downloaded",
                    "path": str(path),
                    "size_mb": size_mb,
                    "source_used": kind,
                    "endpoint": endpoint,
                    "identifier": identifier,
                }
                manifest["total_size_mb"] = round(manifest["total_size_mb"] + size_mb, 2)
                logger.info(f"    ✅ Success ({size_mb:.1f} MB)")
                logger.info(f"    📂 Path: {path}")
                total_dl += 1
            else:
                size_mb = get_directory_size(target)
                reason = f"下载失败或校验未通过（source={kind}, identifier={identifier}）"
                logger.error(f"    ❌ Validation failed for {name}: {reason}")
                manifest["models"][name] = {
                    "status": "download_failed",
                    "path": str(target),
                    "size_mb": size_mb,
                    "source_used": kind,
                    "identifier": identifier,
                    "error": reason,
                }
                if config.get("required", False):
                    total_fail += 1
                else:
                    logger.warning(f"    ⚠️ [IGNORED] Optional model {name} failed, but not required. Skipping...")

        except Exception as e:
            target = output_path / config.get("target_dir", name)
            size_mb = get_directory_size(target)
            logger.error(f"    ❌ Error: {e}")
            manifest["models"][name] = {
                "status": "download_failed",
                "path": str(target),
                "size_mb": size_mb,
                "error": str(e),
            }
            if config.get("required", False):
                total_fail += 1
            else:
                logger.warning(f"    ⚠️ [IGNORED] Optional model {name} failed, but not required. Skipping...")
        logger.info("")

    # 无论模型下载成功与否，都生成配置文件，确保运行时配置可用
    generate_mineru_json(output_path)

    with open(output_path / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    logger.info("=" * 60)
    logger.info(f"✅ Downloaded: {total_dl} | ⏭️  Skipped: {total_skip} | ❌ Failed: {total_fail}")
    logger.info(f"📂 Models root: {output_path}")
    logger.info(f"📄 MinerU config: {get_mineru_config_path()}")

    return 0 if total_fail == 0 else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Tianshu 模型预下载（自动测速选源，默认下载到项目内 models-offline）")
    parser.add_argument(
        "--output",
        default=None,
        help="输出目录（默认取 OFFLINE_MODELS_PATH 或 <项目根>/models-offline）",
    )
    parser.add_argument(
        "--models",
        default=None,
        help=f"逗号分隔模型名（支持键与别名全部；主模型: {', '.join(PRIMARY_MODEL_KEYS)}）",
    )
    parser.add_argument("--force", action="store_true", help="忽略已缓存模型，强制重新下载")
    parser.add_argument(
        "--source",
        default=None,
        help="下载源: auto | modelscope | huggingface | hf-mirror（默认取 MODEL_DOWNLOAD_SOURCE 或 auto）",
    )
    parser.add_argument("--probe-only", action="store_true", help="只做网络测速并输出选源结果 JSON，不下载")
    parser.add_argument("--timeout", type=float, default=3.0, help="单源探测超时（秒，默认 3.0）")
    args = parser.parse_args()

    try:
        sys.exit(
            main(
                output_dir=args.output,
                selected_models=args.models,
                force=args.force,
                source=args.source,
                probe_only=args.probe_only,
                timeout=args.timeout,
            )
        )
    except KeyboardInterrupt:
        sys.exit(130)
