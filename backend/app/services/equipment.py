"""装备管理领域服务。

装备管理按购置兑付回执核对哪件实物可以审批配备：
已随购置流程实物退回库房的装备（physical_returned=True）不能再审批配备，
即使装备单据仍停留在「待审批」。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class EquipmentService(BaseModuleService):
    MODULE = "equipment"
    ENTITY = "装备"
    OPERATION_TERM = "审批配备"
    LIST_FIELDS = ["装备名称", "型号规格", "配备人员", "领用日期", "归还日期", "维护周期", "装备状态", "备注说明"]
    REQUIRED_FIELDS = ["装备名称", "型号规格", "配备人员"]
    STATUS_ORDER = ["草稿", "待审批", "已配备", "已报废"]
    ACTION_RULES = {"审批配备": "已配备", "维修送检": "草稿", "报废处理": "已报废"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "审批配备" and entry.get("physical_returned"):
            return (
                None,
                f"装备「{entry.get('装备名称')}」已实物退回库房（退回回执 "
                f"{entry.get('return_receipt_no', '—')}），不能再审批配备",
            )
        return super().run_action(entry_id, action)

    def mark_purchase_returned(
        self, entry_id: int, return_receipt_no: str
    ) -> tuple[dict[str, Any] | None, str]:
        """购置兑付流程登记实物退回后，同步把装备置为不可配备状态。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("physical_returned"):
            return entry, f"装备「{entry.get('装备名称')}」退回状态已登记，不重复记账"
        entry["physical_returned"] = True
        entry["return_receipt_no"] = return_receipt_no
        entry["装备状态"] = "已退货入库"
        entry["abnormal"] = True
        return entry, f"装备「{entry.get('装备名称')}」已标记实物退回，审批配备将被拦截"
