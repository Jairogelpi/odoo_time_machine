from odoo import api, fields, models

from ..models.rewind_hooks import field_label


class RewindCompareWizard(models.TransientModel):
    """Side-by-side Version Comparison including child One2many line diffs."""

    _name = "rewind.compare.wizard"
    _description = "Odoo Time Machine Compare Versions Wizard"

    model_name = fields.Char(required=True, readonly=True)
    res_id = fields.Integer(required=True, readonly=True)
    from_commit_id = fields.Many2one("rewind.commit", string="From Commit")
    to_commit_id = fields.Many2one("rewind.commit", string="To Commit (blank = Current)")
    include_children = fields.Boolean(string="Include Child Lines", default=True)
    line_ids = fields.One2many("rewind.compare.wizard.line", "wizard_id", string="Differences")

    @api.model
    def create_for_record(self, model_name, res_id):
        wiz = self.create({"model_name": model_name, "res_id": res_id, "include_children": True})
        rows = wiz._build_diff_vals()
        if rows:
            self.env["rewind.compare.wizard.line"].create(
                [{"wizard_id": wiz.id, **vals} for vals in rows]
            )
        return wiz

    def _build_diff_vals(self):
        self.ensure_one()
        if not self.model_name or not self.res_id:
            return []
        timeline = self.env["rewind.change"].get_unified_timeline(
            self.model_name, self.res_id, include_children=self.include_children
        )
        from_id = self.from_commit_id.id if self.from_commit_id else 0
        to_id = self.to_commit_id.id if self.to_commit_id else 10**12
        filtered = timeline.filtered(lambda c: from_id <= c.commit_id.id <= to_id).sorted("id")
        rows = []
        for ch in filtered:
            deltas = ch.get_changes_dict()
            for fname, info in deltas.items():
                rows.append(
                    {
                        "commit_hash": ch.commit_hash or "",
                        "record_label": ch.display_name_snapshot or f"{ch.model_name},{ch.res_id}",
                        "field_label": field_label(self.env, ch.model_name, fname, info),
                        "old_display": str(info.get("old_display", info.get("old", ""))),
                        "new_display": str(info.get("new_display", info.get("new", ""))),
                    }
                )
        return rows

    @api.onchange("from_commit_id", "to_commit_id", "include_children")
    def _onchange_commits(self):
        if not self.model_name or not self.res_id:
            return
        self.line_ids = [(5, 0, 0)] + [(0, 0, vals) for vals in self._build_diff_vals()]


class RewindCompareWizardLine(models.TransientModel):
    _name = "rewind.compare.wizard.line"
    _description = "Odoo Time Machine Compare Versions Line"

    wizard_id = fields.Many2one("rewind.compare.wizard", required=True, ondelete="cascade")
    commit_hash = fields.Char(string="Commit", readonly=True)
    record_label = fields.Char(string="Record", readonly=True)
    field_label = fields.Char(string="Field", readonly=True)
    old_display = fields.Char(string="Before", readonly=True)
    new_display = fields.Char(string="After", readonly=True)
