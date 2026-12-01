import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// --- 跨模块联动 API ---

export async function loadCrossDashboard(): Promise<any> {
  const response = await request('/api/cross/dashboard')
  if (!response.ok) throw new Error('跨模块看板读取失败')
  return await response.json()
}

export async function loadRouteObservations(routeId: number): Promise<any> {
  const response = await request(`/api/cross/route/${routeId}/observations`)
  if (!response.ok) throw new Error('路线关联观测加载失败')
  return await response.json()
}

export async function loadRouteIllegalClues(routeId: number): Promise<any> {
  const response = await request(`/api/cross/route/${routeId}/illegal-clues`)
  if (!response.ok) throw new Error('路线关联线索加载失败')
  return await response.json()
}

export async function loadReportSummary(reportId: number): Promise<any> {
  const response = await request(`/api/cross/report/${reportId}/summary`)
  if (!response.ok) throw new Error('报告汇总加载失败')
  return await response.json()
}

// --- 购置资金单兑付流程 API ---

async function purchasePost(
  entryId: number,
  path: string,
  body: Record<string, unknown> = {},
): Promise<ActionResult> {
  const response = await request(`/api/funding/${entryId}/purchase${path}`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  if (!response.ok) throw new Error('购置兑付请求失败')
  return await response.json()
}

export function registerPurchaseEquipment(
  entryId: number,
  payload: { equipment_id: number; name: string; amount: number },
): Promise<ActionResult> {
  return purchasePost(entryId, '/equipments', payload)
}

export function submitPurchaseReturn(
  entryId: number,
  payload: { equipment_id: number; return_receipt_no: string; equipment_record_id?: number },
): Promise<ActionResult> {
  return purchasePost(entryId, '/returns', payload)
}

export function confirmPurchasePayment(entryId: number): Promise<ActionResult> {
  return purchasePost(entryId, '/payments/confirm')
}

export function queryPurchasePayment(entryId: number, confirmNo: string): Promise<ActionResult> {
  return request(`/api/funding/${entryId}/purchase/payments/${encodeURIComponent(confirmNo)}`).then((r) => r.json())
}

export function withdrawPurchasePayment(entryId: number, confirmNo: string): Promise<ActionResult> {
  return purchasePost(entryId, '/payments/withdraw', { confirm_no: confirmNo })
}

export function resendPurchasePayment(entryId: number, voucherNo: string): Promise<ActionResult> {
  return purchasePost(entryId, '/payments/resend', { withdraw_voucher_no: voucherNo })
}

export function registerPurchaseReceipt(
  entryId: number,
  payload: { confirm_no: string; receipt_no: string },
): Promise<ActionResult> {
  return purchasePost(entryId, '/payments/receipt', payload)
}

export function registerRefundReceivable(
  entryId: number,
  payload: { equipment_id: number; paid_receipt_no: string },
): Promise<ActionResult> {
  return purchasePost(entryId, '/refund-receivables', payload)
}

export function recoverRefundReceivable(entryId: number, equipmentId: number): Promise<ActionResult> {
  return purchasePost(entryId, '/refund-receivables/recover', { equipment_id: equipmentId })
}

export function monthEndReconcile(entryId: number): Promise<ActionResult> {
  return purchasePost(entryId, '/reconcile')
}

export function closePurchaseSettlement(entryId: number): Promise<ActionResult> {
  return purchasePost(entryId, '/close')
}

export async function getPurchaseSettlement(entryId: number): Promise<ActionResult> {
  const response = await request(`/api/funding/${entryId}/purchase/settlement`)
  if (!response.ok) throw new Error('原结算读取失败')
  return await response.json()
}
