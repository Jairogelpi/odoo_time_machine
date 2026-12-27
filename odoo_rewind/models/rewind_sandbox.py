from odoo import api, fields, models, _
from odoo.exceptions import UserError

# Cursor-scoped cache lives on env.cr._rewind_sandbox_cache (multi-worker safe)


class RewindSandboxSession(models.Model):
    """Live What-If Sandbox Session ("Modo Prueba en Vivo").

    Allows any authorized user to toggle Sandbox Mode ON, perform real changes
    across Sales, Products, Contacts, etc., inspect the exact results in Odoo,
    and either Keep Changes or Discard Everything in 1 click (respecting ERP
    Domain Guardrails and user ACLs).
    """

    _name = "rewind.sandbox.session"
    _description = "Odoo Time Machine Live What-If Sandbox Session"
    _order = "id desc"

    name = fields.Char(required=True, default=lambda self: f"Modo Prueba · {fields.Datetime.now().strftime('%d/%m %H:%M')}")
    user_id = fields.Many2one(
        "res.users",
        string="User",
        default=lambda self: self.env.user,
        required=True,
        readonly=True,
        index=True,
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
        index=True,
    )
    state = fields.Selection(
        [
            ("active", "Active"),
            ("kept", "Changes Kept"),
            ("discarded", "Discarded & Reverted"),
        ],
        default="active",
        required=True,
        index=True,
    )
    started_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    closed_at = fields.Datetime(readonly=True)
    commit_ids = fields.One2many("rewind.commit", "sandbox_session_id", string="Captured Commits", readonly=True)
    change_count = fields.Integer(compute="_compute_change_count")

    @api.depends("commit_ids.change_count")
    def _compute_change_count(self):
        for sess in self:
            sess.change_count = sum(sess.commit_ids.mapped("change_count"))

    @api.model
    def _clear_cache(self, uid=None):
        cache = getattr(self.env.cr, "_rewind_sandbox_cache", None)
        if isinstance(cache, dict):
            cache.pop(uid or self.env.uid, None)

    @api.model
    def get_active_session_id(self, uid=None):
        """Return active sandbox session ID for uid (cursor-scoped O(1) cache, multi-worker safe)."""
        target_uid = uid or self.env.uid
        cache = getattr(self.env.cr, "_rewind_sandbox_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self.env.cr._rewind_sandbox_cache = cache
        if target_uid in cache:
            return cache[target_uid] or False
        sess = self.sudo().search(
            [("user_id", "=", target_uid), ("state", "=", "active")],
            order="id desc",
            limit=1,
        )
        sid = sess.id if sess else False
        cache[target_uid] = sid
        return sid

    @api.model
    def get_active_status(self):
        sid = self.get_active_session_id()
        if not sid:
            return {"active": False}
        sess = self.browse(sid)
        if not sess.exists() or sess.state != "active":
            self._clear_cache()
            return {"active": False}
        engine = self.env["rewind.restore.engine"]
        internal_models = {"stock.move", "stock.move.line", "procurement.group", "stock.reference"}
        active_commits = sess.commit_ids.filtered(
            lambda r: r.state != "reverted" and r.origin != "revert" and r.change_ids
        ).sorted("id", reverse=True)
        items = []
        for c in active_commits[:40]:
            changes = c.change_ids
            # Prefer user-facing business record over internal stock side-effects
            primary = changes.filtered(lambda r: r.model_name not in internal_models)[:1] or changes[:1]
            mname = primary.model_name
            model_obj = self.env[mname] if mname in self.env else None
            diffs = []
            for fname, info in (primary.get_changes_dict() or {}).items():
                if not isinstance(info, dict):
                    continue
                flabel = info.get("string") or (
                    model_obj._fields[fname].string
                    if model_obj and fname in model_obj._fields and model_obj._fields[fname].string
                    else fname
                )
                old_raw = info.get("old_display") if "old_display" in info else info.get("old")
                new_raw = info.get("new_display") if "new_display" in info else info.get("new")
                diffs.append(
                    {
                        "label": flabel,
                        "old": "—" if old_raw in (None, False, "") else str(old_raw),
                        "new": "—" if new_raw in (None, False, "") else str(new_raw),
                    }
                )
            sub_changes = []
            for ch in changes:
                if ch.id == primary.id:
                    continue
                sub_changes.append(
                    {
                        "id": ch.id,
                        "model_label": engine._human_model_label(ch.model_name),
                        "record_name": ch.display_name_snapshot or f"#{ch.res_id}",
                        "operation": ch.operation,
                    }
                )
            items.append(
                {
                    "id": c.id,
                    "commit_id": c.id,
                    "model_label": engine._human_model_label(mname),
                    "record_name": primary.display_name_snapshot or f"#{primary.res_id}",
                    "operation": primary.operation,
                    "diffs": diffs[:4],
                    "sub_changes": sub_changes,
                    "date_iso": c.create_date.isoformat() if c.create_date else "",
                }
            )
        return {
            "active": True,
            "session_id": sess.id,
            "name": sess.name,
            "commit_count": len(active_commits),
            "change_count": sess.change_count,
            "started_at": sess.started_at.isoformat() if sess.started_at else "",
            "items": items,
        }

    @api.model
    def start_sandbox(self, label=None):
        """Start a new Live What-If Sandbox Session for the current user."""
        self.check_access("create")
        existing_id = self.get_active_session_id()
        if existing_id:
            existing = self.browse(existing_id)
            if existing.exists() and existing.state == "active":
                return self.get_active_status()
        # Flush & isolate any prior transaction commit before entering sandbox
        self.env.cr._rewind_commit_id = None
        vals = {
            "user_id": self.env.uid,
            "company_id": self.env.company.id,
        }
        if label:
            vals["name"] = label
        sess = self.with_context(rewind_skip_tracking=True).create(vals)
        self._clear_cache()
        return self.get_active_status()

    def action_keep_changes(self):
        """Close the sandbox session and permanently keep all changes made."""
        self.ensure_one()
        self.check_access("write")
        self.with_context(rewind_skip_tracking=True).write(
            {"state": "kept", "closed_at": fields.Datetime.now()}
        )
        self._clear_cache(self.user_id.id)
        self.env.cr._rewind_commit_id = None
        return {"kept": True, "session_id": self.id, "change_count": self.change_count}

    def action_discard_all(self):
        """Discard and safely revert ALL commits performed during this sandbox session
        in reverse chronological order (newest first), respecting ERP Guardrails."""
        self.ensure_one()
        self.check_access("write")
        if self.state != "active":
            raise UserError(_("This sandbox session is already closed."))

        # Temporarily deactivate cache so revert commits are NOT tagged as part of this sandbox!
        self._clear_cache(self.user_id.id)
        cache = getattr(self.env.cr, "_rewind_sandbox_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self.env.cr._rewind_sandbox_cache = cache
        cache[self.user_id.id] = False
        self.env.cr._rewind_commit_id = None

        commits_to_undo = self.commit_ids.filtered(
            lambda c: c.state != "reverted" and c.origin != "revert"
        ).sorted("id", reverse=True)

        engine = self.env["rewind.restore.engine"]
        reverted_count = 0
        guarded_messages = []

        for commit in commits_to_undo:
            plan = engine.plan_revert(commit)
            guarded = [i for i in plan if i["risk_level"] in ("blocked", "compensation_required")]
            if guarded:
                guarded_messages.append(guarded[0]["note"])
                continue
            actionable = [i for i in plan if i.get("selected") and i["operation"] != "skip"]
            if not actionable:
                continue
            engine.execute_revert(commit, selected_items=plan)
            reverted_count += 1

        self.with_context(rewind_skip_tracking=True).write(
            {"state": "discarded", "closed_at": fields.Datetime.now()}
        )
        self._clear_cache(self.user_id.id)
        return {
            "discarded": True,
            "session_id": self.id,
            "reverted_commits": reverted_count,
            "guarded_messages": guarded_messages,
        }
