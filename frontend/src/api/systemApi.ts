/**
 * 系统配置 API
 */

import type {
  SystemConfigResponse,
  SystemConfigUpdateRequest,
  EnginesResponse,
} from './types'
import apiClient from './client'

/** 单个模型状态 */
export interface ModelStatusItem {
  ready: boolean
  name: string
  cache_hint: string
  message: string
  path?: string
  required?: boolean
}

/** 单个下载源探测结果 */
export interface ModelSourceProbe {
  id: string
  label: string
  endpoint: string
  ok: boolean
  latency_ms: number | null
  error?: string | null
}

/** 下载源决策（配置值 / 推荐源 / HF 官方与镜像中较快的 endpoint） */
export interface ModelDownloadSourceInfo {
  configured: string
  selected: string
  selected_label?: string
  recommended?: string | null
  hf_source?: string | null
  hf_endpoint?: string
  hf_latency_ms?: number | null
  reason: string
  results: ModelSourceProbe[]
}

/** 跨平台预下载命令（后端按服务器平台生成） */
export interface ModelDownloadCommand {
  id: string
  label: string
  platform: string
  command: string
  fallback: string
  note: string
}

/** 模型状态接口响应 */
export interface ModelsStatusResponse {
  success: boolean
  models: Record<string, ModelStatusItem>
  catalog: Array<{
    key: string
    name: string
    required: boolean
    auto_download: boolean
    description: string
  }>
  any_ready: boolean
  any_missing: boolean
  first_use_tip: string
  /** 项目内模型缓存根目录 */
  models_offline_root?: string
  /** 当前下载源与各候选源测速结果 */
  download_source?: ModelDownloadSourceInfo
  /** 服务器运行平台：win32 / darwin / linux */
  server_platform?: string
  /** 各平台预下载命令列表 */
  download_commands?: ModelDownloadCommand[]
  timestamp: string
}

export interface ModelSourcesResponse {
  success: boolean
  download_source: ModelDownloadSourceInfo
  error?: string | null
  timestamp?: string
}

export interface ModelPreloadStartResponse {
  success: boolean
  message: string
  output_dir: string
  models?: string
  force: boolean
  source?: string
  started_at: string
}

export interface ModelPreloadStatusResponse {
  success: boolean
  running: boolean
  started_at: string | null
  finished_at: string | null
  success_flag: boolean | null
  return_code: number | null
  error: string | null
  output_dir: string | null
  source?: string | null
  logs: string[]
}

/**
 * 获取模型就绪状态（用于首次使用提示与模型检测）
 */
export async function getModelsStatus(): Promise<ModelsStatusResponse> {
  const response = await apiClient.get<ModelsStatusResponse>('/api/v1/models/status')
  return response.data
}

/**
 * 探测 ModelScope / HuggingFace / HF-Mirror 下载源（可强制重新测速）
 */
export async function getModelSources(force: boolean = false): Promise<ModelSourcesResponse> {
  const response = await apiClient.get<ModelSourcesResponse>('/api/v1/models/sources', {
    params: { force },
  })
  return response.data
}

/**
 * 启动模型预下载（后台任务）
 */
export async function startModelPreload(
  outputDir?: string,
  models?: string,
  force: boolean = false,
  source?: string
): Promise<ModelPreloadStartResponse> {
  const response = await apiClient.post<ModelPreloadStartResponse>('/api/v1/models/preload/start', null, {
    params: {
      output_dir: outputDir,
      models,
      force,
      source,
    },
  })
  return response.data
}

/**
 * 获取模型预下载状态
 */
export async function getModelPreloadStatus(): Promise<ModelPreloadStatusResponse> {
  const response = await apiClient.get<ModelPreloadStatusResponse>('/api/v1/models/preload/status')
  return response.data
}

/**
 * 获取引擎信息（可用引擎列表 + 运行环境版本信息）
 */
export async function getEnginesInfo(): Promise<EnginesResponse> {
  const response = await apiClient.get('/api/v1/engines')
  return response.data
}

/**
 * 获取系统配置（公开接口）
 */
export async function getSystemConfig(): Promise<SystemConfigResponse> {
  const response = await apiClient.get('/api/v1/auth/system/config')
  return response.data
}

/**
 * 更新系统配置（管理员）
 */
export async function updateSystemConfig(
  config: SystemConfigUpdateRequest
): Promise<SystemConfigResponse> {
  const response = await apiClient.post('/api/v1/auth/system/config', config)
  return response.data
}

/**
 * 上传系统 Logo（管理员）
 */
export async function uploadSystemLogo(
  file: File
): Promise<{ success: boolean; logo_url: string; message: string }> {
  const formData = new FormData()
  formData.append('file', file)

  const response = await apiClient.post('/api/v1/auth/system/logo/upload', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  })
  return response.data
}
