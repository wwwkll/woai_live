export type Row = Record<string, any>
export type Api = (path: string, method?: string, data?: any, key?: string) => Promise<any>

export class ApiError extends Error {
  constructor(message: string, public status = 0) { super(message); this.name = 'ApiError' }
}

export function errorMessage(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map(d => `${(d.loc || []).slice(1).join('.')} ${d.msg || ''}`.trim()).join('；')
  return detail ? JSON.stringify(detail) : '后台返回了未说明的错误'
}

/** 写请求仅在鉴权拒绝后刷新令牌重发一次；网络结果未知时不重发。 */
export function createApiClient() {
  let token = ''
  async function connected(path: string, init?: RequestInit) {
    try { return await fetch(path, init) }
    catch { throw new ApiError('无法连接本机后台，操作结果尚未确认。当前输入已保留，请恢复连接后核对。') }
  }
  async function parse(result: Response) {
    let value: any
    try { value = await result.json() }
    catch { throw new ApiError('后台返回非JSON结果，请核对服务状态；写入结果尚未确认。') }
    if (!result.ok) throw new ApiError(
      errorMessage(value.detail ?? value.runtime_error ?? value.error?.message), result.status)
    return value
  }
  async function authFetch(path: string, init: RequestInit = {}) {
    const send = () => { const headers = new Headers(init.headers); headers.set('x-control-token', token); return connected(path, { ...init, headers }) }
    let result = await send()
    if (result.status === 401 || result.status === 403) {
      const boot = await parse(await connected('/api/bootstrap'))
      token = boot.token
      result = await send()
    }
    return result
  }
  const api: Api = async (path, method = 'GET', data, key) => {
    const form = data instanceof FormData
    const value = await parse(await authFetch('/api' + path, {
      method, headers: { ...(!form && data !== undefined ? { 'Content-Type': 'application/json' } : {}), ...(key ? { 'Idempotency-Key': key } : {}) },
      body: data === undefined ? undefined : form ? data : JSON.stringify(data),
    }))
    if (path === '/bootstrap') token = value.token
    return value
  }
  return { api, authFetch }
}
