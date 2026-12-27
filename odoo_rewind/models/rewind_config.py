from odoo import api, fields, models

# Default system/noise fields excluded from change tracking
SYSTEM_IGNORED_FIELDS = frozenset(
    {
        "id",
        "create_uid",
        "create_date",
        "write_uid",
        "write_date",
        "__last_update",
        "display_name",
        "message_ids",
        "message_follower_ids",
        "message_partner_ids",
        "message_is_follower",
        "message_needaction",
        "message_needaction_counter",
        "message_has_error",
        "message_has_error_counter",
        "message_attachment_count",
        "activity_ids",
        "activity_state",
        "activity_user_id",
        "activity_type_id",
        "activity_summary",
        "activity_date_deadline",
        "my_activity_date_deadline",
        "has_message",
        "website_message_ids",
        "password",
        "new_password",
        "totp_secret",
        "totp_last_counter",
        "totp_trusted_device_ids",
        "api_key_ids",
    }
)

# Common parent Many2one field names for unified parent-child timeline linking
KNOWN_PARENT_FIELDS = {
    "sale.order.line": "order_id",
    "purchase.order.line": "order_id",
    "account.move.line": "move_id",
    "stock.move": "picking_id",
    "stock.move.line": "picking_id",
    "project.task": "project_id",
    "mrp.bom.line": "bom_id",
}

# Recommended core ERP models auto-configured on install AND whenever new apps are installed later
RECOMMENDED_ERP_MODELS = (
    ("res.partner", "business", ""),
    ("res.partner.bank", "business", "partner_id"),
    ("product.template", "business", ""),
    ("product.product", "business", ""),
    ("sale.order", "business", ""),
    ("sale.order.line", "business", "order_id"),
    ("purchase.order", "business", ""),
    ("purchase.order.line", "business", "order_id"),
    ("stock.picking", "business", ""),
    ("stock.move", "business", "picking_id"),
    ("account.move", "business", ""),
    ("account.move.line", "business", "move_id"),
    ("account.payment", "business", ""),
    ("mrp.production", "business", ""),
    ("pos.order", "business", ""),
    ("hr.expense.sheet", "business", ""),
    ("crm.lead", "business", ""),
    ("project.project", "business", ""),
    ("project.task", "business", "project_id"),
)

# Process-level config cache kept for backwards compatibility (multi-worker uses ormcache below)
_CONFIG_CACHE = {}


class RewindModelConfig(models.Model):
    _name = "rewind.model.config"
    _description = "Odoo Time Machine Tracked Model Configuration"
    _order = "category, model_name"

    model_id = fields.Many2one(
        "ir.model",
        string="Model",
        required=True,
        ondelete="cascade",
        domain=[("transient", "=", False)],
    )
    model_name = fields.Char(
        related="model_id.model",
        string="Technical Name",
        store=True,
        index=True,
        readonly=True,
    )
    active = fields.Boolean(default=True)
    category = fields.Selection(
        [
            ("business", "Business Data"),
            ("configuration", "Configuration"),
        ],
        default="business",
        required=True,
    )
    log_create = fields.Boolean(string="Log Creation", default=True)
    log_write = fields.Boolean(string="Log Changes", default=True)
    log_unlink = fields.Boolean(string="Log Deletion", default=True)

    field_mode = fields.Selection(
        [
            ("all", "All fields"),
            ("include", "Only selected fields"),
            ("exclude", "All fields except selected"),
        ],
        default="all",
        required=True,
    )
    field_ids = fields.Many2many(
        "ir.model.fields",
        string="Selected Fields",
        domain="[('model_id', '=', model_id)]",
    )

    track_children = fields.Boolean(
        string="Capture Cascade Children (One2many)",
        default=True,
        help="Automatically snapshot child One2many records before ON DELETE CASCADE and link child edits to this record's unified timeline.",
    )
    track_chatter = fields.Boolean(
        string="Capture Chatter & Followers",
        default=True,
        help="Include mail.message and mail.followers in pre-delete Recycle Bin snapshots.",
    )
    track_attachments = fields.Boolean(
        string="Capture Attachments",
        default=True,
        help="Include ir.attachment records (using Odoo 20 raw binary) in pre-delete Recycle Bin snapshots.",
    )
    parent_field_name = fields.Char(
        string="Parent Many2one Field",
        help="Optional Many2one field pointing to the parent document for Unified Parent-Child Timeline (auto-detected for standard Odoo line models).",
    )
    keep_days = fields.Integer(
        string="Retention (Days)",
        default=0,
        help="0 = keep indefinitely.",
    )
    guardrail_policy = fields.Selection(
        [
            ("auto", "Automatic ERP Guardrails"),
            ("warn", "Warn Only"),
            ("compensate_only", "Compensation Required for Terminal States"),
            ("block", "Block All Restores"),
        ],
        default="auto",
        required=True,
    )
    action_time_machine_id = fields.Many2one("ir.actions.server", readonly=True, ondelete="set null")
    action_compare_id = fields.Many2one("ir.actions.server", readonly=True, ondelete="set null")
    action_blame_id = fields.Many2one("ir.actions.server", readonly=True, ondelete="set null")

    _unique_model = models.Constraint(
        "UNIQUE(model_id)",
        "Each model can only have one Odoo Time Machine configuration.",
    )

    @api.model
    def _invalidate_config_cache(self):
        dbname = self.env.cr.dbname
        _CONFIG_CACHE.pop(dbname, None)
        if hasattr(self.env.cr, "_rewind_config_map"):
            delattr(self.env.cr, "_rewind_config_map")
        # A rolled-back configuration change must not leave a stale cache behind
        self.env.cr.postrollback.add(lambda: _CONFIG_CACHE.pop(dbname, None))

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        self._invalidate_config_cache()
        recs._sync_action_bindings()
        return recs

    def write(self, vals):
        res = super().write(vals)
        self._invalidate_config_cache()
        if any(k in vals for k in ("active", "model_id")) and not self.env.context.get("_rewind_syncing_bindings"):
            self._sync_action_bindings()
        return res

    def unlink(self):
        actions = (self.action_time_machine_id | self.action_compare_id | self.action_blame_id).sudo()
        res = super().unlink()
        if actions:
            actions.with_context(rewind_skip_tracking=True).unlink()
        self._invalidate_config_cache()
        return res

    def _sync_action_bindings(self):
        """Auto-bind Odoo Time Machine, Compare Versions, and Field Blame in the
        contextual Action cog menu of every active tracked model."""
        ServerAction = self.env["ir.actions.server"].sudo().with_context(rewind_skip_tracking=True)
        langs = [lang for lang in self.env["res.lang"].get_installed() if lang[0] != "en_US"]

        def names(env):
            return {
                "action_time_machine_id": env._("Odoo Time Machine"),
                "action_compare_id": env._("Odoo Time Machine: Compare Versions"),
                "action_blame_id": env._("Odoo Time Machine: Field Blame"),
            }

        for cfg in self.sudo().with_context(_rewind_syncing_bindings=True, rewind_skip_tracking=True):
            existing = cfg.action_time_machine_id | cfg.action_compare_id | cfg.action_blame_id
            if not cfg.active or not cfg.model_id or cfg.model_name not in self.env:
                if existing:
                    existing.unlink()
                continue
            specs = [
                (
                    "action_time_machine_id",
                    "Odoo Time Machine",
                    "action = env['rewind.model.config'].open_record_time_machine(record._name, record.id)",
                ),
                (
                    "action_compare_id",
                    "Odoo Time Machine: Compare Versions",
                    "action = env['rewind.model.config'].open_record_compare(record._name, record.id)",
                ),
                (
                    "action_blame_id",
                    "Odoo Time Machine: Field Blame",
                    "action = env['rewind.model.config'].open_record_blame(record._name, record.id)",
                ),
            ]
            updates = {}
            for fname, label, code in specs:
                act = cfg[fname].exists()
                vals = {
                    "name": label,
                    "model_id": cfg.model_id.id,
                    "binding_model_id": cfg.model_id.id,
                    "binding_view_types": "form",
                    "state": "code",
                    "code": code,
                }
                if act:
                    act.with_context(lang="en_US").write(vals)
                else:
                    act = ServerAction.with_context(lang="en_US").create(vals)
                    updates[fname] = act.id
                for lang, _name in langs:
                    act.with_context(lang=lang).name = names(self.with_context(lang=lang).env)[fname]
            if updates:
                cfg.write(updates)

    @api.model
    def open_record_time_machine(self, model_name, res_id):
        return {
            "type": "ir.actions.client",
            "name": self.env._("Time Machine — %s", self.env[model_name].browse(res_id).display_name),
            "tag": "odoo_rewind.time_machine_panel",
            "context": {"active_model": model_name, "active_id": res_id},
        }

    @api.model
    def open_record_compare(self, model_name, res_id):
        wiz = self.env["rewind.compare.wizard"].create_for_record(model_name, res_id)
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Compare Versions"),
            "res_model": "rewind.compare.wizard",
            "res_id": wiz.id,
            "view_mode": "form",
            "target": "new",
        }

    @api.model
    def open_record_blame(self, model_name, res_id):
        wiz = self.env["rewind.blame.wizard"].create_for_record(model_name, res_id)
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Field Blame"),
            "res_model": "rewind.blame.wizard",
            "res_id": wiz.id,
            "view_mode": "form",
            "target": "new",
        }

    @api.model
    def get_tracked_map(self):
        """Return a fast dict {model_name: config_dict} cached per cursor (O(1) & multi-worker safe)."""
        cached = getattr(self.env.cr, "_rewind_config_map", None)
        if cached is not None:
            return cached

        configs = self.sudo().search([("active", "=", True)])
        result = {}
        for cfg in configs:
            mname = cfg.model_name
            if not mname or mname.startswith("rewind."):
                continue
            result[mname] = {
                "id": cfg.id,
                "model_name": mname,
                "category": cfg.category,
                "log_create": cfg.log_create,
                "log_write": cfg.log_write,
                "log_unlink": cfg.log_unlink,
                "field_mode": cfg.field_mode,
                "field_names": frozenset(cfg.field_ids.mapped("name")),
                "track_children": cfg.track_children,
                "track_chatter": cfg.track_chatter,
                "track_attachments": cfg.track_attachments,
                "parent_field_name": cfg.parent_field_name or KNOWN_PARENT_FIELDS.get(mname, ""),
                "guardrail_policy": cfg.guardrail_policy,
            }
        self.env.cr._rewind_config_map = result
        return result

    def _register_hook(self):
        """Auto-protect newly installed ERP models even when apps are installed alongside
        or AFTER odoo_rewind (respecting models explicitly archived by an administrator)."""
        super()._register_hook()
        try:
            installed_targets = [row for row in RECOMMENDED_ERP_MODELS if row[0] in self.env]
            if not installed_targets:
                return
            existing_names = set(
                self.sudo()
                .with_context(active_test=False)
                .search([("model_name", "in", [r[0] for r in installed_targets])])
                .mapped("model_name")
            )
            missing = [row for row in installed_targets if row[0] not in existing_names]
            if not missing:
                return
            for mname, cat, parent_f in missing:
                self.enable_model(mname, category=cat, parent_field_name=parent_f or False)
            self.sudo().search([("active", "=", True)])._sync_action_bindings()
            self._invalidate_config_cache()
        except Exception:
            # Never block registry boot on read-only replicas or partial upgrade states
            pass

    @api.model
    def get_model_config(self, model_name):
        return self.get_tracked_map().get(model_name)

    @api.model
    def enable_model(self, model_name, **kwargs):
        """Programmatic helper to enable tracking for a model by technical name."""
        ir_model = self.env["ir.model"].sudo().search([("model", "=", model_name)], limit=1)
        if not ir_model:
            return self.browse()
        existing = self.sudo().search([("model_id", "=", ir_model.id)], limit=1)
        vals = {"active": True, **kwargs}
        if existing:
            existing.write(vals)
            existing._sync_action_bindings()
            return existing
        vals["model_id"] = ir_model.id
        return self.sudo().create(vals)

    @api.model
    def auto_configure_erp_models(self):
        """Discover installed standard Odoo ERP models and configure optimal Odoo Time Machine
        protection (parent-child links, cascade capture, guardrails, and Action menus)."""
        enabled = []
        for mname, cat, parent_f in RECOMMENDED_ERP_MODELS:
            if mname in self.env:
                self.enable_model(mname, category=cat, parent_field_name=parent_f or False)
                enabled.append(mname)
        # Ensure bindings exist on all active configs & chain hashes are anchored
        self.sudo().search([("active", "=", True)])._sync_action_bindings()
        self.env["rewind.commit"].sudo().reanchor_hash_chain()
        self._invalidate_config_cache()
        return enabled

    @api.model
    def action_auto_configure_erp(self):
        enabled = self.auto_configure_erp_models()
        self.env["rewind.ai.service"].sudo().register_odoo20_ai_tools()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Odoo Time Machine Auto-Discovery",
                "message": f"Configured and bound Action menus for {len(enabled)} installed ERP models.",
                "type": "success",
            },
        }

    @api.model
    def _cron_purge_expired_history(self, include_unrestored_trash=False):
        """Scheduled retention job: purges expired rewind.change and restored
        rewind.trash.snapshot rows for models with keep_days > 0, removes empty
        commits, and re-anchors the SHA-256 integrity chain cleanly."""
        configs = self.sudo().search([("keep_days", ">", 0)])
        if not configs:
            return {"purged_changes": 0, "purged_snapshots": 0, "purged_commits": 0}

        now = fields.Datetime.now()
        change_model = self.env["rewind.change"].sudo().with_context(rewind_skip_tracking=True)
        trash_model = self.env["rewind.trash.snapshot"].sudo().with_context(rewind_skip_tracking=True)
        commit_model = self.env["rewind.commit"].sudo().with_context(rewind_skip_tracking=True)

        purged_changes = 0
        purged_snapshots = 0
        touched_commit_ids = set()

        for cfg in configs:
            cutoff = fields.Datetime.subtract(now, days=cfg.keep_days)
            old_changes = change_model.search(
                [("model_name", "=", cfg.model_name), ("create_date", "<", cutoff)]
            )
            if old_changes:
                touched_commit_ids.update(old_changes.mapped("commit_id").ids)
                purged_changes += len(old_changes)
                old_changes.unlink()

            trash_domain = [("root_model", "=", cfg.model_name), ("create_date", "<", cutoff)]
            if not include_unrestored_trash:
                trash_domain.append(("state", "=", "restored"))
            old_snaps = trash_model.search(trash_domain)
            if old_snaps:
                touched_commit_ids.update(old_snaps.mapped("commit_id").ids)
                purged_snapshots += len(old_snaps)
                old_snaps.unlink()

        purged_commits = 0
        if touched_commit_ids:
            empty_commits = commit_model.browse(list(touched_commit_ids)).exists().filtered(
                lambda c: not c.change_ids and not c.trash_ids
            )
            if empty_commits:
                purged_commits = len(empty_commits)
                empty_commits.unlink()
            commit_model.reanchor_hash_chain()

        return {
            "purged_changes": purged_changes,
            "purged_snapshots": purged_snapshots,
            "purged_commits": purged_commits,
        }

    @api.model
    def is_field_tracked(self, cfg, field_name, field_obj):
        """Check whether a specific field should be recorded for a tracked model."""
        if not field_obj or field_name in SYSTEM_IGNORED_FIELDS:
            return False
        if not field_obj.store or field_obj.related:
            return False
        # One2many is handled via child models + pre-cascade snapshots, not raw scalar diffs
        if field_obj.type == "one2many":
            return False
        mode = cfg["field_mode"]
        selected = cfg["field_names"]
        if mode == "include":
            return field_name in selected
        if mode == "exclude":
            return field_name not in selected
        return True
