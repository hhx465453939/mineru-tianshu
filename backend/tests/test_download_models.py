"""模型清单规范化、就绪检测与 mineru.json 生成测试。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_BACKEND = Path(__file__).resolve().parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import download_models as dm  # noqa: E402
from utils.model_cache import MINERU_PIPELINE_REQUIRED_SUBPATHS  # noqa: E402


class DownloadModelsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tianshu_download_models_test_")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_normalize_model_keys_supports_aliases(self):
        keys = dm.normalize_model_keys("mineru, paddleocr,sensevoice")
        self.assertEqual(keys, ["mineru_pipeline", "paddleocr_vl_1_5", "sensevoice"])
        self.assertEqual(dm.normalize_model_keys(None), list(dm.PRIMARY_MODEL_KEYS))
        with self.assertRaises(ValueError):
            dm.normalize_model_keys("mineru,not-a-model")

    def test_mineru_pipeline_readiness(self):
        pipeline_root = self.root / "PDF-Extract-Kit-1.0"
        for rel in MINERU_PIPELINE_REQUIRED_SUBPATHS:
            sub = pipeline_root / rel
            sub.mkdir(parents=True, exist_ok=True)
            (sub / "model.safetensors").write_bytes(b"weights")
        ready, reason = dm.is_model_ready(self.root, "mineru")
        self.assertTrue(ready, reason)

        # 仅有目录/配置但无权重文件也应判为未就绪
        shutil.rmtree(pipeline_root / "models" / "MFR" / "pp_formulanet_plus_m")
        (pipeline_root / "models" / "MFR" / "pp_formulanet_plus_m").mkdir(parents=True)
        ready, reason = dm.is_model_ready(self.root, "mineru_pipeline")
        self.assertFalse(ready)
        self.assertIn("pp_formulanet_plus_m", reason)

        shutil.rmtree(pipeline_root / "models" / "MFR" / "pp_formulanet_plus_m")
        ready, reason = dm.is_model_ready(self.root, "mineru_pipeline")
        self.assertFalse(ready)
        self.assertIn("pp_formulanet_plus_m", reason)

    def test_sensevoice_pt_readiness(self):
        target = self.root / "sensevoice" / "iic" / "SenseVoiceSmall"
        target.mkdir(parents=True, exist_ok=True)
        (target / "config.yaml").write_text("x", encoding="utf-8")
        ready, reason = dm.is_model_ready(self.root, "sensevoice")
        self.assertFalse(ready)
        self.assertIn("pt", reason)
        (target / "model.pt").write_bytes(b"weights")
        ready, reason = dm.is_model_ready(self.root, "sensevoice")
        self.assertTrue(ready, reason)

    def test_yolo_watermark_readiness(self):
        target = self.root / "watermark_models"
        target.mkdir(parents=True, exist_ok=True)
        ready, _ = dm.is_model_ready(self.root, "yolo11")
        self.assertFalse(ready)
        (target / "best.pt").write_bytes(b"weights")
        ready, reason = dm.is_model_ready(self.root, "yolo11")
        self.assertTrue(ready, reason)

    def test_yolo_watermark_accepts_legacy_renamed_file(self):
        target = self.root / "watermark_models"
        target.mkdir(parents=True, exist_ok=True)
        (target / "yolo11x_watermark.pt").write_bytes(b"weights")
        ready, reason = dm.is_model_ready(self.root, "yolo11")
        self.assertTrue(ready, reason)

    def test_entry_source_decision_auto_and_explicit(self):
        entry = dm.MODEL_ENTRIES["paddleocr_vl_1_5"]
        auto_ok = {
            "configured": "auto",
            "hf_endpoint": "https://huggingface.co",
            "results": [{"id": "modelscope", "ok": True}],
        }
        kind, ident, endpoint = dm._decide_entry_download_source(entry, auto_ok)
        self.assertEqual((kind, ident, endpoint), ("modelscope", "PaddlePaddle/PaddleOCR-VL-1.5", None))

        auto_ms_down = {
            "configured": "auto",
            "hf_endpoint": "https://hf-mirror.com",
            "results": [{"id": "modelscope", "ok": False}],
        }
        kind, ident, endpoint = dm._decide_entry_download_source(entry, auto_ms_down)
        self.assertEqual(kind, "huggingface")
        self.assertEqual(endpoint, "https://hf-mirror.com")

        explicit_hf = {
            "configured": "hf-mirror",
            "hf_endpoint": "https://hf-mirror.com",
            "results": [],
        }
        kind, ident, endpoint = dm._decide_entry_download_source(entry, explicit_hf)
        self.assertEqual(
            (kind, ident, endpoint),
            ("huggingface", "PaddlePaddle/PaddleOCR-VL-1.5", "https://hf-mirror.com"),
        )

        # 仅 HF 提供的模型（水印 YOLO）在 auto 下仍走 HF
        yolo_entry = dm.MODEL_ENTRIES["yolo11"]
        kind, ident, endpoint = dm._decide_entry_download_source(yolo_entry, auto_ok)
        self.assertEqual(kind, "huggingface")
        self.assertEqual(ident, "corzent/yolo11x_watermark_detection")

    def test_generate_mineru_json_local_uses_repo_roots(self):
        config_path = dm.generate_mineru_json(self.root)
        self.assertEqual(config_path, self.root / "mineru.json")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        resolved_root = self.root.resolve()
        self.assertEqual(config["models-dir"]["pipeline"], str(resolved_root / "PDF-Extract-Kit-1.0"))
        self.assertEqual(config["models-dir"]["vlm"], str(resolved_root / "MinerU2.5-2509-1.2B"))
        # pipeline 路径不应以 /models 结尾（MinerU 3.0.9 会再拼接 models/...）
        self.assertFalse(config["models-dir"]["pipeline"].endswith("/models"))
        self.assertEqual(config["config_version"], "1.3.1")

    def test_generate_mineru_json_container_mode_keeps_app_paths(self):
        with patch.dict(os.environ, {"TIANSHU_CONTAINER_MODE": "1"}):
            config_path = dm.generate_mineru_json(self.root)
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["models-dir"]["pipeline"], "/app/models/PDF-Extract-Kit-1.0")
        self.assertEqual(config["models-dir"]["vlm"], "/app/models/MinerU2.5-2509-1.2B")


if __name__ == "__main__":
    unittest.main()
