# TRACEABILITY — CHG-20261218-model-download-repair

| 需求 / 问题 | PRD 条目 | 设计（SPEC 章节） | 里程碑 | 验收判据 | 状态 | 证据 / 执行记录 |
|---|---|---|---|---|---|---|
| PS-1 环境与代码错配（mineru 2.6.2 vs 3.0.9，DOCX 解析失败） | 3.1 | 2.1 | M1 | AC-1 | 完成 | `uv pip install "mineru[all]==3.0.9"`（阿里云镜像，24 包）后 `importlib.metadata.version('mineru') == '3.0.9'`；`from mineru.cli.common import do_parse` 导入成功；`requirements.txt` pydantic 锁定更新为 2.12.3/2.41.4 并通过 `uv pip install --dry-run -r backend/requirements.txt`（EXIT=0）。端到端 DOCX：真实生成 docx 经 `MinerUPipelineEngine.parse(parse_mode='pipeline')` 在 `MINERU_MODEL_SOURCE=local` 下 3.3s 完成，MD_LEN=80，内容含“端到端 DOCX 测试 / 这是用来验证 MinerU 3.0.9 原生 DOCX 解析路径的测试段落。”，无 PdfiumError。 |
| PS-2 预下载命令 `.venv` 路径错误 | 3.4 | 2.4 | M3 | AC-7 / AC-10 | 完成 | `api_server.get_models_status()` 返回 Windows 命令：`.\backend\.venv\Scripts\python.exe backend\download_models.py --output .\models-offline`（原 `..\.venv` 错误路径已移除）；docs/README 同步。 |
| PS-3 模型缓存统一到项目目录（含 PaddleX、SenseVoice、水印、Torch） | 3.2 | 2.2 / 2.3 | M2/M3 | AC-4 | 完成 | `utils/model_cache.py` 统一设置 `MODELSCOPE_CACHE/HF_HOME/HUGGINGFACE_HUB_CACHE/PADDLE_PDX_CACHE_HOME/PADDLEOCR_HOME/TORCH_HOME/MINERU_TOOLS_CONFIG_JSON`；单测 `test_configure_model_cache_env_redirects_all_sdks` 等通过；PaddleOCR-VL 引擎改用 `PADDLE_PDX_CACHE_HOME` 并识别 `official_models/PaddleOCR-VL-1.5-0.9B`；SenseVoice/Paraformer 优先读取 `models-offline/sensevoice|paraformer`。 |
| PS-4 下载前网络测速并在 HF / HF Mirror / ModelScope 间选最快 | 3.3 | 2.2 | M2 | AC-2 | 完成 | `backend/.venv/Scripts/python.exe backend/download_models.py --probe-only` EXIT=0；改用真实模型文件路径探测后实测：ModelScope 703ms、HuggingFace 1610ms、HF-Mirror 2110ms，自动选 `modelscope`（HF endpoint 在官方/镜像二者中择优）；新增 `GET /api/v1/models/sources?force=true` 实测 200；`apply_download_source` 同时设置 `HF_HUB_DISABLE_XET=1` 解决 HF-Mirror 不支持 Xet 与官方 Xet 卡住问题。 |
| PS-5 模型清单/状态准确、选择性预下载不静默失败 | 3.4 | 2.2 / 2.4 | M2/M3 | AC-3 / AC-5 / AC-7 | 完成 | 统一 `MODEL_ENTRIES/PRIMARY_MODEL_KEYS` 与别名（`mineru`→`mineru_pipeline`、`paddleocr`→`paddleocr_vl_1_5`）；`status` 逐模型校验权重文件（最终实测 ready：mineru_pipeline/vlm/paddleocr_vl_1_5/sensevoice/paraformer/yolo11=True，仅可选的 paddleocr_vl_0_9=False 且提示“目录不存在”）；幂等预下载命令：`Downloaded: 0 | Skipped: 5 | Failed: 0`，写出 `models-offline/manifest.json` 与本地 `mineru.json`。 |
| PS-6 PaddleOCR-VL / SenseVoice 本地路径与设备修复 | 3.5 | 2.3 | M2 | AC-4 / AC-7 | 完成 | `paddleocr_vl/engine.py` 顶部在导入 paddle/paddlex 前配置缓存、兼容 CPU/GPU 设备、本地候选目录映射 pipeline 名→`PaddleOCR-VL-1.5-0.9B`；`paddleocr_vl_vllm/engine.py` 移除 `/root/.paddlex` 硬编码；worker 传入 `device=self.engine_device`；SenseVoice 本地模型优先且默认缓存改 `models-offline/sensevoice`。PaddleOCR-VL-1.5 模型已从 ModelScope 预下载 1841.0 MB（`models-offline/paddlex_cache/official_models/PaddleOCR-VL-1.5-0.9B/model.safetensors` 1.8G），`is_model_ready` 校验通过；torch-first 场景下 `from paddleocr_vl import PaddleOCRVLEngine` 导入成功。 |
| PS-7 LibreOffice 缺失检测与清晰错误提示 | 3.5 | 2.3 | M3 | AC-7 | 完成 | API `/api/v1/engines` 实测：`paddleocr-vl-vllm available=False`（Docker 守护进程不可用）、`LibreOffice + MinerU available=False`（原因含“未检测到 LibreOffice（libreoffice/soffice）…”）；worker 转换函数兼容 `soffice.exe`/`libreoffice` 并在缺失时抛出含指引的错误。 |
| PS-8 前端模型卡片展示选源/测速/日志，修复 alert 与命令误导 | 3.4 | 2.4 | M3 | AC-6 | 完成 | Dashboard 新增下载源选择、候选源延迟展示、重新测速、预下载日志折叠面板与 toast 错误提示；`npm run typecheck` 与 `npm run build` 均 EXIT=0（built in 26.97s）。 |
| PS-9 安全：默认管理员硬编码口令 + toast XSS/console.log | 3.6 | 2.5 | M4 | AC-8 | 完成 | `auth_db.py` 默认管理员口令改为 `DEFAULT_ADMIN_PASSWORD` 或 `secrets.token_urlsafe(12)` 随机生成、移除硬编码测试口令；`toast.ts` 改用 `DOMParser` 解析静态 SVG（无 innerHTML）并移除 `console.log`。`shipgate security`：EXIT=0，0 error（扫描 239 文件）。 |
| PS-10 文档与实现一致（命令、缓存路径、选源配置、版本说明） | 3.7 | 2.6 | M5 | AC-10 | 完成 | 更新 `docs/WINDOWS_DEPLOYMENT.md` 第 9/10 节、`README.md` 模型管理条目、`.env.example` 选源/缓存说明；本地 `.env` 的 `MODEL_DOWNLOAD_SOURCE` 已由 `modelscope` 改为 `auto`（文件被 gitignore，不入库）。 |
| PS-11 契约、测试、构建与质量闸 | 5 | 3 / 4 | M5 | AC-3 / AC-6 / AC-8 / AC-9 | 完成 | `python -m unittest discover -s backend/tests`：Ran 19 tests OK；`npm run typecheck` / `npm run build` EXIT=0；`shipgate spec check tasks/CHG-20261218-model-download-repair` EXIT=0；`shipgate security` EXIT=0；`shipgate quality --changes` EXIT=0（score 82 ≥ 80，无 error 级发现；全仓基线 40 分的历史遗留项未在本次全量重构）。 |

## 验收执行记录

执行日期：2026-12-18
环境：Windows 10 x64，Python 3.12.13（`backend/.venv`），RTX 3060 12G（torch 2.6.0+cu126），Docker 守护进程未运行。

| 判据 | 命令 | 结果 |
|---|---|---|
| AC-1 | `.venv/Scripts/python.exe -c "import importlib.metadata as m; print(m.version('mineru'))"` | 输出 `3.0.9`，EXIT=0；`do_parse` 导入成功；DOCX 端到端 `DOCX_E2E_OK`（3.3s，MD_LEN=80） |
| AC-2 | `backend/.venv/Scripts/python.exe backend/download_models.py --probe-only` | EXIT=0；`selected=modelscope`，`hf_source=huggingface`，`hf_endpoint=https://huggingface.co`，results 含三源延迟 |
| AC-3 | `backend/.venv/Scripts/python.exe -m unittest discover -s backend/tests -v` | Ran 19 tests，OK（覆盖选源、缓存根、就绪校验、key 规范化、mineru.json 本地/容器路径） |
| AC-4 | 单元测试 `test_configure_model_cache_env_redirects_all_sdks` + 代码核查 | 所有 SDK 缓存环境变量均指向 `<root>/models-offline/*` 且目录自动创建；`MINERU_TOOLS_CONFIG_JSON` 在 config 存在时指向项目内 `mineru.json` |
| AC-5 | `backend/.venv/Scripts/python.exe backend/download_models.py --models mineru_pipeline,mineru_vlm,sensevoice,paraformer,yolo11 --source auto` | EXIT=0；`Downloaded: 0 | Skipped: 5 | Failed: 0`；首次下载 `mineru_pipeline=2481.8 MB`、`mineru_vlm=2216.0 MB` 成功（allow_patterns 避免历史遗留大文件） |
| AC-6 | `cd frontend && npm run typecheck && npm run build` | 均 EXIT=0（vite built in 26.97s） |
| AC-7 | 临时端口启动 `api_server.py` 并 GET `/api/v1/models/status`、`/api/v1/models/sources?force=true`、`/api/v1/engines` | 均 HTTP 200；status 返回正确逐模型 ready/message、`models_offline_root`、`download_source`、修正后的 Windows 命令；engines system packages mineru=3.0.9，document 三引擎 available=True，office LibreOffice available=False 并含原因，paddleocr-vl-vllm available=False（Docker 不可用） |
| AC-8 | `shipgate security` / `shipgate quality --changes` | `✔ [security] ... 0 error（扫描 239 文件）` EXIT=0；`✔ [quality] score 82 ≥ 80，无 error 级发现` EXIT=0 |
| AC-9 | `shipgate spec check tasks/CHG-20261218-model-download-repair` | `✔ [spec] 1 个变更契约成立` EXIT=0 |
| AC-10 | 文档核查 `grep -n "download_models.py" docs/WINDOWS_DEPLOYMENT.md` 等 | 文档包含 `.\\backend\\.venv\\Scripts\\python.exe` 正确命令、`MODEL_DOWNLOAD_SOURCE=auto` 三源测速说明、统一 `models-offline` 路径表、MinerU 3.0.9 与 LibreOffice 说明 |

### 后续清理与补下载记录（2026-12-18 追加）

- 已按用户确认清理旧缓存：删除 `models-offline/modelscope`（约 4.0G 旧重复/不完整缓存）与 `models-offline/huggingface`；清理 C 盘残留 `~/.cache/huggingface`（1.8M）、`~/.cache/paddle`（0）、`~/.cache/torch`（197M）、`~/.paddleocr`（31M）、`~/.paddlex`（生成自本地运行）。清理后 `models-offline` 约 8.5G（MinerU Pipeline 2.5G + VLM 2.2G + PaddleOCR-VL 1.8G + SenseVoice 0.9G + Paraformer 0.95G + 水印 0.2G）。
- 已按用户确认预下载 `paddleocr_vl_1_5`：从 ModelScope 下载成功（`✅ Success (1841.0 MB)` / `Downloaded: 1 | Failed: 0`）；`is_model_ready(models-offline, 'paddleocr_vl_1_5')` 返回 `(True, '已缓存')`。首次尝试走 HuggingFace 官方因 Xet 下载停滞、HF-Mirror 因不支持 Xet 报错，据此补充了 `<HF_HUB_DISABLE_XET=1>`、真实文件探测与 ModelScope 优先策略。
- 说明：本机 Windows 同时安装 paddlepaddle-gpu 与 torch 时，同进程先 `import paddle` 再 `import torch` 会触发 torch `shm.dll` WinError 127（环境层历史兼容问题）；本项目 worker 启动顺序先加载 MinerU（torch）再懒加载 PaddleOCR，`torch → paddleocr_vl` 顺序导入验证正常；`start_all.py` 的启动前检查已改为只检查缓存目录，避免主进程提前触发该冲突。

### 遗留事项（未自动处理，供用户决策）

- C 盘用户目录中其他非本项目目录（如 `.cache/chrome-devtools-mcp` 等）未动。
- `paddleocr_vl_0_9`（旧版可选）模型未预下载；当前状态接口如实显示“未下载”。
- 未安装 LibreOffice（系统级软件），`.doc/.xls/.ppt` 与 `convert_office_to_pdf=true` 仍需用户自行安装；`.docx` 原生解析已验证可用。
- 全仓上游历史质量债（大文件/长函数/装饰注释等 warning）未做大规模重构，按用户说明本项目仅本地使用、后续按新版本移植功能。
