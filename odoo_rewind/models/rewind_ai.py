import json
import re

from odoo import Command, api, models, _
from odoo.exceptions import UserError
from odoo.tools.misc import format_datetime

# The current name of the AI skill, and the one of earlier versions, renamed when found.
SKILL_NAMES = ("Odoo Time Machine — Safe Restore", "Rewind — Time Machine & Safe Restore")


class RewindAIService(models.AbstractModel):
    """Ask the History & Native Odoo 20 Enterprise AI / MCP Tool Provider.

    1. Deterministic natural-language audit query engine (works offline without API keys).
    2. Native Odoo 20 ``ir.actions.server`` AI/MCP tools (``use_in_ai=True``,
       ``ai_tool_name``, validated ``ai_tool_schema``, returning ``ai['result']``)
       so Odoo 20 AI Agents and MCP clients can inspect history, simulate savepoint
       dry-runs, and perform supervised safe restores respecting user ACLs & ERP guardrails.
    """

    _name = "rewind.ai.service"
    _description = "Odoo Time Machine Ask the History & Odoo 20 AI/MCP Tool Service"

    @api.model
    def ask_history(self, question, limit=20, use_llm=True):
        # Enforce caller read access (no sudo leak across companies!)
        self.env["rewind.change"].check_access("read")
        q = (question or "").strip()
        ql = q.lower()

        # When native Odoo 20 AI (ai.session + OpenRouter/BYOK or any configured provider) is active,
        # let the native LLM orchestrate Odoo Time Machine's tools for rich natural-language answers!
        if (
            use_llm
            and q
            and not self.env.context.get("rewind_ai_no_llm")
            and "ai.session" in self.env
            and "ai.skill" in self.env
            and hasattr(self.env["ai.session"], "_get_direct_response")
        ):
            skill = self.env["ai.skill"].sudo().search(
                [("name", "in", SKILL_NAMES)], limit=1
            )
            if skill and skill.tool_ids:
                try:
                    parts = self.env["ai.session"].with_context(rewind_ai_no_llm=True)._get_direct_response(
                        (
                            "Eres el asistente de auditoría y restauración de Odoo Time Machine. "
                            "Responde siempre en el idioma del usuario usando los datos reales de las herramientas de Odoo Time Machine. "
                            "Sé claro, estructurado y conciso."
                        ),
                        [{"type": "text", "text": q}],
                        tools=skill.tool_ids,
                    )
                    llm_text = "\n".join(
                        p.get("text", "") for p in (parts or []) if isinstance(p, dict) and p.get("text")
                    ).strip()
                    if llm_text:
                        det = self.with_context(rewind_ai_no_llm=True).ask_history(q, limit=limit, use_llm=False)
                        return {
                            "question": q,
                            "answer": llm_text,
                            "count": det.get("count", 0),
                            "commit_ids": det.get("commit_ids", []),
                            "powered_by": "odoo_ai_native",
                        }
                except Exception:
                    # Offline, no API key, or unit test environment -> seamless deterministic fallback
                    pass
        change_model = self.env["rewind.change"]
        commit_model = self.env["rewind.commit"]
        trash_model = self.env["rewind.trash.snapshot"]
        alert_model = self.env["rewind.alert.event"]

        domain = []
        if any(w in ql for w in ("delet", "borr", "elimin", "trash", "papelera")):
            domain.append(("operation", "=", "unlink"))
        elif any(w in ql for w in ("creat", "cread", "nuevo", "new")):
            domain.append(("operation", "=", "create"))
        elif any(w in ql for w in ("chang", "modif", "edit", "cambi", "price", "precio")):
            domain.append(("operation", "=", "write"))

        if any(w in ql for w in ("ai", "agent", "agente")):
            domain.append(("origin", "=", "ai_agent"))
        elif any(w in ql for w in ("import", "masiv", "bulk")):
            domain.append(("origin", "=", "import"))
        elif any(w in ql for w in ("revert", "deshac", "restaur")):
            domain.append(("origin", "=", "revert"))

        refs = re.findall(r"\b[A-Z]{1,6}[/-][0-9A-Z/-]{2,20}\b|\bS\d{4,6}\b", q)
        if refs:
            domain.append(("display_name_snapshot", "ilike", refs[0]))

        if any(w in ql for w in ("guardrail", "block", "bloque", "alert", "suspicious", "corrupt")):
            alerts = alert_model.search([], limit=limit)
            lines = [f"- [{a.severity.upper()}] {format_datetime(self.env, a.create_date, dt_format='short')}: {a.message}" for a in alerts]
            answer = (
                _("Found %s security/guardrail alert(s):\n%s", len(alerts), "\n".join(lines))
                if alerts
                else _("No security or guardrail alerts recorded.")
            )
            return {"question": q, "answer": answer, "count": len(alerts), "commit_ids": alerts.mapped("commit_id").ids}

        changes = change_model.search(domain, order="id desc", limit=limit)
        if not changes and refs:
            changes = change_model.search([("changes_json", "ilike", refs[0])], order="id desc", limit=limit)

        trash_note = ""
        if any(w in ql for w in ("delet", "borr", "elimin", "trash", "papelera")):
            deleted_snaps = trash_model.search([("state", "=", "deleted")], limit=5)
            if deleted_snaps:
                trash_note = "\n\n" + _("Currently in Recycle Bin (%s):", len(deleted_snaps)) + "\n" + "\n".join(
                    f"- {s.root_model} '{s.root_name}' (ID {s.root_res_id}, {s.child_count} cascade children, {s.incoming_ref_count} incoming refs)"
                    for s in deleted_snaps
                )

        if not changes:
            total_commits = commit_model.search_count([])
            return {
                "question": q,
                "answer": _("No matching changes found for '%s' (total commits in history: %s).", q, total_commits) + trash_note,
                "count": 0,
                "commit_ids": [],
            }

        lines = [
            f"- {ch.user_id.name}, {format_datetime(self.env, ch.create_date, dt_format='short')}: {ch.summary_text} [{ch.commit_hash} | {ch.origin}]"
            for ch in changes
        ]
        answer = _("Found %s matching change(s):\n%s", len(changes), "\n".join(lines)) + trash_note
        return {
            "question": q,
            "answer": answer,
            "count": len(changes),
            "commit_ids": list(set(changes.mapped("commit_id").ids)),
        }

    # ------------------------------------------------------------------
    # Callable helper methods invoked by Odoo 20 AI / MCP Server Actions
    # ------------------------------------------------------------------
    @api.model
    def ai_tool_inspect_timeline(self, target_model, target_id):
        self.env["rewind.change"].check_access("read")
        changes = self.env["rewind.change"].get_unified_timeline(target_model, int(target_id), include_children=True)[:25]
        return json.dumps(
            [
                {
                    "commit_hash": c.commit_hash,
                    "origin": c.origin,
                    "user": c.user_id.name,
                    "model": c.model_name,
                    "res_id": c.res_id,
                    "operation": c.operation,
                    "summary": c.summary_text,
                }
                for c in changes
            ],
            default=str,
        )

    @api.model
    def ai_tool_dry_run_commit(self, commit_hash):
        self.env["rewind.commit"].check_access("read")
        commit = self.env["rewind.commit"].search([("commit_hash", "=", commit_hash)], limit=1)
        if not commit:
            raise UserError(_("Commit hash '%s' not found.", commit_hash))
        report = self.env["rewind.restore.engine"].dry_run_revert(commit)
        return json.dumps(
            {
                "commit_hash": commit.commit_hash,
                "can_execute": report["can_execute"],
                "overall_risk": report["overall_risk"],
                "will_modify": report["will_modify"],
                "will_create": report["will_create"],
                "will_delete": report["will_delete"],
                "blocked_count": report["blocked_count"],
                "compensation_count": report["compensation_count"],
                "semantic_warning_count": report["semantic_warning_count"],
                "recomputed_preview": report["recomputed_preview"],
                "simulation_error": report["simulation_error"],
            },
            default=str,
        )

    @api.model
    def ai_tool_safe_revert_commit(self, commit_hash):
        self.env["rewind.commit"].check_access("write")
        commit = self.env["rewind.commit"].search([("commit_hash", "=", commit_hash)], limit=1)
        if not commit:
            raise UserError(_("Commit hash '%s' not found.", commit_hash))
        res = self.env["rewind.restore.engine"].execute_revert(commit)
        return json.dumps(
            {
                "reverted_commit": commit.commit_hash,
                "new_revert_commit": res["revert_commit"].commit_hash,
                "summary": res["summary"],
            },
            default=str,
        )

    @api.model
    def ai_tool_restore_trash(self, trash_id):
        self.env["rewind.trash.snapshot"].check_access("write")
        snap = self.env["rewind.trash.snapshot"].browse(int(trash_id))
        if not snap.exists():
            raise UserError(_("Recycle Bin snapshot #%s not found.", trash_id))
        restored = snap.action_restore_snapshot()
        return json.dumps(
            {
                "restored_model": snap.root_model,
                "restored_id": restored.id,
                "restored_name": restored.display_name,
                "restored_children": snap.child_count,
                "repaired_refs": snap.repaired_ref_count,
            },
            default=str,
        )

    # ------------------------------------------------------------------
    # Belay-Style Per-Agent Ledger & Honest Saga Rollback (Belay §8/§10)
    # ------------------------------------------------------------------
    @api.model
    def _ledger_record_name(self, commit):
        """Name of the first record an action touched, and how many more it touched."""
        first = commit.change_ids[:1]
        name = first.display_name_snapshot or f"#{first.res_id}"
        others = len({(ch.model_name, ch.res_id) for ch in commit.change_ids}) - 1
        return _("%(name)s and %(count)s more", name=name, count=others) if others > 0 else name

    @api.model
    def get_agent_ledger(self, agent_id=0, session_id=0, limit=40):
        """Return append-only Belay-style ledger of ERP mutations performed by a specific AI agent."""
        self.env["rewind.commit"].check_access("read")
        domain = [("origin", "=", "ai_agent")]
        if agent_id:
            domain.append(("ai_agent_id", "=", int(agent_id)))
        if session_id:
            domain.append(("ai_session_id", "=", int(session_id)))

        commits = self.env["rewind.commit"].search(domain, order="id desc", limit=int(limit))
        engine = self.env["rewind.restore.engine"]
        rows = []
        active_count = 0
        for c in commits:
            if not c.change_ids:
                continue
            is_reverted = c.state == "reverted"
            if not is_reverted:
                active_count += 1
            first_ch = c.change_ids[:1]
            mname = first_ch.model_name
            model_obj = self.env[mname] if mname in self.env else None
            diffs = []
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
            rows.append(
                {
                    "commit_id": c.id,
                    "commit_hash": c.commit_hash,
                    "label": c.checkpoint_label or c.summary,
                    "tool_name": c.ai_tool_name or "ai_tool",
                    "session_id": c.ai_session_id or 0,
                    "agent_id": c.ai_agent_id or 0,
                    "agent_name": c.ai_agent_name or "",
                    "state": c.state,
                    "is_reverted": is_reverted,
                    "model_name": mname,
                    "res_id": first_ch.res_id,
                    "model_label": engine._human_model_label(mname),
                    "record_name": self._ledger_record_name(c),
                    "operation": first_ch.operation,
                    "change_count": c.change_count,
                    "diffs": diffs,
                    "date_iso": c.create_date.isoformat() if c.create_date else "",
                }
            )
        return {
            "agent_id": int(agent_id or 0),
            "active_count": active_count,
            "total_count": len(rows),
            "items": rows,
        }

    @api.model
    def belay_rollback_agent(self, agent_id=0, session_id=0, commit_id=0, last_only=False, dry_run=False):
        """Belay-Spec §8/§10 Honest Saga Rollback for any Odoo 20 Native AI Agent.

        Runs compensations in strict reverse chronological order and honestly reports
        three buckets (``undone``, ``guarded``, ``skipped``) — never claiming
        ``fully_rewound`` if any ERP Guardrail blocked an irreversible action.
        """
        if dry_run:
            self.env["rewind.commit"].check_access("read")
        else:
            self.env["rewind.commit"].check_access("write")

        domain = [("origin", "=", "ai_agent"), ("state", "!=", "reverted")]
        if commit_id:
            domain.append(("id", "=", int(commit_id)))
        else:
            if agent_id:
                domain.append(("ai_agent_id", "=", int(agent_id)))
            if session_id:
                domain.append(("ai_session_id", "=", int(session_id)))

        commits = self.env["rewind.commit"].search(domain, order="id desc", limit=1 if last_only else 50)
        engine = self.env["rewind.restore.engine"]
        undone, guarded, skipped = [], [], []

        for commit in commits:
            plan = engine.plan_revert(commit)
            blocked = [i for i in plan if i["risk_level"] in ("blocked", "compensation_required")]
            if blocked:
                guarded.append(
                    {
                        "commit_id": commit.id,
                        "commit_hash": commit.commit_hash,
                        "label": commit.checkpoint_label or commit.summary,
                        "reason": blocked[0].get("note") or _("Blocked by ERP Guardrail"),
                        "compensation_type": blocked[0].get("compensation_type") or False,
                    }
                )
                continue
            actionable = [i for i in plan if i.get("selected") and i["operation"] != "skip"]
            if not actionable:
                skipped.append(
                    {
                        "commit_id": commit.id,
                        "commit_hash": commit.commit_hash,
                        "label": commit.checkpoint_label or commit.summary,
                    }
                )
                continue
            if dry_run:
                sim = engine.dry_run_revert(commit, selected_items=plan)
                if not sim.get("can_execute"):
                    guarded.append(
                        {
                            "commit_id": commit.id,
                            "commit_hash": commit.commit_hash,
                            "label": commit.checkpoint_label or commit.summary,
                            "reason": sim.get("simulation_error") or _("Dry-run blocked"),
                            "compensation_type": False,
                        }
                    )
                else:
                    undone.append(
                        {
                            "commit_id": commit.id,
                            "commit_hash": commit.commit_hash,
                            "label": commit.checkpoint_label or commit.summary,
                            "preview": sim.get("recomputed_preview") or [],
                        }
                    )
            else:
                res = engine.execute_revert(commit, selected_items=plan)
                undone.append(
                    {
                        "commit_id": commit.id,
                        "commit_hash": commit.commit_hash,
                        "revert_commit_hash": res["revert_commit"].commit_hash,
                        "label": commit.checkpoint_label or commit.summary,
                    }
                )

        if not undone and not guarded:
            status = "nothing_to_rewind"
        elif undone and not guarded:
            status = "fully_rewound"
        elif undone and guarded:
            status = "partially_rewound"
        else:
            status = "blocked"

        return {
            "dry_run": bool(dry_run),
            "status": status,
            "undone": undone,
            "guarded": guarded,
            "skipped": skipped,
        }

    @api.model
    def ai_tool_list_agent_changes(self, agent_id=0, session_id=0):
        return json.dumps(self.get_agent_ledger(agent_id=agent_id, session_id=session_id, limit=25), default=str)

    @api.model
    def ai_tool_belay_rollback_agent(self, agent_id=0, session_id=0, last_only=True, dry_run=True):
        return json.dumps(
            self.belay_rollback_agent(
                agent_id=agent_id,
                session_id=session_id,
                last_only=bool(last_only),
                dry_run=bool(dry_run),
            ),
            default=str,
        )

    @api.model
    def register_odoo20_ai_tools(self):
        """Register Odoo Time Machine tools natively in Odoo 20 Enterprise AI & MCP (ir.actions.server with use_in_ai=True)."""
        ServerAction = self.env["ir.actions.server"].sudo().with_context(rewind_skip_tracking=True)
        if "use_in_ai" not in ServerAction._fields or "ai_tool_name" not in ServerAction._fields:
            return []

        commit_model = self.env["ir.model"].sudo().search([("model", "=", "rewind.commit")], limit=1)
        if not commit_model:
            return []

        tool_specs = [
            {
                "ai_tool_name": "rewind_ask_history",
                "name": "Odoo Time Machine AI: Ask Change History & Recycle Bin",
                "ai_tool_description": (
                    "Search and answer natural-language audit questions about recent record edits, "
                    "deleted records in the Recycle Bin, AI agent runs, imports, and ERP guardrail alerts."
                ),
                "schema": {
                    "type": "object",
                    "properties": {
                        "question": {
                            "type": "string",
                            "description": "Natural-language question asking who modified or deleted records, or checking guardrail alerts.",
                        }
                    },
                    "required": ["question"],
                },
                "code": "ai['result'] = env['rewind.ai.service'].with_context(rewind_ai_no_llm=True).ask_history(question, use_llm=False)['answer']",
            },
            {
                "ai_tool_name": "rewind_inspect_record_timeline",
                "name": "Odoo Time Machine AI: Inspect Unified Record Timeline",
                "ai_tool_description": (
                    "Retrieve the unified parent-child version history timeline (including child lines and restored ID lineage) "
                    "for any tracked Odoo record."
                ),
                "schema": {
                    "type": "object",
                    "properties": {
                        "target_model": {
                            "type": "string",
                            "description": "Technical Odoo model name of the record to inspect (for example sale.order or res.partner).",
                        },
                        "target_id": {
                            "type": "integer",
                            "description": "Database record ID of the target document whose version timeline should be retrieved.",
                        },
                    },
                    "required": ["target_model", "target_id"],
                },
                "code": "ai['result'] = env['rewind.ai.service'].ai_tool_inspect_timeline(target_model, target_id)",
            },
            {
                "ai_tool_name": "rewind_dry_run_commit",
                "name": "Odoo Time Machine AI: Simulate Safe Restore (PostgreSQL Savepoint Dry-Run)",
                "ai_tool_description": (
                    "Run a non-destructive PostgreSQL savepoint dry-run simulation for reverting a commit hash, "
                    "returning conflicts, semantic warnings, recomputed totals, and ERP guardrail verdicts."
                ),
                "schema": {
                    "type": "object",
                    "properties": {
                        "commit_hash": {
                            "type": "string",
                            "description": "The 12-character hexadecimal Odoo Time Machine commit hash to simulate reverting inside a savepoint.",
                        }
                    },
                    "required": ["commit_hash"],
                },
                "code": "ai['result'] = env['rewind.ai.service'].ai_tool_dry_run_commit(commit_hash)",
            },
            {
                "ai_tool_name": "rewind_safe_revert_commit",
                "name": "Odoo Time Machine AI: Execute Supervised Safe Restore",
                "ai_tool_description": (
                    "Revert a commit hash safely while enforcing the current user's permissions and hard ERP domain guardrails "
                    "on accounting and inventory."
                ),
                "schema": {
                    "type": "object",
                    "properties": {
                        "commit_hash": {
                            "type": "string",
                            "description": "The 12-character hexadecimal Odoo Time Machine commit hash to safely revert.",
                        }
                    },
                    "required": ["commit_hash"],
                },
                "code": "ai['result'] = env['rewind.ai.service'].ai_tool_safe_revert_commit(commit_hash)",
            },
            {
                "ai_tool_name": "rewind_restore_trash",
                "name": "Odoo Time Machine AI: Restore Deleted Record from Recycle Bin",
                "ai_tool_description": (
                    "Restore a deleted record (and all its ON DELETE CASCADE children, Chatter messages, attachments, "
                    "and incoming references) from Odoo Time Machine's Relational Recycle Bin by trash snapshot ID."
                ),
                "schema": {
                    "type": "object",
                    "properties": {
                        "trash_id": {
                            "type": "integer",
                            "description": "The ID of the rewind.trash.snapshot record in the Recycle Bin to restore.",
                        }
                    },
                    "required": ["trash_id"],
                },
                "code": "ai['result'] = env['rewind.ai.service'].ai_tool_restore_trash(trash_id)",
            },
            {
                "ai_tool_name": "rewind_list_agent_changes",
                "name": "Odoo Time Machine Belay: List AI Agent Change Ledger",
                "ai_tool_description": (
                    "List the Belay-style append-only ledger of ERP mutations performed by an AI agent "
                    "(optionally filtered by agent_id or session_id) so they can be inspected or rolled back."
                ),
                "schema": {
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "integer", "description": "The ai.agent ID (pass 0 to list all AI agents)."},
                    },
                    "required": ["agent_id"],
                },
                "code": "ai['result'] = env['rewind.ai.service'].ai_tool_list_agent_changes(agent_id=agent_id)",
            },
            {
                "ai_tool_name": "rewind_belay_rollback_agent",
                "name": "Odoo Time Machine Belay: Honest Saga Rollback of AI Agent Changes",
                "ai_tool_description": (
                    "Perform a Belay-style Saga Rollback (dry-run or live) in reverse order for an AI agent's "
                    "last action or entire session, honestly reporting undone, ERP-guarded, and skipped steps."
                ),
                "schema": {
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "integer", "description": "The ai.agent ID (pass 0 for latest agent runs)."},
                        "last_only": {"type": "boolean", "description": "If true, rewind only the agent's most recent action; if false, rewind all active actions of the agent."},
                        "dry_run": {"type": "boolean", "description": "If true (recommended first), simulate inside a PostgreSQL savepoint without mutating data."},
                    },
                    "required": ["agent_id", "last_only", "dry_run"],
                },
                "code": "ai['result'] = env['rewind.ai.service'].ai_tool_belay_rollback_agent(agent_id=agent_id, last_only=last_only, dry_run=dry_run)",
            },
        ]

        registered = []
        for spec in tool_specs:
            existing = ServerAction.search([("ai_tool_name", "=", spec["ai_tool_name"])], limit=1)
            vals = {
                "name": spec["name"],
                "model_id": commit_model.id,
                "state": "code",
                "code": spec["code"],
                "use_in_ai": True,
                "ai_tool_name": spec["ai_tool_name"],
                "ai_tool_description": spec["ai_tool_description"],
                "ai_tool_schema": json.dumps(spec["schema"]),
            }
            if existing:
                existing.write(vals)
                registered.append(existing.id)
            else:
                act = ServerAction.with_context(default_use_in_ai=True).create(vals)
                registered.append(act.id)

        # Also wire a native Odoo 20 ai.skill and attach it to the default system AI agent ("Odoo AI")
        if registered and "ai.skill" in self.env:
            Skill = self.env["ai.skill"].sudo().with_context(rewind_skip_tracking=True)
            skill_name = SKILL_NAMES[0]
            skill = Skill.search([("name", "in", SKILL_NAMES)], limit=1)
            skill_vals = {
                "name": skill_name,
                "description": (
                    "Inspect change history, find who modified or deleted records, simulate PostgreSQL savepoint "
                    "dry-runs, and execute guardrail-protected safe restores or Recycle Bin recoveries."
                ),
                "instructions": (
                    "You have access to the Odoo Time Machine safe restore tools.\n"
                    "- Use rewind_ask_history to answer natural-language questions about who changed or deleted records, "
                    "recent imports, AI agent runs, Recycle Bin items, or ERP guardrail alerts.\n"
                    "- Use rewind_inspect_record_timeline to inspect the full version history (header + child lines) of a specific record.\n"
                    "- ALWAYS call rewind_dry_run_commit BEFORE calling rewind_safe_revert_commit so you can inform the user "
                    "of the exact impact, conflicts, or ERP Guardrails (Credit Notes / Stock Returns).\n"
                    "- Never promise to raw-revert posted invoices or done deliveries; explain the legal compensation instead."
                ),
                "tool_ids": [Command.set(registered)],
            }
            if skill:
                skill.write(skill_vals)
            else:
                skill = Skill.create(skill_vals)
            if "ai.agent" in self.env:
                sys_agents = self.env["ai.agent"].sudo().with_context(rewind_skip_tracking=True).search(
                    [("is_system_agent", "=", True)]
                )
                if sys_agents:
                    sys_agents.write({"skill_ids": [Command.link(skill.id)]})

        return registered
