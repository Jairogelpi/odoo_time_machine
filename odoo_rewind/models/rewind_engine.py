import json
import logging

from odoo import Command, api, fields, models, _
from odoo.exceptions import UserError

from .rewind_hooks import _serialize_delta_value

_logger = logging.getLogger(__name__)

# Coupled business field groups for Semantic Downstream Dependency detection
SEMANTIC_FIELD_GROUPS = {
    "sale.order.line": [
        {"product_uom_qty", "price_unit", "discount", "tax_ids", "product_id"},
    ],
    "purchase.order.line": [
        {"product_qty", "price_unit", "taxes_id", "product_id"},
    ],
    "account.move.line": [
        {"quantity", "price_unit", "discount", "tax_ids", "product_id"},
    ],
    "sale.order": [
        {"partner_id", "pricelist_id", "payment_term_id", "fiscal_position_id", "currency_id"},
    ],
    "res.partner": [
        {"country_id", "state_id", "zip", "vat", "city"},
    ],
}

# Models whose records created by a sale confirmation are handled by the
# business-aware cancellation (instead of raw deletes).
SALE_CONFIRM_SIDE_EFFECT_MODELS = frozenset(
    {"stock.picking", "stock.move", "stock.move.line", "procurement.group", "stock.reference"}
)

# Odoo fields with a dummy/guard inverse that raises UserError if written directly
# (e.g., stock.move._set_product_qty refuses writes to product_qty in favor of product_uom_qty).
FORBIDDEN_WRITE_FIELDS_BY_MODEL = {
    "stock.move": frozenset({"product_qty"}),
    "stock.move.line": frozenset({"quantity_product_uom"}),
}


class _DryRunRollback(Exception):
    """Internal sentinel to roll back the Dry-Run savepoint."""


def _to_orm_write_val(env, model_obj, fname, raw_val):
    """Convert serialized JSON value from rewind.change back to a valid ORM write value."""
    field_obj = model_obj._fields.get(fname)
    if not field_obj:
        return raw_val
    ttype = field_obj.type
    if ttype == "many2many":
        ids = raw_val if isinstance(raw_val, list) else []
        if field_obj.comodel_name in env:
            ids = env[field_obj.comodel_name].sudo().browse(ids).exists().ids
        return [Command.set(ids)]
    if ttype == "many2one":
        if not raw_val:
            return False
        comodel = field_obj.comodel_name
        if comodel in env:
            if env[comodel].sudo().browse(raw_val).exists():
                return raw_val
            resolved = env["rewind.identity.map"].resolve_current_id(comodel, raw_val)
            if resolved != raw_val and env[comodel].sudo().browse(resolved).exists():
                return resolved
        return False
    if ttype == "datetime" and isinstance(raw_val, str):
        return fields.Datetime.from_string(raw_val.replace("T", " ")[:19])
    if ttype == "date" and isinstance(raw_val, str):
        return raw_val[:10]
    return raw_val


class RewindRestoreEngine(models.AbstractModel):
    """Safe Restore Engine: Conflict Analysis + Semantic Dependency Analyzer +
    ERP Domain Guardrails + Business-aware actions + PostgreSQL Savepoint
    Dry-Run + Atomic Execution.
    """

    _name = "rewind.restore.engine"
    _description = "Odoo Time Machine Safe Restore & Dry-Run Simulation Engine"

    # ------------------------------------------------------------------
    # Analysis helpers
    # ------------------------------------------------------------------
    @api.model
    def _get_coupled_fields(self, model_name, field_name):
        coupled = set()
        for group in SEMANTIC_FIELD_GROUPS.get(model_name, []):
            if field_name in group:
                coupled |= group - {field_name}
        return coupled

    @api.model
    def _find_later_changes(self, commit, model_name, res_id):
        lineage_ids = self.env["rewind.identity.map"].resolve_lineage_ids(model_name, res_id)
        candidates = self.env["rewind.change"].sudo().search(
            [
                ("commit_id", ">", commit.id),
                ("model_name", "=", model_name),
                ("res_id", "in", lineage_ids),
                ("commit_id.reverts_commit_id", "!=", commit.id),
            ],
            order="id asc",
        )
        # Filter out later commits that were already fully reverted (and the revert commits that undid them)
        active_later = candidates.filtered(
            lambda ch: ch.commit_id.state != "reverted"
            and not (ch.commit_id.reverts_commit_id and ch.commit_id.reverts_commit_id.id > commit.id)
        )
        return active_later

    @api.model
    def _covered_by_snapshots(self, commit):
        """Records preserved inside a parent's cascade subgraph (no separate restore)."""
        covered = set()
        for snap in commit.trash_ids:
            try:
                sub = json.loads(snap.subgraph_json or "{}")
            except ValueError:
                continue
            for child in sub.get("children", []):
                covered.add((child["model"], child["old_id"]))
        return covered

    @api.model
    def _item(self, **kw):
        base = {
            "change_id": False,
            "trash_id": False,
            "field_name": False,
            "old_val": None,
            "selected": True,
            "is_locked": False,
            "has_conflict": False,
            "semantic_warning": False,
            "risk_level": "safe",
            "compensation_type": False,
            "semantic_action": False,
            "note": "",
        }
        base.update(kw)
        return base

    # ------------------------------------------------------------------
    # Planning
    # ------------------------------------------------------------------
    @api.model
    def plan_revert(self, commit):
        """Produce revert action items with conflict detection, semantic
        warnings, ERP guardrail verdicts and business-aware actions."""
        commit.ensure_one()
        items = []
        guardrail_svc = self.env["rewind.guardrail.service"]
        id_map = self.env["rewind.identity.map"]
        trash_by_key = {(t.root_model, t.root_res_id): t for t in commit.trash_ids}
        covered = self._covered_by_snapshots(commit)

        for change in commit.change_ids.sorted("id", reverse=True):
            mname = change.model_name
            if mname not in self.env:
                continue
            model_obj = self.env[mname]
            current_res_id = id_map.resolve_current_id(mname, change.res_id)
            record = model_obj.sudo().browse(current_res_id)
            exists = bool(record.exists())
            later_changes = self._find_later_changes(commit, mname, change.res_id)
            label = (record.display_name if exists else False) or change.display_name_snapshot or f"{mname},{change.res_id}"

            if change.operation == "unlink":
                if (mname, change.res_id) in covered:
                    continue  # restored together with its parent subgraph
                if exists:
                    continue  # already restored
                trash = trash_by_key.get((mname, change.res_id))
                if trash and trash.state == "restored":
                    continue
                # Check if restoring this deleted child onto a terminal parent (e.g. posted move / done picking) is unsafe
                parent_verdict = {"level": "safe", "message": "", "compensation_type": False}
                if change.parent_model and change.parent_res_id and change.parent_model in self.env:
                    p_curr_id = id_map.resolve_current_id(change.parent_model, change.parent_res_id)
                    parent_rec = self.env[change.parent_model].sudo().browse(p_curr_id)
                    if parent_rec.exists():
                        parent_verdict = guardrail_svc.evaluate_revert_action(
                            change.parent_model, parent_rec, "create"
                        )
                parent_blocked = parent_verdict["level"] in ("blocked", "compensation_required")
                if parent_blocked:
                    note = parent_verdict["message"]
                elif trash:
                    note = _(
                        "Full relational restore: %(c)s children, %(m)s chatter messages, %(a)s attachments, identity continuity.",
                        c=trash.child_count, m=trash.chatter_count, a=trash.attachment_count,
                    )
                else:
                    note = _("No relational snapshot available; record cannot be restored.")
                items.append(self._item(
                    key=f"change:{change.id}:unlink",
                    change_id=change.id,
                    trash_id=trash.id if trash else False,
                    model_name=mname,
                    res_id=change.res_id,
                    record_label=label,
                    operation="restore_deleted",
                    field_label=_("Restore Deleted Record"),
                    current_display=_("Deleted"),
                    restore_display=change.display_name_snapshot or "",
                    selected=bool(trash) and not parent_blocked,
                    is_locked=(not trash) or parent_blocked,
                    risk_level=parent_verdict["level"] if parent_blocked else ("safe" if trash else "blocked"),
                    compensation_type=parent_verdict.get("compensation_type") or False,
                    note=note,
                ))
                continue

            if change.operation == "create":
                if not exists:
                    continue
                verdict = guardrail_svc.evaluate_revert_action(mname, record, "create")
                is_blocked = verdict["level"] in ("blocked", "compensation_required")
                items.append(self._item(
                    key=f"change:{change.id}:create",
                    change_id=change.id,
                    model_name=mname,
                    res_id=current_res_id,
                    record_label=label,
                    operation="delete_created",
                    field_label=_("Delete Created Record"),
                    current_display=label,
                    restore_display=_("Deleted"),
                    selected=not is_blocked,
                    is_locked=is_blocked,
                    has_conflict=bool(later_changes),
                    risk_level=verdict["level"] if is_blocked else ("warning" if later_changes else "safe"),
                    compensation_type=verdict.get("compensation_type") or False,
                    note=verdict["message"] or (
                        _("Record was modified in %s later commit(s).", len(later_changes)) if later_changes else ""
                    ),
                ))
                continue

            # operation == "write"
            if not exists:
                continue
            for fname, info in change.get_changes_dict().items():
                field_obj = model_obj._fields.get(fname)
                if not field_obj or not field_obj.store:
                    continue
                old_val = info.get("old")
                new_val = info.get("new")
                old_disp = info.get("old_display", str(old_val))
                curr_val, curr_disp = _serialize_delta_value(record, fname, field_obj)

                if (
                    fname in FORBIDDEN_WRITE_FIELDS_BY_MODEL.get(mname, ())
                    or (field_obj.compute and not field_obj.inverse and field_obj.readonly)
                ):
                    items.append(self._item(
                        key=f"change:{change.id}:write:{fname}",
                        change_id=change.id, model_name=mname, res_id=current_res_id,
                        record_label=label, operation="skip", field_name=fname,
                        field_label=info.get("string") or fname,
                        current_display=curr_disp, restore_display=old_disp,
                        selected=False, is_locked=True,
                        note=_("Computed field: recomputed automatically from restored inputs."),
                    ))
                    continue

                # 1. Same-field conflict detection
                has_conflict = False
                conflict_note = ""
                for lch in later_changes:
                    if fname in lch.get_changes_dict():
                        has_conflict = True
                        conflict_note = _("Conflict: modified again later in commit %(h)s (current: %(c)s).",
                                          h=lch.commit_hash, c=curr_disp)
                if not has_conflict and curr_val != new_val:
                    has_conflict = True
                    conflict_note = _("Conflict: current value (%s) differs from commit value.", curr_disp)

                # 2. Semantic downstream dependencies
                semantic_notes = []
                coupled = self._get_coupled_fields(mname, fname)
                if coupled:
                    for lch in later_changes:
                        touched = coupled & set(lch.get_changes_dict().keys())
                        if touched:
                            semantic_notes.append(_(
                                "Semantic dependency: [%(f)s] changed later in commit %(h)s, possibly because of this value. Review before reverting '%(x)s' alone.",
                                f=", ".join(sorted(touched)), h=lch.commit_hash, x=fname,
                            ))
                semantic_warning = bool(semantic_notes)

                # 3. Business-aware action: sale confirmation -> cancel + draft
                if mname == "sale.order" and fname == "state" and old_val in ("draft", "sent") and curr_val == "sale":
                    done_pickings = record.picking_ids.filtered(lambda p: p.state == "done") if "picking_ids" in record._fields else []
                    if done_pickings:
                        items.append(self._item(
                            key=f"change:{change.id}:write:{fname}",
                            change_id=change.id, model_name=mname, res_id=current_res_id,
                            record_label=label, operation="revert_field", field_name=fname,
                            field_label=info.get("string") or fname, old_val=old_val,
                            current_display=curr_disp, restore_display=old_disp,
                            selected=False, is_locked=True, risk_level="compensation_required",
                            compensation_type="stock_return_picking",
                            note=_("Delivery %s is already Done: cancelling the order would desynchronize stock. Create a return first.",
                                   ", ".join(done_pickings.mapped("name"))),
                        ))
                    else:
                        items.append(self._item(
                            key=f"change:{change.id}:write:{fname}",
                            change_id=change.id, model_name=mname, res_id=current_res_id,
                            record_label=label, operation="semantic_action", field_name=fname,
                            field_label=info.get("string") or fname, old_val=old_val,
                            current_display=curr_disp, restore_display=old_disp,
                            semantic_action="sale_cancel_to_draft",
                            note=_("Business-aware restore: order is cancelled through Odoo's own workflow (deliveries and procurements cancelled cleanly), then set back to Quotation."),
                        ))
                    continue

                # 3b. Business-aware action: purchase order confirmation -> cancel + draft (only if no done receipts / posted bills)
                if mname == "purchase.order" and fname == "state" and old_val in ("draft", "sent", "to approve") and curr_val == "purchase":
                    done_picks = record.picking_ids.filtered(lambda p: p.state == "done") if "picking_ids" in record._fields else []
                    posted_bills = record.invoice_ids.filtered(lambda m: m.state == "posted") if "invoice_ids" in record._fields else []
                    if not done_picks and not posted_bills:
                        items.append(self._item(
                            key=f"change:{change.id}:write:{fname}",
                            change_id=change.id, model_name=mname, res_id=current_res_id,
                            record_label=label, operation="semantic_action", field_name=fname,
                            field_label=info.get("string") or fname, old_val=old_val,
                            current_display=curr_disp, restore_display=old_disp,
                            semantic_action="purchase_cancel_to_draft",
                            note=_("Business-aware restore: purchase order and pending receipts cancelled cleanly, then reset to RFQ."),
                        ))
                        continue

                # 4. ERP domain guardrails
                verdict = guardrail_svc.evaluate_revert_action(
                    mname, record, "write", field_name=fname, old_val=old_val, new_val=new_val
                )
                is_blocked = verdict["level"] in ("blocked", "compensation_required")
                risk_level = verdict["level"]
                if risk_level == "safe" and (has_conflict or semantic_warning):
                    risk_level = "warning"
                notes = [n for n in [verdict["message"], conflict_note, *semantic_notes] if n]
                items.append(self._item(
                    key=f"change:{change.id}:write:{fname}",
                    change_id=change.id, model_name=mname, res_id=current_res_id,
                    record_label=label, operation="revert_field", field_name=fname,
                    field_label=info.get("string") or field_obj.string or fname,
                    old_val=old_val, current_display=curr_disp, restore_display=old_disp,
                    selected=(not is_blocked) and (not has_conflict),
                    is_locked=is_blocked, has_conflict=has_conflict,
                    semantic_warning=semantic_warning, risk_level=risk_level,
                    compensation_type=verdict.get("compensation_type") or False,
                    note=" | ".join(notes),
                ))

        self._post_process_plan(items)
        return items

    @api.model
    def _post_process_plan(self, items):
        """Record-level atomicity + business-action side-effect absorption."""
        # A. If a business-aware sale cancellation is planned, its stock side
        #    effects are cancelled by Odoo itself: never raw-delete them.
        if any(i.get("semantic_action") in ("sale_cancel_to_draft", "purchase_cancel_to_draft") for i in items):
            for it in items:
                if it["model_name"] in SALE_CONFIRM_SIDE_EFFECT_MODELS and it["operation"] in ("delete_created", "revert_field"):
                    if it["risk_level"] in ("blocked", "compensation_required"):
                        continue
                    it.update(operation="skip", selected=False, is_locked=True, risk_level="safe",
                              note=_("Handled by the business-aware order cancellation."))

        # B. Record-level atomicity: if any change on a record is locked by a
        #    guardrail, no other raw change may be applied to that record.
        locked_records = {
            (i["model_name"], i["res_id"])
            for i in items
            if i["risk_level"] in ("blocked", "compensation_required")
        }
        for it in items:
            key = (it["model_name"], it["res_id"])
            if key in locked_records and it["risk_level"] not in ("blocked", "compensation_required") and it["operation"] != "skip":
                it.update(selected=False, is_locked=True, risk_level="compensation_required",
                          note=_("Locked: another change on this record requires ERP compensation (record-level atomicity)."))
                if not it.get("compensation_type"):
                    comp = next((x.get("compensation_type") for x in items
                                 if (x["model_name"], x["res_id"]) == key and x.get("compensation_type")), False)
                    it["compensation_type"] = comp
        return items

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------
    @api.model
    def _apply_planned_items(self, commit, selected_items, is_dry_run=False):
        guardrail_svc = self.env["rewind.guardrail.service"]
        preview = []
        stats = {"will_modify": 0, "will_create": 0, "will_delete": 0}

        writes_by_rec, deletes, restores, semantic = {}, [], [], []
        for item in selected_items:
            if not item.get("selected") or item.get("operation") == "skip":
                continue
            # Hard guardrail enforcement — cannot be bypassed via the Python API
            if item.get("is_locked") or item.get("risk_level") in ("blocked", "compensation_required"):
                raise UserError(_("Safe Restore blocked by ERP Guardrail on %(r)s: %(n)s",
                                  r=item["record_label"], n=item.get("note")))
            op = item["operation"]
            if op == "revert_field":
                writes_by_rec.setdefault((item["model_name"], item["res_id"]), []).append(item)
            elif op == "delete_created":
                deletes.append(item)
            elif op == "restore_deleted":
                restores.append(item)
            elif op == "semantic_action":
                semantic.append(item)

        # 1. Business-aware actions first (enforcing calling user's real ACLs!)
        for item in semantic:
            self.env[item["model_name"]].check_access("write")
            rec = self.env[item["model_name"]].browse(item["res_id"])
            if rec.exists():
                rec.check_access("write")
            if item["semantic_action"] == "sale_cancel_to_draft" and rec.exists():
                rec._action_cancel()
                rec.action_draft()
                stats["will_modify"] += 1
                pickings = rec.picking_ids if "picking_ids" in rec._fields else []
                preview.append(
                    f"Cancelled & reset {rec.display_name} to state={rec.state}"
                    + (f"; deliveries: {', '.join(f'{p.name}={p.state}' for p in pickings)}" if pickings else "")
                )
            elif item["semantic_action"] == "purchase_cancel_to_draft" and rec.exists():
                rec.button_cancel()
                rec.button_draft()
                stats["will_modify"] += 1
                preview.append(f"Cancelled & reset {rec.display_name} to state={rec.state}")

        # 2. Restore deleted records (full relational subgraph + incoming ref repair + ACL check)
        for item in restores:
            snap = self.env["rewind.trash.snapshot"].browse(item.get("trash_id") or 0)
            if snap.exists():
                new_rec = snap.action_restore_snapshot()
                stats["will_create"] += 1 + snap.child_count
                extra = ""
                if "amount_untaxed" in new_rec._fields:
                    extra = f", amount_untaxed={new_rec.amount_untaxed}"
                if snap.repaired_ref_count:
                    extra += f", repaired_refs={snap.repaired_ref_count}"
                preview.append(
                    f"Restored {snap.root_model} '{new_rec.display_name}' (ID {snap.root_res_id} -> {new_rec.id}, {snap.child_count} children{extra})"
                )

        # 3. Field reverts, one coherent write per record (NO .sudo() bypass -> enforces caller ACLs & record rules!)
        for (mname, res_id), field_items in writes_by_rec.items():
            model_obj = self.env[mname]
            model_obj.check_access("write")
            rec = model_obj.browse(res_id)
            if not rec.sudo().exists():
                continue
            rec.check_access("write")
            vals = {}
            for fi in field_items:
                verdict = guardrail_svc.evaluate_revert_action(
                    mname, rec.sudo(), "write", field_name=fi["field_name"], old_val=fi.get("old_val")
                )
                if verdict["level"] in ("blocked", "compensation_required"):
                    raise UserError(verdict["message"])
                vals[fi["field_name"]] = _to_orm_write_val(self.env, model_obj, fi["field_name"], fi.get("old_val"))
            if vals:
                rec.write(vals)
                stats["will_modify"] += 1
                parts = [
                    f"{rec._fields[f]._description_string(self.env)}: {_serialize_delta_value(rec, f, rec._fields[f])[1]}"
                    for f in ("state", "amount_untaxed", "amount_total", "price_subtotal")
                    if f in rec._fields
                ]
                preview.append(
                    _("%(record)s goes back (%(values)s)", record=rec.display_name, values=", ".join(parts))
                    if parts
                    else _("%s goes back", rec.display_name)
                )

        # 4. Delete created records (NO .sudo() bypass -> enforces caller unlink ACLs & record rules!)
        for item in deletes:
            model_obj = self.env[item["model_name"]]
            model_obj.check_access("unlink")
            rec = model_obj.browse(item["res_id"])
            if rec.sudo().exists():
                rec.check_access("unlink")
                verdict = guardrail_svc.evaluate_revert_action(item["model_name"], rec.sudo(), "create")
                if verdict["level"] in ("blocked", "compensation_required"):
                    raise UserError(verdict["message"])
                name = rec.display_name
                rec.unlink()
                stats["will_delete"] += 1
                preview.append(f"Deleted {item['model_name']} '{name}'")

        self.env.flush_all()
        return {**stats, "recomputed_preview": preview}

    @api.model
    def dry_run_revert(self, commit, selected_items=None):
        """Simulate the exact restore inside a PostgreSQL savepoint, then roll back."""
        items = selected_items if selected_items is not None else self.plan_revert(commit)
        blocked_items = [i for i in items if i["risk_level"] == "blocked"]
        comp_items = [i for i in items if i["risk_level"] == "compensation_required"]
        semantic_warnings = [i for i in items if i.get("semantic_warning")]
        conflicts = [i for i in items if i.get("has_conflict")]
        runnable = [i for i in items if i.get("selected") and not i.get("is_locked") and i["operation"] != "skip"]

        sim = {"will_modify": 0, "will_create": 0, "will_delete": 0, "recomputed_preview": []}
        simulation_error = False
        cr = self.env.cr
        prev_commit_id = getattr(cr, "_rewind_commit_id", None)
        if runnable:
            try:
                with cr.savepoint():
                    sim = self._apply_planned_items(commit, runnable, is_dry_run=True)
                    raise _DryRunRollback()
            except _DryRunRollback:
                pass
            except Exception as exc:  # noqa: BLE001 - report any business error
                simulation_error = str(exc.args[0]) if getattr(exc, "args", None) else str(exc)
            finally:
                cr._rewind_commit_id = prev_commit_id
                self.env.invalidate_all()

        if blocked_items or simulation_error:
            overall = "blocked"
        elif comp_items:
            overall = "compensation_required"
        elif semantic_warnings or conflicts:
            overall = "warning"
        else:
            overall = "safe"

        guarded_first = (blocked_items or comp_items)[:1]
        if guarded_first:
            g = guarded_first[0]
            self.env["rewind.alert.rule"].sudo().log_guardrail_block(
                commit, g["model_name"], g["res_id"], g["note"]
            )

        return {
            "can_execute": bool(runnable) and not simulation_error,
            "overall_risk": overall,
            **{k: sim[k] for k in ("will_modify", "will_create", "will_delete", "recomputed_preview")},
            "blocked_count": len(blocked_items),
            "compensation_count": len(comp_items),
            "semantic_warning_count": len(semantic_warnings),
            "conflict_count": len(conflicts),
            "blocked_items": blocked_items,
            "compensation_items": comp_items,
            "semantic_warnings": semantic_warnings,
            "simulation_error": simulation_error,
            "items": items,
        }

    @api.model
    def execute_revert(self, commit, selected_items=None):
        """Execute the approved restore atomically as a new, reversible revert commit,
        enforcing Odoo Time Machine Restorer permissions, multi-company rules, and target model ACLs."""
        self.env["rewind.commit"].check_access("write")
        commit.check_access("read")
        is_full_commit_revert = selected_items is None
        items = selected_items if selected_items is not None else self.plan_revert(commit)
        guarded = [i for i in items if i["risk_level"] in ("blocked", "compensation_required")]
        if is_full_commit_revert and guarded:
            self.env["rewind.alert.rule"].sudo().log_guardrail_block(
                commit, guarded[0]["model_name"], guarded[0]["res_id"], guarded[0]["note"]
            )
            raise UserError(_("Safe Restore blocked by ERP Guardrail: %s", guarded[0]["note"]))
        chosen = [i for i in items if i.get("selected") and i["operation"] != "skip"]
        if not chosen:
            if guarded:
                self.env["rewind.alert.rule"].sudo().log_guardrail_block(
                    commit, guarded[0]["model_name"], guarded[0]["res_id"], guarded[0]["note"]
                )
                raise UserError(_("Safe Restore blocked by ERP Guardrail: %s", guarded[0]["note"]))
            raise UserError(_("Select at least one safe change to revert."))

        revert_commit = self.env["rewind.commit"].start_new_commit(
            label=_("Restored to an earlier version (%s undone)", commit.commit_hash),
            origin="revert",
            reverts_commit_id=commit.id,
        )
        summary = self._apply_planned_items(commit, chosen, is_dry_run=False)
        revert_commit._seal_chain_hash()

        actionable = [i for i in items if i["operation"] != "skip"]
        commit.sudo().with_context(rewind_skip_tracking=True).write(
            {"state": "reverted" if len(chosen) == len(actionable) else "partially_reverted"}
        )
        return {"revert_commit": revert_commit, "summary": summary}

    # ------------------------------------------------------------------
    # Point-in-Time State Reconstruction & Multi-Commit Time Travel
    # ------------------------------------------------------------------
    @api.model
    def reconstruct_state_at(self, model_name, res_id, target_commit_id):
        """Reconstruct the complete historical state of a record (and its child lines)
        as it existed right after ``target_commit_id``, compared with live state.
        """
        if model_name not in self.env:
            raise UserError(_("Model %s is not installed.", model_name))
        target_commit_id = int(target_commit_id)
        timeline = self.env["rewind.change"].get_unified_timeline(
            model_name, int(res_id), include_children=True
        ).sorted("id")

        lineage_ids = set(self.env["rewind.identity.map"].resolve_lineage_ids(model_name, int(res_id)))
        current_id = self.env["rewind.identity.map"].resolve_current_id(model_name, int(res_id))
        live_rec = self.env[model_name].sudo().browse(current_id)
        live_exists = bool(live_rec.exists())

        # Replay changes up to target_commit_id to reconstruct header & child records
        header_fields = {}
        children_state = {}  # (child_model, logical_root_id) -> dict

        id_map = self.env["rewind.identity.map"]

        def _canonical_key(mname, rid):
            lids = id_map.resolve_lineage_ids(mname, rid)
            return (mname, min(lids) if lids else rid)

        for ch in timeline:
            if ch.commit_id.id > target_commit_id:
                break
            deltas = ch.get_changes_dict()
            is_root = (ch.model_name == model_name) and (ch.res_id in lineage_ids)
            if is_root:
                if ch.operation == "unlink":
                    header_fields = {"__deleted__": True}
                else:
                    header_fields.pop("__deleted__", None)
                    for fname, info in deltas.items():
                        if fname.startswith("_"):
                            continue
                        header_fields[fname] = {
                            "field": fname,
                            "label": info.get("string") or fname,
                            "value": info.get("new"),
                            "display": info.get("new_display", str(info.get("new", ""))),
                        }
            else:
                ckey = _canonical_key(ch.model_name, ch.res_id)
                if ch.operation == "unlink":
                    children_state.pop(ckey, None)
                else:
                    cnode = children_state.setdefault(
                        ckey,
                        {
                            "model": ch.model_name,
                            "res_id": ch.res_id,
                            "display_name": ch.display_name_snapshot or f"{ch.model_name},{ch.res_id}",
                            "fields": {},
                        },
                    )
                    cnode["display_name"] = ch.display_name_snapshot or cnode["display_name"]
                    for fname, info in deltas.items():
                        if fname.startswith("_"):
                            continue
                        cnode["fields"][fname] = {
                            "label": info.get("string") or fname,
                            "display": info.get("new_display", str(info.get("new", ""))),
                        }

        # Compare reconstructed header fields against live record values
        model_obj = self.env[model_name]
        header_comparison = []
        for fname, hinfo in sorted(header_fields.items()):
            if fname == "__deleted__":
                continue
            fobj = model_obj._fields.get(fname)
            if fobj and live_exists:
                curr_val, curr_disp = _serialize_delta_value(live_rec, fname, fobj)
            else:
                curr_val, curr_disp = (False, _("Deleted"))
            header_comparison.append(
                {
                    "field": fname,
                    "label": hinfo["label"],
                    "historical_display": hinfo["display"],
                    "current_display": curr_disp,
                    "changed_since": hinfo["value"] != curr_val,
                }
            )

        return {
            "model_name": model_name,
            "res_id": current_id,
            "target_commit_id": target_commit_id,
            "was_deleted_at_point": bool(header_fields.get("__deleted__")),
            "live_exists": live_exists,
            "header_fields": header_comparison,
            "children": list(children_state.values()),
            "post_commits_count": len({c.commit_id.id for c in timeline if c.commit_id.id > target_commit_id}),
        }

    @api.model
    def plan_point_in_time_rewind(self, model_name, res_id, target_commit_id):
        """Build a unified rollback plan across ALL commits newer than ``target_commit_id``
        for a record and its child lines, ordered newest-to-oldest and netted per target.
        """
        target_commit_id = int(target_commit_id)
        timeline = self.env["rewind.change"].get_unified_timeline(
            model_name, int(res_id), include_children=True
        )
        later_changes = timeline.filtered(lambda c: c.commit_id.id > target_commit_id).sorted("id", reverse=True)
        if not later_changes:
            return []

        guardrail_svc = self.env["rewind.guardrail.service"]
        id_map = self.env["rewind.identity.map"]

        # Walk backwards from newest change to oldest change > target_commit_id
        # so the earliest change after target_commit_id supplies the true target ``old`` value!
        field_targets = {}  # (mname, curr_id, fname) -> item
        created_since = {}  # (mname, curr_id) -> item
        deleted_since = {}  # (mname, orig_id) -> item

        for ch in later_changes:
            mname = ch.model_name
            if mname not in self.env:
                continue
            model_obj = self.env[mname]
            curr_id = id_map.resolve_current_id(mname, ch.res_id)
            rec = model_obj.sudo().browse(curr_id)
            exists = bool(rec.exists())
            label = (rec.display_name if exists else False) or ch.display_name_snapshot or f"{mname},{ch.res_id}"

            if ch.operation == "create":
                # Record was created after target_commit_id -> must be deleted to return to target point
                field_targets = {k: v for k, v in field_targets.items() if (k[0], k[1]) != (mname, curr_id)}
                if exists:
                    verdict = guardrail_svc.evaluate_revert_action(mname, rec, "create")
                    locked = verdict["level"] in ("blocked", "compensation_required")
                    created_since[(mname, curr_id)] = self._item(
                        key=f"pit:create:{ch.id}",
                        change_id=ch.id,
                        model_name=mname,
                        res_id=curr_id,
                        record_label=label,
                        operation="delete_created",
                        field_label=_("Delete Record Created After Target Point"),
                        current_display=label,
                        restore_display=_("Not Yet Created"),
                        selected=not locked,
                        is_locked=locked,
                        risk_level=verdict["level"],
                        compensation_type=verdict.get("compensation_type") or False,
                        note=verdict["message"],
                    )
            elif ch.operation == "unlink":
                if not exists:
                    trash = ch.commit_id.trash_ids.filtered(
                        lambda t: t.root_model == mname and t.root_res_id == ch.res_id and t.state == "deleted"
                    )[:1]
                    deleted_since[(mname, ch.res_id)] = self._item(
                        key=f"pit:unlink:{ch.id}",
                        change_id=ch.id,
                        trash_id=trash.id if trash else False,
                        model_name=mname,
                        res_id=ch.res_id,
                        record_label=label,
                        operation="restore_deleted",
                        field_label=_("Restore Record Deleted After Target Point"),
                        current_display=_("Deleted"),
                        restore_display=label,
                        selected=bool(trash),
                        is_locked=not trash,
                        risk_level="safe" if trash else "blocked",
                        note=_("Restores full relational snapshot.") if trash else _("No snapshot available."),
                    )
            elif ch.operation == "write" and exists and (mname, curr_id) not in created_since:
                for fname, info in ch.get_changes_dict().items():
                    fobj = model_obj._fields.get(fname)
                    if not fobj or not fobj.store or (fobj.compute and not fobj.inverse and fobj.readonly):
                        continue
                    curr_val, curr_disp = _serialize_delta_value(rec, fname, fobj)
                    old_val = info.get("old")
                    old_disp = info.get("old_display", str(old_val))
                    if curr_val == old_val:
                        field_targets.pop((mname, curr_id, fname), None)
                        continue
                    verdict = guardrail_svc.evaluate_revert_action(
                        mname, rec, "write", field_name=fname, old_val=old_val, new_val=curr_val
                    )
                    locked = verdict["level"] in ("blocked", "compensation_required")
                    field_targets[(mname, curr_id, fname)] = self._item(
                        key=f"pit:write:{mname}:{curr_id}:{fname}",
                        change_id=ch.id,
                        model_name=mname,
                        res_id=curr_id,
                        record_label=label,
                        operation="revert_field",
                        field_name=fname,
                        field_label=info.get("string") or fobj.string or fname,
                        old_val=old_val,
                        current_display=curr_disp,
                        restore_display=old_disp,
                        selected=not locked,
                        is_locked=locked,
                        risk_level=verdict["level"],
                        compensation_type=verdict.get("compensation_type") or False,
                        note=verdict["message"],
                    )

        items = list(deleted_since.values()) + list(field_targets.values()) + list(created_since.values())
        self._post_process_plan(items)
        return items

    @api.model
    def rewind_to_point_in_time(self, model_name, res_id, target_commit_id, dry_run=False):
        """Dry-run or execute a full Point-in-Time Rewind of a record (and its child lines)
        back to ``target_commit_id`` across multiple commits."""
        target_commit = self.env["rewind.commit"].sudo().browse(int(target_commit_id))
        if not target_commit.exists():
            raise UserError(_("Target commit %s does not exist.", target_commit_id))
        items = self.plan_point_in_time_rewind(model_name, res_id, target_commit.id)
        if dry_run:
            return self.dry_run_revert(target_commit, selected_items=items)
        guarded = [i for i in items if i["risk_level"] in ("blocked", "compensation_required")]
        if guarded:
            self.env["rewind.alert.rule"].sudo().log_guardrail_block(
                target_commit, guarded[0]["model_name"], guarded[0]["res_id"], guarded[0]["note"]
            )
            raise UserError(_("Point-in-Time Rewind blocked by ERP Guardrail: %s", guarded[0]["note"]))
        if not items:
            raise UserError(_("Record is already identical to its state at commit %s.", target_commit.commit_hash))
        return self.execute_revert(target_commit, selected_items=items)

    # ------------------------------------------------------------------
    # Non-Destructive Branching: Clone Any Historical Version as New Draft
    # ------------------------------------------------------------------
    @api.model
    def clone_version_as_draft(self, model_name, res_id, target_commit_id):
        """Reconstruct a record + its child lines at ``target_commit_id`` and spawn
        a brand-new clean Draft record without mutating the original document
        (works safely even when the original order/invoice is Posted, Paid, or Done!)."""
        if model_name not in self.env:
            raise UserError(_("Model %s is not installed.", model_name))
        target_model = self.env[model_name]
        target_model.check_access("create")

        target_commit = self.env["rewind.commit"].browse(int(target_commit_id))
        if not target_commit.exists():
            raise UserError(_("Target commit %s does not exist.", target_commit_id))
        target_commit.check_access("read")

        timeline = self.env["rewind.change"].get_unified_timeline(
            model_name, int(res_id), include_children=True
        ).sorted("id")
        lineage_ids = set(self.env["rewind.identity.map"].resolve_lineage_ids(model_name, int(res_id)))
        id_map = self.env["rewind.identity.map"]

        def _ckey(mname, rid):
            lids = id_map.resolve_lineage_ids(mname, rid)
            return (mname, min(lids) if lids else rid)

        raw_header = {}
        raw_children = {}  # (child_model, canonical_id) -> {fname: raw_val}

        for ch in timeline:
            if ch.commit_id.id > target_commit.id:
                break
            deltas = ch.get_changes_dict()
            is_root = (ch.model_name == model_name) and (ch.res_id in lineage_ids)
            if is_root:
                if ch.operation == "unlink":
                    raw_header.clear()
                else:
                    for fname, info in deltas.items():
                        if not fname.startswith("_"):
                            raw_header[fname] = info.get("new")
            else:
                ck = _ckey(ch.model_name, ch.res_id)
                if ch.operation == "unlink":
                    raw_children.pop(ck, None)
                else:
                    cdict = raw_children.setdefault(ck, {"__model__": ch.model_name})
                    for fname, info in deltas.items():
                        if not fname.startswith("_"):
                            cdict[fname] = info.get("new")

        if not raw_header:
            raise UserError(_("No historical field data available at commit %s.", target_commit.commit_hash))

        skip_fields = {
            "id", "state", "posted_before", "inalterable_hash", "invoice_status",
            "delivery_status", "locked", "payment_state", "procurement_group_id",
            "access_token", "transaction_ids", "invoice_ids", "picking_ids",
            "return_id", "move_id", "order_id",
        }
        sequenced_models = {"sale.order", "purchase.order", "account.move", "stock.picking", "mrp.production"}

        def _seed_from_live(m_obj, rec_id, is_child=False):
            """Seed copyable baseline fields from the live record when cloning legacy records
            that existed before Odoo Time Machine started tracking them (ensures required fields like partner_id)."""
            live = m_obj.sudo().browse(rec_id)
            if not live.exists():
                return {}
            try:
                copied = live.copy_data()[0]
            except Exception:
                return {}
            base = {}
            for fname, val in copied.items():
                if fname in skip_fields:
                    continue
                if not is_child and fname == "name" and m_obj._name in sequenced_models:
                    continue
                fobj = m_obj._fields.get(fname)
                if not fobj or not fobj.store or fobj.type == "one2many" or fobj.related:
                    continue
                if fobj.compute and not fobj.inverse and fobj.readonly:
                    continue
                base[fname] = val
            return base

        def _build_create_vals(m_obj, raw_dict, is_child=False, parent_fname=None, parent_new_id=None, live_id=None):
            vals = _seed_from_live(m_obj, live_id, is_child=is_child) if live_id else {}
            for fname, rval in raw_dict.items():
                if fname.startswith("__") or fname in skip_fields:
                    continue
                if not is_child and fname == "name" and m_obj._name in sequenced_models:
                    continue
                fobj = m_obj._fields.get(fname)
                if not fobj or not fobj.store or fobj.type == "one2many" or fobj.related:
                    continue
                if fobj.compute and not fobj.inverse and fobj.readonly:
                    continue
                vals[fname] = _to_orm_write_val(self.env, m_obj, fname, rval)
            if is_child and parent_fname and parent_new_id:
                vals[parent_fname] = parent_new_id
            return vals

        current_root_id = self.env["rewind.identity.map"].resolve_current_id(model_name, int(res_id))
        root_vals = _build_create_vals(target_model, raw_header, is_child=False, live_id=current_root_id)
        provenance = f"[Desde {target_commit.commit_hash}]"
        if "client_order_ref" in target_model._fields:
            base_ref = root_vals.get("client_order_ref") or ""
            root_vals["client_order_ref"] = f"{base_ref} {provenance}".strip()
        elif "ref" in target_model._fields and model_name != "res.partner":
            base_ref = root_vals.get("ref") or ""
            root_vals["ref"] = f"{base_ref} {provenance}".strip()
        elif "name" in root_vals and isinstance(root_vals["name"], str):
            root_vals["name"] = f"{root_vals['name']} {provenance}"

        # Map child model -> inverse Many2one field pointing to model_name
        child_inv_map = {}
        for fobj in target_model._fields.values():
            if fobj.type == "one2many" and fobj.comodel_name and fobj.inverse_name:
                child_inv_map.setdefault(fobj.comodel_name, fobj.inverse_name)

        created_children = 0
        cloned_live_child_keys = set()
        # Identify child lines created AFTER target_commit_id so we don't include future lines
        future_created_children = set()
        for ch in self.env["rewind.change"].sudo().search(
            [
                ("parent_model", "=", model_name),
                ("parent_res_id", "in", self.env["rewind.identity.map"].resolve_lineage_ids(model_name, int(res_id))),
                ("operation", "=", "create"),
                ("commit_id", ">", int(target_commit_id)),
            ]
        ):
            live_cid = self.env["rewind.identity.map"].resolve_current_id(ch.model_name, ch.res_id)
            future_created_children.add((ch.model_name, live_cid))

        with self.env["rewind.commit"].rewind_checkpoint(
            label=f"Clonado borrador desde {target_commit.commit_hash}", origin="revert"
        ):
            new_root = target_model.create(root_vals)
            for (_cm, _cid), cdict in raw_children.items():
                cm_name = cdict["__model__"]
                if cm_name not in self.env:
                    continue
                # Skip auto-balanced journal items (tax/receivable) on account.move; keep product/invoice lines
                if cm_name == "account.move.line" and cdict.get("display_type") in ("payment_term", "tax"):
                    continue
                inv_fname = child_inv_map.get(cm_name)
                if not inv_fname:
                    cfg_child = self.env["rewind.model.config"].get_model_config(cm_name)
                    inv_fname = cfg_child.get("parent_field_name") if cfg_child else None
                if not inv_fname:
                    continue
                child_model = self.env[cm_name]
                child_model.check_access("create")
                live_cid = self.env["rewind.identity.map"].resolve_current_id(cm_name, _cid)
                cloned_live_child_keys.add((cm_name, live_cid))
                cvals = _build_create_vals(
                    child_model,
                    cdict,
                    is_child=True,
                    parent_fname=inv_fname,
                    parent_new_id=new_root.id,
                    live_id=live_cid,
                )
                child_model.create(cvals)
                created_children += 1

            # Also clone untouched baseline One2many cascade lines from live_root (for legacy records
            # whose lines existed before Odoo Time Machine started tracking them!)
            live_root = target_model.sudo().browse(current_root_id)
            if live_root.exists():
                for fname, fobj in target_model._fields.items():
                    if fobj.type != "one2many" or not fobj.comodel_name or not fobj.inverse_name:
                        continue
                    cm_name = fobj.comodel_name
                    if cm_name not in self.env or not self.env["rewind.model.config"].get_model_config(cm_name):
                        continue
                    inv_field = self.env[cm_name]._fields.get(fobj.inverse_name)
                    if not inv_field or getattr(inv_field, "ondelete", None) != "cascade":
                        continue
                    child_model = self.env[cm_name]
                    if not child_model.has_access("create"):
                        continue
                    for live_child in live_root[fname]:
                        if (cm_name, live_child.id) in cloned_live_child_keys:
                            continue
                        if (cm_name, live_child.id) in future_created_children:
                            continue
                        if cm_name == "account.move.line" and getattr(live_child, "display_type", False) in ("payment_term", "tax"):
                            continue
                        cvals = _seed_from_live(child_model, live_child.id, is_child=True)
                        cvals[fobj.inverse_name] = new_root.id
                        child_model.create(cvals)
                        created_children += 1

        return {
            "new_id": new_root.id,
            "new_name": new_root.display_name,
            "model_name": model_name,
            "child_count": created_children,
            "source_commit_hash": target_commit.commit_hash,
        }

    # ------------------------------------------------------------------
    # Human-Centric UX: Named Bookmarks, Field Micro-History & Single-Field Revert
    # ------------------------------------------------------------------
    @api.model
    def create_named_bookmark(self, model_name, res_id, label):
        """Create a human-named Safe Point (milestone bookmark) capturing the current
        record baseline so non-technical users can jump back by name instead of hash."""
        if model_name not in self.env:
            raise UserError(_("Model %s is not installed.", model_name))
        self.env["rewind.commit"].check_access("write")
        rec = self.env[model_name].browse(int(res_id))
        if not rec.exists():
            raise UserError(_("Record no longer exists."))
        rec.check_access("read")

        clean_label = (label or "").strip() or _("Punto seguro guardado")
        commit = self.env["rewind.commit"].start_new_commit(
            label=clean_label, origin="ui"
        )
        commit.sudo().with_context(rewind_skip_tracking=True).write({"is_bookmark": True})

        cfg = self.env["rewind.model.config"].get_model_config(model_name) or {
            "field_mode": "all",
            "field_names": frozenset(),
        }
        cfg_model = self.env["rewind.model.config"]
        baseline = {}
        for fname, fobj in rec._fields.items():
            if not cfg_model.is_field_tracked(cfg, fname, fobj):
                continue
            try:
                val, disp = _serialize_delta_value(rec, fname, fobj)
            except Exception:
                continue
            if val not in (False, "", [], None):
                baseline[fname] = {
                    "old": val,
                    "new": val,
                    "old_display": disp,
                    "new_display": disp,
                    "ttype": fobj.type,
                    "string": fobj._description_string(self.env) or fname,
                }

        self.env["rewind.change"].sudo().with_context(rewind_skip_tracking=True).create(
            {
                "commit_id": commit.id,
                "model_name": model_name,
                "res_id": rec.id,
                "display_name_snapshot": rec.display_name,
                "operation": "write",
                "changes_json": json.dumps(baseline, default=str),
            }
        )
        commit._seal_chain_hash()
        self.env.cr._rewind_commit_id = None
        return {
            "commit_id": commit.id,
            "commit_hash": commit.commit_hash,
            "label": clean_label,
        }

    @api.model
    def get_record_field_histories(self, model_name, res_id):
        """Return per-field evolution dictionary for the Live Form Field Inspector."""
        if model_name not in self.env:
            return {}
        self.env["rewind.change"].check_access("read")
        current_id = self.env["rewind.identity.map"].resolve_current_id(model_name, int(res_id))
        rec = self.env[model_name].sudo().browse(current_id)
        exists = bool(rec.exists())

        changes = self.env["rewind.change"].get_unified_timeline(
            model_name, int(res_id), include_children=True
        ).sorted("id")

        fields_hist = {}
        for ch in changes:
            if ch.commit_id.is_bookmark:
                continue
            target_model = ch.model_name
            if target_model not in self.env:
                continue
            is_child = target_model != model_name
            target_id = self.env["rewind.identity.map"].resolve_current_id(target_model, ch.res_id)
            target_rec = self.env[target_model].sudo().browse(target_id)
            target_exists = bool(target_rec.exists())
            if is_child and not target_exists:
                continue
            child_prefix = ""
            if is_child:
                cname = (target_rec.display_name or ch.display_name_snapshot or f"#{target_id}").strip()
                if len(cname) > 28:
                    cname = cname[:26] + "…"
                child_prefix = f"{cname} · "

            deltas = ch.get_changes_dict()
            for fname, info in deltas.items():
                if fname.startswith("_") or fname not in self.env[target_model]._fields:
                    continue
                fobj = self.env[target_model]._fields[fname]
                if fobj.compute and not fobj.inverse and fobj.readonly:
                    continue
                if fname in (
                    "margin",
                    "margin_percent",
                    "price_subtotal",
                    "price_total",
                    "price_tax",
                    "price_reduce_taxexcl",
                    "price_reduce_taxinc",
                    "amount_untaxed",
                    "amount_tax",
                    "amount_total",
                    "tax_totals",
                ):
                    continue
                curr_val, curr_disp = (
                    _serialize_delta_value(target_rec, fname, fobj) if target_exists else (False, "")
                )
                entry_key = f"{target_model}:{target_id}:{fname}" if is_child else fname
                field_lbl = info.get("string") or fobj.string or fname
                entry = fields_hist.setdefault(
                    entry_key,
                    {
                        "field": entry_key,
                        "target_model": target_model,
                        "target_res_id": target_id,
                        "target_field": fname,
                        "is_child": is_child,
                        "label": f"{child_prefix}{field_lbl}",
                        "current_display": curr_disp,
                        "current_val": curr_val,
                        "steps": [],
                    },
                )
                entry["current_display"] = curr_disp
                entry["current_val"] = curr_val
                entry["steps"].append(
                    {
                        "commit_id": ch.commit_id.id,
                        "commit_hash": ch.commit_hash,
                        "operation": ch.operation,
                        "old_val": info.get("old"),
                        "new_val": info.get("new"),
                        "old_display": info.get("old_display", str(info.get("old", ""))),
                        "new_display": info.get("new_display", str(info.get("new", ""))),
                        "user_name": ch.user_id.name or "",
                        "date_iso": ch.create_date.isoformat() if ch.create_date else "",
                    }
                )

        # Keep only fields that were actually modified (or have >1 distinct state) and order steps newest-first
        result = {}
        for fname, fdata in fields_hist.items():
            has_write = any(s["operation"] == "write" for s in fdata["steps"])
            if has_write:
                fdata["steps"].reverse()
                result[fname] = fdata
        return result

    @api.model
    def revert_single_field(self, model_name, res_id, field_name, target_value):
        """Micro-Rewind: safely restore a single field on a record to a specific
        historical value while enforcing calling-user ACLs and ERP Domain Guardrails."""
        if model_name not in self.env:
            raise UserError(_("Model %s is not installed.", model_name))
        self.env["rewind.commit"].check_access("write")
        model_obj = self.env[model_name]
        model_obj.check_access("write")

        current_id = self.env["rewind.identity.map"].resolve_current_id(model_name, int(res_id))
        rec = model_obj.browse(current_id)
        if not rec.exists():
            raise UserError(_("Record no longer exists."))
        rec.check_access("write")

        fobj = model_obj._fields.get(field_name)
        if not fobj or not fobj.store or (fobj.compute and not fobj.inverse and fobj.readonly):
            raise UserError(_("Field '%s' cannot be restored directly.", field_name))

        curr_val, _curr_disp = _serialize_delta_value(rec, field_name, fobj)
        verdict = self.env["rewind.guardrail.service"].evaluate_revert_action(
            model_name, rec.sudo(), "write", field_name=field_name, old_val=target_value, new_val=curr_val
        )
        if verdict["level"] in ("blocked", "compensation_required"):
            raise UserError(verdict["message"])

        orm_val = _to_orm_write_val(self.env, model_obj, field_name, target_value)
        f_label = fobj._description_string(self.env) or field_name
        with self.env["rewind.commit"].rewind_checkpoint(
            label=_("Field restored: %s", f_label), origin="revert"
        ) as rev_commit:
            rec.write({field_name: orm_val})

        _new_val, new_disp = _serialize_delta_value(rec, field_name, fobj)
        return {
            "field": field_name,
            "label": f_label,
            "new_display": new_disp,
            "revert_commit_hash": rev_commit.commit_hash,
        }

    # ------------------------------------------------------------------
    # Company-Wide Incident Recovery (By Person, Timeframe, Import, or AI)
    # ------------------------------------------------------------------
    @api.model
    def _human_model_label(self, model_name):
        friendly = {
            "sale.order": "Pedido",
            "sale.order.line": "Línea de pedido",
            "account.move": "Factura",
            "account.move.line": "Línea contable",
            "account.payment": "Pago",
            "stock.picking": "Albarán",
            "stock.move": "Movimiento de stock",
            "res.partner": "Contacto",
            "res.partner.bank": "Cuenta bancaria",
            "product.template": "Producto",
            "product.product": "Producto",
            "purchase.order": "Pedido de compra",
            "purchase.order.line": "Línea de compra",
            "ir.config_parameter": "Parámetro de sistema",
        }
        return friendly.get(model_name, model_name)

    @api.model
    def _compute_since_datetime(self, timeframe="1h", since_iso=None):
        now = fields.Datetime.now()
        if timeframe == "custom" and since_iso:
            return fields.Datetime.from_string(since_iso.replace("T", " ")[:19])
        if timeframe == "15m":
            return fields.Datetime.subtract(now, minutes=15)
        if timeframe == "1h":
            return fields.Datetime.subtract(now, hours=1)
        if timeframe == "today":
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        if timeframe == "24h":
            return fields.Datetime.subtract(now, hours=24)
        return fields.Datetime.subtract(now, days=7)

    @api.model
    def preview_incident_recovery(self, timeframe="1h", since_iso=None, user_id=None, origin=None, deleted_only=False):
        """Preview a company-wide rollback by Person, Timeframe, Import, or AI Agent
        in plain human language with ERP Guardrail risk classification."""
        self.env["rewind.commit"].check_access("read")
        since_dt = self._compute_since_datetime(timeframe=timeframe, since_iso=since_iso)

        domain = [
            ("create_date", ">=", since_dt),
            ("state", "!=", "reverted"),
            ("origin", "not in", ("revert", "compensation")),
            ("is_bookmark", "=", False),
        ]
        if user_id:
            domain.append(("user_id", "=", int(user_id)))
        if origin:
            domain.append(("origin", "=", origin))

        commits = self.env["rewind.commit"].search(domain, order="id desc", limit=100)
        if deleted_only:
            commits = commits.filtered(lambda c: bool(c.trash_ids.filtered(lambda t: t.state == "deleted")))

        edited = 0
        created = 0
        deleted = 0
        guarded_commits = 0
        safe_commit_ids = []
        items_preview = []

        for c in commits:
            changes = c.change_ids
            if not changes and not c.trash_ids:
                continue
            plan = self.plan_revert(c)
            is_guarded = any(i["risk_level"] in ("blocked", "compensation_required") for i in plan)
            if is_guarded:
                guarded_commits += 1
            else:
                safe_commit_ids.append(c.id)

            c_edits = len(changes.filtered(lambda ch: ch.operation == "write"))
            c_creates = len(changes.filtered(lambda ch: ch.operation == "create"))
            c_dels = len(changes.filtered(lambda ch: ch.operation == "unlink"))
            edited += c_edits
            created += c_creates
            deleted += c_dels

            first_ch = changes[:1]
            doc_label = first_ch.display_name_snapshot if first_ch else (c.checkpoint_label or c.summary)
            model_lbl = self._human_model_label(first_ch.model_name) if first_ch else ""
            if len(changes) > 1:
                human_desc = f"{len(changes)} registros ({model_lbl})" if model_lbl else f"{len(changes)} registros"
            elif c_dels:
                human_desc = f"Eliminado {model_lbl} {doc_label}".strip()
            elif c_creates:
                human_desc = f"Creado {model_lbl} {doc_label}".strip()
            else:
                human_desc = f"Editado {model_lbl} {doc_label}".strip()

            items_preview.append(
                {
                    "commit_id": c.id,
                    "commit_hash": c.commit_hash,
                    "human_desc": c.checkpoint_label or human_desc,
                    "user_name": c.user_id.name,
                    "origin": c.origin,
                    "date_iso": c.create_date.isoformat() if c.create_date else "",
                    "is_guarded": is_guarded,
                    "record_count": len(changes),
                }
            )

        return {
            "since_iso": since_dt.isoformat(),
            "commit_count": len(items_preview),
            "safe_commit_ids": safe_commit_ids,
            "edited_count": edited,
            "created_count": created,
            "deleted_count": deleted,
            "guarded_count": guarded_commits,
            "items": items_preview[:20],
        }

    @api.model
    def execute_incident_recovery(self, commit_ids):
        """Execute company-wide incident rollback across matched safe commits (newest first),
        automatically protecting any guardrail-locked fiscal/stock commits."""
        self.env["rewind.commit"].check_access("write")
        ids = [int(i) for i in (commit_ids or [])]
        if not ids:
            raise UserError(_("No hay cambios seguros seleccionados para deshacer."))
        commits = self.env["rewind.commit"].browse(ids).exists().sorted("id", reverse=True)

        reverted = 0
        skipped_guarded = 0
        for c in commits:
            if c.state == "reverted":
                continue
            plan = self.plan_revert(c)
            if any(i["risk_level"] in ("blocked", "compensation_required") for i in plan):
                skipped_guarded += 1
                continue
            actionable = [i for i in plan if i.get("selected") and i["operation"] != "skip"]
            if not actionable:
                continue
            self.execute_revert(c, selected_items=plan)
            reverted += 1

        return {
            "reverted_commits": reverted,
            "skipped_guarded": skipped_guarded,
        }
