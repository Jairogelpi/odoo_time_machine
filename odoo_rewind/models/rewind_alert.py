from odoo import api, fields, models, _


class RewindAlertRule(models.Model):
    _name = "rewind.alert.rule"
    _description = "Odoo Time Machine Suspicious Activity & Alert Rule"
    _order = "severity desc, id"

    name = fields.Char(required=True, translate=True)
    active = fields.Boolean(default=True)
    trigger_type = fields.Selection(
        [
            ("mass_delete", "Mass Deletion"),
            ("bulk_write", "Bulk Modification"),
            ("sensitive_config", "Sensitive Configuration Change"),
            ("guardrail_block", "ERP Guardrail Blocked Revert"),
        ],
        required=True,
    )
    threshold = fields.Integer(default=5, help="Record count threshold for mass_delete / bulk_write.")
    severity = fields.Selection(
        [
            ("low", "Low"),
            ("medium", "Medium"),
            ("high", "High"),
            ("critical", "Critical"),
        ],
        default="medium",
        required=True,
    )

    @api.model
    def evaluate_commit(self, commit):
        """Evaluate active alert rules against a commit."""
        rules = self.sudo().search([("active", "=", True)])
        if not rules:
            return
        changes = commit.change_ids
        if not changes:
            return
        event_model = self.env["rewind.alert.event"].sudo().with_context(rewind_skip_tracking=True)
        cfg_map = self.env["rewind.model.config"].get_tracked_map()

        for rule in rules:
            if rule.trigger_type == "mass_delete":
                del_count = len(changes.filtered(lambda c: c.operation == "unlink"))
                if del_count >= rule.threshold:
                    self._create_unique_event(
                        event_model,
                        rule,
                        commit,
                        _("Mass deletion: %s records deleted in commit %s.", del_count, commit.commit_hash),
                    )
            elif rule.trigger_type == "bulk_write":
                write_count = len(changes.filtered(lambda c: c.operation == "write"))
                if write_count >= rule.threshold:
                    self._create_unique_event(
                        event_model,
                        rule,
                        commit,
                        _("Bulk modification: %s records modified in commit %s.", write_count, commit.commit_hash),
                    )
            elif rule.trigger_type == "sensitive_config":
                cfg_changes = [
                    c for c in changes if cfg_map.get(c.model_name, {}).get("category") == "configuration"
                ]
                if len(cfg_changes) >= rule.threshold:
                    models_str = ", ".join(sorted({c.model_name for c in cfg_changes}))
                    self._create_unique_event(
                        event_model,
                        rule,
                        commit,
                        _("Sensitive configuration modified (%s) in commit %s.", models_str, commit.commit_hash),
                    )

    @api.model
    def log_guardrail_block(self, commit, model_name, res_id, reason):
        rule = self.sudo().search([("trigger_type", "=", "guardrail_block"), ("active", "=", True)], limit=1)
        event_model = self.env["rewind.alert.event"].sudo().with_context(rewind_skip_tracking=True)
        if rule and commit:
            existing = event_model.search([("rule_id", "=", rule.id), ("commit_id", "=", commit.id)], limit=1)
            if existing:
                return existing
        return event_model.create(
            {
                "rule_id": rule.id if rule else False,
                "commit_id": commit.id if commit else False,
                "user_id": self.env.uid,
                "company_id": commit.company_id.id if commit else self.env.company.id,
                "severity": rule.severity if rule else "critical",
                "message": _("Guardrail blocked revert on %s,%s: %s", model_name, res_id, reason),
            }
        )

    @api.model
    def _create_unique_event(self, event_model, rule, commit, message):
        exists = event_model.search([("rule_id", "=", rule.id), ("commit_id", "=", commit.id)], limit=1)
        if not exists:
            event_model.create(
                {
                    "rule_id": rule.id,
                    "commit_id": commit.id,
                    "user_id": commit.user_id.id,
                    "company_id": commit.company_id.id,
                    "severity": rule.severity,
                    "message": message,
                }
            )


class RewindAlertEvent(models.Model):
    _name = "rewind.alert.event"
    _description = "Odoo Time Machine Security & Audit Alert Event"
    _order = "id desc"

    rule_id = fields.Many2one("rewind.alert.rule", string="Rule", ondelete="set null")
    commit_id = fields.Many2one("rewind.commit", string="Commit", ondelete="cascade")
    user_id = fields.Many2one("res.users", string="User", readonly=True)
    company_id = fields.Many2one("res.company", string="Company", readonly=True, index=True, default=lambda self: self.env.company)
    severity = fields.Selection(
        [
            ("low", "Low"),
            ("medium", "Medium"),
            ("high", "High"),
            ("critical", "Critical"),
        ],
        default="medium",
        required=True,
    )
    message = fields.Text(required=True)
    acknowledged = fields.Boolean(default=False)

    def action_acknowledge(self):
        self.write({"acknowledged": True})
