from odoo import api, models

CORE_ERP_MODELS = (
    "res.partner",
    "res.partner.bank",
    "product.template",
    "product.product",
    "sale.order",
    "sale.order.line",
    "purchase.order",
    "purchase.order.line",
    "stock.picking",
    "stock.move",
    "account.move",
    "account.move.line",
    "account.payment",
    "mrp.production",
    "project.project",
    "project.task",
    "crm.lead",
)


class RewindHealthService(models.AbstractModel):
    """Partner Recoverability Health Score & 1-Click Auto-Protection Scanner.

    Audits the live Odoo 20 database to report how much of the ERP (including
    custom/third-party models with ON DELETE CASCADE children) is protected by
    Odoo Time Machine, and allows partners to protect all gaps in 1 click.
    """

    _name = "rewind.health.service"
    _description = "Odoo Time Machine Partner Recoverability Health Diagnostics"

    @api.model
    def compute_readiness_report(self):
        self.env["rewind.model.config"].check_access("read")
        tracked = self.env["rewind.model.config"].get_tracked_map()

        installed_core = [m for m in CORE_ERP_MODELS if m in self.env]
        protected_core = [m for m in installed_core if m in tracked]
        unprotected_core = [m for m in installed_core if m not in tracked]

        # Scan custom / third-party models (x_* or non-core) that have ON DELETE CASCADE children
        unprotected_custom_cascade = []
        for mname in sorted(self.env.registry.models.keys()):
            if (
                mname in tracked
                or mname in CORE_ERP_MODELS
                or mname.startswith(("rewind.", "ir.", "base.", "bus.", "mail.", "web.", "res.", "report.", "digest.", "iap.", "auth_"))
            ):
                continue
            m_obj = self.env[mname]
            if m_obj._transient or not m_obj._auto or getattr(m_obj, "_abstract", False):
                continue
            has_cascade_child = False
            for fobj in m_obj._fields.values():
                if fobj.type == "one2many" and fobj.comodel_name in self.env and fobj.inverse_name:
                    inv = self.env[fobj.comodel_name]._fields.get(fobj.inverse_name)
                    if inv and getattr(inv, "ondelete", None) == "cascade":
                        has_cascade_child = True
                        break
            if has_cascade_child:
                unprotected_custom_cascade.append(mname)

        from . import rewind_ai_airbag

        chain = self.env["rewind.commit"].sudo().verify_hash_chain()
        cron = self.env.ref("odoo_rewind.ir_cron_rewind_purge_expired_history", raise_if_not_found=False)
        cron_active = bool(cron and cron.sudo().active)
        ai_airbag_active = rewind_ai_airbag.airbag_is_active(self.env)

        # Compute 0-100 Recoverability Score
        core_ratio = (len(protected_core) / len(installed_core)) if installed_core else 1.0
        score = int(round(core_ratio * 70))
        if chain["valid"]:
            score += 15
        if cron_active:
            score += 5
        if ai_airbag_active or "ai.session" not in self.env:
            score += 10
        score = min(100, max(0, score))

        status = "excellent" if score >= 90 else ("good" if score >= 70 else "attention")
        return {
            "score": score,
            "status": status,
            "installed_core_count": len(installed_core),
            "protected_core_count": len(protected_core),
            "unprotected_core": unprotected_core,
            "unprotected_custom_cascade": unprotected_custom_cascade[:15],
            "chain_valid": chain["valid"],
            "cron_active": cron_active,
            "ai_airbag_active": ai_airbag_active,
        }

    @api.model
    def protect_recommended_models(self, include_custom_cascade=False):
        """1-click Partner action: protect all missing core ERP models (and optionally custom cascade models)."""
        self.env["rewind.model.config"].check_access("write")
        report = self.compute_readiness_report()
        cfg_model = self.env["rewind.model.config"]
        added = []
        for mname in report["unprotected_core"]:
            cfg_model.enable_model(mname, category="business", track_children=True)
            added.append(mname)
        if include_custom_cascade:
            for mname in report["unprotected_custom_cascade"]:
                cfg_model.enable_model(mname, category="business", track_children=True)
                added.append(mname)
        return {
            "added_models": added,
            "report": self.compute_readiness_report(),
        }
