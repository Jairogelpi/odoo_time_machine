import unittest

from odoo.exceptions import UserError
from odoo.tests import tagged

try:
    from odoo.addons.account.tests.common import AccountTestInvoicingCommon
except ImportError:  # account not available
    AccountTestInvoicingCommon = None


if AccountTestInvoicingCommon is not None:

    @tagged("post_install", "-at_install", "rewind", "rewind_erp")
    class TestRewindERP(AccountTestInvoicingCommon):
        """The scenarios where the competitor silently corrupted the ERP."""

        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            if "sale.order" not in cls.env or "stock.picking" not in cls.env:
                raise unittest.SkipTest("sale_stock not installed")
            extra_groups = cls.env["res.groups"]
            for xmlid in (
                "sales_team.group_sale_manager",
                "stock.group_stock_manager",
                "account.group_account_manager",
                "odoo_rewind.group_rewind_admin",
            ):
                grp = cls.env.ref(xmlid, raise_if_not_found=False)
                if grp:
                    extra_groups |= grp
            if extra_groups:
                cls.env.user.sudo().group_ids |= extra_groups
            cls.Config = cls.env["rewind.model.config"]
            cls.Commit = cls.env["rewind.commit"]
            cls.Engine = cls.env["rewind.restore.engine"]
            for model in ("sale.order", "sale.order.line", "stock.picking", "stock.move",
                          "account.move", "account.move.line"):
                cls.Config.enable_model(model)
            cls.product = cls.env["product.product"].create({
                "name": "REWIND Storage Box", "type": "consu", "is_storable": True, "list_price": 50.0,
            })
            cls.product_b = cls.env["product.product"].create({"name": "REWIND Cabinet", "type": "consu", "list_price": 200.0})
            cls.product_c = cls.env["product.product"].create({"name": "REWIND Pen", "type": "consu", "list_price": 100.0})
            cls.warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.env.company.id)], limit=1)
            cls.env["stock.quant"]._update_available_quantity(cls.product, cls.warehouse.lot_stock_id, 100)

        @classmethod
        def tearDownClass(cls):
            super().tearDownClass()
            from odoo.addons.odoo_rewind.models.rewind_config import _CONFIG_CACHE

            _CONFIG_CACHE.clear()

        def setUp(self):
            super().setUp()
            self.env.cr._rewind_commit_id = None

        def _commit(self):
            return self.Commit.start_new_commit()

        def _so(self, lines):
            return self.env["sale.order"].create({
                "partner_id": self.partner_a.id,
                "client_order_ref": "REWIND-TEST",
                "order_line": [
                    (0, 0, {"product_id": p.id, "product_uom_qty": q, "price_unit": pu}) for p, q, pu in lines
                ],
            })

        # --------------------------------------------------------------
        def test_01_sale_order_delete_restore_with_lines(self):
            """Competitor lost 100% of lines (ON DELETE CASCADE). We restore all."""
            so = self._so([(self.product, 10, 100), (self.product_b, 5, 200), (self.product_c, 20, 50)])
            so.message_post(body="REWIND-EXP3 chatter test note", message_type="comment")
            original_total = so.amount_untaxed
            old_id = so.id
            delete_commit = self._commit()
            so.unlink()
            snap = delete_commit.trash_ids.filtered(lambda s: s.root_model == "sale.order")
            self.assertEqual(snap.child_count, 3)

            self.Engine.execute_revert(delete_commit)
            restored = self.env["sale.order"].browse(snap.restored_res_id)
            self.assertEqual(len(restored.order_line), 3)
            self.assertAlmostEqual(restored.amount_untaxed, original_total)
            self.assertEqual(restored.client_order_ref, "REWIND-TEST")
            self.assertEqual(
                sorted(restored.order_line.mapped("product_uom_qty")), [5.0, 10.0, 20.0]
            )
            bodies = " ".join(restored.message_ids.mapped("body"))
            self.assertIn("REWIND-EXP3 chatter test note", bodies)
            self.assertIn(old_id, self.env["rewind.identity.map"].resolve_lineage_ids("sale.order", restored.id))

        def test_02_full_order_revert_with_lines(self):
            """Initial test: header + edited/deleted/added lines revert together."""
            so = self._so([(self.product_c, 10, 100), (self.product_b, 5, 200), (self.product, 20, 50)])
            self.assertAlmostEqual(so.amount_untaxed, 3000)
            l_a, l_b, l_c = so.order_line
            c2 = self._commit()
            so.write({
                "client_order_ref": "ERROR-001",
                "order_line": [
                    (1, l_a.id, {"product_uom_qty": 30}),
                    (1, l_b.id, {"price_unit": 350}),
                    (2, l_c.id),
                    (0, 0, {"product_id": self.product.id, "product_uom_qty": 10, "price_unit": 80}),
                ],
            })
            self.assertAlmostEqual(so.amount_untaxed, 5550)
            self.Engine.execute_revert(c2)
            self.assertEqual(so.client_order_ref, "REWIND-TEST")
            self.assertEqual(len(so.order_line), 3)
            self.assertAlmostEqual(so.amount_untaxed, 3000)

        def test_03_semantic_dependency_on_lines(self):
            """Experiment 2: reverting qty after a dependent discount warns."""
            so = self._so([(self.product_b, 10, 100)])
            line = so.order_line
            c2 = self._commit()
            line.write({"product_uom_qty": 100})
            self._commit()
            line.write({"discount": 20})
            items = self.Engine.plan_revert(c2)
            qty = next(i for i in items if i.get("field_name") == "product_uom_qty")
            self.assertTrue(qty["semantic_warning"])
            self.assertIn("discount", qty["note"])

        def test_04_undo_confirmation_business_aware(self):
            """4.3/4.4: undo confirmation cancels deliveries through Odoo workflow."""
            so = self._so([(self.product, 2, 50)])
            confirm = self._commit()
            so.action_confirm()
            picking = so.picking_ids
            self.assertTrue(picking)
            report = self.Engine.dry_run_revert(confirm)
            self.assertTrue(report["can_execute"], report.get("simulation_error"))
            self.assertEqual(so.state, "sale")  # dry-run left data untouched
            self.Engine.execute_revert(confirm)
            self.assertEqual(so.state, "draft")
            self.assertTrue(all(p.state == "cancel" for p in picking))

        def _confirm_and_deliver(self):
            so = self._so([(self.product, 2, 50)])
            confirm = self._commit()
            so.action_confirm()
            picking = so.picking_ids
            picking.action_assign()
            for move in picking.move_ids:
                move.quantity = move.product_uom_qty
                move.picked = True
            validation = self._commit()
            picking.button_validate()
            self.assertEqual(picking.state, "done")
            return so, picking, confirm, validation

        def test_05_done_delivery_revert_blocked_and_compensated(self):
            """4.5: competitor reopened a Done delivery (double stock risk). We block it."""
            so, picking, confirm, validation = self._confirm_and_deliver()
            qty_before = self.product.qty_available
            report = self.Engine.dry_run_revert(validation)
            self.assertIn(report["overall_risk"], ("compensation_required", "blocked"))
            with self.assertRaises(UserError):
                self.Engine.execute_revert(validation)
            self.assertEqual(picking.state, "done")
            self.assertEqual(self.product.qty_available, qty_before)

            # Reverting the confirmation while delivered is also guarded
            with self.assertRaises(UserError):
                self.Engine.execute_revert(confirm)
            self.assertEqual(so.state, "sale")

            # Guided compensation: real return transfer
            self.env["rewind.guardrail.service"].execute_compensation(
                "stock_return_picking", "stock.picking", picking.id
            )
            returns = self.env["stock.picking"].search([("return_id", "=", picking.id)])
            self.assertTrue(returns)

        def test_06_posted_invoice_revert_blocked_and_compensated(self):
            """Competitor flipped posted->draft and wiped posted_before. We block it."""
            invoice = self.init_invoice("out_invoice", products=self.product_b)
            post_commit = self._commit()
            invoice.action_post()
            self.assertEqual(invoice.state, "posted")
            report = self.Engine.dry_run_revert(post_commit)
            self.assertIn(report["overall_risk"], ("compensation_required", "blocked"))
            items = report["items"]
            self.assertTrue(items, "posting must be captured")
            self.assertTrue(all(i["is_locked"] or i["operation"] == "skip" for i in items
                                if i["model_name"] == "account.move"))
            with self.assertRaises(UserError):
                self.Engine.execute_revert(post_commit)
            self.assertEqual(invoice.state, "posted")
            self.assertTrue(invoice.posted_before)
            self.assertTrue(
                self.env["rewind.alert.event"].sudo().search([("commit_id", "=", post_commit.id)])
            )

            self.env["rewind.guardrail.service"].execute_compensation(
                "account_move_reversal", "account.move", invoice.id
            )
            self.assertTrue(invoice.reversal_move_ids)
