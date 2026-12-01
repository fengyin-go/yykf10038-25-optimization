"""资金使用领域服务。

在通用资源骨架之外，承载「购置资金单办理装备采购兑付」的完整业务：

- 仓管提交装备签收/退货清单，财务据此确认付款并向付款柜台送出指令；
- 柜台实际兑付前，财务可凭原确认号请求撤回，柜台受理后返回撤回凭据，
  原指令立即失效，迟到兑付也不能再次生效；
- 财务凭撤回凭据按最新签收/退回清单重送指令，柜台兑付后返回购置兑付回执；
- 未实际收货（已退货）的设备不能办成兑付，结算金额始终与清单一致；
- 若沿用未撤回的原付款，财务凭实付回执把退货部分登记为应收退货款，供月末追收；
- 同一设备的退还回执重复提交只记一次；
- 任何时候都能重新打开原结算查看实际已付与待处理差额；
- 实物未退清不能做无记录平账，原始购置凭证与已对账金额全程留痕。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


# 付款指令在柜台的生命周期
INSTR_CREATED = "已受理待兑付"      # 柜台已收原指令，尚未兑付
INSTR_WITHDRAWN = "已撤回"          # 柜台受理撤回，指令失效
INSTR_PAID = "已兑付"               # 柜台已实际兑付，返回实付回执
INSTR_REVOKED_PAID = "兑付已作废"   # 失效指令迟到兑付，被柜台作废且不付款


class FundingService(BaseModuleService):
    MODULE = "funding"
    ENTITY = "资金单"
    OPERATION_TERM = "确认使用"
    LIST_FIELDS = ["资金编号", "资金来源", "拨付金额", "使用项目", "拨付日期", "结余情况", "资金状态", "备注说明"]
    REQUIRED_FIELDS = ["资金编号", "资金来源", "拨付金额"]
    # 「待兑付」为购置兑付流程的中间状态：付款已确认送出，柜台尚未兑付，结算未关闭
    STATUS_ORDER = ["草稿", "待确认", "已拨付", "待兑付", "已结算"]
    ACTION_RULES = {"确认使用": "已拨付", "冻结资金": "草稿", "结算关闭": "已结算"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 通用资源路由上的「结算关闭」必须走带守卫的购置结算逻辑，
        # 不能绕过清单核对与无记录平账拦截。
        if action == "结算关闭":
            return self.close_settlement(entry_id)
        return super().run_action(entry_id, action)

    # ------------------------------------------------------------------
    # 购置兑付台账（内存态，与资金单同生命周期）
    # ------------------------------------------------------------------
    def _ledger(self, entry: dict[str, Any]) -> dict[str, Any]:
        ledger = entry.get("purchase_ledger")
        if not isinstance(ledger, dict):
            ledger = {
                "equipments": [],          # 购置设备清单：签收/退回/回执状态
                "instructions": [],        # 付款柜台指令流水
                "receipts": [],            # 购置兑付回执（实付凭据）
                "refund_receivables": [],  # 应收退货款（沿用原付款路径）
                "reconciliations": [],     # 月末对账记录
                "audit_trail": [],         # 全部业务动作留痕
            }
            entry["purchase_ledger"] = ledger
        return ledger

    def _log(self, entry: dict[str, Any], action: str, detail: str) -> None:
        self._ledger(entry)["audit_trail"].append({"action": action, "detail": detail})

    def _find_equipment(self, ledger: dict[str, Any], equipment_id: int) -> dict[str, Any] | None:
        for item in ledger["equipments"]:
            if int(item.get("equipment_id")) == int(equipment_id):
                return item
        return None

    def _find_instruction(self, ledger: dict[str, Any], confirm_no: str) -> dict[str, Any] | None:
        for instr in ledger["instructions"]:
            if instr.get("confirm_no") == confirm_no:
                return instr
        return None

    def _signed_items(self, ledger: dict[str, Any]) -> list[dict[str, Any]]:
        """当前清单中实际签收且未退回的设备。"""
        return [
            item for item in ledger["equipments"]
            if item.get("signed") and not item.get("returned")
        ]

    def _returned_items(self, ledger: dict[str, Any]) -> list[dict[str, Any]]:
        return [item for item in ledger["equipments"] if item.get("returned")]

    def _amount(self, items: list[dict[str, Any]]) -> float:
        return round(sum(float(item.get("amount", 0)) for item in items), 2)

    def _active_instruction(self, ledger: dict[str, Any]) -> dict[str, Any] | None:
        """当前仍可能被柜台兑付的有效指令（已受理待兑付）。"""
        for instr in reversed(ledger["instructions"]):
            if instr.get("status") == INSTR_CREATED:
                return instr
        return None

    def _paid_total(self, ledger: dict[str, Any]) -> float:
        """柜台实际已兑付金额（作废的迟到兑付不计）。"""
        return round(
            sum(
                float(instr.get("amount", 0))
                for instr in ledger["instructions"]
                if instr.get("status") == INSTR_PAID
            ),
            2,
        )

    def _receivable_total(self, ledger: dict[str, Any]) -> float:
        return round(
            sum(float(item.get("amount", 0)) for item in ledger["refund_receivables"]),
            2,
        )

    # ------------------------------------------------------------------
    # 清单维护：装备签收、实物退回（幂等）
    # ------------------------------------------------------------------
    def register_equipment(
        self,
        entry_id: int,
        equipment_id: int,
        name: str,
        amount: float,
        *,
        signed: bool = True,
        returned: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if float(amount) <= 0:
            return None, "设备金额必须大于 0"
        ledger = self._ledger(entry)
        item = self._find_equipment(ledger, equipment_id)
        if item is None:
            item = {
                "equipment_id": int(equipment_id),
                "name": name,
                "amount": round(float(amount), 2),
                "signed": bool(signed),
                "returned": bool(returned),
                "return_receipt_no": None,
                "settled": False,
            }
            ledger["equipments"].append(item)
            self._log(entry, "登记装备", f"装备 {name}（{amount} 万）签收={signed} 退回={returned}")
        else:
            item["signed"] = bool(signed)
            if returned:
                item["returned"] = True
            self._log(entry, "更新装备清单", f"装备 {name} 签收={signed} 退回={item['returned']}")
        self._refresh_summary(entry)
        return entry, f"装备「{name}」已纳入购置清单"

    def submit_return(
        self, entry_id: int, equipment_id: int, return_receipt_no: str
    ) -> tuple[dict[str, Any] | None, str]:
        """仓管提交实物退回。同一设备的退还回执重复提交只记一次。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        item = self._find_equipment(ledger, equipment_id)
        if item is None:
            return None, f"设备 {equipment_id} 不在该购置资金单清单内，无法登记退回"
        if item.get("returned"):
            # 幂等：重复提交不重复记账，仅返回既有回执号
            self._log(entry, "退回回执重复提交", f"装备 {item['name']} 退回已登记，忽略重复回执 {return_receipt_no}")
            return entry, f"装备「{item['name']}」退回已登记（回执 {item.get('return_receipt_no')}），不重复记账"
        item["returned"] = True
        item["return_receipt_no"] = return_receipt_no
        item["settled"] = False
        self._log(entry, "登记实物退回", f"装备 {item['name']} 退回库房，退回回执 {return_receipt_no}")
        self._refresh_summary(entry)
        return entry, f"装备「{item['name']}」已登记实物退回，不能再配备"

    # ------------------------------------------------------------------
    # 付款柜台：确认送出、查实、撤回、重送、兑付回执
    # ------------------------------------------------------------------
    def confirm_payment(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """财务按当前实际签收且未退回的清单，向付款柜台送出付款确认指令。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        items = self._signed_items(ledger)
        if not items:
            return None, "当前没有实际签收且未退回的设备，不能送出付款确认"
        active = self._active_instruction(ledger)
        if active is not None:
            return None, (
                f"确认号 {active['confirm_no']} 的付款指令仍在柜台待兑付，"
                "请先查实结果或办理撤回，不能重复送出"
            )
        amount = self._amount(items)
        confirm_no = f"PAY-{entry_id}-{len(ledger['instructions']) + 1:03d}"
        instr = {
            "confirm_no": confirm_no,
            "status": INSTR_CREATED,
            "amount": amount,
            "equipment_ids": [item["equipment_id"] for item in items],
            "withdraw_voucher_no": None,
            "paid_receipt_no": None,
        }
        ledger["instructions"].append(instr)
        entry["status"] = "待兑付"
        entry["pending"] = True
        self._log(entry, "送出付款确认", f"确认号 {confirm_no}，金额 {amount} 万，柜台已受理待兑付")
        self._refresh_summary(entry)
        return entry, f"付款确认 {confirm_no} 已送出，柜台受理 {amount} 万，等待兑付"

    def query_instruction(self, entry_id: int, confirm_no: str) -> tuple[dict[str, Any] | None, str]:
        """没有收到回执时，重新进入原结算查实柜台结果。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        instr = self._find_instruction(ledger, confirm_no)
        if instr is None:
            return None, f"确认号 {confirm_no} 在本结算单中不存在"
        self._log(entry, "查实柜台结果", f"确认号 {confirm_no} 当前状态：{instr['status']}")
        return entry, f"确认号 {confirm_no} 柜台状态为「{instr['status']}」"

    def withdraw_payment(self, entry_id: int, confirm_no: str) -> tuple[dict[str, Any] | None, str]:
        """柜台实际兑付前，财务凭原确认号请求撤回；受理后返回撤回凭据并使原指令失效。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        instr = self._find_instruction(ledger, confirm_no)
        if instr is None:
            return None, f"确认号 {confirm_no} 在本结算单中不存在"
        if instr["status"] == INSTR_WITHDRAWN:
            return None, f"确认号 {confirm_no} 已撤回（凭据 {instr['withdraw_voucher_no']}），原指令已失效"
        if instr["status"] == INSTR_PAID:
            return None, f"确认号 {confirm_no} 柜台已实际兑付，不能撤回，应按实付回执登记应收退货款"
        if instr["status"] == INSTR_REVOKED_PAID:
            return None, f"确认号 {confirm_no} 为失效后迟到兑付，柜台已作废，无需撤回"
        voucher_no = f"WD-{entry_id}-{len(ledger['instructions']):03d}"
        instr["status"] = INSTR_WITHDRAWN
        instr["withdraw_voucher_no"] = voucher_no
        self._log(
            entry,
            "柜台受理撤回",
            f"确认号 {confirm_no} 失效，撤回凭据 {voucher_no}，原指令金额 {instr['amount']} 万",
        )
        self._refresh_summary(entry)
        return entry, f"柜台已受理撤回，凭据 {voucher_no}，原指令 {confirm_no} 即时失效"

    def resend_payment(self, entry_id: int, withdraw_voucher_no: str) -> tuple[dict[str, Any] | None, str]:
        """凭撤回凭据按最新签收/退回清单重送付款；未实际收货的设备不会进入指令。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        # 撤回凭据一经柜台签发即持续有效：即使该指令后来出现迟到兑付并被作废，
        # 凭据本身仍然成立，可据此重送新指令。
        withdrawn = [
            instr for instr in ledger["instructions"]
            if instr.get("withdraw_voucher_no") == withdraw_voucher_no
            and instr.get("status") in (INSTR_WITHDRAWN, INSTR_REVOKED_PAID)
        ]
        if not withdrawn:
            return None, f"撤回凭据 {withdraw_voucher_no} 不存在或未生效，不能据此重送付款"
        if self._active_instruction(ledger) is not None:
            return None, "仍有付款指令在柜台待兑付，请先查实或撤回"
        items = self._signed_items(ledger)
        if not items:
            return None, "当前没有实际签收且未退回的设备，无可兑付金额"
        amount = self._amount(items)
        confirm_no = f"PAY-{entry_id}-{len(ledger['instructions']) + 1:03d}"
        instr = {
            "confirm_no": confirm_no,
            "status": INSTR_CREATED,
            "amount": amount,
            "equipment_ids": [item["equipment_id"] for item in items],
            "withdraw_voucher_no": None,
            "paid_receipt_no": None,
            "based_on_voucher": withdraw_voucher_no,
        }
        ledger["instructions"].append(instr)
        entry["status"] = "待兑付"
        entry["pending"] = True
        self._log(
            entry,
            "凭撤回凭据重送付款",
            f"凭据 {withdraw_voucher_no} → 新确认号 {confirm_no}，金额 {amount} 万",
        )
        self._refresh_summary(entry)
        return entry, f"已凭撤回凭据重送付款 {confirm_no}，柜台受理 {amount} 万"

    def settle_payment(
        self, entry_id: int, confirm_no: str, receipt_no: str
    ) -> tuple[dict[str, Any] | None, str]:
        """柜台兑付后返回购置兑付回执；已失效指令的迟到兑付一律作废、不付款。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        instr = self._find_instruction(ledger, confirm_no)
        if instr is None:
            return None, f"确认号 {confirm_no} 在本结算单中不存在"
        if instr["status"] == INSTR_PAID:
            return None, f"确认号 {confirm_no} 已兑付（回执 {instr['paid_receipt_no']}），不能重复兑付"
        if instr["status"] == INSTR_WITHDRAWN:
            # 已撤回的 16 万即使迟到也不能再次兑付：柜台作废该笔兑付
            instr["status"] = INSTR_REVOKED_PAID
            instr["revoked_receipt_no"] = receipt_no
            self._log(
                entry,
                "迟到兑付作废",
                f"确认号 {confirm_no} 早已撤回，柜台对迟到兑付凭据 {receipt_no} 作作废处理，未付款",
            )
            self._refresh_summary(entry)
            return entry, f"确认号 {confirm_no} 已撤回，迟到兑付凭据 {receipt_no} 已作废，柜台未付款"
        if instr["status"] == INSTR_REVOKED_PAID:
            return None, f"确认号 {confirm_no} 的兑付已作废，不能再次兑付"
        if any(r.get("receipt_no") == receipt_no for r in ledger["receipts"]):
            return None, f"兑付回执 {receipt_no} 已登记，不能重复使用"

        # 正常兑付：金额必须与当前实际签收且未退回的清单一致
        items = self._signed_items(ledger)
        expected = self._amount(items)
        if round(float(instr["amount"]), 2) != expected:
            return None, (
                f"指令金额 {instr['amount']} 万与当前实际签收清单 {expected} 万不一致，"
                "未实际收货的设备不能办成兑付"
            )
        instr["status"] = INSTR_PAID
        instr["paid_receipt_no"] = receipt_no
        receipt = {
            "receipt_no": receipt_no,
            "confirm_no": confirm_no,
            "amount": expected,
            "equipment_ids": [item["equipment_id"] for item in items],
        }
        ledger["receipts"].append(receipt)
        for item in items:
            item["settled"] = True
        self._log(entry, "柜台兑付回执", f"回执 {receipt_no}，确认号 {confirm_no}，实付 {expected} 万")
        self._refresh_summary(entry)
        return entry, f"柜台已兑付，购置兑付回执 {receipt_no}，实付 {expected} 万"

    # ------------------------------------------------------------------
    # 沿用原付款：凭实付回执登记应收退货款
    # ------------------------------------------------------------------
    def register_refund_receivable(
        self, entry_id: int, equipment_id: int, paid_receipt_no: str
    ) -> tuple[dict[str, Any] | None, str]:
        """未撤回原付款且柜台已实付时，把退货设备金额登记为月末追收的应收退货款。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        item = self._find_equipment(ledger, equipment_id)
        if item is None:
            return None, f"设备 {equipment_id} 不在该购置资金单清单内"
        if not item.get("returned"):
            return None, f"装备「{item['name']}」未发生实物退回，不能登记应收退货款"
        paid_instructions = [
            instr for instr in ledger["instructions"] if instr.get("status") == INSTR_PAID
        ]
        if not any(
            paid_receipt_no == instr.get("paid_receipt_no") for instr in paid_instructions
        ):
            return None, f"实付回执 {paid_receipt_no} 不存在，不能凭空虚记应收退货款"
        for receivable in ledger["refund_receivables"]:
            if int(receivable["equipment_id"]) == int(equipment_id):
                return None, f"装备「{item['name']}」的应收退货款已登记，不能重复登记"
        receivable = {
            "equipment_id": int(equipment_id),
            "name": item["name"],
            "amount": round(float(item["amount"]), 2),
            "paid_receipt_no": paid_receipt_no,
            "recovered": False,
        }
        ledger["refund_receivables"].append(receivable)
        item["settled"] = True
        self._log(
            entry,
            "登记应收退货款",
            f"装备 {item['name']} {item['amount']} 万，依据实付回执 {paid_receipt_no}，月末追收",
        )
        self._refresh_summary(entry)
        return entry, f"已登记「{item['name']}」应收退货款 {item['amount']} 万，纳入月末追收"

    def recover_refund_receivable(
        self, entry_id: int, equipment_id: int
    ) -> tuple[dict[str, Any] | None, str]:
        """月末追收到账后冲回该笔退货购置款。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        for receivable in ledger["refund_receivables"]:
            if int(receivable["equipment_id"]) == int(equipment_id):
                if receivable.get("recovered"):
                    return None, f"装备「{receivable['name']}」的退货款已冲回，不能重复冲回"
                receivable["recovered"] = True
                self._log(
                    entry,
                    "退货款追收冲回",
                    f"装备 {receivable['name']} {receivable['amount']} 万已追回，购置款冲回",
                )
                self._refresh_summary(entry)
                return entry, f"「{receivable['name']}」退货款 {receivable['amount']} 万已追收到账并冲回"
        return None, f"设备 {equipment_id} 没有登记应收退货款，无可冲回款项"

    # ------------------------------------------------------------------
    # 结算关闭、月末对账、原结算重开查询
    # ------------------------------------------------------------------
    def close_settlement(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """结算关闭：金额必须与实际签收/退回清单一致；实物未退清且无记录不得平账。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        if self._active_instruction(ledger) is not None:
            return None, "柜台仍有付款指令待兑付，须先取得兑付回执或完成撤回，才能结算关闭"
        signed = self._signed_items(ledger)
        returned = self._returned_items(ledger)
        payable = self._amount(signed)
        paid = self._paid_total(ledger)
        receivable = self._receivable_total(ledger)

        # 未实际收货的设备不能办成兑付：实付只能覆盖实际签收未退回的设备
        if paid > payable + 1e-9:
            overflow = round(paid - payable, 2)
            if receivable + 1e-9 < overflow:
                return None, (
                    f"实付 {paid} 万超出应付 {payable} 万，差额 {overflow} 万"
                    "未登记应收退货款，实物未退清不能做无记录平账"
                )
        # 退回设备必须有去向：随撤回失效（含撤回后迟到兑付被作废）或登记应收退货款
        for item in returned:
            covered = any(
                item["equipment_id"] in instr.get("equipment_ids", [])
                and instr.get("status") in (INSTR_WITHDRAWN, INSTR_REVOKED_PAID)
                for instr in ledger["instructions"]
            ) or any(
                int(r["equipment_id"]) == item["equipment_id"]
                for r in ledger["refund_receivables"]
            )
            if not covered:
                return None, f"退回装备「{item['name']}」既未随指令撤回也未登记应收退货款，不能平账"
        # 待处理差额必须清零
        if abs(self._pending_gap(ledger)) > 1e-9:
            return None, f"仍有待处理差额 {self._pending_gap(ledger)} 万，不能结算关闭"

        entry["status"] = "已结算"
        entry["pending"] = False
        summary = self._refresh_summary(entry)
        self._log(entry, "结算关闭", f"应付 {payable} 万，实付 {paid} 万，应收退货款 {receivable} 万")
        return entry, (
            f"结算已关闭：实际签收 {len(signed)} 台、退回 {len(returned)} 台，"
            f"应付 {payable} 万、实付 {paid} 万、应收退货款 {receivable} 万"
        )

    def month_end_reconcile(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """月末对账：核对柜台实付与应收退货款是否一致，沉淀对账记录。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        paid = self._paid_total(ledger)
        receivable = self._receivable_total(ledger)
        outstanding = round(
            sum(float(r["amount"]) for r in ledger["refund_receivables"] if not r.get("recovered")),
            2,
        )
        record = {
                "paid_total": paid,
                "receivable_total": receivable,
                "outstanding_receivable": outstanding,
                "consistent": abs(paid - self._amount(self._signed_items(ledger)) - receivable) <= 1e-9,
            }
        ledger["reconciliations"].append(record)
        self._log(
            entry,
            "月末对账",
            f"柜台实付 {paid} 万，应收退货款 {receivable} 万（未追回 {outstanding} 万）",
        )
        return entry, (
            f"月末对账完成：柜台实付 {paid} 万，应收退货款 {receivable} 万，"
            f"待追回 {outstanding} 万，{'账实一致' if record['consistent'] else '存在差额'}"
        )

    def settlement_detail(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """重新打开原结算：查看实际已付、待处理差额、原始凭证与已对账金额。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ledger = self._ledger(entry)
        summary = self._refresh_summary(entry)
        return entry, "原结算查实完成"

    def _pending_gap(self, ledger: dict[str, Any]) -> float:
        """待处理差额 = 柜台实付 - 实际签收应付 - 已登记应收退货款。"""
        payable = self._amount(self._signed_items(ledger))
        gap = self._paid_total(ledger) - payable - self._receivable_total(ledger)
        return round(gap, 2)

    def _refresh_summary(self, entry: dict[str, Any]) -> dict[str, Any]:
        """把清单、实付、回执、应收、差额汇总到资金单上，供列表与前端直接读取。"""
        ledger = self._ledger(entry)
        signed = self._signed_items(ledger)
        returned = self._returned_items(ledger)
        active = self._active_instruction(ledger)
        summary = {
            "signed_count": len(signed),
            "returned_count": len(returned),
            "payable_amount": self._amount(signed),
            "paid_amount": self._paid_total(ledger),
            "receivable_amount": self._receivable_total(ledger),
            "recovered_amount": round(
                sum(
                    float(r["amount"])
                    for r in ledger["refund_receivables"]
                    if r.get("recovered")
                ),
                2,
            ),
            "pending_gap": self._pending_gap(ledger),
            "active_confirm_no": active["confirm_no"] if active else None,
            "receipt_count": len(ledger["receipts"]),
        }
        entry["settlement_summary"] = summary
        return summary

    def domain_snapshot(self) -> dict[str, Any]:
        snapshot = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        snapshot["purchase"] = {
            "settled": sum(1 for row in rows if row.get("status") == "已结算"),
            "awaiting_payment": sum(1 for row in rows if row.get("status") == "待兑付"),
            "receivable_total": round(
                sum(
                    float(row.get("settlement_summary", {}).get("receivable_amount", 0))
                    for row in rows
                ),
                2,
            ),
        }
        return snapshot
