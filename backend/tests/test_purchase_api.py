"""购置兑付流程 API 集成测试。

按业务原场景编排：两台各 8 万设备、财务已送出 16 万付款确认、柜台尚未兑付时
退回 B 机。覆盖撤回改付路径（种子单 FUND-2026-004）与沿用原付款路径（新建单）。
"""
from __future__ import annotations

from fastapi.testclient import TestClient


class TestWithdrawPathOnSeededSettlement:
    """在预置的 FUND-2026-004（id=4）上走撤回 → 重送 → 兑付 → 结算。"""

    def test_withdraw_resend_receipt_close(self, client: TestClient):
        entry_id = 4

        # 刷新原单：能查到已送出的 16 万确认号且柜台尚在待兑付
        resp = client.get(f"/api/funding/{entry_id}/purchase/settlement")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        summary = body["entry"]["settlement_summary"]
        assert summary["active_confirm_no"] == "PAY-4-001"
        assert summary["signed_count"] == 2

        # 暂扣柜台回信期间先查实：结果仍是待兑付
        resp = client.get(f"/api/funding/{entry_id}/purchase/payments/PAY-4-001")
        assert "已受理待兑付" in resp.json()["message"]

        # 仓管把 B 机（equipment_id=5）退回库房，并同步装备管理记录 id=5
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/returns",
            json={"equipment_id": 5, "return_receipt_no": "RET-B-001",
                  "equipment_record_id": 5},
        )
        assert resp.status_code == 200 and resp.json()["ok"] is True

        # 装备管理尝试配备实际退货的 B 机：被拦截
        resp = client.post("/api/equipment/5/actions", json={"action": "审批配备"})
        body = resp.json()
        assert body["ok"] is False and "不能再审批配备" in body["message"]

        # 重复提交同一设备的退回回执：只记一次
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/returns",
            json={"equipment_id": 5, "return_receipt_no": "RET-B-002"},
        )
        body = resp.json()
        assert body["ok"] is True and "不重复记账" in body["message"]
        assert body["entry"]["settlement_summary"]["returned_count"] == 1

        # 柜台实际兑付前请求撤回 16 万原指令
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/payments/withdraw",
            json={"confirm_no": "PAY-4-001"},
        )
        body = resp.json()
        assert body["ok"] is True and "失效" in body["message"]
        voucher_no = body["entry"]["purchase_ledger"]["instructions"][0]["withdraw_voucher_no"]

        # 已撤回的 16 万迟到兑付：柜台作废，不能再次兑付
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/payments/receipt",
            json={"confirm_no": "PAY-4-001", "receipt_no": "LATE-RCPT"},
        )
        body = resp.json()
        assert body["ok"] is True and "已作废" in body["message"]
        assert body["entry"]["settlement_summary"]["paid_amount"] == 0.0

        # 凭撤回凭据重送：只剩 A 机 8 万
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/payments/resend",
            json={"withdraw_voucher_no": voucher_no},
        )
        body = resp.json()
        assert body["ok"] is True
        new_confirm = body["entry"]["purchase_ledger"]["instructions"][-1]["confirm_no"]
        assert body["entry"]["settlement_summary"]["payable_amount"] == 8.0

        # 柜台兑付 8 万并返回购置兑付回执
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/payments/receipt",
            json={"confirm_no": new_confirm, "receipt_no": "RCPT-A-001"},
        )
        body = resp.json()
        assert body["ok"] is True and "购置兑付回执" in body["message"]
        assert body["entry"]["settlement_summary"]["paid_amount"] == 8.0
        assert body["entry"]["settlement_summary"]["pending_gap"] == 0.0

        # 月末对账与结算关闭
        resp = client.post(f"/api/funding/{entry_id}/purchase/reconcile")
        assert "账实一致" in resp.json()["message"]
        resp = client.post(f"/api/funding/{entry_id}/purchase/close")
        body = resp.json()
        assert body["ok"] is True and body["entry"]["status"] == "已结算"

        # 通用资源接口仍可读取该资金单及其台账
        resp = client.get(f"/api/funding/{entry_id}")
        assert resp.json()["settlement_summary"]["paid_amount"] == 8.0


class TestKeepOriginalPaymentPath:
    """新建资金单：先实付 16 万，回执回来后 B 机退清，登记 8 万应收退货款。"""

    def _create_entry(self, client: TestClient) -> int:
        resp = client.post(
            "/api/funding",
            json={"values": {"资金编号": "FUND-API-01", "资金来源": "测试", "拨付金额": 16.0}},
        )
        entry_id = int(resp.json()["entry"]["id"])
        for equipment_id, name in ((301, "A机"), (302, "B机")):
            client.post(
                f"/api/funding/{entry_id}/purchase/equipments",
                json={"equipment_id": equipment_id, "name": name, "amount": 8.0},
            )
        return entry_id

    def test_paid_then_refund_receivable_and_reconcile(self, client: TestClient):
        entry_id = self._create_entry(client)

        resp = client.post(f"/api/funding/{entry_id}/purchase/payments/confirm")
        confirm_no = resp.json()["entry"]["purchase_ledger"]["instructions"][-1]["confirm_no"]

        # 两台均在签收状态时柜台实付 16 万
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/payments/receipt",
            json={"confirm_no": confirm_no, "receipt_no": "RCPT-16-API"},
        )
        assert resp.json()["ok"] is True

        # 回执回来后 B 机退清
        client.post(
            f"/api/funding/{entry_id}/purchase/returns",
            json={"equipment_id": 302, "return_receipt_no": "RET-API-302"},
        )

        # 凭实付回执登记 B 机 8 万应收退货款
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/refund-receivables",
            json={"equipment_id": 302, "paid_receipt_no": "RCPT-16-API"},
        )
        body = resp.json()
        assert body["ok"] is True
        assert body["entry"]["settlement_summary"]["receivable_amount"] == 8.0

        # 月末对账：柜台实付 16 万与应付 8 万 + 应收 8 万一致
        resp = client.post(f"/api/funding/{entry_id}/purchase/reconcile")
        body = resp.json()
        assert "账实一致" in body["message"]

        # 月末追收到账，冲回 B 机 8 万
        resp = client.post(
            f"/api/funding/{entry_id}/purchase/refund-receivables/recover",
            json={"equipment_id": 302},
        )
        body = resp.json()
        assert body["ok"] is True and "已追收到账并冲回" in body["message"]
        assert body["entry"]["settlement_summary"]["recovered_amount"] == 8.0
        resp = client.post(f"/api/funding/{entry_id}/purchase/reconcile")
        assert resp.json()["entry"]["purchase_ledger"]["reconciliations"][-1][
            "outstanding_receivable"
        ] == 0.0

        resp = client.post(f"/api/funding/{entry_id}/purchase/close")
        assert resp.json()["entry"]["status"] == "已结算"

    def test_settle_with_unrecorded_gap_rejected(self, client: TestClient):
        entry_id = self._create_entry(client)
        resp = client.post(f"/api/funding/{entry_id}/purchase/payments/confirm")
        confirm_no = resp.json()["entry"]["purchase_ledger"]["instructions"][-1]["confirm_no"]
        client.post(
            f"/api/funding/{entry_id}/purchase/payments/receipt",
            json={"confirm_no": confirm_no, "receipt_no": "RCPT-16-GAP"},
        )
        client.post(
            f"/api/funding/{entry_id}/purchase/returns",
            json={"equipment_id": 302, "return_receipt_no": "RET-GAP"},
        )
        # 未登记应收退货款即尝试结算关闭：无记录平账被拦截
        resp = client.post(f"/api/funding/{entry_id}/purchase/close")
        body = resp.json()
        assert body["ok"] is False and "无记录平账" in body["message"]

        # 通用资源动作入口的「结算关闭」同样不能绕过守卫
        resp = client.post(f"/api/funding/{entry_id}/actions", json={"action": "结算关闭"})
        body = resp.json()
        assert body["ok"] is False and "无记录平账" in body["message"]
