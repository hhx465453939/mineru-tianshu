"""模型缓存路径统一与本地就绪检查单元测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import utils.model_cache as model_cache  # noqa: E402

CACHE_ENV_KEYS = (
    "OFFLINE_MODELS_PATH",
    "MODELSCOPE_CACHE",
    "HF_HOME",
    "HUGGINGFACE_HUB_CACHE",
    "PADDLE_PDX_CACHE_HOME",
    "PADDLEOCR_HOME",
    "TORCH_HOME",
    "MINERU_TOOLS_CONFIG_JSON",
)


class ModelCacheTests(unittest.TestCase):
    def setUp(self):
        self._env_backup = {k: os.environ.get(k) for k in CACHE_ENV_KEYS}
        for key in CACHE_ENV_KEYS:
            os.environ.pop(key, None)
        self._tmp = tempfile.TemporaryDirectory(prefix="tianshu_model_cache_test_")
        self.project_root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_default_root_is_project_models_offline(self):
        root = model_cache.get_models_offline_root(self.project_root)
        self.assertEqual(root, (self.project_root / "models-offline").resolve())

    def test_offline_models_path_relative_override(self):
        os.environ["OFFLINE_MODELS_PATH"] = "custom-models"
        root = model_cache.get_models_offline_root(self.project_root)
        self.assertEqual(root, (self.project_root / "custom-models").resolve())

    def test_configure_model_cache_env_redirects_all_sdks(self):
        applied = model_cache.configure_model_cache_env(self.project_root)
        base = (self.project_root / "models-offline").resolve()
        self.assertEqual(Path(applied["MODELSCOPE_CACHE"]), base / "modelscope")
        self.assertEqual(Path(applied["HF_HOME"]), base / "huggingface")
        self.assertEqual(Path(applied["HUGGINGFACE_HUB_CACHE"]), base / "huggingface" / "hub")
        self.assertEqual(Path(applied["PADDLE_PDX_CACHE_HOME"]), base / "paddlex_cache")
        self.assertEqual(Path(applied["PADDLEOCR_HOME"]), base / "paddleocr")
        self.assertEqual(Path(applied["TORCH_HOME"]), base / "torch")
        for value in applied.values():
            self.assertTrue(Path(value).exists(), f"缓存目录应自动创建: {value}")

        dirs = model_cache.get_active_cache_dirs(self.project_root)
        self.assertEqual(dirs["paddlex_official_models"], base / "paddlex_cache" / "official_models")
        self.assertEqual(dirs["sensevoice_local"], base / "sensevoice")
        self.assertEqual(dirs["watermark_models"], base / "watermark_models")

    def test_mineru_json_env_set_only_when_config_exists(self):
        base = model_cache.get_models_offline_root(self.project_root)
        base.mkdir(parents=True, exist_ok=True)
        applied = model_cache.configure_model_cache_env(self.project_root)
        self.assertNotIn("MINERU_TOOLS_CONFIG_JSON", applied)
        (base / "mineru.json").write_text("{}", encoding="utf-8")
        applied = model_cache.configure_model_cache_env(self.project_root)
        self.assertEqual(Path(applied["MINERU_TOOLS_CONFIG_JSON"]), base / "mineru.json")

    def test_local_mineru_readiness_checks_required_subpaths(self):
        base = model_cache.get_models_offline_root(self.project_root)
        base.mkdir(parents=True, exist_ok=True)
        pipeline_root = base / "PDF-Extract-Kit-1.0"
        (base / "mineru.json").write_text("{}", encoding="utf-8")
        for rel in model_cache.MINERU_PIPELINE_REQUIRED_SUBPATHS:
            sub = pipeline_root / rel
            sub.mkdir(parents=True, exist_ok=True)
            (sub / "model.safetensors").write_bytes(b"weights")

        self.assertTrue(model_cache.is_local_mineru_ready(self.project_root))
        self.assertFalse(model_cache.is_local_mineru_ready(self.project_root, require_vlm=True))

        vlm_root = base / "MinerU2.5-2509-1.2B"
        vlm_root.mkdir(parents=True, exist_ok=True)
        (vlm_root / "model.safetensors").write_bytes(b"x")
        self.assertTrue(model_cache.is_local_mineru_ready(self.project_root, require_vlm=True))

        # 只有目录/配置、没有权重文件时视为未就绪
        missing_dir = pipeline_root / "models" / "MFR" / "pp_formulanet_plus_m"
        (missing_dir / "model.safetensors").unlink()
        (missing_dir / "config.json").write_text("{}", encoding="utf-8")
        self.assertFalse(model_cache.is_local_mineru_ready(self.project_root))


if __name__ == "__main__":
    unittest.main()
