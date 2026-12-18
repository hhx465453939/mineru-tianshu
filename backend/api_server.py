"""
MinerU Tianshu - API Server
天枢 API 服务器

企业级 AI 数据预处理平台
支持文档、图片、音频、视频等多模态数据处理
提供 RESTful API 接口用于任务提交、查询和管理
企业级认证授权: JWT Token + API Key + SSO
"""

import json
import os
import re
import sys
import subprocess
import tempfile
import threading
import uuid
import zipfile
import shutil  # ✅ 用于删除非空目录
import mimetypes  # ✅ 用于自动识别文件类型
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote

import uvicorn
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Query, Depends, Body, APIRouter
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from loguru import logger
from starlette.background import BackgroundTask
from starlette.types import ASGIApp, Receive, Scope, Send  # ✅ 用于底层中间件

# 导入认证模块
from auth import (
    User,
    Permission,
    get_current_active_user,
    require_permission,
)
from auth.auth_db import AuthDB
from auth.routes import router as auth_router
from task_db import TaskDB

# ✅ [优化] 预注册 MIME 类型，防止精简环境识别失败导致浏览器强制下载
mimetypes.add_type("application/pdf", ".pdf")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/jpeg", ".jpeg")
mimetypes.add_type("text/markdown", ".md")
mimetypes.add_type("application/json", ".json")

# 初始化 FastAPI 应用
app = FastAPI(
    title="MinerU Tianshu API",
    description="天枢 - 企业级 AI 数据预处理平台 | 支持文档、图片、音频、视频等多模态数据处理 | 企业级认证授权",
    version="2.0.0",
    # 不设置 servers，让 FastAPI 自动根据请求的 Host 生成
)


# ============================================================================
# ✅ 终极修复：ASGI 路径重写中间件
# 彻底解决 Nginx proxy_pass 剥离 /api/ 导致所有后端接口(特别是 auth)报 404 的问题
# ============================================================================
class NginxPathRewriteMiddleware:
    """拦截底层 ASGI 请求，给被 Nginx 剥离的路径补全前缀"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path", "")
            # 如果收到 Nginx 发来的 /v1/...，自动补全为 /api/v1/...
            if path.startswith("/v1/"):
                scope["path"] = f"/api{path}"
                # 某些底层组件匹配强依赖 raw_path，也一并修改
                if "raw_path" in scope:
                    scope["raw_path"] = b"/api" + scope["raw_path"]
        await self.app(scope, receive, send)


# 必须最先添加此中间件！
app.add_middleware(NginxPathRewriteMiddleware)

# 添加 CORS 中间件
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 获取项目根目录（backend 的父目录）
PROJECT_ROOT = Path(__file__).parent.parent

# 初始化数据库
# 确保使用环境变量中的数据库路径（与 Worker 保持一致）
db_path_env = os.getenv("DATABASE_PATH")
# Windows 本地：.env 中常见的 Docker 路径 /app/data/db/... 会解析为 E:\app\...，目录往往不存在
if db_path_env and os.name == "nt" and db_path_env.replace("\\", "/").strip().startswith("/app/"):
    db_path_env = None
if db_path_env:
    db_path = str(Path(db_path_env).resolve())
    logger.info(f"📊 API Server using DATABASE_PATH: {db_path_env} -> {db_path}")
    db = TaskDB(db_path)
else:
    logger.warning("⚠️  DATABASE_PATH not set in API Server, using default")
    # Docker 环境: /app/data/db/mineru_tianshu.db
    # 本地环境: ./data/db/mineru_tianshu.db
    default_db_path = PROJECT_ROOT / "data" / "db" / "mineru_tianshu.db"
    default_db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path = str(default_db_path.resolve())
    logger.info(f"📊 Using default database path: {db_path}")
    db = TaskDB(db_path)
auth_db = AuthDB()

# 注册认证路由
app.include_router(auth_router)

# ==============================================================================
# 目录配置 (Output & Upload)
# ==============================================================================

# 1. 配置输出目录（使用共享目录，Docker 环境可访问）
output_path_env = os.getenv("OUTPUT_PATH")
if output_path_env:
    OUTPUT_DIR = Path(output_path_env).resolve()
else:
    # Docker 环境: /app/output
    # 本地环境: ./data/output
    OUTPUT_DIR = (PROJECT_ROOT / "data" / "output").resolve()
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
logger.info(f"📁 Output directory: {OUTPUT_DIR}")

# 2. 配置上传目录 (修改默认为 input)
upload_path_env = os.getenv("UPLOAD_PATH")
if upload_path_env:
    UPLOAD_DIR = Path(upload_path_env).resolve()
else:
    # Docker 环境: /app/input (如果不设置环境变量)
    # 本地环境: ./input (项目根目录下的 input 目录)
    UPLOAD_DIR = (PROJECT_ROOT / "input").resolve()
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
logger.info(f"📁 Upload directory: {UPLOAD_DIR}")


# 注意：此函数已废弃，Worker 已自动上传图片到 RustFS 并替换 URL
def process_markdown_images_legacy(md_content: str, image_dir: Path, result_path: str):
    """
    【向后兼容】处理 Markdown 中的图片引用
    """
    if "http://" in md_content or "https://" in md_content:
        return md_content

    if not image_dir.exists():
        return md_content

    def replace_image_path(match):
        full_match = match.group(0)
        if "![" in full_match:
            image_path = match.group(2)
            alt_text = match.group(1)
        else:
            image_path = match.group(2)
            alt_text = "Image"

        if image_path.startswith("http"):
            return full_match

        try:
            image_filename = Path(image_path).name
            output_dir_str = str(OUTPUT_DIR).replace("\\", "/")
            result_path_str = result_path.replace("\\", "/")

            if result_path_str.startswith(output_dir_str):
                relative_path = result_path_str[len(output_dir_str) :].lstrip("/")
                encoded_relative_path = quote(relative_path, safe="/")
                encoded_filename = quote(image_filename, safe="/")

                static_url = f"/api/v1/files/output/{encoded_relative_path}/images/{encoded_filename}"

                if "![" in full_match:
                    return f"![{alt_text}]({static_url})"
                else:
                    return full_match.replace(image_path, static_url)
        except Exception as e:
            logger.error(f"❌ Failed to generate local URL: {e}")

        return full_match

    try:
        md_pattern = r"!\[([^\]]*)\]\(([^)]+)\)"
        html_pattern = r'<img\s+([^>]*\s+)?src="([^"]+)"([^>]*)>'

        new_content = re.sub(md_pattern, replace_image_path, md_content)
        new_content = re.sub(html_pattern, replace_image_path, new_content)
        return new_content
    except Exception:
        return md_content


def sanitize_archive_name(name: str) -> str:
    """Sanitize file/folder names used inside export archive."""
    sanitized = re.sub(r'[\\/:*?"<>|\r\n]+', "_", name).strip().strip(".")
    return sanitized or "task"


@app.get("/", tags=["系统信息"])
async def root():
    """API根路径"""
    return {
        "service": "MinerU Tianshu",
        "version": "2.0.0",
        "description": "天枢 - 企业级 AI 数据预处理平台",
        "features": "文档、图片、音频、视频等多模态数据处理",
        "docs": "/docs",
    }


# ============================================================================
# 创建 API Router
# ============================================================================
router = APIRouter()


@router.post("/tasks/submit", tags=["任务管理"])
async def submit_task(
    file: UploadFile = File(..., description="文件: PDF/图片/Office/HTML/音频/视频等多种格式"),
    backend: str = Form(
        "auto",
        description="处理后端: pipeline, hybrid-auto-engine, vlm-auto-engine, hybrid-http-client, vlm-http-client, paddleocr-vl, etc.",
    ),
    lang: str = Form("auto", description="语言: ch/en/auto..."),
    method: str = Form("auto", description="解析方法: auto/txt/ocr"),
    formula_enable: bool = Form(True, description="是否启用公式识别"),
    table_enable: bool = Form(True, description="是否启用表格识别"),
    priority: int = Form(0, description="优先级，数字越大越优先"),
    start_page: Optional[int] = Form(None, description="起始页码（从0开始）"),
    end_page: Optional[int] = Form(None, description="结束页码"),
    force_ocr: bool = Form(False, description="[兼容旧版] 是否强制使用OCR"),
    server_url: Optional[str] = Form(None, description="远程服务器地址 (仅 Client 模式需要)"),
    draw_layout_bbox: bool = Form(True, description="绘制布局边框 (_layout.pdf)"),
    draw_span_bbox: bool = Form(True, description="绘制文本边框 (_span.pdf)"),
    dump_markdown: bool = Form(True, description="输出 Markdown"),
    dump_middle_json: bool = Form(True, description="输出中间 JSON"),
    dump_model_output: bool = Form(True, description="输出模型原始数据"),
    dump_content_list: bool = Form(True, description="输出内容列表"),
    dump_orig_pdf: bool = Form(True, description="保存原始/截取 PDF"),
    draw_layout: bool = Form(True, description="[兼容旧版] 是否绘制布局边框"),
    draw_span: bool = Form(True, description="[兼容旧版] 是否绘制文本Span边框"),
    keep_audio: bool = Form(False, description="视频处理时是否保留提取的音频文件"),
    enable_keyframe_ocr: bool = Form(False, description="是否启用视频关键帧OCR识别（实验性功能）"),
    ocr_backend: str = Form("paddleocr-vl", description="关键帧OCR引擎: paddleocr-vl"),
    keep_keyframes: bool = Form(False, description="是否保留提取的关键帧图像"),
    enable_speaker_diarization: bool = Form(False, description="是否启用说话人分离"),
    remove_watermark: bool = Form(False, description="是否启用水印去除"),
    watermark_conf_threshold: float = Form(0.35, description="水印检测置信度阈值"),
    watermark_dilation: int = Form(10, description="水印掩码膨胀大小"),
    convert_office_to_pdf: bool = Form(False, description="是否将 Office 文件转换为 PDF 后再处理"),
    useDocOrientationClassify: bool = Form(False, description="文档方向分类"),
    useDocUnwarping: bool = Form(False, description="文档去弯曲"),
    useLayoutDetection: bool = Form(True, description="是否启用版面分析"),
    useChartRecognition: bool = Form(False, description="是否启用图表识别"),
    useSealRecognition: bool = Form(True, description="是否启用印章识别"),
    useOcrForImageBlock: bool = Form(False, description="是否对图像块进行OCR"),
    mergeTables: bool = Form(True, description="是否合并表格"),
    relevelTitles: bool = Form(True, description="是否重构标题层级"),
    layoutShapeMode: str = Form("auto", description="版面形状模式"),
    promptLabel: str = Form("ocr", description="提示词标签"),
    repetitionPenalty: float = Form(1.0, description="重复惩罚"),
    temperature: float = Form(0.0, description="温度"),
    topP: float = Form(1.0, description="Top P"),
    minPixels: int = Form(147384, description="最小像素"),
    maxPixels: int = Form(2822400, description="最大像素"),
    layoutNms: bool = Form(True, description="是否启用版面 NMS"),
    restructurePages: bool = Form(True, description="是否重构页面"),
    markdownIgnoreLabels: str = Form(
        "header,header_image,footer,footer_image,number,footnote,aside_text", description="忽略的标签 (逗号分隔)"
    ),
    current_user: User = Depends(require_permission(Permission.TASK_SUBMIT)),
):
    try:
        unique_filename = f"{uuid.uuid4().hex}_{file.filename}"
        temp_file_path = UPLOAD_DIR / unique_filename

        with open(temp_file_path, "wb") as temp_file:
            while True:
                chunk = await file.read(1 << 23)
                if not chunk:
                    break
                temp_file.write(chunk)

        options = {
            "lang": lang,
            "method": method,
            "formula_enable": formula_enable,
            "table_enable": table_enable,
            "start_page": start_page,
            "end_page": end_page,
            "force_ocr": force_ocr,
            "server_url": server_url,
            "draw_layout_bbox": draw_layout_bbox,
            "draw_span_bbox": draw_span_bbox,
            "dump_markdown": dump_markdown,
            "dump_middle_json": dump_middle_json,
            "dump_model_output": dump_model_output,
            "dump_content_list": dump_content_list,
            "dump_orig_pdf": dump_orig_pdf,
            "draw_layout": draw_layout,
            "draw_span": draw_span,
            "keep_audio": keep_audio,
            "enable_keyframe_ocr": enable_keyframe_ocr,
            "ocr_backend": ocr_backend,
            "keep_keyframes": keep_keyframes,
            "enable_speaker_diarization": enable_speaker_diarization,
            "remove_watermark": remove_watermark,
            "watermark_conf_threshold": watermark_conf_threshold,
            "watermark_dilation": watermark_dilation,
            "convert_office_to_pdf": convert_office_to_pdf,
            "useDocOrientationClassify": useDocOrientationClassify,
            "useDocUnwarping": useDocUnwarping,
            "useLayoutDetection": useLayoutDetection,
            "useChartRecognition": useChartRecognition,
            "useSealRecognition": useSealRecognition,
            "useOcrForImageBlock": useOcrForImageBlock,
            "mergeTables": mergeTables,
            "relevelTitles": relevelTitles,
            "layoutShapeMode": layoutShapeMode,
            "promptLabel": promptLabel,
            "repetitionPenalty": repetitionPenalty,
            "temperature": temperature,
            "topP": topP,
            "minPixels": minPixels,
            "maxPixels": maxPixels,
            "layoutNms": layoutNms,
            "restructurePages": restructurePages,
            "markdownIgnoreLabels": [label.strip() for label in markdownIgnoreLabels.split(",") if label.strip()],
        }

        options["upload_images"] = os.getenv("RUSTFS_ENABLED", "true").lower() == "true"

        task_id = db.create_task(
            file_name=file.filename,
            file_path=str(temp_file_path),
            backend=backend,
            options=options,
            priority=priority,
            user_id=current_user.user_id,
        )

        logger.info(f"✅ Task submitted: {task_id} - {file.filename}")
        return {
            "success": True,
            "task_id": task_id,
            "status": "pending",
            "message": "Task submitted successfully",
            "file_name": file.filename,
            "user_id": current_user.user_id,
            "created_at": datetime.now().isoformat(),
        }

    except Exception as e:
        logger.error(f"❌ Failed to submit task: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/tasks/{task_id}", tags=["任务管理"])
async def get_task_status(
    task_id: str,
    upload_images: bool = Query(False, description="【已废弃】图片已自动上传到 RustFS"),
    format: str = Query("markdown", description="返回格式: markdown(默认)/json/both"),
    current_user: User = Depends(get_current_active_user),
):
    task = db.get_task(task_id)

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if not current_user.has_permission(Permission.TASK_VIEW_ALL):
        if task.get("user_id") != current_user.user_id:
            raise HTTPException(status_code=403, detail="Permission denied: You can only view your own tasks")

    source_url = None
    if task.get("file_path"):
        try:
            source_filename = Path(task["file_path"]).name
            encoded_source_filename = quote(source_filename)
            source_url = f"/api/v1/files/upload/{encoded_source_filename}"
        except Exception as e:
            logger.warning(f"Failed to generate source_url: {e}")

    response = {
        "success": True,
        "task_id": task_id,
        "status": task["status"],
        "file_name": task["file_name"],
        "source_url": source_url,
        "backend": task["backend"],
        "priority": task["priority"],
        "error_message": task["error_message"],
        "created_at": task["created_at"],
        "started_at": task["started_at"],
        "completed_at": task["completed_at"],
        "user_id": task.get("user_id"),
    }

    if not task.get("is_parent"):
        response["worker_id"] = task.get("worker_id")
        response["retry_count"] = task.get("retry_count")
        response["result_path"] = task.get("result_path")

    if task.get("is_parent"):
        child_count = task.get("child_count", 0)
        child_completed = task.get("child_completed", 0)
        response["is_parent"] = True
        response["subtask_progress"] = {
            "total": child_count,
            "completed": child_completed,
            "percentage": round(child_completed / child_count * 100, 1) if child_count > 0 else 0,
        }
        try:
            children = db.get_child_tasks(task_id)
            response["subtasks"] = [
                {
                    "task_id": child["task_id"],
                    "status": child["status"],
                    "chunk_info": json.loads(child.get("options", "{}")).get("chunk_info"),
                    "error_message": child.get("error_message"),
                }
                for child in children
            ]
        except Exception as exc:
            logger.debug(f"忽略非致命异常: {exc}")

    if task["status"] == "completed":
        if not task["result_path"] or task["result_path"] == "CLEARED":
            response["data"] = None
            response["message"] = "Task completed but result files have been cleaned up"
            return response

        result_dir = Path(task["result_path"])
        if result_dir.exists():
            md_files = list(result_dir.rglob("*.md"))
            json_files = [
                f
                for f in result_dir.rglob("*.json")
                if not f.parent.name.startswith("page_")
                and (f.name in ["content.json", "result.json"] or "_content_list.json" in f.name)
            ]

            if md_files or json_files:
                try:
                    response["data"] = {}
                    response["data"]["json_available"] = len(json_files) > 0

                    pdf_files = list(result_dir.rglob("*.pdf"))
                    preview_pdf = None
                    for pdf in pdf_files:
                        if "_layout.pdf" in pdf.name:
                            preview_pdf = pdf
                            break
                    if not preview_pdf:
                        for pdf in pdf_files:
                            if "_span.pdf" in pdf.name:
                                preview_pdf = pdf
                                break
                    if not preview_pdf:
                        for pdf in pdf_files:
                            if not pdf.name.startswith("page_"):
                                preview_pdf = pdf
                                break

                    if preview_pdf:
                        try:
                            rel_path = preview_pdf.relative_to(OUTPUT_DIR)
                            encoded_path = quote(str(rel_path).replace("\\", "/"), safe="/")
                            response["data"]["pdf_path"] = encoded_path
                        except ValueError as exc:
                            logger.debug(f"忽略非致命异常: {exc}")

                    if format in ["markdown", "both"] and md_files:
                        md_file = next((f for f in md_files if f.name == "result.md"), md_files[0])
                        image_dir = md_file.parent / "images"
                        with open(md_file, "r", encoding="utf-8") as f:
                            md_content = f.read()

                        if image_dir.exists() and ("http://" not in md_content and "https://" not in md_content):
                            md_content = process_markdown_images_legacy(md_content, image_dir, task["result_path"])

                        response["data"]["markdown_file"] = md_file.name
                        response["data"]["content"] = md_content
                        response["data"]["has_images"] = image_dir.exists()

                    if format in ["json", "both"] and json_files:
                        import json as json_lib

                        json_file = json_files[0]
                        try:
                            with open(json_file, "r", encoding="utf-8") as f:
                                json_content = json_lib.load(f)
                            response["data"]["json_file"] = json_file.name
                            response["data"]["json_content"] = json_content
                        except Exception as exc:
                            logger.debug(f"忽略非致命异常: {exc}")
                    elif format == "json" and not json_files:
                        response["data"]["message"] = "JSON format not available for this backend"

                    if not response["data"]:
                        response["data"] = None

                except Exception as e:
                    logger.error(f"❌ Failed to read content: {e}")
                    response["data"] = None
        else:
            logger.error(f"❌ Result directory does not exist: {result_dir}")

    return response


@app.post("/api/v1/tasks/export/archive", tags=["任务管理"])
async def export_tasks_archive(
    payload: dict = Body(..., description='批量导出参数，示例: {"task_ids": ["task-id-1", "task-id-2"]}'),
    current_user: User = Depends(get_current_active_user),
):
    """
    批量打包导出任务完整结果目录（含图片等所有文件）

    需要认证。普通用户只能导出自己的任务，管理员可导出所有任务。
    仅打包 completed 且存在 result_path 的任务。
    """
    task_ids = payload.get("task_ids")
    if not isinstance(task_ids, list):
        raise HTTPException(status_code=400, detail="task_ids must be a list")

    cleaned_task_ids = []
    seen = set()
    for raw_task_id in task_ids:
        task_id = str(raw_task_id).strip()
        if not task_id or task_id in seen:
            continue
        seen.add(task_id)
        cleaned_task_ids.append(task_id)

    if not cleaned_task_ids:
        raise HTTPException(status_code=400, detail="No valid task_ids provided")

    fd, tmp_zip_path = tempfile.mkstemp(prefix="tianshu_tasks_export_", suffix=".zip")
    os.close(fd)

    included = []
    skipped = []

    def _cleanup_tmp_zip():
        try:
            Path(tmp_zip_path).unlink(missing_ok=True)
        except Exception as cleanup_err:
            logger.warning(f"⚠️  Failed to cleanup temp zip {tmp_zip_path}: {cleanup_err}")

    try:
        with zipfile.ZipFile(tmp_zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zipf:
            for task_id in cleaned_task_ids:
                task = db.get_task(task_id)
                if not task:
                    skipped.append({"task_id": task_id, "reason": "Task not found"})
                    continue

                # 权限检查: 用户只能导出自己的任务，管理员/经理可导出所有任务
                if not current_user.has_permission(Permission.TASK_VIEW_ALL):
                    if task.get("user_id") != current_user.user_id:
                        skipped.append({"task_id": task_id, "reason": "Permission denied"})
                        continue

                if task.get("status") != "completed":
                    skipped.append({"task_id": task_id, "reason": f"Task status is {task.get('status')}"})
                    continue

                result_path = task.get("result_path")
                if not result_path:
                    skipped.append({"task_id": task_id, "reason": "result_path is empty"})
                    continue

                result_dir = Path(result_path)
                if not result_dir.exists() or not result_dir.is_dir():
                    skipped.append({"task_id": task_id, "reason": f"result_path not found: {result_path}"})
                    continue

                base_name = sanitize_archive_name(Path(task.get("file_name") or task_id).stem)
                archive_root = Path(f"{base_name}_{task_id}")
                file_count = 0

                for item in result_dir.rglob("*"):
                    if not item.is_file():
                        continue
                    relative = item.relative_to(result_dir)
                    arcname = (archive_root / relative).as_posix()
                    zipf.write(item, arcname=arcname)
                    file_count += 1

                if file_count == 0:
                    skipped.append({"task_id": task_id, "reason": "No files found under result_path"})
                    continue

                included.append(
                    {
                        "task_id": task_id,
                        "file_name": task.get("file_name"),
                        "archive_root": str(archive_root),
                        "file_count": file_count,
                    }
                )

            report = {
                "exported_at": datetime.now().isoformat(),
                "requested_task_count": len(cleaned_task_ids),
                "included_task_count": len(included),
                "skipped_task_count": len(skipped),
                "included": included,
                "skipped": skipped,
            }
            zipf.writestr("_export_report.json", json.dumps(report, ensure_ascii=False, indent=2))

        if not included:
            _cleanup_tmp_zip()
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "No completed tasks with exportable result files",
                    "skipped": skipped,
                },
            )

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        download_name = f"tianshu_tasks_export_{ts}.zip"
        logger.info(f"📦 Export archive ready: {download_name}, included={len(included)}, skipped={len(skipped)}")

        return FileResponse(
            path=tmp_zip_path,
            media_type="application/zip",
            filename=download_name,
            background=BackgroundTask(_cleanup_tmp_zip),
        )
    except HTTPException:
        raise
    except Exception as e:
        _cleanup_tmp_zip()
        logger.error(f"❌ Failed to export tasks archive: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to export archive: {e}")


# ========================================================================
# 物理清理任务接口（解决清理失败、任务依然存在问题）
# ========================================================================

@router.delete("/tasks/{task_id}", tags=["任务管理"])
async def delete_task(task_id: str, current_user: User = Depends(get_current_active_user)):
    """
    【重构】彻底删除任务及其本地文件
    不仅取消 pending 的任务，还会物理抹除文件和数据库记录。
    """
    task = db.get_task(task_id)

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    # 权限检查
    if not current_user.has_permission(Permission.TASK_DELETE_ALL):
        if task.get("user_id") != current_user.user_id:
            raise HTTPException(status_code=403, detail="Permission denied: You can only delete your own tasks")

    # 1. 物理删除 Output 文件夹
    output_dir = OUTPUT_DIR / task_id
    if output_dir.exists():
        shutil.rmtree(output_dir, ignore_errors=True)

    # 2. 物理删除 Upload 的源文件
    if task.get("file_path"):
        file_path = Path(task["file_path"])
        if file_path.exists():
            try:
                file_path.unlink()
            except Exception as e:
                logger.warning(f"⚠️ Failed to delete source file: {e}")

    # 3. 从数据库彻底移除记录
    with db.get_cursor() as cursor:
        cursor.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))

    logger.info(f"🗑️ Task completely deleted: {task_id} by user {current_user.username}")
    return {"success": True, "message": "Task and files completely deleted."}


# ============================================================
# 批量操作接口（本地增强功能）
# ============================================================

class BatchTaskRequest(BaseModel):
    """批量任务操作请求体"""
    task_ids: list[str]


def _filter_task_ids_by_permission(task_ids: list[str], current_user: User) -> list[str]:
    """按权限过滤 task_ids：有 TASK_DELETE_ALL 权限则全部放行，否则只保留本人任务。"""
    if current_user.has_permission(Permission.TASK_DELETE_ALL):
        return list(task_ids)

    placeholders = ",".join("?" * len(task_ids))
    with db.get_cursor() as cursor:
        cursor.execute(
            f"SELECT task_id FROM tasks WHERE task_id IN ({placeholders}) AND user_id = ?",
            (*task_ids, current_user.user_id),
        )
        return [row["task_id"] for row in cursor.fetchall()]


@app.post("/api/v1/tasks/batch/cancel", tags=["任务管理"])
async def batch_cancel_tasks(
    req: BatchTaskRequest,
    current_user: User = Depends(get_current_active_user),
):
    """
    批量取消/停止任务（支持 pending 和 processing 状态）

    需要认证。普通用户只能取消自己的任务，管理员可取消任意任务。
    """
    if not req.task_ids:
        raise HTTPException(status_code=400, detail="task_ids 不能为空")
    if len(req.task_ids) > 500:
        raise HTTPException(status_code=400, detail="单次最多操作 500 个任务")

    allowed_ids = _filter_task_ids_by_permission(req.task_ids, current_user)
    if not allowed_ids:
        raise HTTPException(status_code=403, detail="没有权限取消这些任务")

    cancelled = []
    skipped = []
    for tid in allowed_ids:
        task = db.get_task(tid)
        if task and task["status"] in ("pending", "processing"):
            db.update_task_status(tid, "cancelled")
            cancelled.append(tid)
        else:
            skipped.append(tid)

    logger.info(
        f"⏹️  Batch cancel by {current_user.username}: cancelled={len(cancelled)}, skipped={len(skipped)}"
    )
    return {"success": True, "cancelled": cancelled, "skipped": skipped}


@app.post("/api/v1/tasks/batch/delete", tags=["任务管理"])
async def batch_delete_tasks(
    req: BatchTaskRequest,
    current_user: User = Depends(get_current_active_user),
):
    """
    批量硬删除任务（数据库记录 + 上传文件 + 结果目录，不可恢复）

    需要认证。普通用户只能删除自己的任务，管理员（TASK_DELETE_ALL）可删除任意任务。
    """
    if not req.task_ids:
        raise HTTPException(status_code=400, detail="task_ids 不能为空")
    if len(req.task_ids) > 500:
        raise HTTPException(status_code=400, detail="单次最多操作 500 个任务")

    allowed_ids = _filter_task_ids_by_permission(req.task_ids, current_user)
    if not allowed_ids:
        raise HTTPException(status_code=403, detail="没有权限删除这些任务")

    result = db.delete_tasks_batch(allowed_ids)
    logger.info(
        f"🗑️  Batch delete by {current_user.username}: deleted={len(result['deleted'])}, failed={len(result['failed'])}"
    )
    return {"success": True, **result}


@app.post("/api/v1/tasks/batch/restart", tags=["任务管理"])
async def batch_restart_tasks(
    req: BatchTaskRequest,
    current_user: User = Depends(get_current_active_user),
):
    """
    批量原地重启任务（仅对 failed/pending 生效，重置为 pending 并重新入队，复用原上传文件）

    需要认证。普通用户只能重启自己的任务，管理员可重启任意任务。
    """
    if not req.task_ids:
        raise HTTPException(status_code=400, detail="task_ids 不能为空")
    if len(req.task_ids) > 500:
        raise HTTPException(status_code=400, detail="单次最多操作 500 个任务")

    allowed_ids = _filter_task_ids_by_permission(req.task_ids, current_user)
    if not allowed_ids:
        raise HTTPException(status_code=403, detail="没有权限重启这些任务")

    result = db.restart_tasks_batch(allowed_ids)
    logger.info(
        f"🔄 Batch restart by {current_user.username}: restarted={len(result['restarted'])}, "
        f"skipped={len(result['skipped'])}, failed={len(result['failed'])}"
    )
    return {"success": True, **result}


# ============================================================
# 任务管理接口（上游新增：重试/暂停/恢复/清理）
# ============================================================

@router.delete("/tasks/failed/clear", tags=["任务管理"])
async def clear_failed_tasks_endpoint(current_user: User = Depends(require_permission(Permission.TASK_DELETE_ALL))):
    """
    【重构】一键清理所有失败的任务，包含物理清除文件
    """
    with db.get_cursor() as cursor:
        # 获取所有失败的任务信息
        cursor.execute("SELECT task_id, file_path FROM tasks WHERE status = 'failed'")
        failed_tasks = [dict(row) for row in cursor.fetchall()]

        deleted_count = 0
        for task in failed_tasks:
            t_id = task.get("task_id")
            f_path = task.get("file_path")

            # 删除 Output 文件夹
            output_dir = OUTPUT_DIR / t_id
            if output_dir.exists():
                shutil.rmtree(output_dir, ignore_errors=True)

            # 删除上传的源文件
            if f_path and Path(f_path).exists():
                try:
                    Path(f_path).unlink()
                except Exception as exc:
                    logger.debug(f"忽略非致命异常: {exc}")

            # 从数据库中彻底删除
            cursor.execute("DELETE FROM tasks WHERE task_id = ?", (t_id,))
            deleted_count += 1

    logger.info(f"🧹 Cleared {deleted_count} failed tasks from DB and Disk.")
    return {
        "success": True,
        "deleted_count": deleted_count,
        "message": f"Successfully cleared {deleted_count} failed tasks.",
    }


@router.post("/tasks/{task_id}/retry", tags=["任务管理"])
async def retry_task(task_id: str, current_user: User = Depends(get_current_active_user)):
    """
    重试失败的任务
    """
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if not current_user.has_permission(Permission.TASK_DELETE_ALL):
        if task.get("user_id") != current_user.user_id:
            raise HTTPException(status_code=403, detail="Permission denied")

    if db.retry_task(task_id):
        output_dir = OUTPUT_DIR / task_id
        if output_dir.exists():
            try:
                shutil.rmtree(output_dir)
            except Exception as e:
                logger.warning(f"Warning: Failed to clean up output directory for retried task {task_id}: {e}")

        return {"success": True, "message": "Task submitted for retry"}

    raise HTTPException(status_code=404, detail="Task not found")


@router.post("/tasks/{task_id}/pause", tags=["任务管理"])
async def pause_task_endpoint(task_id: str, current_user: User = Depends(get_current_active_user)):
    """
    暂停任务
    """
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if not current_user.has_permission(Permission.TASK_DELETE_ALL):
        if task.get("user_id") != current_user.user_id:
            raise HTTPException(status_code=403, detail="Permission denied")

    if db.pause_task(task_id):
        return {"success": True, "message": "Task paused"}

    raise HTTPException(status_code=409, detail="Task cannot be paused (must be in pending status)")


@router.post("/tasks/{task_id}/resume", tags=["任务管理"])
async def resume_task_endpoint(task_id: str, current_user: User = Depends(get_current_active_user)):
    """
    恢复任务
    """
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if not current_user.has_permission(Permission.TASK_DELETE_ALL):
        if task.get("user_id") != current_user.user_id:
            raise HTTPException(status_code=403, detail="Permission denied")

    if db.resume_task(task_id):
        return {"success": True, "message": "Task resumed"}

    raise HTTPException(status_code=409, detail="Task cannot be resumed (must be in paused status)")


@router.post("/tasks/{task_id}/clear-cache", tags=["任务管理"])
async def clear_task_cache_endpoint(task_id: str, current_user: User = Depends(get_current_active_user)):
    """
    清理任务缓存：仅删除 output 文件夹
    """
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if not current_user.has_permission(Permission.TASK_DELETE_ALL):
        if task.get("user_id") != current_user.user_id:
            raise HTTPException(status_code=403, detail="Permission denied")

    output_dir = OUTPUT_DIR / task_id
    if output_dir.exists():
        try:
            shutil.rmtree(output_dir)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to delete files: {str(e)}")

    if db.clear_task_cache(task_id):
        return {"success": True, "message": "Task cache cleared, space freed"}

    raise HTTPException(status_code=404, detail="Task not found")


# ============================================================
# 队列管理接口
# ============================================================

@router.get("/queue/stats", tags=["队列管理"])
async def get_queue_stats(current_user: User = Depends(require_permission(Permission.QUEUE_VIEW))):
    stats = db.get_queue_stats()
    return {
        "success": True,
        "stats": stats,
        "total": sum(stats.values()),
        "timestamp": datetime.now().isoformat(),
        "user": current_user.username,
    }


@router.get("/queue/tasks", tags=["队列管理"])
async def list_tasks(
    status: Optional[str] = Query(None, description="筛选状态"),
    limit: int = Query(100, description="返回数量限制", le=1000),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    backend: Optional[str] = Query(None, description="筛选后端引擎"),
    search: Optional[str] = Query(None, description="搜索文件名或任务ID"),
    current_user: User = Depends(get_current_active_user),
):
    can_view_all = current_user.has_permission(Permission.TASK_VIEW_ALL)
    conditions = []
    params = []

    if not can_view_all:
        conditions.append("user_id = ?")
        params.append(current_user.user_id)

    if status:
        conditions.append("status = ?")
        params.append(status)
    if backend:
        conditions.append("backend = ?")
        params.append(backend)

    if search:
        search = search.strip()
        conditions.append("(file_name LIKE ? OR task_id = ?)")
        params.append(f"%{search}%")
        params.append(search)

    where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
    offset = (page - 1) * page_size

    with db.get_cursor() as cursor:
        count_sql = f"SELECT COUNT(*) FROM tasks{where_clause}"
        cursor.execute(count_sql, params)
        total = cursor.fetchone()[0]

        query_params = params + [page_size, offset]
        data_sql = f"""
            SELECT * FROM tasks
            {where_clause}
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
        """
        cursor.execute(data_sql, query_params)
        tasks = [dict(row) for row in cursor.fetchall()]

    return {
        "success": True,
        "total": total,
        "page": page,
        "page_size": page_size,
        "count": len(tasks),
        "tasks": tasks,
        "can_view_all": can_view_all,
    }


@router.post("/admin/cleanup", tags=["系统管理"])
async def cleanup_old_tasks(
    days: int = Query(7, description="清理N天前的任务"),
    current_user: User = Depends(require_permission(Permission.QUEUE_MANAGE)),
):
    deleted_count = db.cleanup_old_task_records(days)
    logger.info(f"🧹 Cleaned up {deleted_count} old tasks by {current_user.username}")
    return {
        "success": True,
        "deleted_count": deleted_count,
        "message": f"Cleaned up {deleted_count} tasks older than {days} days",
    }


@router.post("/admin/reset-stale", tags=["系统管理"])
async def reset_stale_tasks(
    timeout_minutes: int = Query(60, description="超时时间（分钟）"),
    current_user: User = Depends(require_permission(Permission.QUEUE_MANAGE)),
):
    reset_count = db.reset_stale_tasks(timeout_minutes)
    logger.info(f"🔄 Reset {reset_count} stale tasks by {current_user.username}")
    return {
        "success": True,
        "reset_count": reset_count,
        "message": f"Reset tasks processing for more than {timeout_minutes} minutes",
    }


def _find_libreoffice_binary() -> Optional[str]:
    """查找 LibreOffice 可执行文件（兼容 Windows soffice.exe 与 Unix libreoffice）。"""
    for name in ("libreoffice", "soffice"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
        Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
        Path("/usr/bin/libreoffice"),
        Path("/usr/bin/soffice"),
        Path("/opt/libreoffice/program/soffice"),
        Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return None


def _docker_available() -> bool:
    """检测 Docker 守护进程是否可用（带超时，避免拖慢引擎信息接口）。"""
    if not shutil.which("docker"):
        return False
    try:
        result = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


@router.get("/engines", tags=["系统信息"])
async def list_engines():
    import importlib.util
    import importlib.metadata
    import sys

    def _pkg_version(pkg: str) -> str:
        try:
            return importlib.metadata.version(pkg)
        except Exception:
            return "N/A"

    # ── 运行环境信息 ──────────────────────────────────────────
    cuda_version = "N/A"
    gpu_name = "N/A"
    gpu_memory_gb = None
    try:
        import torch

        if torch.cuda.is_available():
            cuda_version = torch.version.cuda or "N/A"
            gpu_name = torch.cuda.get_device_name(0)
            gpu_memory_gb = round(torch.cuda.get_device_properties(0).total_memory / 1024**3, 1)
    except Exception as exc:
        logger.debug(f"忽略非致命异常: {exc}")

    system_info = {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "cuda": cuda_version,
        "gpu": gpu_name,
        "gpu_memory_gb": gpu_memory_gb,
        "packages": {
            "mineru": _pkg_version("mineru"),
            "paddleocr": _pkg_version("paddleocr"),
            "paddlepaddle-gpu": _pkg_version("paddlepaddle-gpu"),
            "torch": _pkg_version("torch"),
            "transformers": _pkg_version("transformers"),
            "litserve": _pkg_version("litserve"),
        },
    }

    # ── 引擎列表 ──────────────────────────────────────────────
    mineru_ver = system_info["packages"]["mineru"]
    paddleocr_ver = system_info["packages"]["paddleocr"]

    # ── 引擎能力探测（与 worker 内 MinerUPipelineEngine._resolve_backend 保持一致）──
    def _parse_version(raw: str) -> tuple:
        parts = []
        for chunk in str(raw).split("."):
            digits = "".join(ch for ch in chunk if ch.isdigit())
            parts.append(int(digits) if digits else 0)
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])

    mineru_version_tuple = _parse_version(mineru_ver)
    mineru_supports_hybrid = mineru_version_tuple >= (3, 0, 0)

    def _engine_availability(name: str) -> dict:
        """返回引擎在当前安装环境中的真实可用性（不再谎报）。"""
        if name == "pipeline":
            return {"available": True, "effective_backend": "pipeline", "unavailable_reason": None}
        if mineru_supports_hybrid:
            # local 模式下 VLM 模型未预下载时，MinerU 会自动降级为 Pipeline，提前告知用户
            if name in ("vlm-auto-engine", "hybrid-auto-engine") and os.getenv(
                "MINERU_MODEL_SOURCE", ""
            ).lower() == "local":
                try:
                    from utils.model_cache import get_models_offline_root, is_vlm_model_ready

                    vlm_root = get_models_offline_root(Path(__file__).resolve().parent.parent) / "MinerU2.5-2509-1.2B"
                    if not is_vlm_model_ready(vlm_root):
                        return {
                            "available": False,
                            "effective_backend": "pipeline",
                            "unavailable_reason": (
                                "本地未预下载 VLM 模型（MinerU2.5-2509-1.2B），提交后自动降级为 Pipeline；"
                                "预下载 mineru_vlm 后可用"
                            ),
                        }
                except Exception as exc:
                    logger.debug(f"VLM local readiness check warning: {exc}")
            return {"available": True, "effective_backend": name, "unavailable_reason": None}
        if name == "hybrid-auto-engine":
            reason = f"Hybrid 模式需要 MinerU 3.x，当前为 {mineru_ver}，提交后会自动降级为 Pipeline"
        else:
            reason = (
                f"当前 MinerU {mineru_ver} 仅支持 pipeline / vlm-http-client 等后端，"
                "提交后会自动降级为 Pipeline"
            )
        return {"available": False, "effective_backend": "pipeline", "unavailable_reason": reason}

    engines = {
        "document": [
            {
                "name": "pipeline",
                "display_name": "Standard Pipeline",
                "version": mineru_ver,
                "description": "基于 PDF-Extract-Kit 的传统多模型管道，速度快，无幻觉，适合大多数文档。",
                "supported_formats": [".pdf", ".png", ".jpg", ".jpeg", ".docx"],
                **_engine_availability("pipeline"),
            },
            {
                "name": "vlm-auto-engine",
                "display_name": "MinerU VLM (视觉大模型)",
                "version": mineru_ver,
                "description": "基于 MinerU 3.X (1.2B) 视觉模型，擅长处理复杂排版、图表和非标准文档。DOCX 文件将使用原生解析。",
                "supported_formats": [".pdf", ".png", ".jpg", ".jpeg", ".docx"],
                **_engine_availability("vlm-auto-engine"),
            },
            {
                "name": "hybrid-auto-engine",
                "display_name": "Hybrid High-Precision (高精度混合)",
                "version": mineru_ver,
                "description": "结合 Pipeline 的稳定性与 VLM 的理解能力，提供最高精度的解析效果。DOCX 文件将使用原生解析。",
                "supported_formats": [".pdf", ".png", ".jpg", ".jpeg", ".docx"],
                **_engine_availability("hybrid-auto-engine"),
            },
        ],
        "ocr": [],
        "audio": [],
        "video": [],
        "format": [],
        "office": [
            {
                "name": "MarkItDown (快速)",
                "value": "auto",
                "version": _pkg_version("markitdown"),
                "description": "Office 文档和文本文件转换引擎（快速但图片提取可能不完整）",
                "supported_formats": [".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".html", ".txt", ".csv"],
                "features": ["文本提取", "基础格式保留", "图片提取（DOCX）"],
                "note": "推荐启用 convert_office_to_pdf 参数以获得更好的图片提取效果",
                "available": _pkg_version("markitdown") != "N/A",
                "unavailable_reason": None if _pkg_version("markitdown") != "N/A" else "未安装 markitdown",
            },
            {
                "name": "LibreOffice + MinerU (完整)",
                "value": "auto",
                "version": mineru_ver,
                "description": "将 Office 文件转为 PDF 后使用 MinerU 处理（慢但图片提取完整）",
                "supported_formats": [".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt"],
                "features": ["完整格式保留", "完整图片提取", "表格识别", "公式识别"],
                "requirement": "需要设置 convert_office_to_pdf=true",
                "available": bool(_find_libreoffice_binary()),
                "unavailable_reason": (
                    None
                    if _find_libreoffice_binary()
                    else "未检测到 LibreOffice（libreoffice/soffice）；.docx 可直接由 MinerU 原生解析，"
                    ".doc/.xls/.ppt 与 convert_office_to_pdf 需要安装 LibreOffice"
                ),
            },
        ],
    }

    # OCR / 音频 / 视频引擎：按真实依赖判定可用性
    paddle_ver = _pkg_version("paddlepaddle-gpu")
    if paddle_ver == "N/A":
        paddle_ver = _pkg_version("paddlepaddle")
    paddleocr_ready = paddle_ver != "N/A" and importlib.util.find_spec("paddleocr") is not None
    paddleocr_reason = None if paddleocr_ready else "缺少 paddlepaddle / paddleocr 依赖（uv pip install paddlepaddle-gpu paddleocr）"

    if importlib.util.find_spec("paddleocr_vl") is not None:
        engines["ocr"].append(
            {
                "name": "paddleocr_vl",
                "display_name": "PaddleOCR-VL v1.5 (0.9B)",
                "version": paddleocr_ver,
                "supported_formats": [".pdf", ".png", ".jpg", ".jpeg"],
                "available": paddleocr_ready,
                "unavailable_reason": paddleocr_reason,
            }
        )

    if importlib.util.find_spec("paddleocr_vl_vllm") is not None:
        docker_ready = _docker_available()
        engines["ocr"].append(
            {
                "name": "paddleocr-vl-vllm",
                "display_name": "PaddleOCR-VL v1.5 (0.9B) (vLLM)",
                "version": paddleocr_ver,
                "supported_formats": [".pdf", ".png", ".jpg", ".jpeg"],
                "available": paddleocr_ready and docker_ready,
                "unavailable_reason": (
                    None
                    if paddleocr_ready and docker_ready
                    else ("需要 Docker 守护进程与 vLLM 容器（当前 Docker 不可用）" if not docker_ready else paddleocr_reason)
                ),
            }
        )

    funasr_ver = _pkg_version("funasr")
    if importlib.util.find_spec("audio_engines") is not None:
        audio_ready = funasr_ver != "N/A"
        engines["audio"].append(
            {
                "name": "sensevoice",
                "display_name": "SenseVoice",
                "version": funasr_ver,
                "supported_formats": [".wav", ".mp3", ".flac", ".m4a", ".ogg"],
                "available": audio_ready,
                "unavailable_reason": None if audio_ready else "未安装 funasr",
            }
        )

    if importlib.util.find_spec("video_engines") is not None:
        video_ready = importlib.util.find_spec("cv2") is not None
        engines["video"].append(
            {
                "name": "video",
                "display_name": "Video Processing",
                "version": "N/A",
                "supported_formats": [".mp4", ".avi", ".mkv", ".mov", ".flv", ".wmv"],
                "available": video_ready,
                "unavailable_reason": None if video_ready else "缺少 opencv-python-headless 依赖",
            }
        )

    try:
        from format_engines import FormatEngineRegistry

        for engine_info in FormatEngineRegistry.list_engines():
            engines["format"].append(
                {
                    "name": engine_info["name"],
                    "display_name": engine_info["name"].upper(),
                    "version": engine_info.get("version", "N/A"),
                    "description": engine_info["description"],
                    "supported_formats": engine_info["extensions"],
                }
            )
    except ImportError as exc:
        logger.debug(f"忽略非致命异常: {exc}")

    return {
        "success": True,
        "engines": engines,
        "system_info": system_info,
        "timestamp": datetime.now().isoformat(),
    }


def _check_model_cache_dir(path: Path, has_any_file: bool = True) -> bool:
    """检查目录存在且（可选）非空。"""
    if not path.exists() or not path.is_dir():
        return False
    if not has_any_file:
        return True
    try:
        return any(path.iterdir())
    except OSError:
        return False


MODEL_PRELOAD_STATE = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "success": None,
    "return_code": None,
    "error": None,
    "output_dir": None,
    "source": None,
    "logs": [],
}
_model_preload_lock = threading.Lock()


def _model_catalog():
    """模型清单：与 download_models.py 共享同一份定义，避免 key 不一致。"""
    try:
        from download_models import MODEL_ENTRIES, PRIMARY_MODEL_KEYS

        return [
            {
                "key": key,
                "name": MODEL_ENTRIES[key]["name"],
                "required": bool(MODEL_ENTRIES[key].get("required", False)),
                "auto_download": bool(MODEL_ENTRIES[key].get("auto_download", False)),
                "description": MODEL_ENTRIES[key].get("description", ""),
            }
            for key in PRIMARY_MODEL_KEYS
        ]
    except Exception as exc:
        logger.warning(f"Failed to load model catalog from download_models: {exc}")
        return []


def _model_download_commands() -> list:
    """构建跨平台手动预下载命令（下载到项目根目录 models-offline）。

    后端虚拟环境位于 backend/.venv；命令默认在项目根目录执行，
    避免在 backend 目录误用 `..\\.venv` 导致 PowerShell 找不到解释器。
    """
    backend_dir = Path(__file__).resolve().parent
    venv_win = backend_dir / ".venv" / "Scripts" / "python.exe"
    venv_unix = backend_dir / ".venv" / "bin" / "python"
    has_venv_win = venv_win.exists()
    has_venv_unix = venv_unix.exists()

    win_fallback = "python backend\\download_models.py --output .\\models-offline"
    win_command = (
        ".\\backend\\.venv\\Scripts\\python.exe backend\\download_models.py --output .\\models-offline"
        if has_venv_win
        else win_fallback
    )
    unix_fallback = "python3 backend/download_models.py --output ./models-offline"
    unix_command = (
        "./backend/.venv/bin/python backend/download_models.py --output ./models-offline"
        if has_venv_unix
        else unix_fallback
    )

    commands = [
        {
            "id": "windows",
            "label": "Windows",
            "platform": "win32",
            "command": win_command,
            "fallback": win_fallback,
            "note": "在项目根目录执行（PowerShell / CMD），自动测速选择最快下载源",
        },
        {
            "id": "macos",
            "label": "macOS",
            "platform": "darwin",
            "command": unix_command,
            "fallback": unix_fallback,
            "note": "在项目根目录执行（Terminal），自动测速选择最快下载源",
        },
        {
            "id": "linux",
            "label": "Linux",
            "platform": "linux",
            "command": unix_command,
            "fallback": unix_fallback,
            "note": "在项目根目录执行（Bash / Zsh），自动测速选择最快下载源",
        },
    ]
    return commands


def _append_model_preload_log(line: str):
    with _model_preload_lock:
        MODEL_PRELOAD_STATE["logs"].append(line.rstrip())
        # Keep only recent lines to avoid memory growth.
        if len(MODEL_PRELOAD_STATE["logs"]) > 300:
            MODEL_PRELOAD_STATE["logs"] = MODEL_PRELOAD_STATE["logs"][-300:]


def _run_model_preload(output_dir: str, selected_models: Optional[str], force: bool, source: Optional[str] = None):
    backend_dir = Path(__file__).parent
    script_path = backend_dir / "download_models.py"
    command = [os.sys.executable, str(script_path), "--output", output_dir]
    if selected_models:
        command.extend(["--models", selected_models])
    if source:
        command.extend(["--source", source])
    if force:
        command.append("--force")

    _append_model_preload_log(f"Command: {' '.join(command)}")

    process = subprocess.Popen(
        command,
        cwd=backend_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        if process.stdout:
            for line in process.stdout:
                _append_model_preload_log(line)
        process.wait()
    except Exception as e:
        with _model_preload_lock:
            MODEL_PRELOAD_STATE["running"] = False
            MODEL_PRELOAD_STATE["finished_at"] = datetime.now().isoformat()
            MODEL_PRELOAD_STATE["success"] = False
            MODEL_PRELOAD_STATE["return_code"] = None
            MODEL_PRELOAD_STATE["error"] = str(e)
        return

    with _model_preload_lock:
        MODEL_PRELOAD_STATE["running"] = False
        MODEL_PRELOAD_STATE["finished_at"] = datetime.now().isoformat()
        MODEL_PRELOAD_STATE["success"] = process.returncode == 0
        MODEL_PRELOAD_STATE["return_code"] = process.returncode
        if process.returncode != 0:
            MODEL_PRELOAD_STATE["error"] = f"download_models.py exited with code {process.returncode}"


@app.get("/api/v1/models/status", tags=["系统信息"])
async def get_models_status():
    """
    模型就绪状态（用于前端展示与首次使用提示）

    逐模型校验实际文件/关键子路径（不再用“目录非空”误判），并返回下载源探测信息。
    """
    from download_models import MODEL_ENTRIES, PRIMARY_MODEL_KEYS, is_model_ready
    from utils.model_cache import get_models_offline_root
    from utils.model_source import resolve_download_source

    output_root = get_models_offline_root(Path(__file__).resolve().parent.parent)
    labels = {
        "mineru_pipeline": "MinerU Pipeline（PDF-Extract-Kit）",
        "mineru_vlm": "MinerU VLM（1.2B）",
        "paddleocr_vl_1_5": "PaddleOCR-VL-1.5（OCR）",
        "paddleocr_vl_0_9": "PaddleOCR-VL-0.9B（旧版，可选）",
        "sensevoice": "SenseVoice（音频）",
        "paraformer": "Paraformer（说话人分离）",
        "yolo11": "YOLO11x（水印检测）",
    }
    status = {}
    for key in PRIMARY_MODEL_KEYS:
        config = MODEL_ENTRIES[key]
        ready, reason = is_model_ready(output_root, key)
        target = output_root / config.get("target_dir", key)
        status[key] = {
            "ready": ready,
            "name": labels.get(key, config["name"]),
            "path": str(target),
            "cache_hint": str(target),
            "message": "已缓存" if ready else (reason or "未下载"),
            "required": bool(config.get("required", False)),
        }

    try:
        source_pref = os.getenv("MODEL_DOWNLOAD_SOURCE", "auto")
        download_source = resolve_download_source(
            source_pref, timeout=2.0, always_probe=True
        )
    except Exception as exc:
        logger.warning(f"Model source probe failed: {exc}")
        download_source = {
            "configured": "auto",
            "selected": "modelscope",
            "selected_label": "ModelScope",
            "reason": f"探测失败: {exc}",
            "results": [],
        }

    any_ready = any(s["ready"] for s in status.values())
    any_missing = not all(s["ready"] for s in status.values())

    return {
        "success": True,
        "models": status,
        "catalog": _model_catalog(),
        "any_ready": any_ready,
        "any_missing": any_missing,
        "models_offline_root": str(output_root),
        "download_source": download_source,
        "first_use_tip": (
            "部分模型尚未预下载到项目内 models-offline。可直接点击「一键预下载模型」"
            "（自动测速选择最快源），或在项目根目录复制下方命令手动执行。"
        ),
        "server_platform": sys.platform,
        "download_commands": _model_download_commands(),
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/api/v1/models/sources", tags=["系统信息"])
async def get_model_sources(force: bool = Query(False, description="是否强制重新测速")):
    """探测 ModelScope / HuggingFace / HF-Mirror 连通性与延迟，返回推荐下载源。"""
    from utils.model_source import resolve_download_source

    source_pref = os.getenv("MODEL_DOWNLOAD_SOURCE", "auto")
    try:
        decision = resolve_download_source(
            source_pref, timeout=3.0, force_probe=force, always_probe=True
        )
        return {
            "success": True,
            "download_source": decision,
            "error": None,
            "timestamp": datetime.now().isoformat(),
        }
    except Exception as exc:
        logger.warning(f"Model source probe failed: {exc}")
        return {
            "success": False,
            "download_source": {
                "configured": source_pref,
                "selected": "modelscope",
                "selected_label": "ModelScope",
                "reason": f"探测失败: {exc}",
                "results": [],
            },
            "error": str(exc),
            "timestamp": datetime.now().isoformat(),
        }


@app.post("/api/v1/models/preload/start", tags=["系统信息"])
async def start_model_preload(
    output_dir: Optional[str] = Query(None, description="模型输出目录"),
    models: Optional[str] = Query(None, description="逗号分隔模型列表，如 mineru_pipeline,sensevoice，支持 mineru/paddleocr 别名"),
    force: bool = Query(False, description="是否强制重新下载"),
    source: Optional[str] = Query(None, description="下载源: auto | modelscope | huggingface | hf-mirror"),
    current_user: User = Depends(require_permission(Permission.QUEUE_MANAGE)),
):
    """启动模型预下载任务（后台执行，自动测速或使用指定源）。"""
    from utils.model_source import normalize_source

    requested_source = source or os.getenv("MODEL_DOWNLOAD_SOURCE", "auto")
    try:
        requested_source = normalize_source(requested_source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    with _model_preload_lock:
        if MODEL_PRELOAD_STATE["running"]:
            raise HTTPException(status_code=409, detail="Model preload is already running")

        project_root = Path(__file__).parent.parent
        target_dir = output_dir or str((project_root / "models-offline").resolve())
        MODEL_PRELOAD_STATE["running"] = True
        MODEL_PRELOAD_STATE["started_at"] = datetime.now().isoformat()
        MODEL_PRELOAD_STATE["finished_at"] = None
        MODEL_PRELOAD_STATE["success"] = None
        MODEL_PRELOAD_STATE["return_code"] = None
        MODEL_PRELOAD_STATE["error"] = None
        MODEL_PRELOAD_STATE["output_dir"] = target_dir
        MODEL_PRELOAD_STATE["source"] = requested_source
        MODEL_PRELOAD_STATE["logs"] = [f"Started by {current_user.username} (source={requested_source})"]

    thread = threading.Thread(
        target=_run_model_preload,
        args=(target_dir, models, force, requested_source),
        daemon=True,
    )
    thread.start()

    return {
        "success": True,
        "message": "Model preload started",
        "output_dir": target_dir,
        "models": models,
        "force": force,
        "source": requested_source,
        "started_at": MODEL_PRELOAD_STATE["started_at"],
    }


@app.get("/api/v1/models/preload/status", tags=["系统信息"])
async def get_model_preload_status(current_user: User = Depends(get_current_active_user)):
    """获取模型预下载任务状态。"""
    with _model_preload_lock:
        return {
            "success": True,
            "running": MODEL_PRELOAD_STATE["running"],
            "started_at": MODEL_PRELOAD_STATE["started_at"],
            "finished_at": MODEL_PRELOAD_STATE["finished_at"],
            "success_flag": MODEL_PRELOAD_STATE["success"],
            "return_code": MODEL_PRELOAD_STATE["return_code"],
            "error": MODEL_PRELOAD_STATE["error"],
            "output_dir": MODEL_PRELOAD_STATE["output_dir"],
            "source": MODEL_PRELOAD_STATE.get("source"),
            "logs": MODEL_PRELOAD_STATE["logs"],
        }


# ============================================================
# 系统健康检查
# ============================================================

@router.get("/health", tags=["系统信息"])
async def health_check():
    try:
        stats = db.get_queue_stats()
        return {
            "status": "healthy",
            "timestamp": datetime.now().isoformat(),
            "database": "connected",
            "queue_stats": stats,
        }
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        return JSONResponse(status_code=503, content={"status": "unhealthy", "error": str(e)})


@router.get("/files/output/{file_path:path}", tags=["文件服务"])
async def serve_output_file(file_path: str):
    """提供输出文件的访问服务"""
    try:
        decoded_path = unquote(file_path).lstrip("/")
        full_path = (OUTPUT_DIR / decoded_path).resolve()

        logger.debug(f"📥 Serving output file: {full_path}")

        if not full_path.is_relative_to(OUTPUT_DIR.resolve()) or not full_path.is_file():
            logger.warning(f"❌ Access denied or file not found: {full_path}")
            raise HTTPException(status_code=404, detail="File not found or access denied")

        media_type, _ = mimetypes.guess_type(full_path)
        media_type = media_type or "application/octet-stream"

        headers = {"Content-Disposition": f"inline; filename*=utf-8''{quote(full_path.name)}"}

        return FileResponse(path=str(full_path), media_type=media_type, headers=headers)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ Error serving output file: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/files/upload/{file_path:path}", tags=["文件服务"])
async def serve_upload_file(file_path: str):
    """提供上传源文件的访问服务"""
    try:
        decoded_path = unquote(file_path).lstrip("/")
        full_path = (UPLOAD_DIR / decoded_path).resolve()

        logger.debug(f"📥 Serving upload file: {full_path}")

        if not full_path.is_relative_to(UPLOAD_DIR.resolve()) or not full_path.is_file():
            logger.warning(f"❌ Access denied or file not found: {full_path}")
            raise HTTPException(status_code=404, detail="File not found or access denied")

        media_type, _ = mimetypes.guess_type(full_path)
        media_type = media_type or "application/octet-stream"

        headers = {"Content-Disposition": f"inline; filename*=utf-8''{quote(full_path.name)}"}

        return FileResponse(path=str(full_path), media_type=media_type, headers=headers)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ Error serving upload file: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


app.include_router(router, prefix="/api/v1")

logger.info(f"📁 File service mounted: /api/v1/files/output -> {OUTPUT_DIR}")
logger.info(f"📁 File service mounted: /api/v1/files/upload -> {UPLOAD_DIR}")

if __name__ == "__main__":
    # 从环境变量读取端口，默认为18657
    api_port = int(os.getenv("API_PORT", "18657"))

    logger.info("🚀 Starting MinerU Tianshu API Server...")
    logger.info(f"📖 API Documentation: http://localhost:{api_port}/docs")

    uvicorn.run(app, host="0.0.0.0", port=api_port, log_level="info")
