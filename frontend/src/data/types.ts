/** 纯前端数据层的公共类型：与全栈版后端返回的结构保持一致，换回后端时页面不用改。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  purchase_ledger?: PurchaseLedger
  settlement_summary?: SettlementSummary
  physical_returned?: boolean
  [field: string]: string | number | boolean | object | null | undefined
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow
}

export type PurchaseEquipment = {
  equipment_id: number
  name: string
  amount: number
  signed: boolean
  returned: boolean
  return_receipt_no: string | null
  settled: boolean
}

export type PaymentInstruction = {
  confirm_no: string
  status: string
  amount: number
  equipment_ids: number[]
  withdraw_voucher_no: string | null
  paid_receipt_no: string | null
  based_on_voucher?: string
  revoked_receipt_no?: string
}

export type RefundReceivable = {
  equipment_id: number
  name: string
  amount: number
  paid_receipt_no: string
  recovered: boolean
}

export type SettlementSummary = {
  signed_count: number
  returned_count: number
  payable_amount: number
  paid_amount: number
  receivable_amount: number
  recovered_amount: number
  pending_gap: number
  active_confirm_no: string | null
  receipt_count: number
}

export type PurchaseLedger = {
  equipments: PurchaseEquipment[]
  instructions: PaymentInstruction[]
  receipts: { receipt_no: string; confirm_no: string; amount: number; equipment_ids: number[] }[]
  refund_receivables: RefundReceivable[]
  reconciliations: { paid_total: number; receivable_total: number; outstanding_receivable: number; consistent: boolean }[]
  audit_trail: { action: string; detail: string }[]
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
