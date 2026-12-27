from odoo.tests import HttpCase, new_test_user, tagged


@tagged("post_install", "-at_install", "rewind")
class TestRewindHttp(HttpCase):
    def test_model_history_with_deleted_order(self):
        """The recycle bin must open when the deleted record has date fields."""
        if "sale.order" not in self.env:
            self.skipTest("sale not installed")
        new_test_user(
            self.env,
            login="rewind_http",
            groups="base.group_user,sales_team.group_sale_manager,odoo_rewind.group_rewind_admin",
        )
        self.env["rewind.model.config"].enable_model("sale.order")
        self.env.cr._rewind_commit_id = None
        partner = self.env["res.partner"].create({"name": "REWIND bin partner"})
        order = self.env["sale.order"].create(
            {"partner_id": partner.id, "date_order": "2026-12-27 18:20:00", "validity_date": "2027-01-26"}
        )
        name = order.name
        order.unlink()

        self.authenticate("rewind_http", "rewind_http")
        data = self.make_jsonrpc_request("/odoo_rewind/model_history", {"model_name": "sale.order"})

        row = next(t for t in data["trash"] if t["name"] == name)
        self.assertTrue(row["header_preview"])
        self.assertNotIn("T18:20", str(row["header_preview"]), "Dates are shown formatted, not raw")
