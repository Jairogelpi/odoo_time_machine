import json

from odoo import api, fields, models


class RewindChange(models.Model):
    """Per-record net-delta change inside a ``rewind.commit``.

    Key improvements over conventional Odoo history modules:
    1. Intra-transaction net-delta collapsing: multiple writes to the same field
       in one commit collapse into a single ``old -> new`` delta (eliminating
       false self-conflicts).
    2. Parent document linking (``parent_model`` / ``parent_res_id``) so child
       line edits (e.g. ``sale.order.line``) appear directly on the parent
       record's Unified Time Machine.
    """

    _name = "rewind.change"
    _description = "Odoo Time Machine Field Change Entry"
    _order = "id desc"

    commit_id = fields.Many2one(
        "rewind.commit",
        string="Commit",
        required=True,
        ondelete="cascade",
        index=True,
    )
    commit_hash = fields.Char(related="commit_id.commit_hash", store=True, readonly=True)
    user_id = fields.Many2one(related="commit_id.user_id", store=True, readonly=True)
    company_id = fields.Many2one(related="commit_id.company_id", store=True, readonly=True, index=True)
    origin = fields.Selection(related="commit_id.origin", store=True, readonly=True)

    model_name = fields.Char(string="Model", required=True, index=True)
    res_id = fields.Integer(string="Record ID", required=True, index=True)
    display_name_snapshot = fields.Char(string="Record Name")

    parent_model = fields.Char(string="Parent Model", index=True)
    parent_res_id = fields.Integer(string="Parent Record ID", index=True)

    operation = fields.Selection(
        [
            ("create", "Created"),
            ("write", "Modified"),
            ("unlink", "Deleted"),
        ],
        required=True,
        index=True,
    )
    changes_json = fields.Text(string="Changes (JSON)", default="{}")
    summary_text = fields.Char(
        string="Summary",
        compute="_compute_summary_text",
        store=True,
    )

    _model_res_idx = models.Index("(model_name, res_id)")
    _parent_idx = models.Index("(parent_model, parent_res_id)")

    @api.depends("operation", "model_name", "display_name_snapshot", "changes_json")
    def _compute_summary_text(self):
        for rec in self:
            data = rec.get_changes_dict()
            label = rec.display_name_snapshot or f"{rec.model_name},{rec.res_id}"
            if rec.operation == "create":
                rec.summary_text = self.env._("Created %s", label)
            elif rec.operation == "unlink":
                rec.summary_text = self.env._("Deleted %s", label)
            else:
                if not data:
                    rec.summary_text = self.env._("Modified %s", label)
                else:
                    snippets = []
                    for fname, info in list(data.items())[:3]:
                        fstring = info.get("string") or fname
                        old_d = info.get("old_display", info.get("old"))
                        new_d = info.get("new_display", info.get("new"))
                        snippets.append(f"{fstring}: {old_d} → {new_d}")
                    more = self.env._(" (+%s more)", len(data) - 3) if len(data) > 3 else ""
                    rec.summary_text = f"{label} — {'; '.join(snippets)}{more}"

    def get_changes_dict(self):
        self.ensure_one()
        if not self.changes_json:
            return {}
        try:
            return json.loads(self.changes_json)
        except (ValueError, TypeError):
            return {}

    def merge_write_delta(self, new_deltas):
        """Collapse subsequent writes to the same record within the same commit.

        Preserves the original ``old`` value from the start of the transaction
        and updates ``new`` to the latest value. Drops fields whose net delta
        became a no-op (``old == new``).
        """
        self.ensure_one()
        current = self.get_changes_dict()
        for fname, info in new_deltas.items():
            if fname in current:
                orig_old = current[fname].get("old")
                orig_old_display = current[fname].get("old_display")
                if orig_old == info.get("new"):
                    current.pop(fname, None)
                else:
                    current[fname] = {
                        **info,
                        "old": orig_old,
                        "old_display": orig_old_display,
                    }
            else:
                if info.get("old") != info.get("new"):
                    current[fname] = info
        self.sudo().with_context(rewind_skip_tracking=True).write(
            {"changes_json": json.dumps(current, default=str)}
        )

    @api.model
    def get_unified_timeline(self, model_name, res_id, include_children=True):
        """Return all changes for a record across its full logical identity lineage,
        optionally including all child line changes (Unified Parent-Child Timeline).
        """
        lineage_ids = self.env["rewind.identity.map"].resolve_lineage_ids(model_name, res_id)
        if include_children:
            domain = [
                "|",
                "&",
                ("model_name", "=", model_name),
                ("res_id", "in", lineage_ids),
                "&",
                ("parent_model", "=", model_name),
                ("parent_res_id", "in", lineage_ids),
            ]
        else:
            domain = [
                ("model_name", "=", model_name),
                ("res_id", "in", lineage_ids),
            ]
        return self.sudo().search(domain, order="id desc")
