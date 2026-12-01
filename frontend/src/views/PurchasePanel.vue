<template>
  <section class="purchase-panel" data-testid="purchase-panel">
    <header class="panel-head">
      <h4>购置兑付结算 · {{ row['资金编号'] }}</h4>
      <button class="btn ghost" type="button" data-testid="refresh-settlement" @click="reload">
        刷新原单
      </button>
    </header>

    <p v-if="message" class="panel-message" :class="{ error: !lastOk }">{{ message }}</p>

    <!-- 结算金额总览：始终与实际签收/退回清单一致 -->
    <div class="stat-row" v-if="summary">
      <article class="stat-card">
        <span class="stat-label">实际签收（台）</span>
        <strong class="stat-value">{{ summary.signed_count }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已退回（台）</span>
        <strong class="stat-value">{{ summary.returned_count }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">应付金额（万）</span>
        <strong class="stat-value">{{ summary.payable_amount }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">柜台实付（万）</span>
        <strong class="stat-value">{{ summary.paid_amount }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">应收退货款（万）</span>
        <strong class="stat-value">{{ summary.receivable_amount }}</strong>
      </article>
      <article class="stat-card" :class="{ 'stat-warn': summary.pending_gap !== 0 }">
        <span class="stat-label">待处理差额（万）</span>
        <strong class="stat-value">{{ summary.pending_gap }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已冲回退货款（万）</span>
        <strong class="stat-value">{{ summary.recovered_amount }}</strong>
      </article>
    </div>

    <!-- 应收退货款（月末追收、到账冲回） -->
    <template v-if="(ledger?.refund_receivables ?? []).length">
      <h5>应收退货款</h5>
      <table class="data-table compact">
        <thead>
          <tr>
            <th>退货设备</th>
            <th>金额（万）</th>
            <th>实付回执</th>
            <th>追收状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in ledger?.refund_receivables ?? []" :key="item.equipment_id">
            <td>{{ item.name }}</td>
            <td>{{ item.amount }}</td>
            <td>{{ item.paid_receipt_no }}</td>
            <td>{{ item.recovered ? '已追收冲回' : '月末待追收' }}</td>
            <td class="row-actions">
              <button
                v-if="!item.recovered"
                class="link"
                type="button"
                @click="onRecover(item.equipment_id)"
              >
                追收冲回
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </template>

    <!-- 装备签收/退回清单 -->
    <h5>装备签收与退回清单</h5>
    <table class="data-table compact">
      <thead>
        <tr>
          <th>设备</th>
          <th>金额（万）</th>
          <th>签收</th>
          <th>实物退回</th>
          <th>退回回执</th>
          <th>兑付状态</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in ledger?.equipments ?? []" :key="item.equipment_id">
          <td>{{ item.name }}</td>
          <td>{{ item.amount }}</td>
          <td>{{ item.signed ? '是' : '否' }}</td>
          <td>{{ item.returned ? '是' : '否' }}</td>
          <td>{{ item.return_receipt_no ?? '—' }}</td>
          <td>{{ item.settled ? '已办结' : '待处理' }}</td>
        </tr>
      </tbody>
    </table>

    <!-- 登记签收 -->
    <form class="inline-form" @submit.prevent="onRegisterEquipment">
      <h5>登记装备签收</h5>
      <input v-model.number="equipmentForm.equipment_id" placeholder="装备ID" required />
      <input v-model="equipmentForm.name" placeholder="装备名称" required />
      <input v-model.number="equipmentForm.amount" placeholder="金额（万）" type="number" min="0" step="0.01" required />
      <button class="btn" type="submit">登记签收</button>
    </form>

    <!-- 实物退回（同一设备重复提交只记一次） -->
    <form class="inline-form" @submit.prevent="onSubmitReturn">
      <h5>仓管实物退回</h5>
      <input v-model.number="returnForm.equipment_id" placeholder="装备ID" required />
      <input v-model="returnForm.return_receipt_no" placeholder="退回回执号" required />
      <input v-model.number="returnForm.equipment_record_id" placeholder="装备管理记录ID（可选）" type="number" />
      <button class="btn" type="submit">提交退回</button>
    </form>

    <!-- 付款柜台指令流水 -->
    <h5>付款柜台指令</h5>
    <table class="data-table compact">
      <thead>
        <tr>
          <th>确认号</th>
          <th>金额（万）</th>
          <th>柜台状态</th>
          <th>撤回凭据</th>
          <th>兑付回执</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="instr in ledger?.instructions ?? []" :key="instr.confirm_no">
          <td>{{ instr.confirm_no }}</td>
          <td>{{ instr.amount }}</td>
          <td>{{ instr.status }}</td>
          <td>{{ instr.withdraw_voucher_no ?? '—' }}</td>
          <td>{{ instr.paid_receipt_no ?? instr.revoked_receipt_no ?? '—' }}</td>
          <td class="row-actions">
            <button class="link" type="button" @click="onQuery(instr.confirm_no)">查实</button>
            <button
              v-if="instr.status === '已受理待兑付'"
              class="link"
              type="button"
              @click="onWithdraw(instr.confirm_no)"
            >
              请求撤回
            </button>
          </td>
        </tr>
      </tbody>
    </table>

    <div class="action-grid">
      <button class="btn primary" type="button" data-testid="confirm-payment" @click="onConfirmPayment">
        送出付款确认
      </button>
      <form class="inline-form tight" @submit.prevent="onResend">
        <input v-model="voucherNo" placeholder="撤回凭据号" required />
        <button class="btn" type="submit">凭凭据重送付款</button>
      </form>
      <form class="inline-form tight" @submit.prevent="onReceipt">
        <input v-model="receiptForm.confirm_no" placeholder="确认号" required />
        <input v-model="receiptForm.receipt_no" placeholder="兑付回执号" required />
        <button class="btn" type="submit">登记兑付回执</button>
      </form>
      <form class="inline-form tight" @submit.prevent="onRefund">
        <input v-model.number="refundForm.equipment_id" placeholder="退货装备ID" type="number" required />
        <input v-model="refundForm.paid_receipt_no" placeholder="实付回执号" required />
        <button class="btn" type="submit">登记应收退货款</button>
      </form>
      <button class="btn" type="button" @click="onReconcile">月末对账</button>
      <button class="btn primary" type="button" data-testid="close-settlement" @click="onClose">
        结算关闭
      </button>
    </div>

    <!-- 月末对账记录 -->
    <template v-if="(ledger?.reconciliations ?? []).length">
      <h5>月末对账记录</h5>
      <table class="data-table compact">
        <thead>
          <tr>
            <th>柜台实付（万）</th>
            <th>应收退货款（万）</th>
            <th>待追回（万）</th>
            <th>账实核对</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(item, idx) in ledger?.reconciliations ?? []" :key="idx">
            <td>{{ item.paid_total }}</td>
            <td>{{ item.receivable_total }}</td>
            <td>{{ item.outstanding_receivable }}</td>
            <td>{{ item.consistent ? '一致' : '存在差额' }}</td>
          </tr>
        </tbody>
      </table>
    </template>

    <!-- 审计轨迹：原始购置凭证与已对账金额全程留痕 -->
    <h5>业务留痕</h5>
    <ul class="audit-list">
      <li v-for="(log, idx) in ledger?.audit_trail ?? []" :key="idx">
        <strong>{{ log.action }}</strong>：{{ log.detail }}
      </li>
    </ul>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  closePurchaseSettlement,
  confirmPurchasePayment,
  getPurchaseSettlement,
  monthEndReconcile,
  registerPurchaseEquipment,
  registerPurchaseReceipt,
  registerRefundReceivable,
  recoverRefundReceivable,
  resendPurchasePayment,
  submitPurchaseReturn,
  withdrawPurchasePayment,
  queryPurchasePayment,
} from '@/api/backend-service'
import type { ActionResult, EntryRow, PurchaseLedger, SettlementSummary } from '@/data/types'

const props = defineProps<{ row: EntryRow }>()
const emit = defineEmits<{ (event: 'changed'): void }>()

const ledger = ref<PurchaseLedger | undefined>()
const summary = ref<SettlementSummary | undefined>()
const message = ref('')
const lastOk = ref(true)

const equipmentForm = ref({ equipment_id: undefined as number | undefined, name: '', amount: undefined as number | undefined })
const returnForm = ref({ equipment_id: undefined as number | undefined, return_receipt_no: '', equipment_record_id: undefined as number | undefined })
const voucherNo = ref('')
const receiptForm = ref({ confirm_no: '', receipt_no: '' })
const refundForm = ref({ equipment_id: undefined as number | undefined, paid_receipt_no: '' })

const entryId = computed(() => Number(props.row.id))

async function apply(result: ActionResult) {
  lastOk.value = result.ok
  message.value = result.message
  if (result.ok && result.entry) {
    ledger.value = result.entry.purchase_ledger
    summary.value = result.entry.settlement_summary
    emit('changed')
  }
}

async function reload() {
  try {
    const result = await getPurchaseSettlement(entryId.value)
    ledger.value = result.entry?.purchase_ledger
    summary.value = result.entry?.settlement_summary
    message.value = result.message
    lastOk.value = result.ok
  } catch (error) {
    message.value = error instanceof Error ? error.message : '原结算读取失败'
    lastOk.value = false
  }
}

async function onRegisterEquipment() {
  if (equipmentForm.value.equipment_id == null || equipmentForm.value.amount == null) return
  await apply(
    await registerPurchaseEquipment(entryId.value, {
      equipment_id: equipmentForm.value.equipment_id,
      name: equipmentForm.value.name,
      amount: equipmentForm.value.amount,
    }),
  )
  equipmentForm.value = { equipment_id: undefined, name: '', amount: undefined }
}

async function onSubmitReturn() {
  if (returnForm.value.equipment_id == null) return
  await apply(
    await submitPurchaseReturn(entryId.value, {
      equipment_id: returnForm.value.equipment_id,
      return_receipt_no: returnForm.value.return_receipt_no,
      equipment_record_id: returnForm.value.equipment_record_id,
    }),
  )
  returnForm.value = { equipment_id: undefined, return_receipt_no: '', equipment_record_id: undefined }
}

async function onConfirmPayment() {
  await apply(await confirmPurchasePayment(entryId.value))
}

async function onQuery(confirmNo: string) {
  await apply(await queryPurchasePayment(entryId.value, confirmNo))
}

async function onWithdraw(confirmNo: string) {
  await apply(await withdrawPurchasePayment(entryId.value, confirmNo))
}

async function onResend() {
  if (!voucherNo.value) return
  await apply(await resendPurchasePayment(entryId.value, voucherNo.value))
  voucherNo.value = ''
}

async function onReceipt() {
  if (!receiptForm.value.confirm_no || !receiptForm.value.receipt_no) return
  await apply(await registerPurchaseReceipt(entryId.value, { ...receiptForm.value }))
  receiptForm.value = { confirm_no: '', receipt_no: '' }
}

async function onRefund() {
  if (refundForm.value.equipment_id == null) return
  await apply(
    await registerRefundReceivable(entryId.value, {
      equipment_id: refundForm.value.equipment_id,
      paid_receipt_no: refundForm.value.paid_receipt_no,
    }),
  )
  refundForm.value = { equipment_id: undefined, paid_receipt_no: '' }
}

async function onReconcile() {
  await apply(await monthEndReconcile(entryId.value))
}

async function onRecover(equipmentId: number) {
  await apply(await recoverRefundReceivable(entryId.value, equipmentId))
}

async function onClose() {
  await apply(await closePurchaseSettlement(entryId.value))
}

onMounted(reload)
</script>
