import hashlib
import json
import uuid
from contextlib import contextmanager

from odoo import api, fields, models, _


class RewindCommit(models.Model):
    """Atomic transaction commit grouping all tracked ORM mutations.

    Features:
    - SHA-256 tamper-evident hash chain (``prev_hash`` + payload -> ``chain_hash``)
    - Causal origin attribution (ui, import, automation, cron, rpc, ai_agent, revert, compensation)
    - Named AI Agent / Script checkpoints via ``rewind_checkpoint()``
    - Direct links to ``reverts_commit_id`` and ``reverted_by_ids`` (supports undo-a-revert)
    """

    _name = "rewind.commit"
    _description = "Odoo Time Machine Transaction Commit"
    _order = "id desc"
    _rec_name = "commit_hash"

    commit_hash = fields.Char(
        string="Commit Hash",
        required=True,
        readonly=True,
        index=True,
        default=lambda self: uuid.uuid4().hex[:12],
    )
    prev_hash = fields.Char(string="Previous Chain Hash", readonly=True)
    chain_hash = fields.Char(string="Integrity Chain Hash (SHA-256)", readonly=True, index=True)

    user_id = fields.Many2one(
        "res.users",
        string="User",
        default=lambda self: self.env.user,
        readonly=True,
        index=True,
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
        readonly=True,
        index=True,
    )
    origin = fields.Selection(
        [
            ("ui", "User Interface"),
            ("import", "Data Import"),
            ("automation", "Automated Action"),
            ("cron", "Scheduled Action"),
            ("rpc", "External API / RPC"),
            ("ai_agent", "AI Agent"),
            ("revert", "Odoo Time Machine Revert"),
            ("compensation", "ERP Business Compensation"),
            ("system", "System"),
        ],
        default="ui",
        required=True,
        readonly=True,
        index=True,
    )
    checkpoint_label = fields.Char(
        string="Checkpoint Label",
        readonly=True,
        index=True,
        help="Optional label set by AI agents, scripts, bookmarks, or bulk operations.",
    )
    ai_agent_id = fields.Integer(
        string="AI Agent ID",
        readonly=True,
        index=True,
        help="Odoo 20 ai.agent ID that originated this commit (Belay-style per-agent ledger).",
    )
    ai_agent_name = fields.Char(string="AI Agent", readonly=True)
    ai_session_id = fields.Integer(string="AI Session ID", readonly=True, index=True)
    ai_tool_name = fields.Char(string="AI Tool", readonly=True)
    is_bookmark = fields.Boolean(
        string="Named Safe Point",
        default=False,
        readonly=True,
        index=True,
    )
    sandbox_session_id = fields.Many2one(
        "rewind.sandbox.session",
        string="Sandbox Session",
        readonly=True,
        ondelete="set null",
        index=True,
    )
    state = fields.Selection(
        [
            ("committed", "Committed"),
            ("partially_reverted", "Partially Reverted"),
            ("reverted", "Reverted"),
        ],
        default="committed",
        required=True,
        index=True,
    )

    reverts_commit_id = fields.Many2one(
        "rewind.commit",
        string="Reverts Commit",
        readonly=True,
        ondelete="set null",
        index=True,
    )
    reverted_by_ids = fields.One2many(
        "rewind.commit",
        "reverts_commit_id",
        string="Reverted By",
        readonly=True,
    )
    change_ids = fields.One2many(
        "rewind.change",
        "commit_id",
        string="Changes",
        readonly=True,
    )
    trash_ids = fields.One2many(
        "rewind.trash.snapshot",
        "commit_id",
        string="Recycle Bin Snapshots",
        readonly=True,
    )
    change_count = fields.Integer(
        string="Records",
        compute="_compute_summary",
        store=True,
    )
    summary = fields.Char(
        string="Summary",
        compute="_compute_summary",
        store=True,
    )
    integrity_status = fields.Selection(
        [
            ("unverified", "Unverified"),
            ("valid", "Valid"),
            ("tampered", "Tampered"),
        ],
        default="valid",
        readonly=True,
    )

    _unique_hash = models.Constraint(
        "UNIQUE(commit_hash)",
        "Commit hash must be unique.",
    )

    @api.depends("change_ids", "change_ids.model_name", "change_ids.operation", "checkpoint_label", "reverts_commit_id")
    def _compute_summary(self):
        for commit in self:
            changes = commit.change_ids
            commit.change_count = len(changes)
            if commit.reverts_commit_id:
                prefix = self.env._("Revert of %s: ", commit.reverts_commit_id.commit_hash)
            elif commit.checkpoint_label:
                prefix = f"{commit.checkpoint_label}: "
            else:
                prefix = ""
            if not changes:
                commit.summary = prefix + self.env._("No changes")
                continue
            ops = {}
            for ch in changes:
                ops[ch.operation] = ops.get(ch.operation, 0) + 1
            names = {
                "create": self.env._("created"),
                "unlink": self.env._("deleted"),
                "write": self.env._("modified"),
            }
            parts = [f"{cnt} {names.get(op, op)}" for op, cnt in sorted(ops.items())]
            models_touched = sorted(
                self.env["ir.model"]._get(name).display_name or name for name in set(changes.mapped("model_name"))
            )
            model_str = ", ".join(models_touched[:3])
            if len(models_touched) > 3:
                model_str += f" (+{len(models_touched) - 3})"
            commit.summary = f"{prefix}{', '.join(parts)} · {model_str}"

    def _compute_chain_hash(self):
        """Fast SQL-backed SHA-256 chain hash computation (scales to 10,000+ changes per commit)."""
        self.ensure_one()
        self.env["rewind.change"].flush_model()
        self.env.cr.execute(
            "SELECT model_name, res_id, operation, COALESCE(changes_json, '{}') "
            "FROM rewind_change WHERE commit_id = %s ORDER BY id",
            [self.id],
        )
        rows = self.env.cr.fetchall()
        payload = {
            "id": self.id,
            "commit_hash": self.commit_hash,
            "prev_hash": self.prev_hash or "",
            "user_id": self.user_id.id,
            "origin": self.origin,
            "checkpoint_label": self.checkpoint_label or "",
            "reverts_commit_id": self.reverts_commit_id.id or 0,
            "changes": [
                {"model": r[0], "res_id": r[1], "op": r[2], "json": r[3]}
                for r in rows
            ],
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    @api.model
    def reanchor_hash_chain(self):
        """Re-seal prev_hash/chain_hash sequentially after authorized retention purges."""
        commits = self.sudo().with_context(rewind_skip_tracking=True).search([], order="id asc")
        prev_h = "GENESIS"
        for commit in commits:
            commit.prev_hash = prev_h
            commit.chain_hash = commit._compute_chain_hash()
            commit.integrity_status = "valid"
            prev_h = commit.chain_hash

    def _seal_chain_hash(self):
        """Seal or refresh the SHA-256 chain hash for this commit."""
        for commit in self.sudo().with_context(rewind_skip_tracking=True):
            prev = self.sudo().search([("id", "<", commit.id)], order="id desc", limit=1)
            prev_h = prev.chain_hash if prev else "GENESIS"
            commit.prev_hash = prev_h
            commit.chain_hash = commit._compute_chain_hash()

    @api.model
    def _detect_origin(self):
        ctx = self.env.context
        if ctx.get("rewind_origin"):
            return ctx["rewind_origin"]
        if ctx.get("import_file"):
            return "import"
        if ctx.get("active_cron_id") or ctx.get("cron_id"):
            return "cron"
        if ctx.get("rewind_revert_of"):
            return "revert"
        return "ui"

    @api.model
    def get_or_create_transaction_commit(self):
        """Return the active rewind.commit for the current DB transaction, creating one if needed."""
        cr = self.env.cr
        commit_id = getattr(cr, "_rewind_commit_id", None)
        if commit_id:
            commit = self.sudo().browse(commit_id)
            if commit.exists():
                return commit

        prev = self.sudo().search([], order="id desc", limit=1)
        prev_h = prev.chain_hash if prev else "GENESIS"
        origin = self._detect_origin()
        auto_label = self.env.context.get("rewind_checkpoint_label") or False
        if not auto_label and origin == "import":
            auto_label = f"Escudo auto-importación CSV/Excel ({fields.Datetime.now().strftime('%d/%m %H:%M')})"
        sandbox_id = False
        if origin != "revert" and "rewind.sandbox.session" in self.env:
            sandbox_id = self.env["rewind.sandbox.session"].get_active_session_id(self.env.uid)
        vals = {
            "commit_hash": uuid.uuid4().hex[:12],
            "prev_hash": prev_h,
            "user_id": self.env.uid,
            "company_id": self.env.company.id,
            "origin": origin,
            "checkpoint_label": auto_label,
            "sandbox_session_id": sandbox_id or False,
            "reverts_commit_id": self.env.context.get("rewind_revert_of") or False,
            "ai_agent_id": self.env.context.get("rewind_ai_agent_id") or 0,
            "ai_agent_name": self.env.context.get("rewind_ai_agent_name") or False,
            "ai_session_id": self.env.context.get("rewind_ai_session_id") or 0,
            "ai_tool_name": self.env.context.get("rewind_ai_tool_name") or False,
        }
        commit = self.sudo().with_context(rewind_skip_tracking=True).create(vals)
        commit._seal_chain_hash()
        cr._rewind_commit_id = commit.id

        # Ensure transaction commit ID is cleared on rollback/commit
        def _clear_tx_commit():
            if getattr(cr, "_rewind_commit_id", None) == commit.id:
                cr._rewind_commit_id = None

        cr.postcommit.add(_clear_tx_commit)
        cr.postrollback.add(_clear_tx_commit)
        return commit

    @api.model
    def start_new_commit(
        self,
        label=None,
        origin=None,
        reverts_commit_id=False,
        ai_agent_id=0,
        ai_agent_name=False,
        ai_session_id=0,
        ai_tool_name=False,
    ):
        """Explicitly start a fresh commit boundary within the current cursor (used by tests, checkpoints, and reverts)."""
        self.env.flush_all()
        prev_id = getattr(self.env.cr, "_rewind_commit_id", None)
        if prev_id:
            prev_c = self.sudo().browse(prev_id)
            if prev_c.exists():
                prev_c._seal_chain_hash()
        self.env.cr._rewind_commit_id = None
        ctx = dict(self.env.context)
        if label is not None:
            ctx["rewind_checkpoint_label"] = label
        if origin is not None:
            ctx["rewind_origin"] = origin
        if reverts_commit_id:
            ctx["rewind_revert_of"] = reverts_commit_id
        if ai_agent_id:
            ctx["rewind_ai_agent_id"] = int(ai_agent_id)
        if ai_agent_name:
            ctx["rewind_ai_agent_name"] = str(ai_agent_name)
        if ai_session_id:
            ctx["rewind_ai_session_id"] = int(ai_session_id)
        if ai_tool_name:
            ctx["rewind_ai_tool_name"] = str(ai_tool_name)
        return self.with_context(**ctx).get_or_create_transaction_commit()

    @api.model
    @contextmanager
    def rewind_checkpoint(
        self,
        label,
        origin="ai_agent",
        ai_agent_id=0,
        ai_agent_name=False,
        ai_session_id=0,
        ai_tool_name=False,
    ):
        """Context manager wrapping an AI agent or script workflow in a named, reversible commit."""
        commit = self.start_new_commit(
            label=label,
            origin=origin,
            ai_agent_id=ai_agent_id,
            ai_agent_name=ai_agent_name,
            ai_session_id=ai_session_id,
            ai_tool_name=ai_tool_name,
        )
        try:
            yield commit
            self.env.flush_all()
            commit._seal_chain_hash()
            self.env["rewind.alert.rule"].sudo().evaluate_commit(commit)
        finally:
            # Never point cursor back to an older commit whose hash is already chained!
            self.env.cr._rewind_commit_id = None

    @api.model
    def verify_hash_chain(self):
        """Verify cryptographic integrity of all commits in order.

        Two transactions running at the same time cannot see each other, so both are sealed on
        top of the same earlier commit. A commit is therefore valid when it links to *any*
        earlier commit, not only to the one right before it. An edited commit still fails its
        own hash, and a deleted one leaves the commits sealed on top of it without a parent.

        Returns a dict: ``{"valid": bool, "checked": int, "tampered_ids": list[int]}``.
        """
        commits = self.sudo().search([], order="id asc")
        tampered = []
        sealed = {"GENESIS"}
        for position, commit in enumerate(commits):
            recomputed = commit._compute_chain_hash()
            linked = commit.prev_hash in sealed if position else commit.prev_hash == "GENESIS"
            ok = linked and commit.chain_hash == recomputed
            status = "valid" if ok else "tampered"
            if commit.integrity_status != status:
                commit.sudo().with_context(rewind_skip_tracking=True).write({"integrity_status": status})
            if not ok:
                tampered.append(commit.id)
            if commit.chain_hash:
                sealed.add(commit.chain_hash)
            if not position:
                sealed.discard("GENESIS")
        return {
            "valid": len(tampered) == 0,
            "checked": len(commits),
            "tampered_ids": tampered,
        }

    def action_verify_integrity(self):
        res = self.verify_hash_chain()
        msg = (
            _("Integrity check passed: all %s commits verified cleanly.", res["checked"])
            if res["valid"]
            else _("TAMPERING DETECTED: %s of %s commits failed SHA-256 chain verification!", len(res["tampered_ids"]), res["checked"])
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Odoo Time Machine Integrity Check"),
                "message": msg,
                "type": "success" if res["valid"] else "danger",
                "sticky": not res["valid"],
            },
        }

    def action_open_restore_wizard(self):
        self.ensure_one()
        wizard = self.env["rewind.restore.wizard"].create_from_commit(self)
        return {
            "name": _("Safe Restore — Commit %s", self.commit_hash),
            "type": "ir.actions.act_window",
            "res_model": "rewind.restore.wizard",
            "res_id": wizard.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_bulk_undo_commits(self):
        """Bulk Undo Center action: safely revert multiple selected bulk/import/AI commits
        in reverse chronological order (newest first), stopping cleanly on any guardrail."""
        engine = self.env["rewind.restore.engine"]
        reverted_hashes = []
        for commit in self.sorted("id", reverse=True):
            if commit.state == "reverted":
                continue
            res = engine.execute_revert(commit)
            reverted_hashes.append(res["revert_commit"].commit_hash)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Bulk Undo Completed"),
                "message": _("Reverted %s operation(s) cleanly (%s).", len(reverted_hashes), ", ".join(reverted_hashes)),
                "type": "success",
            },
        }
