from odoo import api, fields, models, _
from odoo.exceptions import UserError


class RewindRestoreRequest(models.Model):
    """Maker-Checker Governance & Approval Request for Restricted or Guarded Restores.

    Allows any user who encounters a target-model permission boundary or an ERP
    Domain Guardrail (e.g. needing a Credit Note or Stock Return) to submit a
    1-click request carrying the exact PostgreSQL Savepoint Dry-Run Impact Report
    for 1-click Manager/Admin approval and execution.
    """

    _name = "rewind.restore.request"
    _description = "Odoo Time Machine Restore & Compensation Approval Request"
    _order = "id desc"

    name = fields.Char(string="Reference", compute="_compute_name", store=True)
    commit_id = fields.Many2one("rewind.commit", string="Target Commit", required=True, ondelete="cascade", index=True)
    target_model = fields.Char(string="Model", required=True, index=True)
    target_res_id = fields.Integer(string="Record ID", required=True)
    target_name = fields.Char(string="Document")

    request_mode = fields.Selection(
        [
            ("revert_commit", "Revert Commit"),
            ("point_in_time", "Point-in-Time Rewind"),
            ("recycle_bin", "Recycle Bin Restore"),
            ("compensation", "ERP Business Compensation"),
        ],
        default="revert_commit",
        required=True,
    )
    trash_id = fields.Many2one("rewind.trash.snapshot", string="Recycle Bin Snapshot", ondelete="set null")
    compensation_type = fields.Char(string="Compensation Type")

    requester_id = fields.Many2one(
        "res.users",
        string="Requested By",
        default=lambda self: self.env.user,
        required=True,
        readonly=True,
        index=True,
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
        index=True,
    )
    reason = fields.Text(string="Reason / Context", required=True)
    overall_risk = fields.Selection(
        [
            ("safe", "Safe"),
            ("warning", "Warning"),
            ("compensation_required", "Compensation Required"),
            ("blocked", "Blocked / Needs Admin"),
        ],
        default="warning",
        readonly=True,
    )
    dry_run_summary = fields.Text(string="Savepoint Dry-Run Report", readonly=True)

    state = fields.Selection(
        [
            ("pending", "Pending Approval"),
            ("approved", "Approved & Executed"),
            ("rejected", "Rejected"),
        ],
        default="pending",
        required=True,
        index=True,
    )
    reviewer_id = fields.Many2one("res.users", string="Reviewed By", readonly=True)
    review_date = fields.Datetime(string="Reviewed On", readonly=True)
    review_note = fields.Text(string="Reviewer Note")
    executed_commit_id = fields.Many2one("rewind.commit", string="Executed Commit", readonly=True)

    @api.depends("commit_id.commit_hash", "target_name", "target_model", "request_mode")
    def _compute_name(self):
        modes = dict(self._fields["request_mode"]._description_selection(self.env))
        for req in self:
            doc = req.target_name or f"{req.target_model}#{req.target_res_id}"
            req.name = f"{doc} · {modes.get(req.request_mode, req.request_mode)}"

    @api.model
    def submit_request(self, commit_id, target_model, target_res_id, reason=None, request_mode="revert_commit"):
        """Create a Maker-Checker request enriched automatically with a Savepoint Dry-Run summary."""
        self.env["rewind.commit"].check_access("read")
        commit = self.env["rewind.commit"].browse(int(commit_id))
        if not commit.exists():
            raise UserError(_("Target commit not found."))
        commit.check_access("read")

        # Run dry-run analysis using sudo read-only inspection so the manager sees full impact
        engine = self.env["rewind.restore.engine"].sudo()
        if request_mode == "point_in_time" and target_model and target_res_id:
            report = engine.rewind_to_point_in_time(target_model, int(target_res_id), commit.id, dry_run=True)
        else:
            report = engine.dry_run_revert(commit)

        comp_items = report.get("compensation_items") or []
        comp_type = comp_items[0].get("compensation_type") if comp_items else False
        if comp_type and request_mode in ("revert_commit", "point_in_time"):
            request_mode = "compensation"

        trash = commit.trash_ids[:1]
        if trash and trash.state == "deleted" and request_mode == "revert_commit":
            request_mode = "recycle_bin"

        doc_name = f"{target_model},{target_res_id}"
        if target_model in self.env and target_res_id:
            rec = self.env[target_model].sudo().browse(int(target_res_id))
            if rec.exists():
                doc_name = rec.display_name
            elif trash:
                doc_name = trash.root_name

        risks = dict(self._fields["overall_risk"]._description_selection(self.env))
        summary_lines = [
            _("Risk: %s", risks.get(report["overall_risk"], report["overall_risk"])),
            _(
                "Simulated effects: %(modify)s modified, %(create)s created or restored, %(delete)s deleted",
                modify=report["will_modify"], create=report["will_create"], delete=report["will_delete"],
            ),
            _(
                "Conflicts: %(conflicts)s | Warnings: %(warnings)s | Guardrails: %(guardrails)s",
                conflicts=report["conflict_count"], warnings=report["semantic_warning_count"],
                guardrails=report["blocked_count"] + report["compensation_count"],
            ),
        ]
        if report.get("recomputed_preview"):
            summary_lines.extend(f"• {p}" for p in report["recomputed_preview"][:8])

        return self.create(
            {
                "commit_id": commit.id,
                "target_model": target_model or (trash.root_model if trash else "rewind.commit"),
                "target_res_id": int(target_res_id or (trash.root_res_id if trash else commit.id)),
                "target_name": doc_name,
                "request_mode": request_mode,
                "trash_id": trash.id if trash else False,
                "compensation_type": comp_type or False,
                "reason": reason or _("Approval requested from Odoo Time Machine interface."),
                "overall_risk": report["overall_risk"],
                "dry_run_summary": "\n".join(summary_lines),
                "company_id": commit.company_id.id or self.env.company.id,
            }
        )

    def _ensure_admin_reviewer(self):
        if not (self.env.su or self.env.user.has_group("odoo_rewind.group_rewind_admin") or self.env.user.has_group("base.group_system")):
            raise UserError(_("Only an Odoo Time Machine Administrator can approve or reject restore requests."))

    def action_approve_and_execute(self):
        """Approve and execute the requested restore or ERP business compensation."""
        self.ensure_one()
        # Belay Spec §7: Structural No-Self-Approval — an AI agent can never approve its own request.
        if self.env.context.get("rewind_in_ai_tool"):
            raise UserError(
                _("Belay Policy §7: An AI agent cannot approve its own restore request. Human administrator approval is required.")
            )
        self._ensure_admin_reviewer()
        if self.state != "pending":
            raise UserError(_("This request has already been processed."))

        executed_commit = self.env["rewind.commit"]
        engine = self.env["rewind.restore.engine"]

        if self.request_mode == "compensation" and self.compensation_type:
            self.env["rewind.guardrail.service"].execute_compensation(
                self.compensation_type,
                self.target_model,
                self.target_res_id,
                reason=f"Approved request #{self.id}: {self.reason}",
            )
            executed_commit = self.env["rewind.commit"].search([("origin", "=", "compensation")], order="id desc", limit=1)
        elif self.request_mode == "recycle_bin" and self.trash_id:
            self.trash_id.action_restore_snapshot()
            executed_commit = self.trash_id.restored_commit_id
        elif self.request_mode == "point_in_time":
            res = engine.rewind_to_point_in_time(self.target_model, self.target_res_id, self.commit_id.id, dry_run=False)
            executed_commit = res["revert_commit"]
        else:
            res = engine.execute_revert(self.commit_id)
            executed_commit = res["revert_commit"]

        self.write(
            {
                "state": "approved",
                "reviewer_id": self.env.uid,
                "review_date": fields.Datetime.now(),
                "executed_commit_id": executed_commit.id if executed_commit else False,
            }
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Request Approved & Executed"),
                "message": _("Executed restore request for %s.", self.target_name),
                "type": "success",
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},  # show the new state
            },
        }

    def action_reject(self):
        self.ensure_one()
        self._ensure_admin_reviewer()
        if self.state != "pending":
            raise UserError(_("This request has already been processed."))
        self.write(
            {
                "state": "rejected",
                "reviewer_id": self.env.uid,
                "review_date": fields.Datetime.now(),
            }
        )
