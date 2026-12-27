import hashlib
import html as html_lib
import json

from odoo import api, fields, models, _
from odoo.exceptions import AccessError

from .rewind_hooks import field_label


class RewindForensicService(models.AbstractModel):
    """1-Click Printable Forensic Audit Certificate sealed with SHA-256.

    Generates a standalone, print-ready Apple-style Roadmap audit report for
    any tracked record, including its complete parent-child timeline, identity
    continuity chain, Guardrail alerts, and live SHA-256 hash-chain proof.
    """

    _name = "rewind.forensic.service"
    _description = "Odoo Time Machine 1-Click Forensic Audit Certificate Service"

    @api.model
    def generate_record_certificate_html(self, res_model, res_id):
        if res_model not in self.env:
            raise AccessError(_("Model '%s' does not exist.", res_model))

        # Enforce caller read access on both the target record (if alive) and rewind.change
        self.env["rewind.change"].check_access("read")
        rec = self.env[res_model].browse(res_id)
        record_exists = rec.exists()
        if record_exists:
            rec.check_access("read")
            display_name = rec.display_name or f"{res_model},{res_id}"
        else:
            display_name = f"{res_model} #{res_id} (Deleted / Archived)"

        model_label = self.env["ir.model"]._get(res_model).name or res_model
        timeline = self.env["rewind.change"].get_unified_timeline(res_model, res_id, include_children=True)[:200]
        chain_status = self.env["rewind.commit"].sudo().verify_hash_chain()
        id_chain = self.env["rewind.identity.map"].sudo().resolve_lineage_ids(res_model, res_id)
        commit_ids = timeline.mapped("commit_id").ids
        alerts = (
            self.env["rewind.alert.event"]
            .sudo()
            .search([("commit_id", "in", commit_ids)], order="id desc", limit=20)
            if commit_ids
            else self.env["rewind.alert.event"].browse()
        )

        generated_at = fields.Datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
        company_name = self.env.company.name or "Odoo 20 Enterprise"
        issuer_name = self.env.user.name or "Administrator"

        # Compute deterministic SHA-256 fingerprint of this certificate's evidence payload
        evidence_payload = json.dumps(
            {
                "model": res_model,
                "res_id": res_id,
                "logical_ids": sorted(id_chain),
                "chain_valid": chain_status["valid"],
                "events": [
                    {
                        "id": ch.id,
                        "commit_hash": ch.commit_id.commit_hash,
                        "chain_hash": ch.commit_id.chain_hash,
                        "op": ch.operation,
                        "user": ch.user_id.login or "",
                        "date": ch.create_date.isoformat() if ch.create_date else "",
                        "changes": ch.changes_json or "{}",
                    }
                    for ch in timeline
                ],
            },
            sort_keys=True,
        )
        certificate_seal = hashlib.sha256(evidence_payload.encode("utf-8")).hexdigest()

        esc = html_lib.escape
        nodes_html = []
        op_names = {"create": "Creación", "write": "Cambio", "unlink": "Borrado"}
        for idx, ch in enumerate(timeline):
            is_latest = idx == 0
            try:
                diff = json.loads(ch.changes_json or "{}")
            except Exception:
                diff = {}
            diff_lines = []
            for fname, delta in list(diff.items())[:14]:
                if fname.startswith("_"):
                    continue
                if isinstance(delta, dict) and ("old" in delta or "new" in delta):
                    flabel = esc(field_label(self.env, ch.model_name, fname, delta))
                    old_v = esc(str(delta.get("old_display", delta.get("old", "—"))))
                    new_v = esc(str(delta.get("new_display", delta.get("new", "—"))))
                    # a safe point records values that did not change: show them once
                    before = "" if old_v in ("", new_v) else f"<del class='old'>{old_v}</del> <span class='arrow'>&rarr;</span> "
                    diff_lines.append(
                        f"<div class='diff-row'>"
                        f"<span class='diff-field'>{flabel}</span>"
                        f"<span class='diff-vals'>{before}<ins class='new'>{new_v}</ins></span>"
                        f"</div>"
                    )
            if not diff_lines:
                diff_lines.append(f"<div class='muted'>{esc(getattr(ch, 'changes_summary', '') or ch.operation)}</div>")

            op_cls = f"op-{esc(ch.operation)}"
            node_cls = "node is-current" if is_latest else "node"
            active_pill = "<span class='active-pill'>&#10003; Último estado verificado</span>" if is_latest else ""
            rec_ref = esc(ch.display_name_snapshot or f"{ch.model_name} #{ch.res_id}")
            dt_str = esc(ch.create_date.strftime("%Y-%m-%d %H:%M:%S UTC") if ch.create_date else "")
            user_str = esc(ch.user_id.name or "Sistema")
            origin_str = esc(ch.origin or "ui")
            chash = esc(ch.commit_id.commit_hash or "")
            chain_short = esc((ch.commit_id.chain_hash or "")[:14])

            nodes_html.append(
                f"<div class='{node_cls}' style='animation-delay: {min(idx, 12) * 35}ms;'>"
                f"  <div class='rail'><span class='dot'></span><span class='line'></span></div>"
                f"  <div class='card'>"
                f"    <div class='card-top'>"
                f"      <div>"
                f"        <div class='kicker'>{dt_str} · <strong>{user_str}</strong> · origen: {origin_str}</div>"
                f"        <div class='card-title'>{rec_ref} <span class='op-badge {op_cls}'>{esc(op_names.get(ch.operation, ch.operation) if not ch.commit_id.is_bookmark else "Punto seguro")}</span></div>"
                f"      </div>"
                f"      {active_pill}"
                f"    </div>"
                f"    <div class='diffs'>{''.join(diff_lines)}</div>"
                f"    <div class='card-foot mono'>Commit {chash} · Cadena {chain_short}… · {esc(ch.model_name)} #{ch.res_id}</div>"
                f"  </div>"
                f"</div>"
            )

        alerts_html = ""
        if alerts:
            items = "".join(
                f"<li><strong>[{esc(a.severity.upper())}]</strong> {esc(a.create_date.strftime('%Y-%m-%d %H:%M') if a.create_date else '')} — {esc(a.message)}</li>"
                for a in alerts
            )
            alerts_html = (
                f"<section class='alert-box'>"
                f"<h2>Alertas de Seguridad y Guardrails ERP ({len(alerts)})</h2>"
                f"<ul>{items}</ul>"
                f"</section>"
            )

        seal_cls = "seal-box is-valid" if chain_status["valid"] else "seal-box is-invalid"
        chain_badge = (
            "<span class='seal-pill is-valid'>&#10003; CADENA SHA-256 ÍNTEGRA VERIFICADA</span>"
            if chain_status["valid"]
            else "<span class='seal-pill is-invalid'>&#9888; ADVERTENCIA: CADENA SHA-256 COMPROMETIDA</span>"
        )

        return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>Certificado Forense Odoo Time Machine — {esc(display_name)}</title>
<style>
  :root {{
    --bg: #F6F7F9;
    --surface: #FFFFFF;
    --surface-subtle: #F8F9FB;
    --ink: #181C24;
    --muted: #5C6675;
    --border: #E2E6EC;
    --brand: #714B67;
    --green: #16A34A;
    --green-soft: rgba(22, 163, 74, 0.09);
    --red: #C62828;
    --red-soft: rgba(198, 40, 40, 0.10);
  }}
  @keyframes nodeIn {{
    from {{ opacity: 0; transform: translateY(8px); }}
    to {{ opacity: 1; transform: translateY(0); }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif;
    color: var(--ink);
    background: var(--bg);
    margin: 0;
    padding: 32px 20px 56px;
    -webkit-font-smoothing: antialiased;
  }}
  .sheet {{
    max-width: 820px;
    margin: 0 auto;
    background: var(--surface);
    border: 1px solid var(--border);
    border-top: 4px solid var(--brand);
    border-radius: 12px;
    padding: 36px 42px;
    box-shadow: 0 12px 36px rgba(15, 23, 42, 0.06);
  }}
  .top {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 16px;
    padding-bottom: 22px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 22px;
  }}
  .eyebrow {{
    font-size: 0.74rem;
    font-weight: 700;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--brand);
    margin-bottom: 6px;
  }}
  h1 {{
    margin: 0 0 6px 0;
    font-size: 1.5rem;
    letter-spacing: -0.025em;
    font-weight: 700;
  }}
  .sub {{
    color: var(--muted);
    font-size: 0.9rem;
  }}
  .print-btn {{
    background: var(--brand);
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 10px 18px;
    font-weight: 600;
    cursor: pointer;
    font-size: 0.86rem;
    flex-shrink: 0;
    transition: opacity 150ms ease, transform 150ms ease;
  }}
  .print-btn:hover {{ opacity: 0.92; transform: translateY(-1px); }}
  .meta-grid {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 12px;
    margin-bottom: 18px;
  }}
  .meta-card {{
    background: var(--surface-subtle);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 11px 14px;
    font-size: 0.84rem;
  }}
  .meta-card span {{
    display: block;
    color: var(--muted);
    font-size: 0.72rem;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    margin-bottom: 3px;
  }}
  .seal-box {{
    border-radius: 10px;
    padding: 14px 18px;
    margin-bottom: 28px;
    font-size: 0.84rem;
  }}
  .seal-box.is-valid {{
    background: var(--green-soft);
    border: 1px solid rgba(22, 163, 74, 0.35);
  }}
  .seal-box.is-invalid {{
    background: var(--red-soft);
    border: 1px solid rgba(198, 40, 40, 0.35);
  }}
  .seal-head {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 8px;
  }}
  .seal-pill {{
    display: inline-flex;
    align-items: center;
    padding: 4px 11px;
    border-radius: 999px;
    font-weight: 700;
    font-size: 0.75rem;
    color: #FFFFFF;
  }}
  .seal-pill.is-valid {{ background: var(--green); }}
  .seal-pill.is-invalid {{ background: var(--red); }}
  .seal-hash {{
    font-size: 0.77rem;
    color: var(--muted);
    word-break: break-all;
  }}
  .section-title {{
    text-align: center;
    font-size: 0.8rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--muted);
    margin: 0 0 20px 0;
  }}
  .roadmap {{
    max-width: 640px;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
  }}
  .node {{
    display: flex;
    gap: 16px;
    animation: nodeIn 220ms cubic-bezier(0.22, 1, 0.36, 1) both;
    break-inside: avoid;
  }}
  .node:last-child .line {{ display: none; }}
  .rail {{
    display: flex;
    flex-direction: column;
    align-items: center;
    width: 20px;
    flex-shrink: 0;
    padding-top: 14px;
  }}
  .dot {{
    width: 12px;
    height: 12px;
    border-radius: 50%;
    border: 2px solid #9AA4B2;
    background: var(--surface);
    flex-shrink: 0;
  }}
  .node.is-current .dot {{
    width: 15px;
    height: 15px;
    border-color: var(--green);
    background: var(--green);
    box-shadow: 0 0 0 5px rgba(22, 163, 74, 0.2);
  }}
  .line {{
    width: 2px;
    flex: 1 1 auto;
    min-height: 24px;
    background: var(--border);
    margin: 5px 0;
  }}
  .node.is-current .line {{
    background: linear-gradient(to bottom, var(--green), var(--border));
  }}
  .card {{
    flex: 1 1 auto;
    background: var(--surface-subtle);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 18px;
    margin-bottom: 14px;
  }}
  .node.is-current .card {{
    border: 1.5px solid var(--green);
    background: var(--green-soft);
  }}
  .card-top {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 10px;
    margin-bottom: 10px;
  }}
  .kicker {{
    font-size: 0.76rem;
    color: var(--muted);
    margin-bottom: 3px;
  }}
  .card-title {{
    font-size: 0.98rem;
    font-weight: 600;
    color: var(--ink);
  }}
  .active-pill {{
    display: inline-flex;
    align-items: center;
    background: var(--green);
    color: #FFFFFF;
    font-size: 0.72rem;
    font-weight: 600;
    padding: 3px 10px;
    border-radius: 999px;
    flex-shrink: 0;
  }}
  .op-badge {{
    display: inline-block;
    font-size: 0.68rem;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 5px;
    background: var(--border);
    color: var(--ink);
    margin-left: 6px;
    vertical-align: middle;
  }}
  .op-create {{ background: rgba(22, 163, 74, 0.16); color: var(--green); }}
  .op-unlink {{ background: var(--red-soft); color: var(--red); }}
  .diffs {{
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 10px 12px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    font-size: 0.84rem;
  }}
  .diff-row {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    flex-wrap: wrap;
  }}
  .diff-field {{ color: var(--muted); font-weight: 500; }}
  .old {{ background: var(--red-soft); color: var(--red); padding: 1px 6px; border-radius: 4px; text-decoration: line-through; }}
  .new {{ background: rgba(22, 163, 74, 0.15); color: var(--green); padding: 1px 6px; border-radius: 4px; text-decoration: none; font-weight: 600; }}
  .arrow {{ color: var(--muted); margin: 0 3px; }}
  .card-foot {{
    margin-top: 9px;
    font-size: 0.73rem;
    color: var(--muted);
  }}
  .mono {{ font-family: "Cascadia Code", "SF Mono", Consolas, monospace; }}
  .muted {{ color: var(--muted); font-size: 0.82rem; }}
  .alert-box {{
    max-width: 640px;
    margin: 22px auto 0;
    background: #FEF7E0;
    border: 1px solid #F2D388;
    border-radius: 10px;
    padding: 14px 18px;
    font-size: 0.84rem;
  }}
  .alert-box h2 {{ margin: 0 0 8px 0; font-size: 0.92rem; }}
  footer {{
    margin-top: 30px;
    padding-top: 14px;
    border-top: 1px solid var(--border);
    font-size: 0.77rem;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
  }}
  @media (max-width: 680px) {{
    .sheet {{ padding: 22px 18px; }}
    .meta-grid {{ grid-template-columns: 1fr; }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    .node {{ animation: none; }}
  }}
  @media print {{
    body {{ background: #FFFFFF; padding: 0; }}
    .sheet {{ border: none; border-radius: 0; box-shadow: none; padding: 0; max-width: 100%; }}
    .print-btn {{ display: none; }}
    .node {{ animation: none; }}
  }}
</style>
</head>
<body>
  <div class="sheet">
    <div class="top">
      <div>
        <div class="eyebrow">Odoo Time Machine · Evidencia Criptográfica</div>
        <h1>Certificado Forense de Trazabilidad ERP</h1>
        <div class="sub">{esc(company_name)} · Documento: <strong>{esc(model_label)} — {esc(display_name)}</strong></div>
      </div>
      <button class="print-btn" onclick="window.print()">Imprimir / Guardar PDF</button>
    </div>

    <div class="meta-grid">
      <div class="meta-card"><span>Modelo y Registro</span><strong class="mono">{esc(res_model)} #{res_id}</strong></div>
      <div class="meta-card"><span>Emitido por / Fecha</span><strong>{esc(issuer_name)}</strong><div class="muted">{esc(generated_at)}</div></div>
      <div class="meta-card"><span>Continuidad de IDs</span><strong class="mono">{esc(', '.join(str(i) for i in sorted(id_chain)))}</strong></div>
    </div>

    <div class="{seal_cls}">
      <div class="seal-head">
        {chain_badge}
        <span class="muted"><strong>{len(timeline)}</strong> evento(s) auditado(s)</span>
      </div>
      <div class="seal-hash">Huella criptográfica SHA-256 de este certificado: <code class="mono">{certificate_seal}</code></div>
    </div>

    <h2 class="section-title">Roadmap Cronológico Unificado (Cabecera y Líneas)</h2>
    <div class="roadmap">
      {''.join(nodes_html) if nodes_html else '<div class="muted" style="text-align:center;">No se han registrado cambios para este documento.</div>'}
    </div>

    {alerts_html}

    <footer>
      <span>Generado por Odoo Time Machine for Odoo 20 Enterprise (v20.0.1.0.0)</span>
      <span class="mono">SHA-256: {certificate_seal[:20]}</span>
    </footer>
  </div>
</body>
</html>"""
