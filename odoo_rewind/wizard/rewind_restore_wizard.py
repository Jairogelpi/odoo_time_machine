import json

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class RewindRestoreWizard(models.TransientModel):
    """Interactive Safe Restore Wizard with real PostgreSQL Savepoint Dry-Run
    simulation, semantic dependency warnings, and 1-click ERP Compensation.
    """

    _name = "rewind.restore.wizard"
    _description = "Odoo Time Machine Safe Restore & Dry-Run Wizard"

    commit_id = fields.Many2one("rewind.commit", string="Target Commit", required=True, readonly=True)
    line_ids = fields.One2many("rewind.restore.wizard.line", "wizard_id", string="Planned Changes")

    overall_risk = fields.Selection(
        [
            ("safe", "Safe"),
            ("warning", "Warning (Conflicts / Semantic Dependencies)"),
            ("compensation_required", "ERP Compensation Required"),
            ("blocked", "Blocked by Guardrail / Simulation Error"),
        ],
        default="safe",
        readonly=True,
    )
    dry_run_executed = fields.Boolean(default=False, readonly=True)
    dry_run_report = fields.Text(string="Dry-Run Impact Report", readonly=True)
    simulation_error = fields.Text(string="Simulation Error", readonly=True)
    has_compensation = fields.Boolean(compute="_compute_flags")
    can_execute = fields.Boolean(compute="_compute_flags")

    @api.depends("line_ids.selected", "line_ids.is_locked", "line_ids.compensation_type", "simulation_error")
    def _compute_flags(self):
        for wiz in self:
            wiz.has_compensation = any(bool(l.compensation_type) for l in wiz.line_ids)
            wiz.can_execute = any(l.selected and not l.is_locked for l in wiz.line_ids) and not wiz.simulation_error

    @api.model
    def create_from_commit(self, commit):
        engine = self.env["rewind.restore.engine"]
        report = engine.dry_run_revert(commit)
        wiz = self.create(
            {
                "commit_id": commit.id,
                "overall_risk": report["overall_risk"],
                "dry_run_executed": True,
                "simulation_error": report.get("simulation_error") or False,
                "dry_run_report": self._format_report(report),
            }
        )
        line_vals = []
        for item in report["items"]:
            line_vals.append(
                {
                    "wizard_id": wiz.id,
                    "item_key": item["key"],
                    "change_id": item.get("change_id") or False,
                    "trash_id": item.get("trash_id") or False,
                    "model_name": item["model_name"],
                    "res_id": item["res_id"],
                    "record_label": item["record_label"],
                    "operation": item["operation"],
                    "field_name": item.get("field_name") or False,
                    "field_label": item.get("field_label") or "",
                    "old_val_json": json.dumps(item.get("old_val"), default=str),
                    "current_display": item.get("current_display") or "",
                    "restore_display": item.get("restore_display") or "",
                    "selected": item.get("selected", False),
                    "is_locked": item.get("is_locked", False),
                    "has_conflict": item.get("has_conflict", False),
                    "semantic_warning": item.get("semantic_warning", False),
                    "risk_level": item.get("risk_level", "safe"),
                    "compensation_type": item.get("compensation_type") or False,
                    "semantic_action": item.get("semantic_action") or False,
                    "note": item.get("note") or "",
                }
            )
        if line_vals:
            self.env["rewind.restore.wizard.line"].create(line_vals)
        return wiz

    @api.model
    def _format_report(self, report):
        lines = [
            f"Risk Level: {report['overall_risk'].upper()}",
            f"Planned Effects (verified in PostgreSQL savepoint): "
            f"{report['will_modify']} modified, {report['will_create']} restored/created, {report['will_delete']} deleted.",
            f"Conflicts: {report['conflict_count']} | Semantic Warnings: {report['semantic_warning_count']} | "
            f"Blocked: {report['blocked_count']} | Compensation Required: {report['compensation_count']}",
        ]
        if report.get("recomputed_preview"):
            lines.append("\nSimulated Outcomes:")
            lines.extend(f"  • {p}" for p in report["recomputed_preview"])
        if report.get("simulation_error"):
            lines.append(f"\nSimulation Error:\n  {report['simulation_error']}")
        return "\n".join(lines)

    def _serialize_selected_items(self):
        self.ensure_one()
        items = []
        for l in self.line_ids:
            items.append(
                {
                    "key": l.item_key,
                    "change_id": l.change_id.id if l.change_id else False,
                    "trash_id": l.trash_id.id if l.trash_id else False,
                    "model_name": l.model_name,
                    "res_id": l.res_id,
                    "record_label": l.record_label,
                    "operation": l.operation,
                    "field_name": l.field_name or False,
                    "field_label": l.field_label,
                    "old_val": json.loads(l.old_val_json) if l.old_val_json else None,
                    "current_display": l.current_display,
                    "restore_display": l.restore_display,
                    "selected": l.selected,
                    "is_locked": l.is_locked,
                    "has_conflict": l.has_conflict,
                    "semantic_warning": l.semantic_warning,
                    "risk_level": l.risk_level,
                    "compensation_type": l.compensation_type or False,
                    "semantic_action": l.semantic_action or False,
                    "note": l.note or "",
                }
            )
        return items

    def action_run_dry_run(self):
        self.ensure_one()
        report = self.env["rewind.restore.engine"].dry_run_revert(
            self.commit_id, selected_items=self._serialize_selected_items()
        )
        self.write(
            {
                "overall_risk": report["overall_risk"],
                "dry_run_executed": True,
                "simulation_error": report.get("simulation_error") or False,
                "dry_run_report": self._format_report(report),
            }
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_confirm_restore(self):
        self.ensure_one()
        res = self.env["rewind.restore.engine"].execute_revert(
            self.commit_id, selected_items=self._serialize_selected_items()
        )
        revert_commit = res["revert_commit"]
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Safe Restore Completed"),
                "message": _("Created revert commit %s.", revert_commit.commit_hash),
                "type": "success",
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    def action_execute_compensation(self):
        self.ensure_one()
        comp_line = self.line_ids.filtered(lambda l: l.compensation_type)[:1]
        if not comp_line:
            raise UserError(_("No ERP business compensation action is required for this commit."))
        res = self.env["rewind.guardrail.service"].execute_compensation(
            comp_line.compensation_type, comp_line.model_name, comp_line.res_id
        )
        return res.get("action") or {"type": "ir.actions.act_window_close"}

    def action_request_approval(self):
        """Submit a 1-click Maker-Checker approval request to a Odoo Time Machine Administrator."""
        self.ensure_one()
        first_line = self.line_ids[:1]
        req = self.env["rewind.restore.request"].submit_request(
            commit_id=self.commit_id.id,
            target_model=first_line.model_name if first_line else "rewind.commit",
            target_res_id=first_line.res_id if first_line else self.commit_id.id,
            reason=_("Requested from Safe Restore Wizard on commit %s.", self.commit_id.commit_hash),
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Approval Requested"),
                "message": _("Submitted request '%s' to Odoo Time Machine Administrators.", req.name),
                "type": "info",
                "next": {"type": "ir.actions.act_window_close"},
            },
        }


class RewindRestoreWizardLine(models.TransientModel):
    _name = "rewind.restore.wizard.line"
    _description = "Odoo Time Machine Safe Restore Wizard Line"

    wizard_id = fields.Many2one("rewind.restore.wizard", required=True, ondelete="cascade")
    item_key = fields.Char(required=True)
    change_id = fields.Many2one("rewind.change")
    trash_id = fields.Many2one("rewind.trash.snapshot")
    model_name = fields.Char(readonly=True)
    res_id = fields.Integer(readonly=True)
    record_label = fields.Char(string="Record", readonly=True)
    operation = fields.Char(readonly=True)
    field_name = fields.Char(readonly=True)
    field_label = fields.Char(string="Field / Action", readonly=True)
    old_val_json = fields.Text(readonly=True)
    current_display = fields.Char(string="Current Value", readonly=True)
    restore_display = fields.Char(string="Value to Restore", readonly=True)

    selected = fields.Boolean(string="Revert", default=True)
    is_locked = fields.Boolean(readonly=True)
    has_conflict = fields.Boolean(readonly=True)
    semantic_warning = fields.Boolean(readonly=True)
    risk_level = fields.Selection(
        [
            ("safe", "Safe"),
            ("warning", "Warning"),
            ("compensation_required", "Compensation Required"),
            ("blocked", "Blocked"),
        ],
        readonly=True,
    )
    compensation_type = fields.Char(readonly=True)
    semantic_action = fields.Char(readonly=True)
    note = fields.Char(string="Guardrail / Conflict Note", readonly=True)
