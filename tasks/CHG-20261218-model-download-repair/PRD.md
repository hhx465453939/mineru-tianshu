# PRD — 模型下载/本地缓存/引擎可用性修复（Windows 本地源码部署）

- **变更编号**: CHG-20261218-model-download-repair
- **日期**: 2026-12-18
- **状态**: APPROVED（用户本轮指令：查清问题、写完整开发计划并解决）

## 1. 背景与问题

项目当前是 MinerU-Tianshu v3.0 代码 + 少量本地二次开发（Windows 源码运行，`backend/.venv`，RTX 3060 12G，无 Docker）。实际使用中暴露出一组阻断性问题：

1. **模型下载命令必错**：前端 Dashboard 复制的命令为 `cd backend; ..\.venv\Scripts\python.exe download_models.py ...`，但虚拟环境位于 `backend/.venv`，PowerShell 报「无法识别 `..\.venv\Scripts\python.exe`」。
2. **运行环境与代码错配**：`backend/.venv` 安装 `mineru 2.6.2`，而仓库代码/`requirements.txt` 面向 `mineru 3.x`（`>=3.0.9`）。实测 `.docx` 任务 `孙凯岳父.docx` 失败：`PdfiumError: Failed to load document (PDFium: Data format error)`（2.6.2 把 docx 字节当 PDF 解析）；`hybrid-auto-engine` / `vlm-auto-engine` 后端名在 2.6.2 不存在，触发 `ValueError: Unsupported backend`，只能被降级到 Pipeline。
3. **模型未落到统一目录且不完整**：`models-offline` 内 PDF-Extract-Kit 3.0 必需的 `MFR/pp_formulanet_plus_m` 缺失、`Layout` 目录结构不符；`MinerU2.5-2509-1.2B` 未下载；`models-offline/modelscope/models` 与 `hub/models` 各有一份约 2G 的重复缓存；`~/.cache/huggingface`、`~/.paddleocr` 仍有 C 盘残留。
4. **下载源没有自动测速选择**：`.env` 写死 `MODEL_DOWNLOAD_SOURCE=modelscope`、`HF_ENDPOINT=https://hf-mirror.com`；`download_models.py` 没有探测 HuggingFace / HF-Mirror / ModelScope 的网络延迟并选择最快可达源；`HF_ENDPOINT` 甚至在 `huggingface_hub` 导入之后才设置，对 0.36 不生效；worker 的 `auto` 分支 `find_spec` 返回值未判断，实际不会回退。
5. **模型状态/清单不可信**：`/api/v1/models/status` 用「目录是否有任意文件」判就绪（`.lock` 即误判已缓存）；`_model_catalog()` 的 key（`mineru`、`paddleocr`）与 `download_models.py` 的 key（`mineru_pipeline`、`paddleocr_vl_1_5`）不一致，按清单选择性预下载会静默下载 0 个模型。
6. **PaddleOCR-VL / 音频等本地引擎跑不起来或模型路径不对**：
   - `paddleocr_vl/engine.py` 用 `PADDLEX_HOME`（默认 `/root/.paddlex`，Windows 不存在），而 PaddleX 3.4 实际读取 `PADDLE_PDX_CACHE_HOME`；检查本地模型时用 pipeline 名 `PaddleOCR-VL-1.5` 查 `official_models/PaddleOCR-VL-1.5`，与实际模型目录 `PaddleOCR-VL-1.5-0.9B` 不一致 → 每次判定未命中并触发下载。
   - `paddleocr_vl_vllm/engine.py` 同样写死 `/root/.paddlex`。
   - SensorVoice 引擎默认缓存目录仍是项目内旧路径 `models/sensevoice`，与预下载目录/ModelScope 缓存不一致。
   - `start_all.py` 的 OCR 检查仍查 `~/.paddleocr/models`。
   - 缺少 LibreOffice 时旧版 Office（.doc/.xls/.ppt）与 `convert_office_to_pdf=true` 失败，但引擎信息面板未提示这一依赖缺失。
7. **安全/质量基线**：`shipgate security` 报 3 个高危（`backend/auth/auth_db.py` 硬编码默认管理员口令与测试口令、`frontend/src/utils/toast.ts` `innerHTML` XSS 风险）；`shipgate quality` 全仓基线 40 分（历史遗留，主要是宽泛捕获/大文件/叙事注释等，非本次引入）。

## 2. 用户与使用场景

- 用户：项目所有者，在 Windows + RTX 3060 本机以源码方式运行（`backend/.venv` + `npm run dev`），网络环境为国内（实测 `huggingface.co` 超时、`hf-mirror.com` 约 5.5s、`modelscope.cn` 约 0.7s）。
- 场景：在 Dashboard 查看模型状态 → 一键/命令行预下载模型到项目内 `models-offline` → 提交 PDF/图片/Word/音频任务 → 全部在本地跑通；能看清当前使用的下载源与下载日志。

## 3. 目标（可判定）

1. 后端虚拟环境与仓库代码对齐：`backend/.venv` 中 `mineru==3.0.9` 可导入，DOCX 走 MinerU 3.x 原生解析不再报 PDFium 错。
2. 所有模型缓存与下载默认落在项目目录（`OFFLINE_MODELS_PATH` 可覆盖，默认 `<项目根>/models-offline`）：ModelScope、HuggingFace、PaddleX/PaddleOCR、SenseVoice/Paraformer、水印模型、Torch 缓存；不再新增写入用户主目录。
3. 新增网络测速选源能力：可选 `auto | modelscope | huggingface | hf-mirror`，`auto` 并行探测延迟并选最快可达源；下载脚本、后端运行时、API、前端展示处处一致；`HF_ENDPOINT` 在任何 `huggingface_hub`/`mineru` 导入前生效。
4. 模型预下载命令可复制即用（PowerShell 从项目根执行 `cd backend; .\.venv\Scripts\python.exe download_models.py --output ..\models-offline` 成功），API 清单/键与脚本一致，状态检测准确（校验关键子路径而非目录非空）。
5. 本地引擎路径统一且能力探测如实：PaddleOCR-VL 使用 `PADDLE_PDX_CACHE_HOME` 指向项目内缓存并能识别本地 `official_models/PaddleOCR-VL-1.5-0.9B`；SenseVoice/Paraformer 优先使用项目内预下载目录；引擎信息面板能说明缺失依赖（如 LibreOffice）。
6. 安全闸不再命中：默认管理员口令不再硬编码（环境变量或首次初始化随机生成并提示），删除测试硬编码口令；`toast.ts` 去除 `innerHTML` 与生产环境 `console.log`。
7. 文档更新：Windows 部署文档与 README 中模型下载/缓存/测速选源/命令/依赖说明与实现一致。

## 4. 非目标

- 不升级/追平上游新功能，不做大规模架构重构或 UI 重设计。
- 不安装系统级软件（如 LibreOffice）——只做检测、明确提示与命令兼容查找。
- 不清理用户已有模型缓存/数据库中的历史数据（重复缓存清理只给出建议，不在本次自动删除）。
- 不为旧版 Office（.doc/.xls/.ppt）引入新引擎；无 LibreOffice 时给出清晰错误提示。
- 不修改 Docker 部署主链路（保持容器 `mineru.json` 路径兼容）。

## 5. 成功判据（摘要）

- `backend/.venv/Scripts/python.exe -m unittest discover -s backend/tests -v` 全绿。
- `backend/.venv/Scripts/python.exe backend/download_models.py --probe-only` 输出可达性与推荐源（本机应推荐 ModelScope 或 hf-mirror，不选 huggingface.co）。
- `python -m py_compile` 覆盖全部改动 Python 文件通过；`frontend npm run typecheck && npm run build` 通过。
- 启动后端后 `GET /api/v1/models/status` 返回准确的逐模型状态与下载源信息；`GET /api/v1/engines` 正确反映 mineru 3.0.9 与各引擎可用性。
- `shipgate security` 0 高危（针对本次改动范围）；`shipgate spec check` 通过；`shipgate quality --changes` 对本次改动文件无新增 error 级问题。
