import json
from datetime import datetime

from odoo import http
from odoo.http import request
from odoo.tools import html2plaintext
from odoo.tools.misc import format_date, format_datetime, formatLang


class RewindController(http.Controller):
    @http.route("/odoo_rewind/timeline", type="jsonrpc", auth="user")
    def get_unified_timeline(self, model_name, res_id, include_children=True):
        """Return unified parent-child timeline + logical identity lineage for Owl 3 UI."""
        request.env["rewind.change"].check_access("read")
        changes = request.env["rewind.change"].get_unified_timeline(
            model_name, int(res_id), include_children=bool(include_children)
        )
        return [
            {
                "id": ch.id,
                "commit_id": ch.commit_id.id,
                "commit_hash": ch.commit_hash,
                "checkpoint_label": ch.commit_id.checkpoint_label or "",
                "is_bookmark": bool(ch.commit_id.is_bookmark),
                "origin": ch.origin,
                "user_name": ch.user_id.name,
                "create_date": ch.create_date.isoformat() if ch.create_date else "",
                "model_name": ch.model_name,
                "res_id": ch.res_id,
                "is_child": ch.model_name != model_name,
                "display_name": ch.display_name_snapshot,
                "operation": ch.operation,
                "summary": ch.summary_text,
                "changes": ch.get_changes_dict(),
            }
            for ch in changes
        ]

    @http.route("/odoo_rewind/snapshot_at", type="jsonrpc", auth="user")
    def reconstruct_snapshot_at(self, model_name, res_id, commit_id):
        """Reconstruct full historical state (header + child lines) as of commit_id."""
        request.env["rewind.change"].check_access("read")
        return request.env["rewind.restore.engine"].reconstruct_state_at(
            model_name, int(res_id), int(commit_id)
        )

    @http.route("/odoo_rewind/point_in_time", type="jsonrpc", auth="user")
    def point_in_time_rewind(self, model_name, res_id, commit_id, dry_run=True):
        """Run PostgreSQL savepoint Dry-Run or execute full Point-in-Time Rewind."""
        if dry_run:
            request.env["rewind.commit"].check_access("read")
            return request.env["rewind.restore.engine"].rewind_to_point_in_time(
                model_name, int(res_id), int(commit_id), dry_run=True
            )
        request.env["rewind.commit"].check_access("write")
        res = request.env["rewind.restore.engine"].rewind_to_point_in_time(
            model_name, int(res_id), int(commit_id), dry_run=False
        )
        return {
            "executed": True,
            "revert_commit_id": res["revert_commit"].id,
            "revert_commit_hash": res["revert_commit"].commit_hash,
            "summary": res["summary"],
        }

    @http.route("/odoo_rewind/dry_run", type="jsonrpc", auth="user")
    def dry_run_commit(self, commit_id):
        request.env["rewind.commit"].check_access("read")
        commit = request.env["rewind.commit"].browse(int(commit_id))
        if not commit.exists():
            return {"error": "Commit not found"}
        return request.env["rewind.restore.engine"].dry_run_revert(commit)

    @http.route("/odoo_rewind/compensate", type="jsonrpc", auth="user")
    def execute_legal_compensation(self, model_name, res_id, compensation_type, reason=None):
        """Execute a 1-click legal ERP compensation (Credit Note, Stock Return with Lots, etc.)."""
        return request.env["rewind.guardrail.service"].execute_compensation(
            compensation_type=compensation_type,
            model_name=model_name,
            res_id=int(res_id),
            reason=reason,
        )

    @http.route("/odoo_rewind/guardrail_check", type="jsonrpc", auth="user")
    def check_record_guardrail(self, model_name, res_id, field_name=None):
        """Evaluate ERP Guardrail for a live record so single-field restore can offer 1-click compensation."""
        if model_name not in request.env:
            return {"level": "safe"}
        rec = request.env[model_name].browse(int(res_id))
        if not rec.exists():
            return {"level": "safe"}
        return request.env["rewind.guardrail.service"].evaluate_revert_action(
            model_name, rec, "write", field_name=field_name
        )

    @http.route("/odoo_rewind/ask", type="jsonrpc", auth="user")
    def ask_history(self, question):
        request.env["rewind.change"].check_access("read")
        return request.env["rewind.ai.service"].ask_history(question)

    @http.route("/odoo_rewind/agent_ledger", type="jsonrpc", auth="user")
    def get_agent_ledger(self, agent_id=0, session_id=0, limit=40):
        """Belay-style append-only ledger of ERP mutations performed by a specific Odoo 20 ai.agent."""
        return request.env["rewind.ai.service"].get_agent_ledger(
            agent_id=int(agent_id or 0),
            session_id=int(session_id or 0),
            limit=int(limit or 40),
        )

    @http.route("/odoo_rewind/agent_rollback", type="jsonrpc", auth="user")
    def belay_rollback_agent(self, agent_id=0, session_id=0, commit_id=0, last_only=False, dry_run=False):
        """Belay-Spec §8/§10 Honest Saga Rollback for any Odoo 20 native ai.agent."""
        return request.env["rewind.ai.service"].belay_rollback_agent(
            agent_id=int(agent_id or 0),
            session_id=int(session_id or 0),
            commit_id=int(commit_id or 0),
            last_only=bool(last_only),
            dry_run=bool(dry_run),
        )

    @http.route("/odoo_rewind/demo/telemetry", type="jsonrpc", auth="user")
    def demo_telemetry(self):
        return request.env["rewind.demo.service"].get_telemetry()

    @http.route("/odoo_rewind/demo/run", type="jsonrpc", auth="user")
    def demo_run_step(self, scenario_id, step, state_payload=None):
        return request.env["rewind.demo.service"].run_scenario_step(
            scenario_id, step, state_payload=state_payload
        )

    @http.route("/odoo_rewind/form_pill_meta", type="jsonrpc", auth="user")
    def form_pill_meta(self, model_name, res_id):
        """Lightweight metadata for the inline Form Header Pill (version count + latest commit)."""
        if not request.env["rewind.change"].has_access("read"):
            return {"tracked": False, "version_count": 0}
        cfg = request.env["rewind.model.config"].get_model_config(model_name)
        if not cfg:
            return {"tracked": False, "version_count": 0}
        changes = request.env["rewind.change"].get_unified_timeline(model_name, int(res_id), include_children=True)
        commit_ids = list(dict.fromkeys(changes.mapped("commit_id").ids))
        field_histories = request.env["rewind.restore.engine"].get_record_field_histories(
            model_name, int(res_id)
        )
        return {
            "tracked": True,
            "version_count": len(commit_ids),
            "change_count": len(changes),
            "modified_field_count": len(field_histories),
            "latest_commit_id": commit_ids[0] if commit_ids else 0,
        }

    @http.route("/odoo_rewind/clone_draft", type="jsonrpc", auth="user")
    def clone_version_as_draft(self, model_name, res_id, commit_id):
        """Branch/clone any historical version of a record (and its child lines) into a fresh Draft copy."""
        return request.env["rewind.restore.engine"].clone_version_as_draft(
            model_name, int(res_id), int(commit_id)
        )

    @http.route("/odoo_rewind/request_approval", type="jsonrpc", auth="user")
    def request_approval(self, commit_id, model_name, res_id, reason=None, request_mode="point_in_time"):
        """Submit a 1-click Maker-Checker approval request from the Form Drawer or Systray."""
        req = request.env["rewind.restore.request"].submit_request(
            commit_id=int(commit_id),
            target_model=model_name,
            target_res_id=int(res_id),
            reason=reason,
            request_mode=request_mode,
        )
        return {"id": req.id, "name": req.name, "overall_risk": req.overall_risk}

    @http.route("/odoo_rewind/systray_feed", type="jsonrpc", auth="user")
    def systray_feed(self, limit=30):
        """Live Flight-Recorder feed for the global Top Systray popover (human-readable & searchable)."""
        if not request.env["rewind.commit"].has_access("read"):
            return {"enabled": False, "commits": [], "trash": [], "pending_requests": 0}
        engine = request.env["rewind.restore.engine"]
        commits = request.env["rewind.commit"].search(
            [("origin", "!=", "revert"), ("state", "!=", "reverted")],
            order="id desc",
            limit=int(limit),
        )
        trash = request.env["rewind.trash.snapshot"].search(
            [("state", "=", "deleted")],
            order="id desc",
            limit=8,
        )
        pending_reqs = (
            request.env["rewind.restore.request"].search_count([("state", "=", "pending")])
            if request.env["rewind.restore.request"].has_access("read")
            else 0
        )
        commit_rows = []
        for c in commits:
            changes = c.change_ids
            if not changes and not c.is_bookmark:
                continue
            first_ch = changes[:1]
            mname = first_ch.model_name if first_ch else ""
            res_id = first_ch.res_id if first_ch else 0
            model_label = engine._human_model_label(mname) if mname else "ERP"
            rec_name = (
                (first_ch.display_name_snapshot if first_ch else "")
                or c.checkpoint_label
                or c.summary
                or f"#{c.id}"
            )
            op = "bookmark" if c.is_bookmark else (first_ch.operation if first_ch else "write")

            # Collect ALL changed records & fields so the user can see & expand everything
            all_changes = []
            preview_diffs = []
            total_fields = 0
            for ch in changes:
                ch_mname = ch.model_name
                ch_model_label = engine._human_model_label(ch_mname) if ch_mname else "ERP"
                ch_model_obj = request.env[ch_mname] if ch_mname in request.env else None
                ch_dict = ch.get_changes_dict() or {}
                field_rows = []
                for fname, info in ch_dict.items():
                    if not isinstance(info, dict):
                        continue
                    flabel = (
                        info.get("string")
                        or (
                            ch_model_obj._fields[fname].string
                            if ch_model_obj and fname in ch_model_obj._fields and ch_model_obj._fields[fname].string
                            else fname
                        )
                    )
                    old_raw = info.get("old_display") if "old_display" in info else info.get("old")
                    new_raw = info.get("new_display") if "new_display" in info else info.get("new")
                    old_str = "—" if old_raw in (None, False, "") else str(old_raw)
                    new_str = "—" if new_raw in (None, False, "") else str(new_raw)
                    frow = {"label": flabel, "old": old_str, "new": new_str}
                    field_rows.append(frow)
                    total_fields += 1
                    if len(preview_diffs) < 2:
                        preview_diffs.append(frow)
                all_changes.append(
                    {
                        "id": ch.id,
                        "model_name": ch_mname,
                        "model_label": ch_model_label,
                        "res_id": ch.res_id,
                        "record_name": ch.display_name_snapshot or f"#{ch.res_id}",
                        "operation": ch.operation,
                        "fields": field_rows,
                    }
                )

            if c.is_bookmark and c.checkpoint_label:
                detail = f"Punto Seguro: {c.checkpoint_label}"
            elif preview_diffs:
                detail = " · ".join(f"{d['label']}: {d['old']} → {d['new']}" for d in preview_diffs)
            elif first_ch and first_ch.operation == "create":
                detail = f"Nuevo registro en {model_label}"
            elif first_ch and first_ch.operation == "unlink":
                detail = f"Eliminado de {model_label} (guardado en Papelera)"
            else:
                detail = c.checkpoint_label or c.summary or "Operación registrada"

            extra_recs = max(0, len(changes) - 1)
            commit_rows.append(
                {
                    "id": c.id,
                    "record_name": rec_name,
                    "model_name": mname,
                    "model_label": model_label,
                    "res_id": res_id,
                    "operation": op,
                    "is_bookmark": bool(c.is_bookmark),
                    "checkpoint_label": c.checkpoint_label or "",
                    "detail": detail,
                    "preview_diffs": preview_diffs,
                    "total_fields": total_fields,
                    "all_changes": all_changes,
                    "extra_records": extra_recs,
                    "user": c.user_id.name,
                    "date_iso": c.create_date.isoformat() if c.create_date else "",
                    "date": c.create_date.strftime("%d/%m %H:%M") if c.create_date else "",
                }
            )
        return {
            "enabled": True,
            "pending_requests": pending_reqs,
            "commits": commit_rows,
            "trash": [
                {
                    "id": t.id,
                    "model": t.root_model,
                    "model_label": engine._human_model_label(t.root_model),
                    "name": t.root_name,
                    "children": t.child_count,
                    "incoming_refs": t.incoming_ref_count,
                }
                for t in trash
            ],
        }

    @http.route("/odoo_rewind/restore_trash", type="jsonrpc", auth="user")
    def restore_trash_from_systray(self, trash_id):
        """1-click Recycle Bin restore directly from the Top Systray Flight-Recorder."""
        snap = request.env["rewind.trash.snapshot"].browse(int(trash_id))
        if not snap.exists():
            return {"error": "Snapshot not found"}
        restored = snap.action_restore_snapshot()
        return {
            "restored_model": snap.root_model,
            "restored_id": restored.id,
            "restored_name": restored.display_name,
            "children": snap.child_count,
            "repaired_refs": snap.repaired_ref_count,
        }

    @http.route("/odoo_rewind/latest_deleted_toast", type="jsonrpc", auth="user")
    def latest_deleted_toast(self, model_name, deleted_ids):
        """Fetch snapshot metadata right after a user deletes record(s) to power the 12s Gmail-style Undo Toast."""
        if not request.env["rewind.trash.snapshot"].has_access("read"):
            return {"found": False}
        ids = [int(x) for x in (deleted_ids or []) if isinstance(x, (int, str)) and str(x).isdigit()]
        if not ids:
            return {"found": False}
        snap = request.env["rewind.trash.snapshot"].search(
            [
                ("root_model", "=", model_name),
                ("root_res_id", "in", ids),
                ("state", "=", "deleted"),
            ],
            order="id desc",
            limit=1,
        )
        if not snap:
            return {"found": False}
        return {
            "found": True,
            "trash_id": snap.id,
            "name": snap.root_name,
            "model": snap.root_model,
            "children": snap.child_count,
            "incoming_refs": snap.incoming_ref_count,
            "extra_deleted": max(0, len(ids) - 1),
        }

    @http.route("/odoo_rewind/bookmark", type="jsonrpc", auth="user")
    def create_bookmark(self, model_name, res_id, label):
        return request.env["rewind.restore.engine"].create_named_bookmark(
            model_name, int(res_id), label
        )

    @http.route("/odoo_rewind/field_histories", type="jsonrpc", auth="user")
    def field_histories(self, model_name, res_id):
        return request.env["rewind.restore.engine"].get_record_field_histories(
            model_name, int(res_id)
        )

    @http.route("/odoo_rewind/revert_single_field", type="jsonrpc", auth="user")
    def revert_single_field(self, model_name, res_id, field_name, target_value):
        return request.env["rewind.restore.engine"].revert_single_field(
            model_name, int(res_id), field_name, target_value
        )

    # --- Live What-If Sandbox Mode ---
    @http.route("/odoo_rewind/sandbox/status", type="jsonrpc", auth="user")
    def sandbox_status(self):
        if not request.env["rewind.sandbox.session"].has_access("read"):
            return {"active": False}
        return request.env["rewind.sandbox.session"].get_active_status()

    @http.route("/odoo_rewind/sandbox/start", type="jsonrpc", auth="user")
    def sandbox_start(self, label=None):
        return request.env["rewind.sandbox.session"].start_sandbox(label=label)

    @http.route("/odoo_rewind/sandbox/keep", type="jsonrpc", auth="user")
    def sandbox_keep(self, session_id):
        sess = request.env["rewind.sandbox.session"].browse(int(session_id))
        if not sess.exists():
            return {"kept": False}
        return sess.action_keep_changes()

    @http.route("/odoo_rewind/sandbox/discard", type="jsonrpc", auth="user")
    def sandbox_discard(self, session_id):
        sess = request.env["rewind.sandbox.session"].browse(int(session_id))
        if not sess.exists():
            return {"discarded": False}
        return sess.action_discard_all()

    # --- Hyper-Simple Recovery Home & Incident Recovery ---
    @http.route("/odoo_rewind/recovery/home", type="jsonrpc", auth="user")
    def recovery_home_data(self):
        request.env["rewind.commit"].check_access("read")
        engine = request.env["rewind.restore.engine"]
        my_commits = request.env["rewind.commit"].search(
            [
                ("user_id", "=", request.env.uid),
                ("origin", "not in", ("revert", "compensation")),
                ("state", "!=", "reverted"),
                ("is_bookmark", "=", False),
                ("change_ids", "!=", False),  # read-only checkpoints of the AI airbag
            ],
            order="id desc",
            limit=15,
        )
        trash = request.env["rewind.trash.snapshot"].search(
            [("state", "=", "deleted")],
            order="id desc",
            limit=20,
        )
        users = request.env["res.users"].sudo().search([("share", "=", False), ("active", "=", True)], limit=40)
        sandbox = (
            request.env["rewind.sandbox.session"].get_active_status()
            if request.env["rewind.sandbox.session"].has_access("read")
            else {"active": False}
        )
        recent_rows = []
        for c in my_commits:
            first_ch = c.change_ids[:1]
            mname = first_ch.model_name if first_ch else ""
            res_id = first_ch.res_id if first_ch else 0
            model_label = engine._human_model_label(mname) if mname else "ERP"
            rec_name = (first_ch.display_name_snapshot if first_ch else "") or c.checkpoint_label or c.summary
            model_obj = request.env[mname] if mname in request.env else None
            diffs = []
            if first_ch:
                for fname, info in list((first_ch.get_changes_dict() or {}).items())[:3]:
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
            recent_rows.append(
                {
                    "id": c.id,
                    "hash": c.commit_hash,
                    "model_name": mname,
                    "res_id": res_id,
                    "model_label": model_label,
                    "record_name": rec_name,
                    "operation": first_ch.operation if first_ch else "write",
                    "diffs": diffs,
                    "label": c.checkpoint_label or f"{model_label}: {rec_name}",
                    "summary": c.summary,
                    "origin": c.origin,
                    "date_iso": c.create_date.isoformat() if c.create_date else "",
                    "count": c.change_count,
                }
            )
        bookmarks = request.env["rewind.commit"].search(
            [("is_bookmark", "=", True), ("state", "!=", "reverted")],
            order="id desc",
            limit=20,
        )
        pending_reqs = (
            request.env["rewind.restore.request"].search_count([("state", "=", "pending")])
            if request.env["rewind.restore.request"].has_access("read")
            else 0
        )
        bookmark_rows = []
        for b in bookmarks:
            bch = b.change_ids[:1]
            bmname = bch.model_name if bch else ""
            bres_id = bch.res_id if bch else 0
            bookmark_rows.append(
                {
                    "id": b.id,
                    "hash": b.commit_hash,
                    "checkpoint_label": b.checkpoint_label or b.summary,
                    "model_name": bmname,
                    "res_id": bres_id,
                    "model_label": engine._human_model_label(bmname) if bmname else "ERP",
                    "record_name": (bch.display_name_snapshot if bch else "") or f"#{bres_id}",
                    "user": b.user_id.name,
                    "date_iso": b.create_date.isoformat() if b.create_date else "",
                }
            )
        return {
            "sandbox": sandbox,
            "pending_requests": pending_reqs,
            "recent_mine": recent_rows,
            "bookmarks": bookmark_rows,
            "deleted_items": [
                {
                    "id": t.id,
                    "name": t.root_name,
                    "model_label": engine._human_model_label(t.root_model),
                    "model": t.root_model,
                    "children": t.child_count,
                    "incoming_refs": t.incoming_ref_count,
                    "date_iso": t.create_date.isoformat() if t.create_date else "",
                }
                for t in trash
            ],
            "users": [{"id": u.id, "name": u.name} for u in users],
        }

    @http.route("/odoo_rewind/recovery/preview", type="jsonrpc", auth="user")
    def recovery_preview(self, timeframe="1h", since_iso=None, user_id=None, origin=None, deleted_only=False):
        return request.env["rewind.restore.engine"].preview_incident_recovery(
            timeframe=timeframe,
            since_iso=since_iso,
            user_id=user_id,
            origin=origin,
            deleted_only=bool(deleted_only),
        )

    @http.route("/odoo_rewind/recovery/execute", type="jsonrpc", auth="user")
    def recovery_execute(self, commit_ids):
        return request.env["rewind.restore.engine"].execute_incident_recovery(commit_ids)

    @http.route("/odoo_rewind/recovery/restore_all_trash", type="jsonrpc", auth="user")
    def recovery_restore_all_trash(self, trash_ids):
        snaps = request.env["rewind.trash.snapshot"].browse([int(x) for x in (trash_ids or [])]).exists()
        restored = 0
        for snap in snaps.filtered(lambda s: s.state == "deleted"):
            snap.action_restore_snapshot()
            restored += 1
        return {"restored": restored}

    @http.route("/odoo_rewind/health/report", type="jsonrpc", auth="user")
    def health_report(self):
        return request.env["rewind.health.service"].compute_readiness_report()

    @http.route("/odoo_rewind/health/protect", type="jsonrpc", auth="user")
    def health_protect(self, include_custom_cascade=False):
        return request.env["rewind.health.service"].protect_recommended_models(
            include_custom_cascade=bool(include_custom_cascade)
        )

    # --- Safe Studio / Configuration Snapshot ---
    @http.route("/odoo_rewind/config_snapshot/status", type="jsonrpc", auth="user")
    def config_snapshot_status(self):
        return request.env["rewind.config.snapshot"].get_latest_active_status()

    @http.route("/odoo_rewind/config_snapshot/create", type="jsonrpc", auth="user")
    def config_snapshot_create(self, name=None):
        return request.env["rewind.config.snapshot"].create_snapshot(name=name)

    @http.route("/odoo_rewind/config_snapshot/restore", type="jsonrpc", auth="user")
    def config_snapshot_restore(self, snapshot_id):
        snap = request.env["rewind.config.snapshot"].browse(int(snapshot_id))
        if not snap.exists():
            return {"restored": False}
        return snap.action_restore_config_only()

    # --- Model-Level History & Trash (Layer 1 on every tracked ListView!) ---
    @http.route("/odoo_rewind/model_pill_meta", type="jsonrpc", auth="user")
    def model_pill_meta(self, model_name):
        if not model_name or model_name.startswith("rewind."):
            return {"tracked": False, "trash_count": 0, "commit_count": 0}
        if not request.env["rewind.change"].has_access("read"):
            return {"tracked": False, "trash_count": 0, "commit_count": 0}
        cfg = request.env["rewind.model.config"].get_model_config(model_name)
        if not cfg:
            return {"tracked": False, "trash_count": 0, "commit_count": 0}
        trash_count = request.env["rewind.trash.snapshot"].search_count(
            [("root_model", "=", model_name), ("state", "=", "deleted")]
        )
        return {
            "tracked": True,
            "trash_count": trash_count,
        }

    @http.route("/odoo_rewind/model_history", type="jsonrpc", auth="user")
    def model_history(self, model_name, limit=60):
        """Return model-wide timeline commits (including child-line edits) and deleted
        Recycle Bin snapshots strictly scoped to ``model_name``."""
        if not model_name or model_name not in request.env:
            return {"tracked": False, "commits": [], "trash": []}
        request.env["rewind.change"].check_access("read")
        engine = request.env["rewind.restore.engine"]
        changes = request.env["rewind.change"].search(
            [
                "|",
                ("model_name", "=", model_name),
                ("parent_model", "=", model_name),
            ],
            order="id desc",
            limit=int(limit) * 4,
        )
        by_commit = {}
        commit_order = []
        for ch in changes:
            cid = ch.commit_id.id
            if cid not in by_commit:
                if len(commit_order) >= int(limit):
                    continue
                commit_order.append(ch.commit_id)
                by_commit[cid] = []
            diffs = []
            for fname, info in (ch.get_changes_dict() or {}).items():
                if fname.startswith("_"):
                    continue
                diffs.append(
                    {
                        "field": fname,
                        "label": info.get("string") or fname,
                        "oldDisplay": info.get("old_display", str(info.get("old", ""))),
                        "newDisplay": info.get("new_display", str(info.get("new", ""))),
                    }
                )
            by_commit[cid].append(
                {
                    "id": ch.id,
                    "model_name": ch.model_name,
                    "res_id": ch.res_id,
                    "display_name": ch.display_name_snapshot or f"{ch.model_name} #{ch.res_id}",
                    "operation": ch.operation,
                    "summary": getattr(ch, "changes_summary", False) or ch.operation,
                    "fieldDiffs": diffs[:10],
                }
            )

        commits_out = []
        for c in commit_order:
            entries = by_commit.get(c.id, [])
            first = entries[0] if entries else None
            op = first["operation"] if first else "write"
            rec_name = first["display_name"] if first else c.summary
            commits_out.append(
                {
                    "commit_id": c.id,
                    "commit_hash": c.commit_hash,
                    "user_name": c.user_id.name or "Sistema",
                    "origin": c.origin,
                    "state": c.state,
                    "is_bookmark": bool(c.is_bookmark),
                    "checkpoint_label": c.checkpoint_label or "",
                    "date_iso": c.create_date.isoformat() if c.create_date else "",
                    "operation": op,
                    "record_name": rec_name,
                    "entries": entries,
                    "can_revert": c.state != "reverted" and c.origin not in ("revert", "compensation") and not c.is_bookmark,
                }
            )

        trash_snaps = request.env["rewind.trash.snapshot"].search(
            [("root_model", "=", model_name), ("state", "=", "deleted")],
            order="id desc",
            limit=50,
        )
        trash_out = []
        mfields = request.env[model_name]._fields if model_name in request.env else {}
        for t in trash_snaps:
            snap_data = json.loads(t.subgraph_json or "{}")
            header_preview = []
            for fname, node in ((snap_data.get("root") or {}).get("fields") or {}).items():
                fobj, val = mfields.get(fname), node.get("v")
                if not fobj or not val or val is True or fobj.type in ("one2many", "many2many", "binary", "html"):
                    continue
                if node.get("t") == "m2o":
                    linked = request.env[node["comodel"]].browse(val).exists()
                    if not linked or not linked.has_access("read"):
                        continue
                    val = linked.display_name
                elif fobj.type == "selection":
                    val = dict(fobj._description_selection(request.env)).get(val, val)
                elif fobj.type in ("date", "datetime"):
                    moment = datetime.fromisoformat(str(val))  # snapshots store ISO dates
                    val = format_date(request.env, moment) if fobj.type == "date" else format_datetime(request.env, moment, dt_format="short")
                elif fobj.type in ("float", "monetary"):
                    val = formatLang(request.env, val)
                disp = str(val)
                if len(disp) > 80:
                    disp = disp[:77] + "…"
                header_preview.append({"label": fobj._description_string(request.env) or fname, "value": disp})
            children_preview = []
            for ch_item in (snap_data.get("children") or [])[:30]:
                cvals = {k: n.get("v") for k, n in (ch_item.get("fields") or {}).items()}
                cname = (
                    ch_item.get("display_name")
                    or cvals.get("name")
                    or f"{ch_item.get('model', 'Línea')} #{ch_item.get('old_id', '')}"
                )
                qty = cvals.get("product_uom_qty") or cvals.get("quantity")
                price = cvals.get("price_unit")
                meta_parts = []
                if qty not in (None, False):
                    meta_parts.append(f"Cant: {formatLang(request.env, qty)}")
                if price not in (None, False):
                    meta_parts.append(f"Precio: {formatLang(request.env, price)}")
                children_preview.append({"name": str(cname)[:90], "meta": " · ".join(meta_parts)})
            chatter_preview = [
                html2plaintext(m["body"]).strip()[:140]
                for m in (snap_data.get("messages") or [])[:10]
                if m.get("body")
            ]
            att_names = [a.get("name") for a in (snap_data.get("attachments") or [])[:10] if a.get("name")]

            # Previous history commits for this deleted record before it was unlinked
            prev_changes = request.env["rewind.change"].get_unified_timeline(
                t.root_model, t.root_res_id, include_children=True
            )[:15]
            prev_history = [
                {
                    "id": pch.id,
                    "operation": pch.operation,
                    "user_name": pch.user_id.name or "Sistema",
                    "date_iso": pch.create_date.isoformat() if pch.create_date else "",
                    "summary": getattr(pch, "changes_summary", False) or pch.display_name_snapshot or pch.operation,
                }
                for pch in prev_changes
            ]

            trash_out.append(
                {
                    "id": t.id,
                    "name": t.root_name,
                    "children": t.child_count,
                    "incoming_refs": t.incoming_ref_count,
                    "user_name": t.create_uid.name or "Sistema",
                    "date_iso": t.create_date.isoformat() if t.create_date else "",
                    "header_preview": header_preview[:14],
                    "children_preview": children_preview,
                    "chatter_preview": chatter_preview,
                    "attachments": att_names,
                    "prev_history": prev_history,
                }
            )
        return {
            "tracked": True,
            "model_label": engine._human_model_label(model_name),
            "commits": commits_out,
            "trash": trash_out,
        }

    # --- 1-Click Printable Forensic Audit Certificate (SHA-256 Sealed) ---
    @http.route("/odoo_rewind/forensic/certificate/<string:model>/<int:res_id>", type="http", auth="user")
    def forensic_certificate(self, model, res_id):
        html = request.env["rewind.forensic.service"].generate_record_certificate_html(model, int(res_id))
        return request.make_response(
            html,
            headers=[
                ("Content-Type", "text/html; charset=utf-8"),
                ("Cache-Control", "no-store"),
            ],
        )


