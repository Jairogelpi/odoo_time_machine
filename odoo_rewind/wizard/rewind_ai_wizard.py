from odoo import fields, models


class RewindAIQueryWizard(models.TransientModel):
    _name = "rewind.ai.query.wizard"
    _description = "Odoo Time Machine Ask the History"

    question = fields.Char(
        string="Ask the History",
        required=True,
    )
    answer = fields.Text(string="Answer", readonly=True)

    def action_ask(self):
        self.ensure_one()
        res = self.env["rewind.ai.service"].ask_history(self.question)
        self.answer = res["answer"]
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }
