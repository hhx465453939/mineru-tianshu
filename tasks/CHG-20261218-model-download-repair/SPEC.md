---
change_id: CHG-20261218-model-download-repair
version: 2
status: approved
prd_ref: PRD.md
health_ref: null
supersedes: null
approved_by: 用户（2026-12-18 本轮指令：查问题、写完整计划并解决）
approved_at: 2026-12-18
---

# SPEC — 模型下载/本地缓存/引擎可用性修复

## 1. 上下文与约束

- 运行形态：Windows 源码部署，后端虚拟环境在 `backend/.venv`（Python 3.12.13，torch 2.6.0+cu126，RTX 3060 12G，Docker 未运行）。
- 代码基线：HEAD `0aed7d2`（已合并上游 v3.0，保留本地自定义功能）；`requirements.txt` 要求 `mineru[all]>=3.0.9`。
- 本机网络实测：`huggingface.co` 超时（>8s）、`hf-mirror.com` 200/5.47s、`modelscope.cn` 200/0.73s。
- 兼容性：不破坏 Docker 部署（`scripts/docker-entrypoint.sh` 仍从 `/app/models/mineru.json` 分发容器路径配置）。
- 安全：不得引入明文密钥；不改用户数据库现有账号。
- 质量闸基线：全仓 `shipgate quality` 为历史遗留 40 分；本次以 `--changes` 增量与改动文件责任范围为准，修掉触碰文件内可修问题。

## 2. 选型与设计

### 2.1 环境对齐（M1）

- 选择：把 `backend/.venv` 的 `mineru` 升级到 **3.0.9**（`mineru[all]==3.0.9`，与 `requirements.txt`/README 3.0.9 章节一致），保留全部本地自定义代码。
- 备选方向：
  - 降级代码回 2.6.2：会丢失 DOCX 原生解析、hybrid/vlm 后端与 `mineru.json` 新格式，且需回退大量上游改动 → 否决。
  - 安装最新版 mineru（会拉到 torch 2.12/transformers 5.x，与本项目锁定版本冲突）→ 否决，固定 3.0.9。
- 安装源：使用国内镜像（`https://mirrors.aliyun.com/pypi/simple/`，实测 0.39s）。
- 代价：升级会更新 pydantic 2.10.5→2.12.3、新增 lmdeploy/ray/python-docx 等 23 个包，需回归 API 导入与前端构建。

### 2.2 模型缓存统一（M2）

新增/修改：

- `backend/utils/model_cache.py`
  - `get_models_offline_root(project_root=None)`：优先 `OFFLINE_MODELS_PATH`（相对路径基于项目根解析），否则 `<project_root>/models-offline`。
  - `configure_model_cache_env(project_root=None)`：`setdefault` 设置
    - `MODELSCOPE_CACHE=<base>/modelscope`
    - `HF_HOME=<base>/huggingface`
    - `HUGGINGFACE_HUB_CACHE=<base>/huggingface/hub`
    - `PADDLE_PDX_CACHE_HOME=<base>/paddlex_cache`（与 PaddleX 3.4 读取的变量一致）
    - `PADDLEOCR_HOME=<base>/paddleocr`
    - `TORCH_HOME=<base>/torch`
    - 若 `<base>/mineru.json` 存在，设置 `MINERU_TOOLS_CONFIG_JSON` 指向它。
  - `get_active_cache_dirs()` 返回与上述一致的目录（`paddlex_cache/official_models` 等）。
- `backend/utils/model_source.py`（新增）
  - 候选源：`modelscope`（https://www.modelscope.cn）、`huggingface`（https://huggingface.co）、`hf-mirror`（https://hf-mirror.com）。
  - `probe_sources(timeout=3.0)` 并行测速（urllib，捕获异常），返回按（可达、延迟）排序的结果。
  - `resolve_download_source(preferred="auto", timeout=3.0, probe_fn=None)`：显式值直用；`auto` 选最快可达；全部不可达时给出明确 `reason` 并退回 `modelscope`。
  - `apply_download_source(decision)`：映射 `MINERU_MODEL_SOURCE` / `HF_ENDPOINT`（必须在任何 `huggingface_hub`/`mineru` 导入前调用）。
  - 结果带短 TTL 缓存避免首页重复探测。
- `backend/download_models.py`
  - 在导入第三方库前初始化 `configure_model_cache_env()`；设置 `HF_ENDPOINT` 先于 `huggingface_hub` 导入。
  - CLI：`--output` 默认取 `OFFLINE_MODELS_PATH`/项目 `models-offline`；新增 `--source auto|modelscope|huggingface|hf-mirror`、`--probe-only`。
  - 模型清单单一来源：导出 `MODEL_ENTRIES`，API 侧引用同一清单；`--models` 接受脚本 key 及别名（`mineru` → `mineru_pipeline`、`paddleocr` → `paddleocr_vl_1_5` 等），未知 key 明确报错。
  - 按选源决定各模型下载路径：HF 源模型走选中的 endpoint；ModelScope 源模型走 ModelScope。
  - `mineru.json`：本地源码模式写入 `output_dir` 下绝对路径（pipeline=`<out>/PDF-Extract-Kit-1.0/models`，vlm=`<out>/MinerU2.5-2509-1.2B`）；当 `output_dir` 为 `/app/models` 或 `TIANSHU_CONTAINER_MODE=1` 时保持容器路径 `/app/models/...`。
  - 预下载目录对齐运行期消费：SenseVoice → `sensevoice/iic/SenseVoiceSmall`、Paraformer → `paraformer/iic/<model>`、YOLO11 → `watermark_models/best.pt`（并让水印引擎复用）。
  - `verify`/`check_model_exists` 与 API 状态检测共用同一实现（校验 MinerU 3.0 关键子路径、safetensors、pt 文件等）。
  - manifest 记录实际下载源、endpoint、成功/失败状态。
- `backend/litserve_worker.py`：`setup()` 中在导入 mineru 前调用 `apply_download_source(resolve_download_source(os.getenv("MODEL_DOWNLOAD_SOURCE","auto")))`，修复 `find_spec` 返回值未判断的问题。
- `backend/start_all.py`：启动子进程前调用 `configure_model_cache_env(project_root)` 与 `resolve/apply_download_source`，日志打印选定源与延迟。

### 2.3 引擎与工作流（M2/M3）

- `backend/paddleocr_vl/engine.py`
  - 模块顶部在导入 `paddle/paddlex` 前设置 `PADDLE_PDX_CACHE_HOME`（经 `configure_model_cache_env`）；去掉 `/root/.paddlex` 硬编码。
  - 本地模型查找：对 pipeline 名 `PaddleOCR-VL-1.5` 同时检查 `official_models/PaddleOCR-VL-1.5-0.9B`（及 `PaddleOCR-VL-0.9B`）；命中传本地路径，否则传 pipeline 名由 PaddleX 在项目缓存目录下载。
- `backend/paddleocr_vl_vllm/engine.py`：改为设置 `PADDLE_PDX_CACHE_HOME`（去掉 `/root/.paddlex`）。
- `backend/litserve_worker.py`：`PaddleOCRVLEngine` 实例化传 `device=self.engine_device`（不再硬编码 `cuda:0`）。
- `backend/audio_engines/sensevoice_engine.py`：默认缓存目录改为 `get_models_offline_root()/sensevoice`；模型加载时若 `<base>/sensevoice/iic/SenseVoiceSmall` 或 `<base>/paraformer/iic/...` 存在则直接传本地目录给 `AutoModel`，否则保持 ModelScope ID。
- `backend/remove_watermark/watermark_remover.py`：优先复用 `<base>/watermark_models/best.pt`（预下载产物），再回退 HF 下载。
- `backend/litserve_worker.py`：`_convert_office_to_pdf` / `_convert_office_to_new_format` 兼容查找 `soffice`（Windows 默认安装路径）与 `libreoffice`，找不到时抛出含安装指引的清晰错误。
- `backend/api_server.py` `/api/v1/engines`：
  - 保留文档后端按 mineru 版本的真实可用性判定（3.0.9 下 vlm/hybrid 可用）。
  - OCR/音频/视频引擎按真实依赖判定（`importlib.metadata` 有 paddleocr/funasr 等），并标注不可用原因；Office 条目给出 LibreOffice 检测结果。

### 2.4 API 与前端模型管理（M3）

- `backend/api_server.py`
  - 修复 `_model_download_commands()`：Windows 使用 `.\.venv\Scripts\python.exe`（backend 下 `.venv`），Unix 使用 `./.venv/bin/python`；命令与 fallback 保持可复制执行。
  - `_model_catalog()` 由 `download_models.MODEL_ENTRIES` 生成（含 key/name/required/auto_download/description），键与脚本一致。
  - `get_models_status()`：使用共享就绪检测（`is_model_ready(output_root, key)`）替代目录非空判断；返回 `download_source`（配置值、推荐源、候选源延迟）与 `models_offline_root`。
  - 新增 `GET /api/v1/models/sources?force=false`：返回探测结果与推荐源（公开或登录均可，仅供展示）。
  - `POST /api/v1/models/preload/start` 增加 `source` 查询参数（默认 `auto`），传给脚本 `--source`；`MODEL_PRELOAD_STATE` 记录 `source` 与最终选择，状态接口返回 `source`。
  - 预下载日志保留最近 300 行不变（供前端展示）。
- `frontend/src/api/systemApi.ts` + `types`：新增 `ModelSourceInfo` / `ModelSourcesResponse`，`startModelPreload(..., source?)`，`getModelSources()`。
- `frontend/src/views/Dashboard.vue`：
  - 模型卡片展示当前配置源与各候选源延迟（推荐源高亮），提供「重新测速」。
  - 预下载提供源选择（自动/ModelScope/HuggingFace/HF-Mirror）并随请求传参。
  - 展示预下载日志（可折叠）与失败原因；用 toast 替代 `alert`。
- 前端 i18n：`zh-CN.ts` / `en-US.ts` 新增对应文案键。

### 2.5 安全与质量（M4）

- `backend/auth/auth_db.py`：首次创建 admin 时读取 `DEFAULT_ADMIN_PASSWORD`；未设置则 `secrets.token_urlsafe(12)` 随机生成，仅日志提示一次；移除 `__main__` 中的硬编码测试口令（改为随机/环境变量）。
- `frontend/src/utils/toast.ts`：用 `DOMParser` 解析静态 SVG 常量替代 `innerHTML`，移除 `console.log` 调试输出。
- 修复本次触碰文件中质量闸报出的可修问题（如 `api_server.py` 的 `except: pass` 补充日志/窄化异常等）。

### 2.6 文档（M5）

- `docs/WINDOWS_DEPLOYMENT.md`、`README.md`：更新模型缓存统一位置（models-offline 各子目录）、下载源自动测速与配置项（`MODEL_DOWNLOAD_SOURCE=auto|modelscope|huggingface|hf-mirror`、`HF_ENDPOINT`）、修正后的预下载命令、LibreOffice 依赖说明、`.venv` 与 MinerU 3.0.9 版本说明。

## 3. 里程碑

| 里程碑 | 内容 | 依赖 | 验收 | 回滚 |
|---|---|---|---|---|
| M1 | 升级 `backend/.venv` 到 `mineru==3.0.9` 并冒烟导入 | 网络/镜像 | `python -c "import importlib.metadata; print(version('mineru'))"` 输出 3.0.9；`from mineru.cli.common import do_parse` 成功 | `uv pip install mineru==2.6.2` 回退（记录原版本） |
| M2 | `model_cache.py` / 新增 `model_source.py` / `download_models.py` / `litserve_worker.py` / `start_all.py` / 引擎路径修复 | M1（读取 3.0.9 模型结构） | `--probe-only` 选最快源；`--models sensevoice` 幂等跳过；`PADDLE_PDX_CACHE_HOME` 指向项目内；`mineru.json` 为本地绝对路径 | git revert 本里程碑提交 |
| M3 | API（models/engines/preload/sources）+ 前端 Dashboard/API/types/i18n | M2 | 前端 typecheck/build 通过；API 响应字段正确；引擎状态如实 | git revert 本里程碑提交 |
| M4 | 安全修复（auth_db、toast）与质量清理 | - | `shipgate security` 0 高危；改动文件 aislop 无新增 error | git revert 本里程碑提交 |
| M5 | 文档 + 单元测试 + 全量验证与质量闸复跑 | M1–M4 | 见 AC | - |

## 4. 验收判据

- AC-1 `backend/.venv/Scripts/python.exe -c "import importlib.metadata as m; assert m.version('mineru')=='3.0.9'; print(m.version('mineru'))"` 退出码 0 且输出 `3.0.9`。
- AC-2 `backend/.venv/Scripts/python.exe backend/download_models.py --probe-only > probe.json` 退出码 0，JSON 含 `recommended` 与 `results`，且推荐源为探测结果中可达且延迟最小者。
- AC-3 `backend/.venv/Scripts/python.exe -m unittest discover -s backend/tests -v` 全绿（覆盖选源逻辑、缓存根目录、模型就绪校验、key 规范化）。
- AC-4 `cd backend && .\.venv\Scripts\python.exe -c "from utils.model_cache import configure_model_cache_env, get_active_cache_dirs; ..."` 中 `MODELSCOPE_CACHE`/`HF_HOME`/`PADDLE_PDX_CACHE_HOME`/`MINERU_TOOLS_CONFIG_JSON` 均位于项目 `models-offline` 下且位于导入第三方库之前可设置。
- AC-5 `backend/.venv/Scripts/python.exe backend/download_models.py --models sensevoice` 能在已存在缓存时输出 `exists`/`skipped` 并退出 0（不重复下载）；`--models mineru` 别名可映射到 `mineru_pipeline`。
- AC-6 `cd frontend && npm run typecheck` 与 `npm run build` 退出码 0。
- AC-7 启动 API 后（临时端口）`GET /api/v1/models/status` 返回的 `catalog` key 与脚本一致、`models` 逐项 `ready` 不因 `.lock` 误报、包含 `download_source`；`GET /api/v1/models/sources` 返回探测结果；`GET /api/v1/engines` 在 mineru 3.0.9 下 `vlm-auto-engine`/`hybrid-auto-engine` 的 `available` 为 `true`（或给出真实原因）。
- AC-8 `shipgate security --changes`（或对改动文件运行 `shipgate security`）无高危发现；`shipgate quality --changes` 无新增 error（若历史遗留导致整文件报错，需在 TRACEABILITY 记录并说明）。
- AC-9 `shipgate spec check tasks/CHG-20261218-model-download-repair` 退出码 0。
- AC-10 文档中包含 `.\.venv\Scripts\python.exe` 命令、`MODEL_DOWNLOAD_SOURCE=auto` 与测速选源说明、模型缓存统一路径说明。

## 5. 风险与代价

- MinerU 升级引入 lmdeploy/ray 等大包，安装耗时与磁盘占用增加；已用固定 3.0.9 避免 torch/transformers 大版本变化。
- API 状态检测首次探测可能带来最多约 3 秒延迟；通过 TTL 缓存与并发探测控制。
- 修改 `mineru.json` 生成逻辑需保持 Docker 容器模式兼容（按 `/app/models` 路径判断分支）。
- 不对用户既有重复缓存/历史数据做删除，避免误删运行数据。

## 6. 实施修订记录（v2，2026-12-18）

实施中发现并纳入的细节调整（不改变需求范围与红线）：

1. **MinerU Pipeline 精简下载**：`PDF-Extract-Kit-1.0` 仓库含历史遗留的 `UniMERNet`/`unimernet_base*` 等数 GB 权重（MinerU 3.0.9 不使用）。`download_models.py` 为 `mineru_pipeline` 增加 `allow_patterns`，仅拉取 `ModelPath` 实际引用的 8 个子路径（实测 2.48 GB，约 3 分钟完成），并补充 `models/Layout/PP-DocLayoutV2` 等路径校验。
2. **就绪校验强化**：除目录存在外，要求必需子路径下存在非空权重文件（`.safetensors/.pth/.bin/.onnx/.pt`），避免下载中途或仅配置目录被误判为就绪；SenseVoice/Paraformer 权重为 `model.pt`，`verify` 由 `safetensors` 修正为 `pt`；YOLO 兼容既有 `yolo11x_watermark.pt` 与预下载 `best.pt`。
3. **`requirements.txt` 版本对齐**：`mineru[all]>=3.0.9` 在 Windows 依赖 `lmdeploy/openai-harmony`，要求 `pydantic>=2.11.7`，原 `pydantic==2.10.5 / pydantic-core==2.27.2` 无法满足；更新为已安装并验证通过的 `pydantic==2.12.3 / pydantic-core==2.41.4`。
4. **前端引擎可用性联动**：`TaskSubmit.vue` 的 `engineAvailability` 由仅 document 扩展为 document/ocr/audio/video 四组；`EngineInfo.vue` 详情列表展示不可用引擎原因；`api_server.list_engines` 为 OCR/音频/视频/Office 增加真实 `available` 与 `unavailable_reason`。
5. **质量闸遗留错误清理**：触碰文件中 22 处裸 `except: pass` 改为记录 debug 日志（不吞异常）；`pyproject.toml` 增加 `[project.optional-dependencies].full` 声明可选引擎依赖（torch/paddlepaddle/paddleocr/paddlex/ultralytics/simple-lama-inpainting）供依赖检查识别，不改动 Docker 构建使用的 `requirements.txt` 安装集合。
6. **全仓质量基线说明**：`shipgate quality --changes` 通过（score 82 ≥ 80，0 error）；全仓 `shipgate quality` 仍存在上游遗留债（主要为大文件/长函数/装饰注释等 warning 与少量未改动文件的遗留项），不在本次重构范围。
7. **测速探测与 HF 下载稳定性**：`model_source` 的 HF 探测改用真实模型仓库小文件路径（`/resolve/main/config.json`）而非首页；`apply_download_source` 自动设置 `HF_HUB_DISABLE_XET=1`（实测 HF-Mirror 不支持 Xet 导致定位文件失败，HuggingFace 官方 Xet 路径在本地网络卡在 50KB）；`paddleocr_vl_1_5 / paddleocr_vl_0_9` 增加 ModelScope 等价仓库并在 `auto` 下优先走 ModelScope（实测 1.79GB 权重约 14MB/s 下载成功）；`_decide_entry_download_source` 支持每模型在 ModelScope 与 HuggingFace 间按选源切换。
