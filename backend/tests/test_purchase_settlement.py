"""购置资金单兑付流程测试。

场景来自业务要求：同一笔购置两台设备各 8 万元，仓管提交验收后又退回其中一台，
财务已按两份签收送出 16 万付款确认，柜台尚未兑付。覆盖：

1. 撤回路径：柜台受理撤回 → 凭撤回凭据改付 A 机 8 万 → 回执 → 结算；
2. 沿用原付款路径：柜台实付 16 万 → 凭实付回执登记 B 机 8 万应收退货款 → 月末追收；
3. 守卫：未收货不能兑付、迟到兑付作废、重复退回只记一次、退货装备不能配备、
   无记录平账被拦截、原结算可重开查实实付与差额。
"""
from __future__ import annotations

import pytest

from app.services.funding import (
    INSTR_CREATED,
    INSTR_PAID,
    INSTR_REVOKED_PAID,
    INSTR_WITHDRAWN,
    FundingService,
)
from app.store import store


@pytest.fixture
def service() -> FundingService:
    return FundingService()


@pytest.fixture
def new_entry(service: FundingService) -> dict:
    """新建一笔购置资金单，并登记 A/B 两台各 8 万的签收设备。"""
    entry, _ = service.create_entry(
        {"资金编号": "FUND-TEST", "资金来源": "测试资金", "拨付金额": 16.0}
    )
    entry_id = int(entry["id"])
    service.register_equipment(entry_id, equipment_id=101, name="A机", amount=8.0)
    service.register_equipment(entry_id, equipment_id=102, name="B机", amount=8.0)
    return entry


def _ledger(entry: dict) -> dict:
    return entry["purchase_ledger"]


class TestWithdrawThenResend:
    """路径一：柜台兑付前撤回 16 万，凭撤回凭据改付 A 机 8 万。"""

    def test_full_withdraw_resend_and_settle(self, service, new_entry):
        entry_id = int(new_entry["id"])

        # 财务按两份签收送出 16 万付款确认，柜台受理尚未兑付
        entry, msg = service.confirm_payment(entry_id)
        assert entry is not None
        assert entry["status"] == "待兑付"
        instr = _ledger(entry)["instructions"][-1]
        confirm_no = instr["confirm_no"]
        assert instr["status"] == INSTR_CREATED
        assert instr["amount"] == 16.0

        # 未收到回执时可重新进入原结算查实，结果仍是待兑付
        entry, msg = service.query_instruction(entry_id, confirm_no)
        assert INSTR_CREATED in msg

        # 仓管把 B 机退回库房
        entry, msg = service.submit_return(entry_id, 102, "RET-102-1")
        assert "已登记实物退回" in msg
        assert entry["settlement_summary"]["returned_count"] == 1
        assert entry["settlement_summary"]["payable_amount"] == 8.0

        # 财务在实际兑付前凭原确认号请求撤回，柜台返回撤回凭据并使原指令失效
        entry, msg = service.withdraw_payment(entry_id, confirm_no)
        assert entry is not None
        withdrawn = _ledger(entry)["instructions"][-1]
        assert withdrawn["status"] == INSTR_WITHDRAWN
        voucher_no = withdrawn["withdraw_voucher_no"]
        assert voucher_no and "凭据" in msg and "失效" in msg

        # 已撤回的 16 万指令即使迟到兑付也不能再次兑付：柜台作废且不付款
        entry, msg = service.settle_payment(entry_id, confirm_no, "LATE-RECEIPT-1")
        assert "已作废" in msg and "未付款" in msg
        assert _ledger(entry)["instructions"][-1]["status"] == INSTR_REVOKED_PAID
        assert entry["settlement_summary"]["paid_amount"] == 0.0
        # 作废后再次兑付仍被拒绝
        entry, msg = service.settle_payment(entry_id, confirm_no, "LATE-RECEIPT-2")
        assert entry is None

        # 没有撤回凭据不能重送
        entry, msg = service.resend_payment(entry_id, "WD-NOT-EXIST")
        assert entry is None

        # 凭撤回凭据按最新清单重送，只剩 A 机 8 万，B 机不在指令内
        entry, msg = service.resend_payment(entry_id, voucher_no)
        assert entry is not None
        new_instr = _ledger(entry)["instructions"][-1]
        assert new_instr["amount"] == 8.0
        assert new_instr["equipment_ids"] == [101]

        # 柜台兑付返回购置兑付回执
        entry, msg = service.settle_payment(entry_id, new_instr["confirm_no"], "RCPT-A-1")
        assert "购置兑付回执" in msg
        assert new_instr["status"] == INSTR_PAID
        assert entry["settlement_summary"]["paid_amount"] == 8.0
        assert entry["settlement_summary"]["pending_gap"] == 0.0

        # 结算关闭：金额与实际签收/退回清单一致
        entry, msg = service.close_settlement(entry_id)
        assert entry is not None and entry["status"] == "已结算"
        assert "应付 8.0 万" in msg and "实付 8.0 万" in msg

    def test_cannot_confirm_second_payment_while_pending(self, service, new_entry):
        entry_id = int(new_entry["id"])
        service.confirm_payment(entry_id)
        entry, msg = service.confirm_payment(entry_id)
        assert entry is None and "待兑付" in msg


class TestKeepOriginalPayment:
    """路径二：沿用两台签收时送出的原付款，实付后登记 B 机应收退货款。"""

    def test_paid_then_register_refund_receivable(self, service, new_entry):
        entry_id = int(new_entry["id"])
        entry, _ = service.confirm_payment(entry_id)
        confirm_no = _ledger(entry)["instructions"][-1]["confirm_no"]

        # B 机退回，但财务不撤回，柜台按原指令实付 16 万并返回回执
        service.submit_return(entry_id, 102, "RET-102-2")
        entry, msg = service.settle_payment(entry_id, confirm_no, "RCPT-16-1")
        # 指令金额 16 万与当前清单应付 8 万不一致，未实际收货设备不能兑付
        assert entry is None and "不能办成兑付" in msg

        # 退回发生在兑付之后：重新登记一台未退回即兑付的场景由路径一覆盖；
        # 本路径要求实付时清单仍为两台，即先兑付后补退回
        # —— 重建一笔资金单模拟「先实付 16 万、回执回来后 B 机才退清」
        entry2, _ = service.create_entry(
            {"资金编号": "FUND-TEST-2", "资金来源": "测试资金", "拨付金额": 16.0}
        )
        eid2 = int(entry2["id"])
        service.register_equipment(eid2, equipment_id=201, name="A机", amount=8.0)
        service.register_equipment(eid2, equipment_id=202, name="B机", amount=8.0)
        entry2, _ = service.confirm_payment(eid2)
        confirm2 = _ledger(entry2)["instructions"][-1]["confirm_no"]
        entry2, msg = service.settle_payment(eid2, confirm2, "RCPT-16-2")
        assert entry2 is not None and "实付 16.0 万" in msg

        # 回执回来后 B 机实物退清
        entry2, _ = service.submit_return(eid2, 202, "RET-202-1")

        # 财务拿实付回执登记 B 机 8 万应收退货款
        entry2, msg = service.register_refund_receivable(eid2, 202, "RCPT-16-2")
        assert entry2 is not None and "应收退货款 8.0 万" in msg
        assert entry2["settlement_summary"]["receivable_amount"] == 8.0
        assert entry2["settlement_summary"]["pending_gap"] == 0.0

        # 重复登记被拒绝
        entry2, msg = service.register_refund_receivable(eid2, 202, "RCPT-16-2")
        assert entry2 is None and "不能重复登记" in msg
        # 虚假回执不能登记
        entry2, msg = service.register_refund_receivable(eid2, 202, "FAKE-RCPT")
        assert entry2 is None

        # 月末对账：柜台实付 16 万 = 应付 8 万 + 应收退货款 8 万，账实一致
        entry2, msg = service.month_end_reconcile(eid2)
        assert "账实一致" in msg
        record = _ledger(entry2)["reconciliations"][-1]
        assert record["paid_total"] == 16.0
        assert record["outstanding_receivable"] == 8.0
        assert record["consistent"] is True

        # 月末追收到账，冲回 B 机 8 万购置款
        entry2, msg = service.recover_refund_receivable(eid2, 202)
        assert "已追收到账并冲回" in msg
        assert entry2["settlement_summary"]["recovered_amount"] == 8.0
        entry2, _ = service.month_end_reconcile(eid2)
        assert _ledger(entry2)["reconciliations"][-1]["outstanding_receivable"] == 0.0
        # 重复冲回被拒绝
        entry2, msg = service.recover_refund_receivable(eid2, 202)
        assert entry2 is None and "不能重复冲回" in msg

        # 结算关闭
        entry2, msg = service.close_settlement(eid2)
        assert entry2 is not None and entry2["status"] == "已结算"

    def test_no_record_write_off_blocked(self, service, new_entry):
        """实物未退清且未登记应收/未撤回时，不能做无记录平账。"""
        entry_id = int(new_entry["id"])
        entry, _ = service.confirm_payment(entry_id)
        confirm_no = _ledger(entry)["instructions"][-1]["confirm_no"]
        # 先实付 16 万（两台均在签收状态）
        entry, _ = service.settle_payment(entry_id, confirm_no, "RCPT-16-3")
        # 随后 B 机退回，但不登记应收退货款
        entry, _ = service.submit_return(entry_id, 102, "RET-102-3")
        entry, msg = service.close_settlement(entry_id)
        assert entry is None and "无记录平账" in msg


class TestGuardsAndIdempotency:
    def test_duplicate_return_receipt_only_recorded_once(self, service, new_entry):
        entry_id = int(new_entry["id"])
        entry, first = service.submit_return(entry_id, 102, "RET-DUP-1")
        entry, second = service.submit_return(entry_id, 102, "RET-DUP-2")
        assert "不重复记账" in second
        item = next(i for i in _ledger(entry)["equipments"] if i["equipment_id"] == 102)
        assert item["return_receipt_no"] == "RET-DUP-1"
        assert entry["settlement_summary"]["returned_count"] == 1

    def test_return_unknown_equipment_rejected(self, service, new_entry):
        entry_id = int(new_entry["id"])
        entry, msg = service.submit_return(entry_id, 999, "RET-X")
        assert entry is None and "不在该购置资金单清单内" in msg

    def test_withdraw_after_paid_rejected(self, service, new_entry):
        entry_id = int(new_entry["id"])
        entry, _ = service.confirm_payment(entry_id)
        confirm_no = _ledger(entry)["instructions"][-1]["confirm_no"]
        entry, _ = service.settle_payment(entry_id, confirm_no, "RCPT-X")
        entry, msg = service.withdraw_payment(entry_id, confirm_no)
        assert entry is None and "已实际兑付" in msg

    def test_reopen_settlement_shows_paid_and_gap(self, service, new_entry):
        entry_id = int(new_entry["id"])
        entry, _ = service.confirm_payment(entry_id)
        confirm_no = _ledger(entry)["instructions"][-1]["confirm_no"]
        entry, _ = service.settle_payment(entry_id, confirm_no, "RCPT-OPEN")
        entry, _ = service.submit_return(entry_id, 102, "RET-OPEN")
        # 重开原结算：能看到实际已付 16 万、待处理差额 8 万
        entry, msg = service.settlement_detail(entry_id)
        summary = entry["settlement_summary"]
        assert summary["paid_amount"] == 16.0
        assert summary["payable_amount"] == 8.0
        assert summary["pending_gap"] == 8.0
        # 原始购置凭证与审计轨迹仍可查
        assert len(_ledger(entry)["audit_trail"]) >= 4
        assert len(_ledger(entry)["equipments"]) == 2

    def test_no_equipment_no_payment(self, service):
        entry, _ = service.create_entry(
            {"资金编号": "FUND-EMPTY", "资金来源": "测试资金", "拨付金额": 1.0}
        )
        result, msg = service.confirm_payment(int(entry["id"]))
        assert result is None and "没有实际签收" in msg


class TestEquipmentAllocationGuard:
    def _create_equipment(self) -> int:
        from app.services.equipment import EquipmentService

        equip_service = EquipmentService()
        entry, _ = equip_service.create_entry(
            {"装备名称": "测试装备", "型号规格": "TEST-X", "配备人员": "测试员"}
        )
        return int(entry["id"])

    def test_returned_equipment_cannot_be_allocated(self):
        from app.services.equipment import EquipmentService

        equip_service = EquipmentService()
        returned_id = self._create_equipment()
        entry, msg = equip_service.mark_purchase_returned(returned_id, "RET-TEST-1")
        assert entry is not None and entry["physical_returned"] is True
        result, msg = equip_service.run_action(returned_id, "审批配备")
        assert result is None and "不能再审批配备" in msg

        # 另一台未退回的装备仍可正常审批配备
        normal_id = self._create_equipment()
        result, msg = equip_service.run_action(normal_id, "审批配备")
        assert result is not None and result["status"] == "已配备"

    def test_mark_returned_is_idempotent(self):
        from app.services.equipment import EquipmentService

        equip_service = EquipmentService()
        equipment_id = self._create_equipment()
        entry, _ = equip_service.mark_purchase_returned(equipment_id, "RET-TEST-2")
        entry, second = equip_service.mark_purchase_returned(equipment_id, "RET-TEST-2-AGAIN")
        assert "不重复记账" in second
        assert entry["return_receipt_no"] == "RET-TEST-2"
