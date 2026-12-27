from odoo import api, models
from odoo.exceptions import UserError


class RewindGuardrailRegistry:
    """Extensible registry of ERP domain guardrails (L1 & L2 Enterprise protection)."""

    _handlers = {}

    @classmethod
    def register(cls, model_name):
        def decorator(fn):
            cls._handlers.setdefault(model_name, []).append(fn)
            return fn

        return decorator

    @classmethod
    def evaluate(cls, env, model_name, record, operation, field_name=None, old_val=None, new_val=None):
        cfg = env["rewind.model.config"].get_model_config(model_name)
        if cfg and cfg.get("guardrail_policy") == "block":
            return {
                "level": "blocked",
                "code": "CONFIG_BLOCKED",
                "message": env._("Model %s is configured with 'Block All Restores' policy.", model_name),
                "compensation_type": False,
            }

        verdicts = []
        for handler in cls._handlers.get(model_name, []):
            res = handler(env, record, operation, field_name, old_val, new_val)
            if res:
                verdicts.append(res)

        # Universal Generic Enterprise Lock Guardrail (applies to ANY Odoo or 3rd-party model!)
        if record and record.exists():
            if getattr(record, "inalterable_hash", False) and (
                operation == "create" or field_name == "inalterable_hash"
            ):
                verdicts.append(
                    {
                        "level": "blocked",
                        "code": "UNIVERSAL_INALTERABLE_HASH_LOCK",
                        "message": env._(
                            "BLOCKED: Record %s is cryptographically sealed by Odoo's inalterable_hash legal lock.",
                            record.display_name,
                        ),
                        "compensation_type": False,
                    }
                )
            elif field_name == "posted_before" and getattr(record, "posted_before", False) and not old_val:
                verdicts.append(
                    {
                        "level": "blocked",
                        "code": "UNIVERSAL_POSTED_BEFORE_LOCK",
                        "message": env._(
                            "BLOCKED: Reverting 'posted_before' on %s would violate legal audit-trail immutability.",
                            record.display_name,
                        ),
                        "compensation_type": False,
                    }
                )

        if not verdicts:
            return {"level": "safe", "code": "OK", "message": "", "compensation_type": False}

        priority = {"blocked": 4, "compensation_required": 3, "warning": 2, "safe": 1}
        verdicts.sort(key=lambda v: priority.get(v["level"], 0), reverse=True)
        top = verdicts[0]
        if cfg and cfg.get("guardrail_policy") == "warn" and top["level"] in ("blocked", "compensation_required"):
            top = {**top, "level": "warning"}
        return top


@RewindGuardrailRegistry.register("account.move")
def _guardrail_account_move(env, record, operation, field_name, old_val, new_val):
    """L1 + L2 Accounting Guardrail: protects posted entries, posted_before audit locks,
    and Paid / Partially Reconciled invoices/entries."""
    if not record or not record.exists():
        return None
    is_posted = getattr(record, "state", None) == "posted"
    was_posted = bool(getattr(record, "posted_before", False))
    payment_state = getattr(record, "payment_state", False)
    has_reconciliation = payment_state in ("paid", "in_payment", "partial") or (
        "line_ids" in record._fields and any(getattr(l, "reconciled", False) for l in record.line_ids)
    )

    if is_posted and has_reconciliation:
        return {
            "level": "compensation_required",
            "code": "ACCOUNT_PAID_RECONCILED",
            "message": env._(
                "BLOCKED: Invoice/Entry %(name)s is already reconciled/paid (payment_state=%(ps)s). "
                "Raw revert would break bank/payment reconciliation. Issue a Credit Note / Reversal instead.",
                name=record.display_name,
                ps=payment_state or "reconciled",
            ),
            "compensation_type": "account_move_reversal",
        }

    if operation == "create" and (is_posted or was_posted):
        return {
            "level": "compensation_required",
            "code": "ACCOUNT_POSTED_DELETE",
            "message": env._(
                "Cannot delete posted accounting entry %s. Fiscal audit rules require a Credit Note / Reversal.",
                record.display_name,
            ),
            "compensation_type": "account_move_reversal",
        }

    if field_name == "posted_before" and was_posted and not old_val:
        return {
            "level": "blocked",
            "code": "ACCOUNT_POSTED_BEFORE_WIPE",
            "message": env._(
                "BLOCKED: Reverting 'posted_before' on %s would destroy Odoo's legal fiscal audit-trail lock.",
                record.display_name,
            ),
            "compensation_type": "account_move_reversal",
        }

    if field_name == "state" and is_posted and old_val != "posted":
        return {
            "level": "compensation_required",
            "code": "ACCOUNT_POSTED_RAW_DRAFT",
            "message": env._(
                "BLOCKED: Raw revert of posted invoice/entry %s to '%s' corrupts fiscal sequencing. Use guided Credit Note / Reversal compensation instead.",
                record.display_name,
                old_val,
            ),
            "compensation_type": "account_move_reversal",
        }

    if is_posted and field_name in ("invoice_date", "date", "name", "partner_id", "currency_id", "inalterable_hash"):
        return {
            "level": "compensation_required",
            "code": "ACCOUNT_POSTED_MUTATION",
            "message": env._(
                "Cannot raw-modify '%s' on posted entry %s. Create a Credit Note / Reversal instead.",
                field_name,
                record.display_name,
            ),
            "compensation_type": "account_move_reversal",
        }
    return None


@RewindGuardrailRegistry.register("account.move.line")
def _guardrail_account_move_line(env, record, operation, field_name, old_val, new_val):
    if not record or not record.exists():
        return None
    if getattr(record, "reconciled", False):
        return {
            "level": "compensation_required",
            "code": "ACCOUNT_LINE_RECONCILED",
            "message": env._(
                "BLOCKED: Journal item %s is reconciled with a payment. Unreconcile or issue a Credit Note.",
                record.display_name,
            ),
            "compensation_type": "account_move_reversal",
        }
    move = getattr(record, "move_id", None)
    if move and getattr(move, "state", None) == "posted":
        return {
            "level": "compensation_required",
            "code": "ACCOUNT_LINE_POSTED",
            "message": env._(
                "Cannot raw-revert journal item on posted entry %s. Use Credit Note / Reversal.",
                move.display_name,
            ),
            "compensation_type": "account_move_reversal",
        }
    return None


@RewindGuardrailRegistry.register("account.payment")
def _guardrail_account_payment(env, record, operation, field_name, old_val, new_val):
    """L2 Payment Guardrail: prevents raw state/amount corruption on posted/paid payments."""
    if not record or not record.exists():
        return None
    state = getattr(record, "state", None)
    if state and state not in ("draft", "canceled", "cancelled"):
        return {
            "level": "compensation_required",
            "code": "ACCOUNT_PAYMENT_ACTIVE",
            "message": env._(
                "BLOCKED: Payment %(name)s is in state '%(st)s'. Raw revert would corrupt bank journal & reconciliations. Use guided Payment Cancellation/Reset compensation.",
                name=record.display_name,
                st=state,
            ),
            "compensation_type": "account_payment_cancel",
        }
    return None


@RewindGuardrailRegistry.register("stock.picking")
def _guardrail_stock_picking(env, record, operation, field_name, old_val, new_val):
    """L1 + L2 Inventory Guardrail: protects Done transfers and detects Lot/Serial traceability."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "done":
        lots = (
            record.move_line_ids.mapped("lot_id.name")
            if "move_line_ids" in record._fields
            else []
        )
        if lots:
            return {
                "level": "compensation_required",
                "code": "STOCK_PICKING_DONE_WITH_LOTS",
                "message": env._(
                    "BLOCKED: Validated transfer %(name)s tracked Lots/Serials [%(lots)s]. "
                    "Raw revert would corrupt lot traceability. Use guided Stock Return (preserves exact Lots/Serials).",
                    name=record.display_name,
                    lots=", ".join(sorted(set(lots))[:5]),
                ),
                "compensation_type": "stock_return_picking",
            }
        return {
            "level": "compensation_required",
            "code": "STOCK_PICKING_DONE",
            "message": env._(
                "BLOCKED: Transfer %s is already Done. Raw revert would reopen Validate and risk double stock deduction. Use guided Stock Return compensation instead.",
                record.display_name,
            ),
            "compensation_type": "stock_return_picking",
        }
    return None


@RewindGuardrailRegistry.register("stock.move")
def _guardrail_stock_move(env, record, operation, field_name, old_val, new_val):
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "done":
        lots = record.move_line_ids.mapped("lot_id.name") if "move_line_ids" in record._fields else []
        lot_note = f" (Lots/Serials: {', '.join(sorted(set(lots))[:5])})" if lots else ""
        return {
            "level": "compensation_required",
            "code": "STOCK_MOVE_DONE_WITH_LOTS" if lots else "STOCK_MOVE_DONE",
            "message": env._(
                "BLOCKED: Stock move %(name)s%(lots)s is Done. Raw write to '%(f)s' would desynchronize stock.quant inventory. Use guided Stock Return compensation instead.",
                name=record.display_name,
                lots=lot_note,
                f=field_name or operation,
            ),
            "compensation_type": "stock_return_picking",
        }
    return None


@RewindGuardrailRegistry.register("purchase.order")
def _guardrail_purchase_order(env, record, operation, field_name, old_val, new_val):
    """L2 Purchase Guardrail: blocks raw revert on locked POs or POs with Done receipts / Posted vendor bills."""
    if not record or not record.exists():
        return None
    state = getattr(record, "state", None)
    done_picks = record.picking_ids.filtered(lambda p: p.state == "done") if "picking_ids" in record._fields else []
    posted_bills = record.invoice_ids.filtered(lambda m: m.state == "posted") if "invoice_ids" in record._fields else []

    if done_picks and (operation == "create" or field_name in ("state", "partner_id", "currency_id")):
        return {
            "level": "compensation_required",
            "code": "PURCHASE_RECEIPT_DONE",
            "message": env._(
                "BLOCKED: Purchase Order %(po)s already has received transfer(s) [%(p)s]. Return the received goods first.",
                po=record.display_name,
                p=", ".join(done_picks.mapped("name")),
            ),
            "compensation_type": "stock_return_picking",
        }
    if posted_bills and (operation == "create" or field_name in ("state", "partner_id", "currency_id")):
        return {
            "level": "compensation_required",
            "code": "PURCHASE_BILL_POSTED",
            "message": env._(
                "BLOCKED: Purchase Order %(po)s has posted Vendor Bill(s) [%(b)s]. Reverse the vendor bill first.",
                po=record.display_name,
                b=", ".join(posted_bills.mapped("name")),
            ),
            "compensation_type": "account_move_reversal",
        }
    if state == "done" and (operation == "create" or field_name == "state"):
        return {
            "level": "blocked",
            "code": "PURCHASE_LOCKED",
            "message": env._(
                "BLOCKED: Purchase Order %s is Locked (Done). Unlock it via Odoo's Unlock button before modifying.",
                record.display_name,
            ),
            "compensation_type": False,
        }
    return None


@RewindGuardrailRegistry.register("mrp.production")
def _guardrail_mrp_production(env, record, operation, field_name, old_val, new_val):
    """L2 Manufacturing Guardrail: blocks raw revert on completed Manufacturing Orders (routes to Unbuild)."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "done":
        return {
            "level": "compensation_required",
            "code": "MRP_PRODUCTION_DONE",
            "message": env._(
                "BLOCKED: Manufacturing Order %s is Done (components consumed & finished goods produced). Execute an Unbuild Order instead.",
                record.display_name,
            ),
            "compensation_type": "mrp_unbuild",
        }
    return None


@RewindGuardrailRegistry.register("pos.order")
def _guardrail_pos_order(env, record, operation, field_name, old_val, new_val):
    """L2 Point of Sale Guardrail: protects paid/done/invoiced POS receipts & cash sessions."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) in ("paid", "done", "invoiced"):
        return {
            "level": "compensation_required",
            "code": "POS_ORDER_FINALIZED",
            "message": env._(
                "BLOCKED: POS Order %(name)s is already %(st)s. Raw revert would corrupt cash register & fiscal receipt sequencing. Issue a POS Refund instead.",
                name=record.display_name,
                st=record.state,
            ),
            "compensation_type": "pos_order_refund",
        }
    return None


@RewindGuardrailRegistry.register("hr.payslip")
def _guardrail_hr_payslip(env, record, operation, field_name, old_val, new_val):
    """L2 Payroll Guardrail: protects done/paid employee payslips & payroll journal entries."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) in ("done", "paid"):
        return {
            "level": "compensation_required",
            "code": "HR_PAYSLIP_FINALIZED",
            "message": env._(
                "BLOCKED: Payslip %(name)s is already %(st)s. Raw revert would break payroll accounting & legal filings. Create a Payroll Credit Note instead.",
                name=record.display_name,
                st=record.state,
            ),
            "compensation_type": "hr_payslip_refund",
        }
    return None


@RewindGuardrailRegistry.register("hr.expense.sheet")
def _guardrail_hr_expense_sheet(env, record, operation, field_name, old_val, new_val):
    """L2 Expenses Guardrail: protects posted/paid employee expense reports."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) in ("post", "done"):
        return {
            "level": "compensation_required",
            "code": "HR_EXPENSE_POSTED",
            "message": env._(
                "BLOCKED: Expense Report %(name)s is already posted/paid. Reverse the accounting journal entry instead.",
                name=record.display_name,
            ),
            "compensation_type": "account_move_reversal",
        }
    return None


@RewindGuardrailRegistry.register("sign.request")
def _guardrail_sign_request(env, record, operation, field_name, old_val, new_val):
    """L2 Odoo Sign Guardrail: legally signed documents cannot be raw-reverted to unsigned."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "signed":
        return {
            "level": "blocked",
            "code": "SIGN_REQUEST_SIGNED",
            "message": env._(
                "BLOCKED: Sign Request %s is legally signed with a cryptographic audit trail and cannot be raw-reverted.",
                record.display_name,
            ),
            "compensation_type": False,
        }
    return None


@RewindGuardrailRegistry.register("account.bank.statement.line")
def _guardrail_bank_statement_line(env, record, operation, field_name, old_val, new_val):
    """L2 Bank Statement Guardrail: protects reconciled bank statement lines."""
    if not record or not record.exists():
        return None
    if getattr(record, "is_reconciled", False):
        return {
            "level": "blocked",
            "code": "BANK_STATEMENT_RECONCILED",
            "message": env._(
                "BLOCKED: Bank statement line %s is already reconciled. Unreconcile it in Accounting before modifying.",
                record.display_name,
            ),
            "compensation_type": False,
        }
    return None


@RewindGuardrailRegistry.register("stock.scrap")
def _guardrail_stock_scrap(env, record, operation, field_name, old_val, new_val):
    """L2 Inventory Scrap Guardrail: protects validated stock scrap orders."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "done":
        return {
            "level": "blocked",
            "code": "STOCK_SCRAP_DONE",
            "message": env._(
                "BLOCKED: Scrap Order %s is Done and already adjusted stock.quant inventory. Use an Inventory Adjustment instead.",
                record.display_name,
            ),
            "compensation_type": False,
        }
    return None


@RewindGuardrailRegistry.register("stock.landed.cost")
def _guardrail_stock_landed_cost(env, record, operation, field_name, old_val, new_val):
    """L2 Landed Costs Guardrail: protects validated landed costs already applied to inventory valuation."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "done":
        has_move = bool("account_move_id" in record._fields and record.account_move_id and record.account_move_id.state == "posted")
        return {
            "level": "compensation_required" if has_move else "blocked",
            "code": "STOCK_LANDED_COST_DONE",
            "message": env._(
                "BLOCKED: Landed Cost %s is already Done and posted to inventory valuation. Reverse the accounting journal entry instead.",
                record.display_name,
            ),
            "compensation_type": "account_move_reversal" if has_move else False,
        }
    return None


@RewindGuardrailRegistry.register("stock.valuation.layer")
def _guardrail_stock_valuation_layer(env, record, operation, field_name, old_val, new_val):
    """L2 Inventory Valuation Guardrail: FIFO/AVCO valuation layers are immutable accounting records."""
    if not record or not record.exists():
        return None
    return {
        "level": "blocked",
        "code": "STOCK_VALUATION_IMMUTABLE",
        "message": env._(
            "BLOCKED: Inventory Valuation Layer %s is an immutable FIFO/AVCO ledger entry and cannot be raw-reverted.",
            record.display_name,
        ),
        "compensation_type": False,
    }


@RewindGuardrailRegistry.register("account.asset")
def _guardrail_account_asset(env, record, operation, field_name, old_val, new_val):
    """L2 Fixed Assets Guardrail: protects running/closed assets with posted depreciation entries."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) in ("open", "close"):
        posted = record.depreciation_move_ids.filtered(lambda m: m.state == "posted") if "depreciation_move_ids" in record._fields else []
        if posted:
            return {
                "level": "blocked",
                "code": "ACCOUNT_ASSET_POSTED",
                "message": env._(
                    "BLOCKED: Asset %(name)s has %(cnt)s posted depreciation entry/entries. Modify or dispose of the asset via Odoo Accounting.",
                    name=record.display_name,
                    cnt=len(posted),
                ),
                "compensation_type": False,
            }
    return None


@RewindGuardrailRegistry.register("account.analytic.line")
def _guardrail_invoiced_timesheet(env, record, operation, field_name, old_val, new_val):
    """L2 Timesheets Guardrail: protects timesheet lines already billed on a customer invoice."""
    if not record or not record.exists():
        return None
    inv = getattr(record, "timesheet_invoice_id", False)
    if inv and getattr(inv, "state", None) == "posted":
        return {
            "level": "blocked",
            "code": "TIMESHEET_ALREADY_INVOICED",
            "message": env._(
                "BLOCKED: Timesheet entry %(name)s is already billed on posted invoice %(inv)s. Issue a Credit Note on the invoice first.",
                name=record.display_name,
                inv=inv.display_name,
            ),
            "compensation_type": False,
        }
    return None


@RewindGuardrailRegistry.register("hr.leave")
def _guardrail_hr_leave(env, record, operation, field_name, old_val, new_val):
    """L2 Time Off Guardrail: protects approved leaves that affect payroll work entries."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "validate":
        return {
            "level": "blocked",
            "code": "HR_LEAVE_VALIDATED",
            "message": env._(
                "BLOCKED: Time Off request %s is already Approved (impacts payroll/work entries). Use HR Refuse/Reset workflow instead.",
                record.display_name,
            ),
            "compensation_type": False,
        }
    return None


@RewindGuardrailRegistry.register("repair.order")
def _guardrail_repair_order(env, record, operation, field_name, old_val, new_val):
    """L2 Repair Order Guardrail: protects completed repair orders."""
    if not record or not record.exists():
        return None
    if getattr(record, "state", None) == "done":
        return {
            "level": "blocked",
            "code": "REPAIR_ORDER_DONE",
            "message": env._(
                "BLOCKED: Repair Order %s is Done (parts consumed & billed) and cannot be raw-reverted.",
                record.display_name,
            ),
            "compensation_type": False,
        }
    return None


class RewindGuardrailService(models.AbstractModel):
    _name = "rewind.guardrail.service"
    _description = "Odoo Time Machine ERP Guardrail & Business Compensation Service"

    @api.model
    def evaluate_revert_action(self, model_name, record, operation, field_name=None, old_val=None, new_val=None):
        return RewindGuardrailRegistry.evaluate(
            self.env, model_name, record, operation, field_name=field_name, old_val=old_val, new_val=new_val
        )

    @api.model
    def _preserve_return_lots(self, orig_picking, ret_picking):
        """Copy exact delivered Lot/Serial assignments from orig_picking onto ret_picking move lines."""
        if "move_line_ids" not in orig_picking._fields:
            return
        orig_lotted_mls = orig_picking.move_line_ids.filtered(lambda ml: ml.lot_id and ml.quantity > 0)
        if not orig_lotted_mls:
            return
        for ret_move in ret_picking.move_ids:
            src_move = ret_move.origin_returned_move_id
            matching_mls = (
                orig_lotted_mls.filtered(lambda ml: ml.move_id == src_move)
                if src_move
                else orig_lotted_mls.filtered(lambda ml: ml.product_id == ret_move.product_id)
            )
            if not matching_mls:
                continue
            # Clear generic un-lotted lines created by confirm/assign and recreate exact lot lines
            ret_move.move_line_ids.unlink()
            uom_field = "uom_id" if "uom_id" in self.env["stock.move.line"]._fields else "product_uom_id"
            move_uom = ret_move.uom_id.id if "uom_id" in ret_move._fields else ret_move.product_uom.id
            new_mls = []
            for oml in matching_mls:
                new_mls.append(
                    {
                        "picking_id": ret_picking.id,
                        "move_id": ret_move.id,
                        "product_id": ret_move.product_id.id,
                        uom_field: move_uom,
                        "location_id": ret_picking.location_id.id,
                        "location_dest_id": ret_picking.location_dest_id.id,
                        "lot_id": oml.lot_id.id,
                        "quantity": oml.quantity,
                    }
                )
            self.env["stock.move.line"].create(new_mls)

    @api.model
    def execute_compensation(self, compensation_type, model_name, res_id, reason=None):
        """Execute a valid ERP business compensation (enforcing caller permissions)."""
        self.env["rewind.commit"].check_access("write")
        if model_name not in self.env:
            raise UserError(self.env._("Model %s is not installed.", model_name))
        record = self.env[model_name].browse(res_id)
        if not record.exists():
            raise UserError(self.env._("Target record %s,%s no longer exists.", model_name, res_id))
        record.check_access("write")

        if compensation_type == "account_move_reversal":
            if model_name == "account.move":
                move = record
            elif model_name == "purchase.order" and "invoice_ids" in record._fields:
                move = record.invoice_ids.filtered(lambda m: m.state == "posted")[:1]
            elif "account_move_id" in record._fields and record.account_move_id:
                move = record.account_move_id
            else:
                move = getattr(record, "move_id", None)
            if not move or move.state != "posted":
                raise UserError(self.env._("Compensation requires a posted account.move."))
            move.check_access("write")
            if "account.move.reversal" not in self.env:
                raise UserError(self.env._("Accounting reversal wizard is not available."))
            with self.env["rewind.commit"].rewind_checkpoint(
                label=self.env._("Compensation: Credit Note for %s", move.display_name), origin="compensation"
            ):
                wizard = self.env["account.move.reversal"].with_context(
                    active_model="account.move", active_ids=move.ids
                ).create(
                    {
                        "reason": reason or self.env._("Odoo Time Machine Safe Restore Compensation"),
                        "journal_id": move.journal_id.id,
                    }
                )
                action = wizard.reverse_moves()
                return {
                    "compensation_type": compensation_type,
                    "source_record": move.display_name,
                    "action": action,
                }

        if compensation_type == "account_payment_cancel":
            payment = record
            payment.check_access("write")
            with self.env["rewind.commit"].rewind_checkpoint(
                label=self.env._("Compensation: Cancel Payment %s", payment.display_name), origin="compensation"
            ):
                if hasattr(payment, "action_draft"):
                    payment.action_draft()
                if hasattr(payment, "action_cancel"):
                    payment.action_cancel()
                return {
                    "compensation_type": compensation_type,
                    "source_record": payment.display_name,
                    "action": {
                        "type": "ir.actions.act_window",
                        "res_model": "account.payment",
                        "res_id": payment.id,
                        "view_mode": "form",
                    },
                }

        if compensation_type == "stock_return_picking":
            if model_name == "stock.picking":
                picking = record
            elif model_name in ("sale.order", "purchase.order") and "picking_ids" in record._fields:
                picking = record.picking_ids.filtered(lambda p: p.state == "done")[:1]
            else:
                picking = getattr(record, "picking_id", None)
            if not picking or picking.state != "done":
                raise UserError(self.env._("Compensation requires a Done stock.picking."))
            picking.check_access("write")
            with self.env["rewind.commit"].rewind_checkpoint(
                label=self.env._("Compensation: Return Transfer for %s", picking.display_name), origin="compensation"
            ):
                if hasattr(picking, "action_return"):
                    action = picking.action_return()
                    ret_id = action.get("res_id") if isinstance(action, dict) else False
                    if ret_id:
                        ret_picking = self.env["stock.picking"].browse(ret_id)
                        if hasattr(ret_picking, "action_return_all"):
                            ret_picking.action_return_all()
                        ret_picking.action_confirm()
                        self._preserve_return_lots(picking, ret_picking)
                    return {
                        "compensation_type": compensation_type,
                        "source_record": picking.display_name,
                        "action": action,
                    }
                raise UserError(self.env._("Stock return action is not available."))

        if compensation_type == "mrp_unbuild":
            if "mrp.unbuild" not in self.env:
                raise UserError(self.env._("Manufacturing Unbuild model (mrp.unbuild) is not installed."))
            mo = record
            with self.env["rewind.commit"].rewind_checkpoint(
                label=self.env._("Compensation: Unbuild %s", mo.display_name), origin="compensation"
            ):
                unbuild_uom_f = "product_uom_id" if "product_uom_id" in self.env["mrp.unbuild"]._fields else "uom_id"
                mo_uom = mo.product_uom_id.id if "product_uom_id" in mo._fields else mo.uom_id.id
                unbuild = self.env["mrp.unbuild"].create(
                    {
                        "product_id": mo.product_id.id,
                        "mo_id": mo.id,
                        "product_qty": mo.product_qty,
                        unbuild_uom_f: mo_uom,
                        "company_id": mo.company_id.id,
                    }
                )
                return {
                    "compensation_type": compensation_type,
                    "source_record": mo.display_name,
                    "action": {
                        "type": "ir.actions.act_window",
                        "res_model": "mrp.unbuild",
                        "res_id": unbuild.id,
                        "view_mode": "form",
                    },
                }

        if compensation_type == "pos_order_refund":
            if not hasattr(record, "refund"):
                raise UserError(self.env._("POS Refund action is not available on this record."))
            with self.env["rewind.commit"].rewind_checkpoint(
                label=self.env._("Compensation: POS Refund for %s", record.display_name), origin="compensation"
            ):
                action = record.refund()
                return {
                    "compensation_type": compensation_type,
                    "source_record": record.display_name,
                    "action": action,
                }

        if compensation_type == "hr_payslip_refund":
            if not hasattr(record, "refund_sheet"):
                raise UserError(self.env._("Payroll Credit Note action is not available on this record."))
            with self.env["rewind.commit"].rewind_checkpoint(
                label=self.env._("Compensation: Payroll Credit Note for %s", record.display_name), origin="compensation"
            ):
                action = record.refund_sheet()
                return {
                    "compensation_type": compensation_type,
                    "source_record": record.display_name,
                    "action": action,
                }

        raise UserError(self.env._("Unsupported compensation type: %s", compensation_type))
