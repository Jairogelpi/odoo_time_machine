from odoo import api, fields, models, _
from odoo.exceptions import UserError

CONFIG_SNAPSHOT_MODELS = (
    "ir.ui.view",
    "ir.access",
    "ir.actions.server",
    "base.automation",
    "account.tax",
    "product.pricelist",
    "ir.config_parameter",
)


class RewindConfigSnapshot(models.Model):
    """Safe Studio / Pre-Upgrade Configuration Snapshot.

    Captures a logical checkpoint of ERP metadata & configuration models
    (views, access rules, automations, taxes, pricelists) so partners and admins
    can roll back broken Studio/config edits in 1 click WITHOUT touching a single
    Sales Order, Invoice, Delivery, or Contact created in the meantime.
    """

    _name = "rewind.config.snapshot"
    _description = "Odoo Time Machine Configuration & Studio Safety Snapshot"
    _order = "id desc"

    name = fields.Char(required=True, default=lambda self: _("Foto de configuración"))
    state = fields.Selection(
        [
            ("active", "Active"),
            ("restored", "Restored"),
            ("archived", "Archived"),
        ],
        default="active",
        required=True,
    )
    user_id = fields.Many2one("res.users", default=lambda self: self.env.user, readonly=True)
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, readonly=True)
    snapshot_date = fields.Datetime(default=fields.Datetime.now, readonly=True)
    boundary_commit_id = fields.Many2one("rewind.commit", readonly=True, ondelete="set null")
    boundary_chain_hash = fields.Char(readonly=True)
    protected_models_csv = fields.Char(readonly=True)
    restored_date = fields.Datetime(readonly=True)
    restored_changes_count = fields.Integer(readonly=True)

    @api.model
    def _installed_config_models(self):
        return [m for m in CONFIG_SNAPSHOT_MODELS if m in self.env]

    @api.model
    def create_snapshot(self, name=None):
        """Ensure metadata models are tracked and seal a 1-click config safety point."""
        self.check_access("create")
        cfg_model = self.env["rewind.model.config"]
        installed = self._installed_config_models()
        for mname in installed:
            cfg_model.enable_model(mname, category="configuration", track_children=False)

        # Flush any pending work and record the exact commit boundary
        self.env.flush_all()
        last_commit = self.env["rewind.commit"].sudo().search([], order="id desc", limit=1)
        label = (name or "").strip() or _("Foto de configuración (%s)", fields.Datetime.now().strftime("%H:%M"))

        snap = self.create(
            {
                "name": label,
                "state": "active",
                "boundary_commit_id": last_commit.id if last_commit else False,
                "boundary_chain_hash": last_commit.chain_hash if last_commit else "GENESIS",
                "protected_models_csv": ",".join(installed),
            }
        )
        return snap.get_status_dict()

    @api.model
    def get_latest_active_status(self):
        if not self.has_access("read"):
            return {"has_snapshot": False}
        snap = self.search([("state", "=", "active")], order="id desc", limit=1)
        if not snap:
            return {"has_snapshot": False}
        return snap.get_status_dict()

    def _get_config_changes_since(self):
        """Return strictly configuration-model changes created after this snapshot boundary."""
        self.ensure_one()
        models_list = [m for m in (self.protected_models_csv or "").split(",") if m] or self._installed_config_models()
        domain = [("model_name", "in", models_list), ("commit_id.state", "!=", "reverted")]
        if self.boundary_commit_id:
            domain.append(("commit_id", ">", self.boundary_commit_id.id))
        else:
            domain.append(("create_date", ">=", self.snapshot_date))
        return self.env["rewind.change"].sudo().search(domain, order="commit_id desc, id desc")

    def get_status_dict(self):
        self.ensure_one()
        cfg_changes = self._get_config_changes_since()
        business_domain = [("commit_id.state", "!=", "reverted")]
        models_list = [m for m in (self.protected_models_csv or "").split(",") if m] or self._installed_config_models()
        business_domain.append(("model_name", "not in", models_list))
        if self.boundary_commit_id:
            business_domain.append(("commit_id", ">", self.boundary_commit_id.id))
        else:
            business_domain.append(("create_date", ">=", self.snapshot_date))
        untouched_business_changes = self.env["rewind.change"].sudo().search_count(business_domain)

        return {
            "has_snapshot": True,
            "snapshot_id": self.id,
            "name": self.name,
            "state": self.state,
            "date_iso": self.snapshot_date.isoformat() if self.snapshot_date else "",
            "boundary_commit_id": self.boundary_commit_id.id if self.boundary_commit_id else False,
            "config_changes_since": len(cfg_changes),
            "untouched_business_changes": untouched_business_changes,
            "protected_models_count": len(models_list),
        }

    def action_restore_config_only(self):
        """Roll back ONLY configuration/Studio changes since this snapshot,
        guaranteeing 0 business records (orders, invoices, deliveries) are touched."""
        self.ensure_one()
        self.check_access("write")
        if self.state != "active":
            raise UserError(_("This configuration snapshot is already %s.", self.state))

        cfg_changes = self._get_config_changes_since()
        engine = self.env["rewind.restore.engine"]
        reverted_changes = 0
        reverted_commits = 0

        # Group by commit in reverse chronological order so each commit restores cleanly
        commit_ids_ordered = []
        changes_by_commit = {}
        for ch in cfg_changes:
            cid = ch.commit_id.id
            if cid not in changes_by_commit:
                commit_ids_ordered.append(cid)
                changes_by_commit[cid] = []
            changes_by_commit[cid].append(ch.id)

        models_set = set(
            [m for m in (self.protected_models_csv or "").split(",") if m] or self._installed_config_models()
        )
        for cid in commit_ids_ordered:
            commit = self.env["rewind.commit"].browse(cid)
            if not commit.exists() or commit.state == "reverted":
                continue
            plan = engine.plan_revert(commit)
            cfg_items = [
                it
                for it in (plan or [])
                if it.get("model_name") in models_set and not it.get("is_locked")
            ]
            if not cfg_items:
                continue
            engine.execute_revert(commit, selected_items=cfg_items)
            reverted_changes += len(cfg_items)
            reverted_commits += 1

        self.write(
            {
                "state": "restored",
                "restored_date": fields.Datetime.now(),
                "restored_changes_count": reverted_changes,
            }
        )
        return {
            "restored": True,
            "snapshot_id": self.id,
            "reverted_commits": reverted_commits,
            "reverted_changes": reverted_changes,
        }
