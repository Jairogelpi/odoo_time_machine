import base64

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install", "rewind")
class TestRewindCore(TransactionCase):
    """Benchmark scenarios that only need base + mail."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Config = cls.env["rewind.model.config"]
        cls.Commit = cls.env["rewind.commit"]
        cls.Engine = cls.env["rewind.restore.engine"]
        cls.Config.enable_model("res.partner", track_children=True)
        cls.Config.enable_model("res.partner.bank", parent_field_name="partner_id")
        cls.Commit.reanchor_hash_chain()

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

    def _item(self, items, field_name):
        return next(i for i in items if i.get("field_name") == field_name)

    # ------------------------------------------------------------------
    def test_01_transaction_grouping_and_net_delta(self):
        """Multiple writes to the same field inside one transaction collapse
        into one net delta (no false self-conflict like the competitor)."""
        partner = self.env["res.partner"].create({"name": "REWIND Net", "city": "Madrid"})
        c = self._commit()
        partner.write({"city": "Paris"})
        partner.write({"city": "Rome"})
        changes = c.change_ids.filtered(lambda ch: ch.res_id == partner.id and ch.operation == "write")
        self.assertEqual(len(changes), 1)
        delta = changes.get_changes_dict()["city"]
        self.assertEqual((delta["old"], delta["new"]), ("Madrid", "Rome"))
        items = self.Engine.plan_revert(c)
        city = self._item(items, "city")
        self.assertFalse(city["has_conflict"])
        self.assertTrue(city["selected"])

    def test_02_selective_revert_independent_fields(self):
        """Experiment 1: revert V2 only, keep later independent V3."""
        partner = self.env["res.partner"].create({"name": "REWIND Exp1", "city": "Madrid", "phone": "100"})
        c2 = self._commit()
        partner.write({"city": "ERROR"})
        self._commit()
        partner.write({"phone": "150"})
        self.Engine.execute_revert(c2)
        self.assertEqual(partner.city, "Madrid")
        self.assertEqual(partner.phone, "150")

    def test_03_same_field_conflict(self):
        """Benchmark 3.2: same field modified later is detected and unselected."""
        partner = self.env["res.partner"].create({"name": "REWIND Conf", "ref": "REF-V1"})
        c2 = self._commit()
        partner.write({"ref": "REF-V2"})
        self._commit()
        partner.write({"ref": "REF-V3"})
        items = self.Engine.plan_revert(c2)
        ref = self._item(items, "ref")
        self.assertTrue(ref["has_conflict"])
        self.assertFalse(ref["selected"])
        with self.assertRaises(UserError):
            self.Engine.execute_revert(c2, items)
        ref["selected"] = True  # explicit user override
        self.Engine.execute_revert(c2, items)
        self.assertEqual(partner.ref, "REF-V1")

    def test_04_semantic_dependency_warning(self):
        """Experiment 2: coupled field modified later raises a semantic warning."""
        partner = self.env["res.partner"].create({"name": "REWIND Sem", "zip": "28001", "city": "Madrid"})
        c2 = self._commit()
        partner.write({"zip": "99999"})
        self._commit()
        partner.write({"city": "Wrong City"})
        report = self.Engine.dry_run_revert(c2)
        zip_item = self._item(report["items"], "zip")
        self.assertTrue(zip_item["semantic_warning"])
        self.assertEqual(report["overall_risk"], "warning")
        # Dry-run never mutates data
        self.assertEqual(partner.zip, "99999")

    def test_05_recycle_bin_cascade_chatter_attachments_identity(self):
        """Experiment 3: deleted record restored with ON DELETE CASCADE children,
        chatter, attachments and unbroken logical identity/history."""
        partner = self.env["res.partner"].create({"name": "REWIND Trash", "city": "Bilbao"})
        self.env["res.partner.bank"].create([
            {"partner_id": partner.id, "account_number": "ES7620770024003102575766"},
            {"partner_id": partner.id, "account_number": "ES9121000418450200051332"},
        ])
        partner.message_post(body="REWIND chatter note", message_type="comment")
        self.env["ir.attachment"].create({
            "name": "contract.txt", "res_model": "res.partner", "res_id": partner.id, "raw": b"contract-bytes",
        })
        old_id = partner.id
        self._commit()
        partner.write({"city": "Vitoria"})
        delete_commit = self._commit()
        partner.unlink()

        snap = delete_commit.trash_ids
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap.child_count, 2)
        self.assertGreaterEqual(snap.chatter_count, 1)
        self.assertEqual(snap.attachment_count, 1)

        self.Engine.execute_revert(delete_commit)
        self.assertEqual(snap.state, "restored")
        restored = self.env["res.partner"].browse(snap.restored_res_id)
        self.assertTrue(restored.exists())
        self.assertEqual(restored.city, "Vitoria")
        self.assertEqual(
            sorted(n.replace(" ", "") for n in restored.bank_ids.mapped("account_number")),
            ["ES7620770024003102575766", "ES9121000418450200051332"],
        )
        bodies = " ".join(self.env["mail.message"].search(
            [("model", "=", "res.partner"), ("res_id", "=", restored.id)]).mapped("body"))
        self.assertIn("REWIND chatter note", bodies)
        att = self.env["ir.attachment"].search([("res_model", "=", "res.partner"), ("res_id", "=", restored.id)])
        self.assertEqual(len(att), 1)
        self.assertEqual(bytes(att.raw), b"contract-bytes")

        lineage = self.env["rewind.identity.map"].resolve_lineage_ids("res.partner", restored.id)
        self.assertIn(old_id, lineage)
        timeline = self.env["rewind.change"].get_unified_timeline("res.partner", restored.id)
        self.assertTrue(timeline.filtered(lambda ch: ch.res_id == old_id and ch.operation == "write"))

    def test_06_unified_parent_child_timeline(self):
        partner = self.env["res.partner"].create({"name": "REWIND Parent"})
        self._commit()
        bank = self.env["res.partner.bank"].create({"partner_id": partner.id, "account_number": "DE89370400440532013000"})
        self._commit()
        bank.write({"account_number": "DE89370400440532013001"})
        timeline = self.env["rewind.change"].get_unified_timeline("res.partner", partner.id)
        self.assertTrue(timeline.filtered(lambda ch: ch.model_name == "res.partner.bank" and ch.operation == "write"))

    def test_07_undo_a_revert(self):
        partner = self.env["res.partner"].create({"name": "REWIND Undo", "city": "A"})
        c = self._commit()
        partner.write({"city": "B"})
        revert = self.Engine.execute_revert(c)["revert_commit"]
        self.assertEqual(partner.city, "A")
        self._commit()
        self.Engine.execute_revert(revert)
        self.assertEqual(partner.city, "B")

    def test_08_ai_checkpoint_bulk_undo(self):
        """5.2/5.4: an AI agent run is grouped in one checkpoint and fully reverted."""
        with self.Commit.rewind_checkpoint("agent-run-42") as ck:
            created = self.env["res.partner"].create([{"name": f"AI partner {i}"} for i in range(3)])
        self.assertEqual(ck.origin, "ai_agent")
        self.assertEqual(ck.checkpoint_label, "agent-run-42")
        self.assertEqual(len(ck.change_ids.filtered(lambda c: c.operation == "create")), 3)
        self.Engine.execute_revert(ck)
        self.assertFalse(created.exists())

    def test_09_hash_chain_tamper_detection(self):
        partner = self.env["res.partner"].create({"name": "REWIND Chain"})
        c = self._commit()
        partner.write({"city": "Valencia"})
        self.env.flush_all()
        self.assertTrue(self.Commit.verify_hash_chain()["valid"])
        self.env.cr.execute(
            "UPDATE rewind_change SET changes_json = %s WHERE commit_id = %s",
            ('{"city": {"old": false, "new": "FORGED"}}', c.id),
        )
        self.env.invalidate_all()
        res = self.Commit.verify_hash_chain()
        self.assertFalse(res["valid"])
        self.assertIn(c.id, res["tampered_ids"])

    def test_09b_simultaneous_commits_are_not_reported_as_tampering(self):
        """Two users saving at once are sealed on the same parent: that is not tampering."""
        partner = self.env["res.partner"].create({"name": "REWIND Fork"})
        self._commit()
        partner.write({"city": "Valencia"})
        first = self._commit()
        partner.write({"city": "Bilbao"})
        second = self._commit()
        second.sudo().with_context(rewind_skip_tracking=True).write({"prev_hash": first.prev_hash})
        second.sudo().with_context(rewind_skip_tracking=True).write({"chain_hash": second._compute_chain_hash()})
        self.assertTrue(self.Commit.verify_hash_chain()["valid"])

    def test_09c_deleted_commit_is_detected(self):
        partner = self.env["res.partner"].create({"name": "REWIND Gap"})
        self._commit()
        partner.write({"city": "Valencia"})
        gone = self._commit()
        partner.write({"city": "Bilbao"})
        last = self._commit()
        self.assertEqual(last.prev_hash, gone.chain_hash)
        self.env.cr.execute("DELETE FROM rewind_change WHERE commit_id = %s", (gone.id,))
        self.env.cr.execute("DELETE FROM rewind_commit WHERE id = %s", (gone.id,))
        self.env.invalidate_all()
        res = self.Commit.verify_hash_chain()
        self.assertFalse(res["valid"])
        self.assertIn(last.id, res["tampered_ids"])

    def test_10_ask_the_history(self):
        partner = self.env["res.partner"].create({"name": "REWIND Ask"})
        self._commit()
        partner.unlink()
        res = self.env["rewind.ai.service"].ask_history("Show deleted records")
        self.assertGreaterEqual(res["count"], 1)
        self.assertIn("REWIND Ask", res["answer"])

    def test_11_restore_wizard_flow(self):
        partner = self.env["res.partner"].create({"name": "REWIND Wiz", "city": "A"})
        c = self._commit()
        partner.write({"city": "B"})
        wiz = self.env["rewind.restore.wizard"].create_from_commit(c)
        self.assertEqual(wiz.overall_risk, "safe")
        self.assertIn("modified", wiz.dry_run_report)
        self.assertEqual(partner.city, "B")
        wiz.action_confirm_restore()
        self.assertEqual(partner.city, "A")

    def test_12_contextual_actions_compare_and_blame(self):
        cfg = self.Config.search([("model_name", "=", "res.partner")], limit=1)
        cfg._sync_action_bindings()
        self.assertTrue(cfg.action_time_machine_id.binding_model_id)
        self.assertTrue(cfg.action_compare_id.binding_model_id)
        self.assertTrue(cfg.action_blame_id.binding_model_id)

        partner = self.env["res.partner"].create({"name": "REWIND Blame", "city": "Sevilla"})
        self._commit()
        partner.write({"city": "Granada"})

        comp_act = self.Config.open_record_compare("res.partner", partner.id)
        comp_wiz = self.env["rewind.compare.wizard"].browse(comp_act["res_id"])
        self.assertTrue(comp_wiz.line_ids)

        blame_act = self.Config.open_record_blame("res.partner", partner.id)
        blame_wiz = self.env["rewind.blame.wizard"].browse(blame_act["res_id"])
        self.assertTrue(blame_wiz.line_ids.filtered(lambda l: l.current_value == "Granada"))

    def test_13_point_in_time_reconstruction_and_multi_commit_rewind(self):
        """Reconstruct record + child lines at V1 and rewind across 4 commits (V4->V3->V2->V1) in one shot."""
        c1 = self._commit("V1")
        partner = self.env["res.partner"].create({"name": "REWIND PIT", "city": "V1-City", "phone": "111"})
        b1 = self.env["res.partner.bank"].create({"partner_id": partner.id, "account_number": "DE89370400440532013000"})

        self._commit("V2")
        partner.write({"city": "V2-City"})

        self._commit("V3")
        partner.write({"phone": "333"})
        b2 = self.env["res.partner.bank"].create({"partner_id": partner.id, "account_number": "FR7630006000011234567890189"})

        self._commit("V4")
        partner.write({"city": "V4-City"})
        b1.unlink()

        # Reconstruct historical state at V1
        snap = self.Engine.reconstruct_state_at("res.partner", partner.id, c1.id)
        self.assertEqual(snap["post_commits_count"], 3)
        city_cmp = next(f for f in snap["header_fields"] if f["field"] == "city")
        self.assertEqual(city_cmp["historical_display"], "V1-City")
        self.assertEqual(city_cmp["current_display"], "V4-City")
        self.assertTrue(city_cmp["changed_since"])
        self.assertEqual(len(snap["children"]), 1)

        # Savepoint Dry-Run does not mutate live state
        dry = self.Engine.rewind_to_point_in_time("res.partner", partner.id, c1.id, dry_run=True)
        self.assertTrue(dry["can_execute"])
        self.assertEqual(partner.city, "V4-City")

        # Execute multi-commit Point-in-Time Rewind back to V1
        self.Engine.rewind_to_point_in_time("res.partner", partner.id, c1.id, dry_run=False)
        self.assertEqual(partner.city, "V1-City")
        self.assertEqual(partner.phone, "111")
        self.assertFalse(b2.exists())
        accts = [n.replace(" ", "") for n in partner.bank_ids.mapped("account_number")]
        self.assertEqual(accts, ["DE89370400440532013000"])

    def test_14_auto_configure_erp_models(self):
        enabled = self.Config.auto_configure_erp_models()
        self.assertIn("res.partner", enabled)
        self.assertIn("res.partner.bank", enabled)


