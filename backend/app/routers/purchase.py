"""购置资金单兑付流程 API。

围绕资金使用模块的购置兑付台账提供专项端点：
装备签收/退回、付款柜台指令（送出/查实/撤回/重送/兑付回执）、
应收退货款、月末对账与结算关闭。
前缀 /api/funding/{entry_id}/purchase，先于通用资源路由注册。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services import service_for
from app.services.equipment import EquipmentService
from app.services.funding import FundingService

router = APIRouter(prefix="/api/funding", tags=["购置兑付"])


class EquipmentPayload(BaseModel):
    equipment_id: int
    name: str
    amount: float
    signed: bool = True
    returned: bool = False


class ReturnPayload(BaseModel):
    equipment_id: int
    return_receipt_no: str
    # 可选：同步到装备管理模块的实物记录
    equipment_record_id: int | None = None


class WithdrawPayload(BaseModel):
    confirm_no: str


class VoucherPayload(BaseModel):
    withdraw_voucher_no: str


class ReceiptPayload(BaseModel):
    confirm_no: str
    receipt_no: str


class RefundPayload(BaseModel):
    equipment_id: int
    paid_receipt_no: str


class EquipmentIdPayload(BaseModel):
    equipment_id: int


def _funding_service() -> FundingService:
    service = service_for("funding")
    assert isinstance(service, FundingService)
    return service


def _result(entry: dict[str, Any] | None, message: str) -> dict[str, Any]:
    return {"ok": entry is not None, "message": message, "entry": entry}


@router.post("/{entry_id}/purchase/equipments")
def register_equipment(entry_id: int, payload: EquipmentPayload) -> dict[str, Any]:
    """仓管提交装备验收签收（或直接登记已退回设备）。"""
    entry, message = _funding_service().register_equipment(
        entry_id,
        payload.equipment_id,
        payload.name,
        payload.amount,
        signed=payload.signed,
        returned=payload.returned,
    )
    return _result(entry, message)


@router.post("/{entry_id}/purchase/returns")
def submit_return(entry_id: int, payload: ReturnPayload) -> dict[str, Any]:
    """仓管把实物退回库房；同步拦截装备管理中的审批配备。"""
    service = _funding_service()
    entry, message = service.submit_return(
        entry_id, payload.equipment_id, payload.return_receipt_no
    )
    if entry is not None and payload.equipment_record_id is not None:
        equip_service = service_for("equipment")
        assert isinstance(equip_service, EquipmentService)
        _, equip_message = equip_service.mark_purchase_returned(
            payload.equipment_record_id, payload.return_receipt_no
        )
        message = f"{message}；{equip_message}"
    return _result(entry, message)


@router.post("/{entry_id}/purchase/payments/confirm")
def confirm_payment(entry_id: int) -> dict[str, Any]:
    """财务按实际签收未退回清单向付款柜台送出付款确认。"""
    entry, message = _funding_service().confirm_payment(entry_id)
    return _result(entry, message)


@router.get("/{entry_id}/purchase/payments/{confirm_no}")
def query_payment(entry_id: int, confirm_no: str) -> dict[str, Any]:
    """未收到回执时重新进入原结算查实柜台结果。"""
    entry, message = _funding_service().query_instruction(entry_id, confirm_no)
    return _result(entry, message)


@router.post("/{entry_id}/purchase/payments/withdraw")
def withdraw_payment(entry_id: int, payload: WithdrawPayload) -> dict[str, Any]:
    """柜台兑付前凭原确认号请求撤回，取得撤回凭据并使原指令失效。"""
    entry, message = _funding_service().withdraw_payment(entry_id, payload.confirm_no)
    return _result(entry, message)


@router.post("/{entry_id}/purchase/payments/resend")
def resend_payment(entry_id: int, payload: VoucherPayload) -> dict[str, Any]:
    """财务凭撤回凭据按最新清单重送付款。"""
    entry, message = _funding_service().resend_payment(entry_id, payload.withdraw_voucher_no)
    return _result(entry, message)


@router.post("/{entry_id}/purchase/payments/receipt")
def payment_receipt(entry_id: int, payload: ReceiptPayload) -> dict[str, Any]:
    """柜台返回购置兑付回执；已撤回指令的迟到兑付将被作废且不付款。"""
    entry, message = _funding_service().settle_payment(
        entry_id, payload.confirm_no, payload.receipt_no
    )
    return _result(entry, message)


@router.post("/{entry_id}/purchase/refund-receivables")
def register_refund(entry_id: int, payload: RefundPayload) -> dict[str, Any]:
    """沿用原付款时，凭实付回执登记退货设备的应收退货款。"""
    entry, message = _funding_service().register_refund_receivable(
        entry_id, payload.equipment_id, payload.paid_receipt_no
    )
    return _result(entry, message)


@router.post("/{entry_id}/purchase/refund-receivables/recover")
def recover_refund(entry_id: int, payload: EquipmentIdPayload) -> dict[str, Any]:
    """月末追收到账后冲回该笔退货购置款。"""
    entry, message = _funding_service().recover_refund_receivable(
        entry_id, payload.equipment_id
    )
    return _result(entry, message)


@router.post("/{entry_id}/purchase/reconcile")
def month_end_reconcile(entry_id: int) -> dict[str, Any]:
    """月末核对柜台实付与应收退货款是否一致。"""
    entry, message = _funding_service().month_end_reconcile(entry_id)
    return _result(entry, message)


@router.get("/{entry_id}/purchase/settlement")
def settlement_detail(entry_id: int) -> dict[str, Any]:
    """重新打开原结算：实际已付、待处理差额、原始凭证与对账记录。"""
    entry, message = _funding_service().settlement_detail(entry_id)
    return _result(entry, message)


@router.post("/{entry_id}/purchase/close")
def close_settlement(entry_id: int) -> dict[str, Any]:
    """结算关闭：金额与签收/退回清单一致，实物未退清不得无记录平账。"""
    entry, message = _funding_service().close_settlement(entry_id)
    return _result(entry, message)
