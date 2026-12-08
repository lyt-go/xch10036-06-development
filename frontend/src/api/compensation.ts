/** 位移补偿复核工作台 API：材料核对、复核受理、温度更正、报告审核入口与签发比较。 */
import { request } from './client'

export type ScopeReason = { code: string; detail: string }

export type MaterialBrief = {
  module?: string
  id: number
  记录编号: string
  对应桥梁?: string
  测点编号?: string
  传感器编号?: string
  测点位置?: string
  记录时间?: string
  '温度值℃'?: number | null
  温标?: string
  数据来源?: string
  来源类型?: string
  原温标?: string
  来源凭证?: string
  水平位移?: string
  水平位移mm?: number | null
  采集时间?: string
  screen?: { ok: boolean; reasons: ScopeReason[] }
}

export type Materials = {
  point_code: string
  bridge_name: string
  window_start: string
  window_end: string
  displacement_records: MaterialBrief[]
  displacement_excluded: MaterialBrief[]
  temperature_records: MaterialBrief[]
  temperature_excluded: MaterialBrief[]
}

export type Review = Record<string, any>

export type Correction = Record<string, any>

export type MaterialCheck = {
  report_id: number
  report_no: string
  report_status: string
  linked: boolean
  publishable: boolean | null
  state: string
  reasons: string[]
  review: Record<string, any> | null
  eligibility?: Record<string, any>
  existing_issuance_assessment?: Record<string, any> | null
}

export type QueueItem = {
  report_id: number
  报告编号: string
  对应桥梁: string
  报告类型: string
  评估等级: string
  编制人: string
  状态: string
  补偿复核编号: string
  material_state: string
  publishable: boolean | null
  reasons: string[]
  latest_legal_review_no: string | null
}

async function compRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const data: any = await response.json().catch(() => ({}))
  if (!response.ok || data?.ok === false) {
    const reasons: string = Array.isArray(data?.reasons)
      ? data.reasons.map((r: ScopeReason) => r.detail).join('；')
      : ''
    throw new Error(`${data?.message || `接口返回 ${response.status}`}${reasons ? `（${reasons}）` : ''}`)
  }
  return data as T
}

function post(path: string, body: Record<string, unknown> = {}) {
  return compRequest<Record<string, any>>(path, { method: 'POST', body: JSON.stringify(body) })
}

export function fetchPoints(): Promise<{ ok: boolean; points: Array<Record<string, any>> }> {
  return compRequest('/api/compensation/points')
}

export function fetchMaterials(pointCode: string, start: string, end: string, bridge?: string) {
  const q = new URLSearchParams({ point_code: pointCode, window_start: start, window_end: end })
  if (bridge) q.set('bridge_name', bridge)
  return compRequest<{ ok: boolean; materials: Materials }>(`/api/compensation/materials?${q}`)
}

export function fetchReviews(pointCode?: string) {
  const q = new URLSearchParams()
  if (pointCode) q.set('point_code', pointCode)
  const suffix = q.toString() ? `?${q}` : ''
  return compRequest<{ ok: boolean; items: Review[]; total: number }>(`/api/compensation/reviews${suffix}`)
}

export function createReview(body: Record<string, unknown>) {
  return post('/api/compensation/reviews', body)
}

export function completeReview(reviewId: number) {
  return post(`/api/compensation/reviews/${reviewId}/complete`)
}

export function reviewPublishability(reviewId: number) {
  return compRequest<{ ok: boolean; eligibility: Record<string, any> }>(
    `/api/compensation/reviews/${reviewId}/publishability`,
  )
}

export function createCorrectedRound(reviewId: number) {
  return post(`/api/compensation/reviews/${reviewId}/new-round`)
}

export function createReportForReview(reviewId: number, body: Record<string, unknown> = {}) {
  return post(`/api/compensation/reviews/${reviewId}/reports`, body)
}

export function submitCorrection(body: Record<string, unknown>) {
  return post('/api/compensation/corrections', body)
}

export function fetchReportQueue(bridge?: string) {
  const q = new URLSearchParams()
  if (bridge) q.set('bridge_name', bridge)
  const suffix = q.toString() ? `?${q}` : ''
  return compRequest<{ ok: boolean; items: QueueItem[]; total: number }>(
    `/api/compensation/report-queue${suffix}`,
  )
}

export function materialCheck(reportId: number) {
  return compRequest<{ ok: boolean; check: MaterialCheck }>(
    `/api/compensation/reports/${reportId}/material-check`,
  )
}

export function recordIssuance(reportId: number, actor = '审批员') {
  return post(`/api/compensation/reports/${reportId}/issue`, { actor })
}

export function relinkReport(reportId: number, reviewId: number) {
  return post(`/api/compensation/reports/${reportId}/relink`, { review_id: reviewId })
}

export function compareIssuances(firstReportId: number, correctedReportId: number) {
  const q = new URLSearchParams({
    first_report_id: String(firstReportId),
    corrected_report_id: String(correctedReportId),
  })
  return compRequest<{ ok: boolean; comparison: Record<string, any> }>(
    `/api/compensation/compare?${q}`,
  )
}
