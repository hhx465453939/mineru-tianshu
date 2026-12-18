"""模型下载源测速与选择逻辑单元测试（不依赖外网）。"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_BACKEND = Path(__file__).resolve().parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from utils.model_source import (  # noqa: E402
    apply_download_source,
    normalize_source,
    resolve_download_source,
)


def _fake_probe(table):
    """构造 (source_id, timeout) -> probe dict 的假探测函数。"""

    def _probe(source_id, timeout):
        latency, ok = table[source_id]
        return {
            "id": source_id,
            "label": source_id,
            "endpoint": {
                "modelscope": "https://www.modelscope.cn",
                "huggingface": "https://huggingface.co",
                "hf-mirror": "https://hf-mirror.com",
            }[source_id],
            "ok": ok,
            "latency_ms": latency if ok else None,
            "error": None if ok else "timeout",
        }

    return _probe


class ModelSourceTests(unittest.TestCase):
    def setUp(self):
        self._env_backup = {k: os.environ.get(k) for k in ("MINERU_MODEL_SOURCE", "HF_ENDPOINT")}

    def tearDown(self):
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_normalize_source(self):
        self.assertEqual(normalize_source(None), "auto")
        self.assertEqual(normalize_source("auto"), "auto")
        self.assertEqual(normalize_source("modelscope"), "modelscope")
        self.assertEqual(normalize_source("hf"), "huggingface")
        self.assertEqual(normalize_source("hf_mirror"), "hf-mirror")
        with self.assertRaises(ValueError):
            normalize_source("unknown-source")

    def test_auto_picks_fastest_reachable(self):
        decision = resolve_download_source(
            "auto",
            timeout=1.0,
            always_probe=True,
            probe_fn=_fake_probe({"modelscope": (60, True), "huggingface": (None, False), "hf-mirror": (180, True)}),
        )
        self.assertEqual(decision["selected"], "modelscope")
        self.assertEqual(decision["recommended"], "modelscope")
        self.assertEqual(decision["hf_source"], "hf-mirror")
        self.assertEqual(decision["hf_endpoint"], "https://hf-mirror.com")
        self.assertEqual([r["id"] for r in decision["results"]][-1], "huggingface")

    def test_auto_prefers_hf_official_when_fastest(self):
        decision = resolve_download_source(
            "auto",
            timeout=1.0,
            always_probe=True,
            probe_fn=_fake_probe({"modelscope": (90, True), "huggingface": (20, True), "hf-mirror": (40, True)}),
        )
        self.assertEqual(decision["selected"], "huggingface")
        self.assertEqual(decision["hf_source"], "huggingface")
        self.assertEqual(decision["hf_endpoint"], "https://huggingface.co")

    def test_explicit_source_skips_probe_and_maps_endpoint(self):
        def _boom(source_id, timeout):
            raise AssertionError("显式指定源且 always_probe=False 时不应触发探测")

        decision = resolve_download_source("hf-mirror", timeout=1.0, always_probe=False, probe_fn=_boom)
        self.assertEqual(decision["selected"], "hf-mirror")
        self.assertEqual(decision["hf_endpoint"], "https://hf-mirror.com")
        self.assertEqual(decision["results"], [])

    def test_explicit_modelscope_still_chooses_fastest_hf_endpoint(self):
        decision = resolve_download_source(
            "modelscope",
            timeout=1.0,
            always_probe=True,
            probe_fn=_fake_probe({"modelscope": (70, True), "huggingface": (None, False), "hf-mirror": (150, True)}),
        )
        self.assertEqual(decision["selected"], "modelscope")
        self.assertEqual(decision["hf_endpoint"], "https://hf-mirror.com")

    def test_apply_download_source_sets_env_before_import(self):
        decision = {
            "selected": "huggingface",
            "hf_endpoint": "https://huggingface.co",
        }
        applied = apply_download_source(decision)
        self.assertEqual(applied["MINERU_MODEL_SOURCE"], "huggingface")
        self.assertEqual(os.environ["HF_ENDPOINT"], "https://huggingface.co")
        self.assertEqual(os.environ["MINERU_MODEL_SOURCE"], "huggingface")

    def test_apply_modelscope_keeps_hf_endpoint_mirror(self):
        decision = {"selected": "modelscope", "hf_endpoint": "https://hf-mirror.com"}
        with patch.dict(os.environ, {}, clear=False):
            apply_download_source(decision)
            self.assertEqual(os.environ["MINERU_MODEL_SOURCE"], "modelscope")
            self.assertEqual(os.environ["HF_ENDPOINT"], "https://hf-mirror.com")


if __name__ == "__main__":
    unittest.main()
