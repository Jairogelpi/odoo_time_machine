import logging

from odoo import models

_logger = logging.getLogger(__name__)

_ORIG_AI_TOOL_RUN = None


def _extract_agent_attribution(env, record, tools_context):
    """Extract Odoo 20 native ai.agent / ai.session attribution from tools_context or env.context
    so every AI tool mutation is stamped onto a Belay-style per-agent ledger."""
    ctx = env.context or {}
    tctx = tools_context if isinstance(tools_context, dict) else {}

    agent = tctx.get("agent") or tctx.get("ai_agent")
    session = tctx.get("session") or tctx.get("ai_session")

    agent_id = (
        (getattr(agent, "id", 0) if agent else 0)
        or int(tctx.get("agent_id") or tctx.get("ai_agent_id") or ctx.get("ai_agent_id") or ctx.get("rewind_ai_agent_id") or 0)
    )
    session_id = (
        (getattr(session, "id", 0) if session else 0)
        or int(tctx.get("session_id") or tctx.get("ai_session_id") or ctx.get("ai_session_id") or ctx.get("rewind_ai_session_id") or 0)
    )

    if not agent_id and session_id and "ai.session" in env:
        sess_rec = env["ai.session"].sudo().browse(session_id)
        if sess_rec.exists() and "agent_id" in sess_rec._fields and sess_rec.agent_id:
            agent = sess_rec.agent_id
            agent_id = agent.id

    agent_name = False
    if agent and getattr(agent, "name", False):
        agent_name = agent.name
    elif agent_id and "ai.agent" in env:
        ag = env["ai.agent"].sudo().browse(agent_id)
        if ag.exists():
            agent_name = ag.display_name or getattr(ag, "name", False)

    return agent_id, agent_name, session_id


def _rewind_ai_tool_run(self, record, arguments, tools_context):
    """Zero-Config Auto-Airbag (Belay-Style Transactional Layer) for Odoo 20 Enterprise AI Agents.

    1. Automatically wraps EVERY non-Rewind AI/MCP tool execution in a named,
       SHA-256-sealed ``rewind.commit(origin='ai_agent')`` stamped with
       ``ai_agent_id``, ``ai_agent_name``, ``ai_session_id``, and ``ai_tool_name``.
    2. Injects ``rewind_in_ai_tool=True`` into context to structurally enforce
       Belay Policy §7 (no AI agent can ever self-approve its own restore request).
    """
    tool_name = getattr(self.sudo(), "ai_tool_name", "") or self.sudo().name or "ai_tool"
    if tool_name.startswith("rewind_") or "rewind.commit" not in self.env:
        return _ORIG_AI_TOOL_RUN(self.with_context(rewind_in_ai_tool=True), record, arguments, tools_context)

    agent_id, agent_name, session_id = _extract_agent_attribution(self.env, record, tools_context)

    explanation = ""
    if isinstance(arguments, dict):
        explanation = str(arguments.get("explanation") or arguments.get("reason") or "").strip()
    prefix = f"[{agent_name}] " if agent_name else ""
    label = f"{prefix}AI Airbag: {tool_name}"
    if explanation:
        label = f"{label} — {explanation[:80]}"

    with self.env["rewind.commit"].rewind_checkpoint(
        label=label,
        origin="ai_agent",
        ai_agent_id=agent_id,
        ai_agent_name=agent_name,
        ai_session_id=session_id,
        ai_tool_name=tool_name,
    ):
        return _ORIG_AI_TOOL_RUN(self.with_context(rewind_in_ai_tool=True), record, arguments, tools_context)


def airbag_is_active(env):
    """True when AI tool calls of this database go through the airbag."""
    server_action_cls = env.registry.models.get("ir.actions.server")
    return getattr(server_action_cls, "_ai_tool_run", None) is _rewind_ai_tool_run


class RewindAIAirbagInstaller(models.AbstractModel):
    """Installs the Zero-Config AI/MCP Auto-Airbag when Odoo 20's ``ai`` addon is present."""

    _name = "rewind.ai.airbag.installer"
    _description = "Odoo Time Machine Zero-Config AI & MCP Auto-Airbag"

    def _register_hook(self):
        global _ORIG_AI_TOOL_RUN
        super()._register_hook()
        # Odoo rebuilds this class whenever a registry is loaded (module install, upgrade, another
        # database), so the check is made on the class itself and not on a process-wide flag.
        server_action_cls = self.env.registry.models.get("ir.actions.server")
        current = getattr(server_action_cls, "_ai_tool_run", None)
        if current and current is not _rewind_ai_tool_run:
            _ORIG_AI_TOOL_RUN = current
            server_action_cls._ai_tool_run = _rewind_ai_tool_run
            _logger.info("Odoo Time Machine Zero-Config AI & MCP Auto-Airbag installed on ir.actions.server._ai_tool_run.")
