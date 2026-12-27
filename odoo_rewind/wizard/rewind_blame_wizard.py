from odoo import api, fields, models

from ..models.rewind_hooks import field_label


class RewindBlameWizard(models.TransientModel):
    """Per-field Blame view showing who last modified each field and in which commit."""

    _name = "rewind.blame.wizard"
    _description = "Odoo Time Machine Field Blame Wizard"

    model_name = fields.Char(required=True, readonly=True)
    res_id = fields.Integer(required=True, readonly=True)
    line_ids = fields.One2many("rewind.blame.wizard.line", "wizard_id", string="Field Blame")

    @api.model
    def create_for_record(self, model_name, res_id):
        timeline = self.env["rewind.change"].get_unified_timeline(model_name, res_id, include_children=True)
        latest_by_field = {}
        origins = dict(self.env["rewind.commit"]._fields["origin"]._description_selection(self.env))
        for ch in timeline.sorted("id", reverse=True):
            deltas = ch.get_changes_dict()
            for fname, info in deltas.items():
                key = (ch.model_name, ch.res_id, fname)
                if key not in latest_by_field:
                    latest_by_field[key] = {
                        "record_label": ch.display_name_snapshot or f"{ch.model_name},{ch.res_id}",
                        "field_label": field_label(self.env, ch.model_name, fname, info),
                        "current_value": str(info.get("new_display", info.get("new", ""))),
                        "user_name": ch.user_id.name or "",
                        "commit_hash": ch.commit_hash or "",
                        "change_date": ch.create_date,
                        "origin": origins.get(ch.origin, ch.origin or ""),
                    }
        wiz = self.create({"model_name": model_name, "res_id": res_id})
        if latest_by_field:
            self.env["rewind.blame.wizard.line"].create(
                [{"wizard_id": wiz.id, **vals} for vals in latest_by_field.values()]
            )
        return wiz


class RewindBlameWizardLine(models.TransientModel):
    _name = "rewind.blame.wizard.line"
    _description = "Odoo Time Machine Field Blame Line"

    wizard_id = fields.Many2one("rewind.blame.wizard", required=True, ondelete="cascade")
    record_label = fields.Char(string="Record", readonly=True)
    field_label = fields.Char(string="Field", readonly=True)
    current_value = fields.Char(string="Last Recorded Value", readonly=True)
    user_name = fields.Char(string="Modified By", readonly=True)
    commit_hash = fields.Char(string="Commit", readonly=True)
    change_date = fields.Datetime(string="Date", readonly=True)
    origin = fields.Char(string="Origin", readonly=True)
