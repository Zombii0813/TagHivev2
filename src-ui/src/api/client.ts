import axios, { AxiosInstance, AxiosRequestConfig } from 'axios'
import { getApiBaseUrl, resolveApiBaseUrl, getSessionToken } from './baseUrl'

declare module 'axios' {
  interface AxiosRequestConfig {
    /** 没有响应时也允许原样重发一次。只给用 POST 传查询条件的只读接口（搜索、计数等）用。 */
    retryOnNetworkError?: boolean
  }
}

/**
 * 删除请求的超时。项目超出回收站容量时，系统会弹窗询问是否永久删除，
 * 后端要等用户作答才返回；超时太短会让界面报「失败」，而文件随后其实被删了。
 */
export const DELETE_TIMEOUT_MS = 10 * 60 * 1000

/** 标签包导出、导入的超时：封面和照片随包走，图多时要写几个 GB。 */
export const PACK_TIMEOUT_MS = 60 * 60 * 1000

// 没有响应时可以安全重发的请求方法：重复执行不会改变结果
const IDEMPOTENT_METHODS = new Set(['get', 'head', 'options'])

interface RetryCandidate {
  config?: { method?: string; retryOnNetworkError?: boolean }
  response?: { status?: number }
}

/**
 * 判断一次失败的请求能否原样重发一次。
 *
 * - 401：请求在鉴权阶段就被拒绝，服务端没有执行它，任何方法都可以换上新凭据重发。
 * - 没有响应（超时、连接断开）：请求可能已经在服务端执行（复制、移动、导入等
 *   在后端线程里会照常跑完），只有幂等的读请求、以及显式标为只读的 POST 查询
 *   （retryOnNetworkError）才能重发，写请求重发会执行两遍。
 */
export function shouldRetry(error: RetryCandidate): boolean {
  if (error.response) return error.response.status === 401
  if (error.config?.retryOnNetworkError) return true
  const method = (error.config?.method || 'get').toLowerCase()
  return IDEMPOTENT_METHODS.has(method)
}

/**
 * 写操作失败时给用户看的说明。
 *
 * 优先用后端的 detail（例如「这次导入正在提交，请等待完成」）。没有响应时写请求
 * 不会被重发，但后端可能仍在执行，要提醒用户先刷新确认，不要重复操作。
 *
 * @param error axios 抛出的错误
 * @param fallback 有响应但没有 detail 时的说明，例如「移动失败」
 */
export function writeErrorMessage(error: unknown, fallback: string): string {
  const failure = error as { response?: { data?: { detail?: unknown } } } | null
  if (failure && typeof failure === 'object' && !failure.response) {
    return `${fallback}：请求没有得到响应，操作可能仍在后台进行，请稍后刷新确认，不要重复操作`
  }
  const detail = failure?.response?.data?.detail
  return typeof detail === 'string' && detail ? detail : fallback
}

class ApiClient {
  private client: AxiosInstance

  constructor() {
    this.client = axios.create({
      baseURL: getApiBaseUrl(),
      timeout: 30000,
      headers: {
        'Content-Type': 'application/json',
      },
    })

    // 请求拦截器：每次请求都从 baseUrl 模块取最新值，
    // 避免 ApiClient 在 baseURL 解析完成前实例化导致使用空串/旧值
    this.client.interceptors.request.use(
      async (config) => {
        await resolveApiBaseUrl()
        config.headers.Authorization = `Bearer ${getSessionToken()}`
        config.baseURL = getApiBaseUrl()
        return config
      },
      (error) => {
        return Promise.reject(error)
      }
    )

    // 响应拦截器
    this.client.interceptors.response.use(
      (response) => response.data,
      async (error) => {
        if (error.config && !error.config._retried && shouldRetry(error)) {
          error.config._retried = true
          await resolveApiBaseUrl(true)
          return this.client.request(error.config)
        }
        if (error.config && !error.response) {
          // 写请求没有响应时不重发，但要刷新会话（sidecar 可能已重启），让后续请求能恢复
          void resolveApiBaseUrl(true).catch(() => {})
        }
        console.error('API Error:', error)
        return Promise.reject(error)
      }
    )
  }

  async get<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
    return this.client.get(url, config)
  }

  async post<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
    return this.client.post(url, data, config)
  }

  async put<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
    return this.client.put(url, data, config)
  }

  async delete<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
    return this.client.delete(url, config)
  }
}

export const apiClient = new ApiClient()
