import json
import time
import unittest

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

try:
    from odoo.addons.account.tests.common import AccountTestInvoicingCommon
except ImportError:
    AccountTestInvoicingCommon = None


@tagged("post_install", "-at_install", "rewind", "rewind_phase2")
class TestRewindPhase2Core(TransactionCase):
    """Verifies Enterprise Phase 2 Pillars 1, 2, 3, and 5."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Config = cls.env["rewind.model.config"]
        cls.Commit = cls.env["rewind.commit"]
        cls.Engine = cls.env["rewind.restore.engine"]
        cls.Config.enable_model("res.partner", track_children=True)
        cls.Config.enable_model("ir.config_parameter", category="configuration")
        cls.Commit.reanchor_hash_chain()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        from odoo.addons.odoo_rewind.models.rewind_config import _CONFIG_CACHE

        _CONFIG_CACHE.clear()

    def setUp(self):
        super().setUp()
        self.env.cr._rewind_commit_id = None

    def _commit(self, label=None, origin=None):
        return self.Commit.start_new_commit(label=label, origin=origin)

    # ------------------------------------------------------------------
    # Pillar 1: Anti-Privilege-Escalation & Multi-Company Isolation
    # ------------------------------------------------------------------
    def test_01_anti_privilege_escalation_and_multicompany_isolation(self):
        """A Odoo Time Machine Restorer cannot use Odoo Time Machine to modify models they lack write ACLs on,
        nor read/restore commits belonging to another company."""
        company_a = self.env.company
        company_b = self.env["res.company"].create({"name": "Odoo Time Machine Isolated Co B"})

        restorer_group = self.env.ref("odoo_rewind.group_rewind_restorer")
        user_group = self.env.ref("base.group_user")
        limited_user = self.env["res.users"].create(
            {
                "name": "Limited Restorer A",
                "login": "limited_restorer_a",
                "company_id": company_a.id,
                "company_ids": [(6, 0, [company_a.id])],
                "group_ids": [(6, 0, [user_group.id, restorer_group.id])],
            }
        )

        # 1. Privilege escalation attempt: admin modifies ir.config_parameter (system-only model)
        param = self.env["ir.config_parameter"].sudo().create({"key": "rewind.sec.test", "value": "safe_v1"})
        sys_commit = self._commit("Admin Config Change")
        param.write({"value": "safe_v2"})

        # Limited Restorer has Odoo Time Machine Restorer rights, NOT base.group_system -> must raise AccessError!
        with self.assertRaises(AccessError):
            self.Engine.with_user(limited_user).execute_revert(sys_commit.with_user(limited_user))
        self.assertEqual(param.value, "safe_v2")

        # 2. Multi-company isolation: create a commit in Company B
        self.env.cr._rewind_commit_id = None
        commit_b = self.Commit.with_company(company_b).start_new_commit(label="Co B Secret")
        partner_b = self.env["res.partner"].with_company(company_b).create(
            {"name": "Secret Partner B", "company_id": company_b.id}
        )
        self.assertEqual(commit_b.company_id, company_b)

        # User A must not see Company B's commit in search, nor be allowed to read/revert it
        visible_to_a = self.Commit.with_user(limited_user).search([("id", "=", commit_b.id)])
        self.assertFalse(visible_to_a)
        with self.assertRaises(AccessError):
            self.Engine.with_user(limited_user).execute_revert(commit_b.with_user(limited_user))
        self.assertTrue(partner_b.exists())

    # ------------------------------------------------------------------
    # Pillar 2: Pre-Unlink Incoming Reference Scanner & Controlled Repair
    # ------------------------------------------------------------------
    def test_02_incoming_reference_scanner_and_controlled_repair(self):
        """Deleting a record referenced via ON DELETE SET NULL captures incoming FKs
        and repairs them on restore without overwriting newer manual reassignments."""
        parent = self.env["res.partner"].create({"name": "REWIND Parent Corp"})
        other_parent = self.env["res.partner"].create({"name": "REWIND Other Corp"})
        child_auto = self.env["res.partner"].create({"name": "Child Auto Repair", "parent_id": parent.id})
        child_reassigned = self.env["res.partner"].create({"name": "Child Reassigned", "parent_id": parent.id})

        del_commit = self._commit("Delete Referenced Parent")
        parent.unlink()

        # PostgreSQL ON DELETE SET NULL cleared parent_id on both external contacts
        self.env.invalidate_all()
        self.assertFalse(child_auto.parent_id)
        self.assertFalse(child_reassigned.parent_id)

        snap = del_commit.trash_ids.filtered(lambda s: s.root_name == "REWIND Parent Corp")
        self.assertTrue(snap)
        self.assertGreaterEqual(snap.incoming_ref_count, 2)

        # User manually reassigns child_reassigned before restoring parent
        self._commit("Manual Reassignment")
        child_reassigned.write({"parent_id": other_parent.id})

        # Restore parent -> child_auto is automatically reconnected; child_reassigned is preserved!
        restored_parent = snap.action_restore_snapshot()
        self.assertEqual(child_auto.parent_id.id, restored_parent.id)
        self.assertEqual(child_reassigned.parent_id.id, other_parent.id)
        self.assertGreaterEqual(snap.repaired_ref_count, 1)

    # ------------------------------------------------------------------
    # Pillar 3: Vectorized Batch Capture (1,000+ records) & Retention Cron
    # ------------------------------------------------------------------
    def test_03_vectorized_batch_performance_and_retention_cron(self):
        """Batch create + batch write of 1,000 records runs fast with valid SHA-256 chain,
        and retention cron purges expired changes while preserving chain integrity."""
        t0 = time.monotonic()
        c_create = self._commit("Bulk Import 1000", origin="import")
        partners = self.env["res.partner"].create(
            [{"name": f"Bulk Partner {i}", "city": "Madrid"} for i in range(1000)]
        )
        c_write = self._commit("Bulk Update 1000", origin="import")
        partners.write({"city": "Barcelona"})
        elapsed = time.monotonic() - t0

        self.assertEqual(len(c_create.change_ids), 1000)
        self.assertEqual(len(c_write.change_ids), 1000)
        self.assertLess(elapsed, 30.0, f"Vectorized 1,000-record create+write took too long: {elapsed:.2f}s")
        self.assertTrue(self.Commit.verify_hash_chain()["valid"])

        # Test retention purge cron (keep_days = 30)
        cfg = self.Config.search([("model_name", "=", "res.partner")], limit=1)
        cfg.write({"keep_days": 30})
        old_date = fields.Datetime.subtract(fields.Datetime.now(), days=45)

        # Backdate c_write and its changes + also test that unrestored trash is protected!
        p_trash = self.env["res.partner"].create({"name": "Protected Trash Partner"})
        c_del = self._commit("Old Delete")
        p_trash.unlink()

        self.env.cr.execute(
            "UPDATE rewind_change SET create_date = %s WHERE commit_id IN %s",
            (old_date, (c_write.id, c_del.id)),
        )
        self.env.cr.execute(
            "UPDATE rewind_trash_snapshot SET create_date = %s WHERE commit_id = %s",
            (old_date, c_del.id),
        )
        self.env.invalidate_all()

        purge_res = self.Config._cron_purge_expired_history(include_unrestored_trash=False)
        self.assertGreaterEqual(purge_res["purged_changes"], 1000)
        self.assertFalse(c_write.exists(), "Empty expired commit should be cleaned up")
        self.assertTrue(c_del.trash_ids.exists(), "Unrestored Recycle Bin snapshot must be protected by default")
        self.assertTrue(self.Commit.verify_hash_chain()["valid"], "Hash chain must remain valid after retention purge")
        cfg.write({"keep_days": 0})

    # ------------------------------------------------------------------
    # Pillar 5: Native Odoo 20 AI/MCP Tools (use_in_ai) & Bulk Undo Center
    # ------------------------------------------------------------------
    def test_04_odoo20_ai_tools_and_bulk_undo_center(self):
        """Registers native Odoo 20 use_in_ai tools (when ai addon is installed) and
        executes Bulk Undo across multiple commits newest-first."""
        p1 = self.env["res.partner"].create({"name": "Bulk AI 1", "city": "Orig1"})
        p2 = self.env["res.partner"].create({"name": "Bulk AI 2", "city": "Orig2"})

        b1 = self._commit("AI Batch 1", origin="ai_agent")
        (p1 | p2).write({"city": "Step1"})
        b2 = self._commit("AI Batch 2", origin="ai_agent")
        (p1 | p2).write({"city": "Step2"})

        # Bulk Undo Center: revert b1 and b2 together (automatically newest-first: b2 then b1!)
        (b1 | b2).action_bulk_undo_commits()
        self.assertEqual(p1.city, "Orig1")
        self.assertEqual(p2.city, "Orig2")

        # Native Odoo 20 AI tools check
        ai_svc = self.env["rewind.ai.service"]
        tool_ids = ai_svc.register_odoo20_ai_tools()
        ServerAction = self.env["ir.actions.server"]
        if "use_in_ai" in ServerAction._fields:
            self.assertEqual(len(tool_ids), 7)
            tools = ServerAction.browse(tool_ids)
            self.assertTrue(all(t.use_in_ai for t in tools))
            ask_tool = tools.filtered(lambda t: t.ai_tool_name == "rewind_ask_history")
            out = ask_tool._ai_tool_run(None, {"question": "Show AI agent changes"}, {})
            self.assertIn("Bulk AI", out)

            c_ai = self._commit("AI Single Edit", origin="ai_agent")
            p1.write({"city": "AI-City"})
            dry_tool = tools.filtered(lambda t: t.ai_tool_name == "rewind_dry_run_commit")
            dry_json = json.loads(dry_tool._ai_tool_run(None, {"commit_hash": c_ai.commit_hash}, {}))
            self.assertTrue(dry_json["can_execute"])
            self.assertEqual(p1.city, "AI-City")

            rev_tool = tools.filtered(lambda t: t.ai_tool_name == "rewind_safe_revert_commit")
            rev_tool._ai_tool_run(None, {"commit_hash": c_ai.commit_hash}, {})
            self.assertEqual(p1.city, "Orig1")

    def test_05_named_bookmarks_field_micro_history_and_single_field_revert(self):
        """Human-first UX: create a named Safe Point bookmark, inspect per-field micro-history,
        and restore a single field without touching newer edits on sibling fields."""
        partner = self.env["res.partner"].create({"name": "REWIND Human UX", "city": "Bilbao", "phone": "600111222"})

        bm = self.Engine.create_named_bookmark("res.partner", partner.id, "Antes de cambiar sede y teléfono")
        bm_commit = self.Commit.browse(bm["commit_id"])
        self.assertTrue(bm_commit.is_bookmark)
        self.assertEqual(bm_commit.checkpoint_label, "Antes de cambiar sede y teléfono")

        self._commit("Cambio ciudad")
        partner.write({"city": "Zaragoza"})
        self._commit("Cambio teléfono")
        partner.write({"phone": "699888777"})

        fhist = self.Engine.get_record_field_histories("res.partner", partner.id)
        self.assertIn("city", fhist)
        self.assertIn("phone", fhist)
        self.assertEqual(fhist["city"]["steps"][0]["new_display"], "Zaragoza")

        # Micro-Rewind ONLY 'city' back to 'Bilbao' while preserving 'phone' = '699888777'!
        res = self.Engine.revert_single_field("res.partner", partner.id, "city", "Bilbao")
        self.assertEqual(res["new_display"], "Bilbao")
        self.assertEqual(partner.city, "Bilbao")
        self.assertEqual(partner.phone, "699888777")

    def test_06_proactive_import_shield_auto_labeling(self):
        """CSV/Excel imports (context import_file=True) automatically stamp a Pre-Flight Shield checkpoint."""
        self.env.cr._rewind_commit_id = None
        imported = self.env["res.partner"].with_context(import_file=True).create(
            [{"name": "CSV Row 1"}, {"name": "CSV Row 2"}]
        )
        commit = self.Commit.browse(self.env.cr._rewind_commit_id)
        self.assertEqual(commit.origin, "import")
        self.assertIn("Escudo auto-importación", commit.checkpoint_label)
        self.Engine.execute_revert(commit)
        self.assertFalse(imported.exists())

    def test_07_live_what_if_sandbox_discard_and_keep(self):
        """Live What-If Sandbox captures all changes across commits and discards or keeps them in 1 click."""
        Sandbox = self.env["rewind.sandbox.session"]
        p_orig = self.env["res.partner"].create({"name": "Sandbox Base", "city": "Madrid"})
        p_to_del = self.env["res.partner"].create({"name": "Sandbox Delete Me", "city": "Sevilla"})

        # 1. Start Sandbox -> edit, create, delete -> Discard All
        st = Sandbox.start_sandbox("Prueba de precios y clientes")
        self.assertTrue(st["active"])
        sess = Sandbox.browse(st["session_id"])

        self._commit()
        p_orig.write({"city": "SANDBOX-EDIT-1"})
        self._commit()
        p_new = self.env["res.partner"].create({"name": "Sandbox Temp Partner"})
        self._commit()
        p_to_del.unlink()

        self.assertGreaterEqual(len(sess.commit_ids), 3)
        res = sess.action_discard_all()
        self.assertTrue(res["discarded"])
        self.assertEqual(sess.state, "discarded")
        self.assertEqual(p_orig.city, "Madrid")
        self.assertFalse(p_new.exists())
        self.assertTrue(self.env["res.partner"].search([("name", "=", "Sandbox Delete Me")]))
        self.assertFalse(Sandbox.get_active_status()["active"])

        # 2. Start Sandbox -> edit -> Keep Changes
        st2 = Sandbox.start_sandbox("Prueba aprobada")
        sess2 = Sandbox.browse(st2["session_id"])
        self._commit()
        p_orig.write({"city": "Bilbao"})
        sess2.action_keep_changes()
        self.assertEqual(sess2.state, "kept")
        self.assertEqual(p_orig.city, "Bilbao")

    def test_08_company_wide_incident_recovery_by_origin_and_timeframe(self):
        """Preview and undo a company-wide incident filtered by origin/timeframe in 1 click."""
        p1 = self.env["res.partner"].create({"name": "Incident P1", "city": "Vigo"})
        p2 = self.env["res.partner"].create({"name": "Incident P2", "city": "Málaga"})

        self._commit("Import erróneo 1", origin="import")
        (p1 | p2).write({"city": "ERROR-CSV-1"})
        self._commit("Import erróneo 2", origin="import")
        (p1 | p2).write({"city": "ERROR-CSV-2"})

        preview = self.Engine.preview_incident_recovery(timeframe="1h", origin="import")
        self.assertGreaterEqual(preview["commit_count"], 2)
        self.assertGreaterEqual(preview["edited_count"], 4)

        exec_res = self.Engine.execute_incident_recovery(preview["safe_commit_ids"])
        self.assertGreaterEqual(exec_res["reverted_commits"], 2)
        self.assertEqual(p1.city, "Vigo")
        self.assertEqual(p2.city, "Málaga")

    def test_09_ai_auto_airbag_wraps_ai_tool_calls(self):
        """Zero-Config AI/MCP Auto-Airbag automatically wraps non-Rewind Odoo 20 AI tool calls
        in a named rewind.commit(origin='ai_agent') that can be reverted in 1 click."""
        ServerAction = self.env["ir.actions.server"]
        if "use_in_ai" not in ServerAction._fields or not hasattr(ServerAction, "_ai_tool_run"):
            self.skipTest("Odoo 20 'ai' addon not installed in this database")

        partner = self.env["res.partner"].create({"name": "AI Airbag Target", "city": "Valencia"})
        model_partner = self.env["ir.model"]._get("res.partner")
        ai_action = ServerAction.sudo().create(
            {
                "name": "Dummy AI City Updater",
                "model_id": model_partner.id,
                "state": "code",
                "use_in_ai": True,
                "ai_tool_name": "dummy_ai_update_city",
                "code": (
                    "record.write({'city': 'AI-HALLUCINATED-CITY'})\n"
                    "ai['result'] = {'ok': True}\n"
                ),
            }
        )

        # Call the AI tool directly without any manual checkpoint — the Auto-Airbag intercepts it!
        ai_action._ai_tool_run(
            record=partner,
            arguments={"partner_id": partner.id, "new_city": "AI-HALLUCINATED-CITY", "explanation": "Update city"},
            tools_context={},
        )
        self.assertEqual(partner.city, "AI-HALLUCINATED-CITY")

        airbag_commit = self.Commit.search(
            [("origin", "=", "ai_agent"), ("checkpoint_label", "ilike", "AI Airbag: dummy_ai_update_city")],
            order="id desc",
            limit=1,
        )
        self.assertTrue(airbag_commit, "AI Auto-Airbag must automatically create a named ai_agent commit")

        # 1-click revert restores the exact pre-AI state
        self.Engine.execute_revert(airbag_commit)
        self.assertEqual(partner.city, "Valencia")

    def test_10_partner_health_score_and_auto_protect(self):
        """Partner Recoverability Health Score audits core ERP models, SHA-256 chain & AI Airbag,
        and 1-click protect_recommended_models() fills all gaps."""
        Health = self.env["rewind.health.service"]
        report = Health.compute_readiness_report()
        self.assertGreaterEqual(report["score"], 0)
        self.assertLessEqual(report["score"], 100)
        self.assertTrue(report["chain_valid"])
        if "use_in_ai" in self.env["ir.actions.server"]._fields:
            self.assertTrue(report["ai_airbag_active"])

        res = Health.protect_recommended_models(include_custom_cascade=False)
        self.assertIn("report", res)
        self.assertEqual(res["report"]["unprotected_core"], [])
        self.assertGreaterEqual(res["report"]["score"], 95)

    def test_11_config_snapshot_rolls_back_config_without_touching_business_data(self):
        """Safe Studio / Config Snapshot rolls back ONLY metadata/config edits
        while leaving 100% of business records created/edited in the meantime untouched."""
        Snap = self.env["rewind.config.snapshot"]
        param = self.env["ir.config_parameter"].sudo().create({"key": "rewind.studio.test_flag", "value": "SAFE_ORIG"})

        # 1. Take Config Snapshot
        st = Snap.create_snapshot("Antes de tocar Studio")
        self.assertTrue(st["has_snapshot"])
        snap = Snap.browse(st["snapshot_id"])

        # 2. Break config AND create/edit real business data in the meantime
        self._commit("Broken Studio Config Edit")
        param.sudo().write({"value": "BROKEN_CONFIG_999"})

        self._commit("Real Customer Order / Partner Created")
        live_partner = self.env["res.partner"].create({"name": "Live Order Partner During Studio", "city": "Granada"})

        status_mid = snap.get_status_dict()
        self.assertGreaterEqual(status_mid["config_changes_since"], 1)
        self.assertGreaterEqual(status_mid["untouched_business_changes"], 1)

        # 3. Restore ONLY config -> config restored, business partner 100% untouched!
        res = snap.action_restore_config_only()
        self.assertTrue(res["restored"])
        self.assertEqual(snap.state, "restored")
        self.assertEqual(param.sudo().value, "SAFE_ORIG")
        self.assertTrue(live_partner.exists())
        self.assertEqual(live_partner.city, "Granada")

    def test_12_forensic_audit_certificate_sha256_sealed(self):
        """1-Click Forensic Audit Certificate outputs printable HTML with timeline diff & SHA-256 seal."""
        partner = self.env["res.partner"].create({"name": "Forensic Audit Client", "city": "Toledo"})
        self._commit("Audit City Change")
        partner.write({"city": "Zaragoza"})

        html = self.env["rewind.forensic.service"].generate_record_certificate_html("res.partner", partner.id)
        self.assertIn("Certificado Forense de Trazabilidad ERP", html)
        self.assertIn("Forensic Audit Client", html)
        self.assertIn("Toledo", html)
        self.assertIn("Zaragoza", html)
        self.assertIn("CADENA SHA-256 ÍNTEGRA VERIFICADA", html)
        self.assertIn("Huella criptográfica SHA-256", html)

    def test_13_universal_and_all_enterprise_domain_guardrails(self):
        """Verify complete Odoo 20 Enterprise Guardrail coverage (POS, Payroll, Expenses,
        Sign, Bank Statements, Scrap, Repair) + Universal Generic Legal Lock fallback."""
        from types import SimpleNamespace
        from odoo.addons.odoo_rewind.models.rewind_guardrail import RewindGuardrailRegistry

        class _FakeRec(SimpleNamespace):
            def exists(self):
                return True

        cases = [
            ("pos.order", _FakeRec(state="paid", display_name="POS/001"), "POS_ORDER_FINALIZED", "pos_order_refund"),
            ("hr.payslip", _FakeRec(state="done", display_name="SLIP/001"), "HR_PAYSLIP_FINALIZED", "hr_payslip_refund"),
            ("hr.expense.sheet", _FakeRec(state="post", display_name="EXP/001"), "HR_EXPENSE_POSTED", "account_move_reversal"),
            ("sign.request", _FakeRec(state="signed", display_name="SIGN/001"), "SIGN_REQUEST_SIGNED", False),
            ("account.bank.statement.line", _FakeRec(is_reconciled=True, display_name="BNK/001"), "BANK_STATEMENT_RECONCILED", False),
            ("stock.scrap", _FakeRec(state="done", display_name="SP/001"), "STOCK_SCRAP_DONE", False),
            ("repair.order", _FakeRec(state="done", display_name="REP/001"), "REPAIR_ORDER_DONE", False),
        ]
        for model_name, fake_rec, expected_code, expected_comp in cases:
            verdict = RewindGuardrailRegistry.evaluate(
                self.env, model_name, fake_rec, "write", field_name="state", old_val="draft", new_val="done"
            )
            self.assertEqual(verdict["code"], expected_code, f"Guardrail mismatch for {model_name}")
            self.assertEqual(verdict["compensation_type"], expected_comp)

        # Universal Generic Lock protects ANY custom/3rd-party model with inalterable_hash
        custom_sealed = _FakeRec(inalterable_hash="sha256_legal_seal", display_name="X_CUSTOM/001")
        v_univ = RewindGuardrailRegistry.evaluate(
            self.env, "x_custom.legal_doc", custom_sealed, "write", field_name="inalterable_hash", old_val="", new_val="sha256_legal_seal"
        )
        self.assertEqual(v_univ["level"], "blocked")
        self.assertEqual(v_univ["code"], "UNIVERSAL_INALTERABLE_HASH_LOCK")





if AccountTestInvoicingCommon is not None:

    @tagged("post_install", "-at_install", "rewind", "rewind_phase2")
    class TestRewindPhase2ERP(AccountTestInvoicingCommon):
        """Verifies Pillar 4: Level-2 ERP Guardrails (Paid/Reconciled Invoices, Payments, Lots/Serials)."""

        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            if "sale.order" not in cls.env or "stock.picking" not in cls.env:
                raise unittest.SkipTest("sale_stock not installed")
            extra_groups = cls.env["res.groups"]
            for xmlid in (
                "sales_team.group_sale_manager",
                "stock.group_stock_manager",
                "stock.group_production_lot",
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
            for m in ("account.move", "account.move.line", "account.payment", "stock.picking", "stock.move"):
                cls.Config.enable_model(m)

        @classmethod
        def tearDownClass(cls):
            super().tearDownClass()
            from odoo.addons.odoo_rewind.models.rewind_config import _CONFIG_CACHE

            _CONFIG_CACHE.clear()

        def setUp(self):
            super().setUp()
            self.env.cr._rewind_commit_id = None

        def _commit(self, label=None):
            return self.Commit.start_new_commit(label=label)

        def test_01_paid_reconciled_invoice_and_payment_guardrails(self):
            """Paid/reconciled invoice flags ACCOUNT_PAID_RECONCILED and active payment flags ACCOUNT_PAYMENT_ACTIVE."""
            product = self.env["product.product"].create({"name": "L2 Service", "type": "service", "list_price": 250.0})
            invoice = self.init_invoice("out_invoice", products=product)
            c_post = self._commit("Post Invoice")
            invoice.action_post()

            c_pay = self._commit("Register Payment")
            pay_wiz = (
                self.env["account.payment.register"]
                .with_context(active_model="account.move", active_ids=invoice.ids)
                .create({})
            )
            pay_act = pay_wiz.action_create_payments()
            payment = self.env["account.payment"].browse(pay_act.get("res_id")) if isinstance(pay_act, dict) and pay_act.get("res_id") else self.env["account.payment"].search([], order="id desc", limit=1)

            # 1. Reconciled invoice revert is blocked with reconciled/paid code
            verdict = self.env["rewind.guardrail.service"].evaluate_revert_action(
                "account.move", invoice, "write", field_name="state", old_val="draft", new_val="posted"
            )
            self.assertEqual(verdict["code"], "ACCOUNT_PAID_RECONCILED")
            with self.assertRaises(UserError):
                self.Engine.execute_revert(c_post)

            # 2. Active payment revert is blocked by ACCOUNT_PAYMENT_ACTIVE guardrail
            if payment and payment.state not in ("draft", "canceled", "cancelled"):
                p_verdict = self.env["rewind.guardrail.service"].evaluate_revert_action(
                    "account.payment", payment, "create"
                )
                self.assertEqual(p_verdict["code"], "ACCOUNT_PAYMENT_ACTIVE")
                with self.assertRaises(UserError):
                    self.Engine.execute_revert(c_pay)

        def test_02_lotted_delivery_guardrail_and_lot_preserving_return(self):
            """Done delivery with Lot/Serial numbers flags STOCK_PICKING_DONE_WITH_LOTS
            and guided return transfer preserves exact lot_id on return move lines."""
            warehouse = self.env["stock.warehouse"].search([("company_id", "=", self.env.company.id)], limit=1)
            lot_prod = self.env["product.product"].create(
                {
                    "name": "Serialized Medical Device",
                    "type": "consu",
                    "is_storable": True,
                    "tracking": "lot",
                    "list_price": 500.0,
                }
            )
            lot = self.env["stock.lot"].create(
                {"name": "LOT-REWIND-999", "product_id": lot_prod.id, "company_id": self.env.company.id}
            )
            self.env["stock.quant"]._update_available_quantity(
                lot_prod, warehouse.lot_stock_id, 5.0, lot_id=lot
            )

            out_type = warehouse.out_type_id
            cust_loc = self.env.ref("stock.stock_location_customers")
            picking = self.env["stock.picking"].create(
                {
                    "picking_type_id": out_type.id,
                    "location_id": warehouse.lot_stock_id.id,
                    "location_dest_id": cust_loc.id,
                    "partner_id": self.partner_a.id,
                }
            )
            move = self.env["stock.move"].create(
                {
                    "picking_id": picking.id,
                    "product_id": lot_prod.id,
                    "product_uom_qty": 2.0,
                    "location_id": warehouse.lot_stock_id.id,
                    "location_dest_id": cust_loc.id,
                }
            )
            picking.action_confirm()
            picking.action_assign()
            move.move_line_ids.unlink()
            uom_field = "uom_id" if "uom_id" in self.env["stock.move.line"]._fields else "product_uom_id"
            move_uom = move.uom_id.id if "uom_id" in move._fields else move.product_uom.id
            self.env["stock.move.line"].create(
                {
                    "picking_id": picking.id,
                    "move_id": move.id,
                    "product_id": lot_prod.id,
                    uom_field: move_uom,
                    "location_id": warehouse.lot_stock_id.id,
                    "location_dest_id": cust_loc.id,
                    "lot_id": lot.id,
                    "quantity": 2.0,
                }
            )
            move.picked = True

            c_val = self._commit("Validate Lotted Delivery")
            picking.button_validate()
            self.assertEqual(picking.state, "done")

            # Guardrail explicitly detects and names LOT-REWIND-999
            verdict = self.env["rewind.guardrail.service"].evaluate_revert_action(
                "stock.picking", picking, "write", field_name="state", old_val="assigned", new_val="done"
            )
            self.assertEqual(verdict["code"], "STOCK_PICKING_DONE_WITH_LOTS")
            self.assertIn("LOT-REWIND-999", verdict["message"])
            with self.assertRaises(UserError):
                self.Engine.execute_revert(c_val)

            # Guided return transfer preserves exact LOT-REWIND-999!
            comp = self.env["rewind.guardrail.service"].execute_compensation(
                "stock_return_picking", "stock.picking", picking.id
            )
            ret_picking = self.env["stock.picking"].browse(comp["action"]["res_id"])
            self.assertTrue(ret_picking.exists())
            self.assertEqual(ret_picking.move_line_ids.mapped("lot_id"), lot)
            self.assertAlmostEqual(sum(ret_picking.move_line_ids.mapped("quantity")), 2.0)

        def test_03_interactive_demo_studio_all_7_scenarios(self):
            """End-to-end verification of all 7 live Interactive Demo Studio scenarios."""
            demo = self.env["rewind.demo.service"]
            telemetry = demo.get_telemetry()
            self.assertTrue(telemetry["chain_valid"])
            self.assertTrue(telemetry["has_erp"])

            for scenario_id in (
                "cascade_incoming",
                "accounting_guardrail",
                "inventory_lots",
                "time_machine",
                "ai_bulk_undo",
                "sha256_tamper",
                "security_acl",
            ):
                s1 = demo.run_scenario_step(scenario_id, "setup", {})
                self.assertTrue(s1["incident_facts"], f"Setup facts missing for {scenario_id}")
                if scenario_id == "sha256_tamper":
                    self.assertFalse(s1["telemetry"]["chain_valid"])
                s2 = demo.run_scenario_step(scenario_id, "resolve", s1["state"])
                self.assertTrue(s2["resolution_facts"], f"Resolve facts missing for {scenario_id}")
                self.assertTrue(s2["telemetry"]["chain_valid"], f"Chain invalid after resolving {scenario_id}")

        def test_04_clone_historical_version_as_new_draft_on_confirmed_order(self):
            """Clone V1 of a Sales Order (header + lines) into a brand-new Draft quotation
            even after the original order has been modified and confirmed."""
            p_a = self.env["product.product"].create({"name": "Clone Server", "type": "consu", "list_price": 100.0})
            p_b = self.env["product.product"].create({"name": "Clone Switch", "type": "consu", "list_price": 200.0})

            c_v1 = self._commit("Clone V1")
            so = self.env["sale.order"].create(
                {
                    "partner_id": self.partner_a.id,
                    "client_order_ref": "QUOTE-V1",
                    "order_line": [
                        (0, 0, {"product_id": p_a.id, "product_uom_qty": 10.0, "price_unit": 100.0}),
                        (0, 0, {"product_id": p_b.id, "product_uom_qty": 5.0, "price_unit": 200.0}),
                    ],
                }
            )
            self.assertAlmostEqual(so.amount_untaxed, 2000.0)

            self._commit("Clone V2 Mutate & Confirm")
            so.order_line[1].unlink()
            so.order_line[0].write({"product_uom_qty": 1.0})
            so.action_confirm()
            self.assertEqual(so.state, "sale")
            self.assertAlmostEqual(so.amount_untaxed, 100.0)

            # Spawn a brand-new Draft clone from V1 without touching the confirmed order!
            cloned = self.Engine.clone_version_as_draft("sale.order", so.id, c_v1.id)
            new_so = self.env["sale.order"].browse(cloned["new_id"])
            self.assertTrue(new_so.exists())
            self.assertNotEqual(new_so.id, so.id)
            self.assertEqual(new_so.state, "draft")
            self.assertEqual(len(new_so.order_line), 2)
            self.assertAlmostEqual(new_so.amount_untaxed, 2000.0)
            self.assertIn(c_v1.commit_hash, new_so.client_order_ref)
            # Original confirmed order remains untouched
            self.assertEqual(so.state, "sale")
            self.assertAlmostEqual(so.amount_untaxed, 100.0)

        def test_05_maker_checker_restore_approval_workflow(self):
            """Non-admin submits a restore approval request with automatic Dry-Run summary;
            non-admin cannot self-approve; Odoo Time Machine Admin approves & executes in 1 click."""
            restorer_group = self.env.ref("odoo_rewind.group_rewind_restorer")
            user_group = self.env.ref("base.group_user")
            requester = self.env["res.users"].sudo().create(
                {
                    "name": "Sales Requester",
                    "login": "sales_requester_wf",
                    "company_id": self.env.company.id,
                    "company_ids": [(6, 0, [self.env.company.id])],
                    "group_ids": [(6, 0, [user_group.id, restorer_group.id])],
                }
            )
            self.Config.enable_model("ir.config_parameter", category="configuration")
            param = self.env["ir.config_parameter"].sudo().create({"key": "rewind.wf.test", "value": "OLD_VAL"})
            c_sys = self._commit("System Param Change")
            param.sudo().write({"value": "NEW_VAL"})

            # Requester submits approval request
            req = (
                self.env["rewind.restore.request"]
                .with_user(requester)
                .submit_request(c_sys.id, "ir.config_parameter", param.id, reason="Please revert config limit")
            )
            self.assertEqual(req.state, "pending")
            self.assertIn("Risk:", req.dry_run_summary)

            # Requester cannot self-approve!
            with self.assertRaises(UserError):
                req.with_user(requester).action_approve_and_execute()
            self.assertEqual(param.sudo().value, "NEW_VAL")

            # Admin approves & executes in 1 click
            req.sudo().action_approve_and_execute()
            self.assertEqual(req.state, "approved")
            self.assertTrue(req.executed_commit_id)
            self.assertEqual(param.sudo().value, "OLD_VAL")


