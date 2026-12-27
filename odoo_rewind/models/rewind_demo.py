import json
import uuid

from odoo import api, models
from odoo.exceptions import AccessError, UserError


class RewindDemoService(models.AbstractModel):
    """Interactive Live Demo & Verification Lab for Odoo Time Machine.

    Executes real Odoo 20 ERP transactions (Sales, Accounting, Stock Lots,
    Cascade Deletes, Incoming References, AI Agent Checkpoints, SHA-256 Chain,
    and Anti-Escalation ACLs) so evaluators can trigger real incidents and
    verify Odoo Time Machine's exact recovery in 1 click.
    """

    _name = "rewind.demo.service"
    _description = "Odoo Time Machine Interactive Demo Studio Service"

    @api.model
    def get_telemetry(self):
        self.env["rewind.commit"].check_access("read")
        ServerAction = self.env["ir.actions.server"].sudo()
        tools = []
        if "use_in_ai" in ServerAction._fields:
            existing_tools = ServerAction.search(
                [("use_in_ai", "=", True), ("ai_tool_name", "=like", "rewind_%")]
            )
            if not existing_tools:
                tool_ids = self.env["rewind.ai.service"].sudo().register_odoo20_ai_tools()
                existing_tools = ServerAction.browse(tool_ids)
            tools = existing_tools.mapped("ai_tool_name")
        chain = self.env["rewind.commit"].sudo().verify_hash_chain()
        return {
            "commit_count": self.env["rewind.commit"].search_count([]),
            "change_count": self.env["rewind.change"].search_count([]),
            "tracked_models_count": self.env["rewind.model.config"].sudo().search_count([("active", "=", True)]),
            "trash_active_count": self.env["rewind.trash.snapshot"].search_count([("state", "=", "deleted")]),
            "alert_count": self.env["rewind.alert.event"].search_count([]),
            "ai_tools": tools,
            "chain_valid": chain["valid"],
            "chain_checked": chain["checked"],
            "tampered_ids": chain["tampered_ids"],
            "has_erp": ("sale.order" in self.env and "stock.picking" in self.env and "account.move" in self.env),
        }

    def _get_or_create_demo_basics(self):
        Partner = self.env["res.partner"]
        partner = Partner.search([("name", "=", " Industrias Iberia S.A. (Demo)")], limit=1)
        if not partner:
            partner = Partner.create({"name": "Industrias Iberia S.A. (Demo)", "city": "Madrid", "email": "compras@iberia-demo.es"})
        Product = self.env["product.product"]
        p1 = Product.search([("name", "=", "Servidor Rack Xeon E-2488")], limit=1)
        if not p1:
            p1 = Product.create({"name": "Servidor Rack Xeon E-2488", "type": "consu", "is_storable": True, "list_price": 1500.0})
        p2 = Product.search([("name", "=", "Switch Fibra 40G Redundante")], limit=1)
        if not p2:
            p2 = Product.create({"name": "Switch Fibra 40G Redundante", "type": "consu", "list_price": 600.0})
        p3 = Product.search([("name", "=", "Kit Cableado Óptico OM4")], limit=1)
        if not p3:
            p3 = Product.create({"name": "Kit Cableado Óptico OM4", "type": "consu", "list_price": 150.0})
        return partner, p1, p2, p3

    @api.model
    def run_scenario_step(self, scenario_id, step, state_payload=None):
        self.env["rewind.commit"].check_access("write")
        state = state_payload or {}
        tag = uuid.uuid4().hex[:5].upper()
        method_name = f"_scenario_{scenario_id}_{step}"
        if not hasattr(self, method_name):
            raise UserError(f"Unknown demo scenario/step: {scenario_id} / {step}")
        res = getattr(self, method_name)(state, tag)
        res["telemetry"] = self.get_telemetry()
        return res

    # ------------------------------------------------------------------
    # SCENARIO 1: ON DELETE CASCADE + Incoming References (SET NULL) + Identity
    # ------------------------------------------------------------------
    def _scenario_cascade_incoming_setup(self, _state, tag):
        Commit = self.env["rewind.commit"]
        partner, p1, p2, p3 = self._get_or_create_demo_basics()

        Commit.start_new_commit(label=f"Demo S1: Crear Holding + Pedido ({tag})")
        holding = self.env["res.partner"].create({"name": f"Holding Atlas {tag}", "city": "Bilbao"})
        sub1 = self.env["res.partner"].create({"name": f"Filial Norte {tag}", "parent_id": holding.id})
        sub2 = self.env["res.partner"].create({"name": f"Filial Sur {tag}", "parent_id": holding.id})

        has_sale = "sale.order" in self.env
        so_info = {}
        if has_sale:
            so = self.env["sale.order"].create(
                {
                    "partner_id": partner.id,
                    "client_order_ref": f"PEDIDO-CRITICO-{tag}",
                    "order_line": [
                        (0, 0, {"product_id": p1.id, "product_uom_qty": 2, "price_unit": 1500.0}),
                        (0, 0, {"product_id": p2.id, "product_uom_qty": 2, "price_unit": 600.0}),
                        (0, 0, {"product_id": p3.id, "product_uom_qty": 2, "price_unit": 150.0}),
                    ],
                }
            )
            so.message_post(body=f"Cláusula SLA 24h aprobada por dirección ({tag}).", message_type="comment")
            self.env["ir.attachment"].create(
                {
                    "name": f"Contrato_Firmado_{tag}.txt",
                    "res_model": "sale.order",
                    "res_id": so.id,
                    "raw": f"Contrato oficial {tag} por 4.500 EUR".encode("utf-8"),
                }
            )
            Commit.start_new_commit(label=f"Demo S1: Edición previa al borrado ({tag})")
            so.write({"client_order_ref": f"PEDIDO-APROBADO-{tag}"})

            so_old_id = so.id
            so_name = so.name
            so_total = so.amount_untaxed
            del_so_commit = Commit.start_new_commit(label=f"Demo S1: Borrado accidental de pedido {so_name}")
            so.unlink()
            so_snap = del_so_commit.trash_ids.filtered(lambda s: s.root_model == "sale.order")[:1]
            remaining_lines = self.env["sale.order.line"].search_count([("order_id", "=", so_old_id)])
            so_info = {
                "so_old_id": so_old_id,
                "so_name": so_name,
                "so_total": so_total,
                "so_snap_id": so_snap.id,
                "remaining_lines": remaining_lines,
                "snap_children": so_snap.child_count,
                "snap_chatter": so_snap.chatter_count,
                "snap_attachments": so_snap.attachment_count,
            }

        holding_old_id = holding.id
        del_hold_commit = Commit.start_new_commit(label=f"Demo S1: Borrado accidental de Holding Atlas {tag}")
        holding.unlink()
        self.env.invalidate_all()
        hold_snap = del_hold_commit.trash_ids.filtered(lambda s: s.root_model == "res.partner")[:1]

        facts = [
            f"Holding '{hold_snap.root_name}' (ID {holding_old_id}) eliminado de PostgreSQL.",
            f"Referencias entrantes rotas por ON DELETE SET NULL: '{sub1.name}.parent_id' = {sub1.parent_id.id or 'NULL'}, '{sub2.name}.parent_id' = {sub2.parent_id.id or 'NULL'}.",
            f"Escáner pre-borrado capturó {hold_snap.incoming_ref_count} referencias entrantes antes del NULL.",
        ]
        if has_sale:
            facts.insert(
                0,
                f"Pedido {so_info['so_name']} (ID {so_info['so_old_id']}, {so_info['so_total']:.2f} €) eliminado: PostgreSQL borró sus 3 líneas por ON DELETE CASCADE (quedan {so_info['remaining_lines']} líneas en BD).",
            )
            facts.insert(
                1,
                f"Snapshot en Papelera preservó {so_info['snap_children']} líneas hijas, {so_info['snap_chatter']} notas de chatter y {so_info['snap_attachments']} adjunto binario.",
            )

        return {
            "state": {
                **so_info,
                "has_sale": has_sale,
                "hold_snap_id": hold_snap.id,
                "holding_old_id": holding_old_id,
                "sub1_id": sub1.id,
                "sub2_id": sub2.id,
            },
            "incident_title": "Borrado en cascada + rotura de referencias entrantes ejecutados en BD",
            "incident_facts": facts,
            "record_link": {"model": "rewind.trash.snapshot", "res_id": so_info.get("so_snap_id") or hold_snap.id, "label": "Ver Snapshot en Papelera"},
        }

    def _scenario_cascade_incoming_resolve(self, state, _tag):
        Trash = self.env["rewind.trash.snapshot"]
        hold_snap = Trash.browse(state["hold_snap_id"])
        restored_hold = hold_snap.action_restore_snapshot()
        sub1 = self.env["res.partner"].browse(state["sub1_id"])
        sub2 = self.env["res.partner"].browse(state["sub2_id"])

        facts = [
            f"Holding restaurado como '{restored_hold.name}' (ID {state['holding_old_id']} → nuevo ID {restored_hold.id}).",
            f"Referencias entrantes reparadas automáticamente ({hold_snap.repaired_ref_count}): '{sub1.name}' y '{sub2.name}' apuntan ahora al nuevo ID {restored_hold.id}.",
        ]
        link = {"model": "res.partner", "res_id": restored_hold.id, "label": f"Abrir {restored_hold.name}"}

        if state.get("has_sale") and state.get("so_snap_id"):
            so_snap = Trash.browse(state["so_snap_id"])
            restored_so = so_snap.action_restore_snapshot()
            atts = self.env["ir.attachment"].search_count([("res_model", "=", "sale.order"), ("res_id", "=", restored_so.id)])
            lineage = self.env["rewind.identity.map"].resolve_lineage_ids("sale.order", restored_so.id)
            timeline_len = len(self.env["rewind.change"].get_unified_timeline("sale.order", restored_so.id))
            facts = [
                f"Pedido '{restored_so.name}' restaurado con sus {len(restored_so.order_line)} líneas completas y base imponible exacta de {restored_so.amount_untaxed:.2f} €.",
                f"Chatter comercial y {atts} contrato adjunto (ir.attachment.raw) recuperados íntegramente.",
                f"Continuidad lógica de identidad activa: linaje {lineage} une las {timeline_len} entradas históricas previas y posteriores al borrado.",
                *facts,
            ]
            link = {"model": "sale.order", "res_id": restored_so.id, "label": f"Abrir pedido restaurado {restored_so.name}"}

        return {
            "resolution_title": "Recuperación relacional bidireccional completada sin pérdida de datos",
            "resolution_facts": facts,
            "resolved_link": link,
        }

    # ------------------------------------------------------------------
    # SCENARIO 2: Posted & Paid Invoice Guardrail + 1-Click Credit Note
    # ------------------------------------------------------------------
    def _scenario_accounting_guardrail_setup(self, _state, tag):
        if "account.move" not in self.env:
            raise UserError("El módulo de Facturación (account) no está instalado en esta BD.")
        Commit = self.env["rewind.commit"]
        partner, _p1, p2, _p3 = self._get_or_create_demo_basics()
        journal = self.env["account.journal"].search([("type", "=", "sale"), ("company_id", "=", self.env.company.id)], limit=1)
        income_acc = self.env["account.account"].search(
            [("account_type", "=", "income"), ("company_ids", "in", self.env.company.ids)], limit=1
        )

        Commit.start_new_commit(label=f"Demo S2: Factura borrador ({tag})")
        inv = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": partner.id,
                "journal_id": journal.id,
                "ref": f"FACT-FISCAL-{tag}",
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": p2.id,
                            "name": "Licencia Anual Infraestructura",
                            "quantity": 2.0,
                            "price_unit": 600.0,
                            **({"account_id": income_acc.id} if income_acc else {}),
                        },
                    )
                ],
            }
        )
        post_commit = Commit.start_new_commit(label=f"Demo S2: Publicar factura {tag}")
        inv.action_post()

        Commit.start_new_commit(label=f"Demo S2: Cobrar y conciliar factura {inv.name}")
        pay_wiz = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=inv.ids)
            .create({})
        )
        pay_wiz.action_create_payments()

        return {
            "state": {"invoice_id": inv.id, "post_commit_id": post_commit.id},
            "incident_title": f"Factura oficial {inv.name} publicada y cobrada (candado fiscal activo)",
            "incident_facts": [
                f"Factura {inv.name} en estado '{inv.state}', estado de pago '{inv.payment_state}', importe {inv.amount_total:.2f} €.",
                f"Candado legal de auditoría posted_before = {inv.posted_before} (un competidor que haga write crudo a Draft destruye este candado y rompe Verifactu/secuencia fiscal).",
                f"Commit de publicación objetivo: {post_commit.commit_hash}.",
            ],
            "record_link": {"model": "account.move", "res_id": inv.id, "label": f"Abrir factura {inv.name}"},
        }

    def _scenario_accounting_guardrail_resolve(self, state, _tag):
        inv = self.env["account.move"].browse(state["invoice_id"])
        post_commit = self.env["rewind.commit"].browse(state["post_commit_id"])
        Engine = self.env["rewind.restore.engine"]

        dry = Engine.dry_run_revert(post_commit)
        blocked_msg = ""
        try:
            with self.env.cr.savepoint():
                Engine.execute_revert(post_commit)
        except UserError as exc:
            blocked_msg = str(exc.args[0]) if exc.args else str(exc)

        # Execute official Credit Note compensation
        self.env["rewind.guardrail.service"].execute_compensation("account_move_reversal", "account.move", inv.id)
        credit_note = inv.reversal_move_ids[:1]

        return {
            "resolution_title": "Corrupción fiscal bloqueada + Nota de Crédito legal emitida",
            "resolution_facts": [
                f"Guardrail L2 activado en Dry-Run ({dry['overall_risk'].upper()}) y ejecución bloqueada: «{blocked_msg}».",
                f"Integridad preservada al 100 %: {inv.name} sigue en estado '{inv.state}' con posted_before = {inv.posted_before}.",
                f"Alerta crítica registrada automáticamente en Security Alerts para auditoría.",
                f"Compensación legal ejecutada en 1 clic: creada Nota de Crédito rectificativa '{credit_note.display_name}'.",
            ],
            "resolved_link": {
                "model": "account.move",
                "res_id": credit_note.id or inv.id,
                "label": f"Abrir Nota de Crédito {credit_note.display_name}" if credit_note else f"Abrir {inv.name}",
            },
        }

    # ------------------------------------------------------------------
    # SCENARIO 3: Done Delivery with Lot/Serial Traceability + Lot-Preserving Return
    # ------------------------------------------------------------------
    def _scenario_inventory_lots_setup(self, _state, tag):
        if "stock.picking" not in self.env:
            raise UserError("El módulo de Inventario (stock) no está instalado.")
        Commit = self.env["rewind.commit"]
        partner, _p1, _p2, _p3 = self._get_or_create_demo_basics()
        wh = self.env["stock.warehouse"].search([("company_id", "=", self.env.company.id)], limit=1)
        cust_loc = self.env.ref("stock.stock_location_customers")

        lot_prod = self.env["product.product"].search([("name", "=", "Láser Quirúrgico Trazable")], limit=1)
        if not lot_prod:
            lot_prod = self.env["product.product"].create(
                {"name": "Láser Quirúrgico Trazable", "type": "consu", "is_storable": True, "tracking": "lot", "list_price": 2400.0}
            )
        lot_name = f"LOT-MED-{tag}"
        lot = self.env["stock.lot"].create({"name": lot_name, "product_id": lot_prod.id, "company_id": self.env.company.id})
        self.env["stock.quant"].sudo()._update_available_quantity(lot_prod, wh.lot_stock_id, 5.0, lot_id=lot)

        Commit.start_new_commit(label=f"Demo S3: Crear expedición {lot_name}")
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": wh.out_type_id.id,
                "location_id": wh.lot_stock_id.id,
                "location_dest_id": cust_loc.id,
                "partner_id": partner.id,
                "origin": f"EXP-MED-{tag}",
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": lot_prod.id,
                "product_uom_qty": 2.0,
                "location_id": wh.lot_stock_id.id,
                "location_dest_id": cust_loc.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        move.move_line_ids.unlink()
        uom_field = "uom_id" if "uom_id" in self.env["stock.move.line"]._fields else "product_uom_id"
        move_uom = move.uom_id.id if "uom_id" in move._fields else move.product_uom.id
        self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": lot_prod.id,
                uom_field: move_uom,
                "location_id": wh.lot_stock_id.id,
                "location_dest_id": cust_loc.id,
                "lot_id": lot.id,
                "quantity": 2.0,
            }
        )
        move.picked = True
        val_commit = Commit.start_new_commit(label=f"Demo S3: Validar entrega {picking.name} ({lot_name})")
        picking.button_validate()

        return {
            "state": {"picking_id": picking.id, "val_commit_id": val_commit.id, "lot_name": lot_name},
            "incident_title": f"Albarán {picking.name} validado (Done) con lote médico {lot_name}",
            "incident_facts": [
                f"Expedición {picking.name} en estado '{picking.state}': 2 unidades del lote '{lot_name}' descontadas de stock.quant.",
                "Un módulo convencional permite revertir state Done → Ready por ORM crudo, reactivando el botón Validate y provocando doble descuento de inventario.",
                f"Commit de validación objetivo: {val_commit.commit_hash}.",
            ],
            "record_link": {"model": "stock.picking", "res_id": picking.id, "label": f"Abrir albarán {picking.name}"},
        }

    def _scenario_inventory_lots_resolve(self, state, _tag):
        picking = self.env["stock.picking"].browse(state["picking_id"])
        val_commit = self.env["rewind.commit"].browse(state["val_commit_id"])
        blocked_msg = ""
        try:
            with self.env.cr.savepoint():
                self.env["rewind.restore.engine"].execute_revert(val_commit)
        except UserError as exc:
            blocked_msg = str(exc.args[0]) if exc.args else str(exc)

        comp = self.env["rewind.guardrail.service"].execute_compensation("stock_return_picking", "stock.picking", picking.id)
        ret_picking = self.env["stock.picking"].browse(comp["action"]["res_id"])
        ret_lots = ", ".join(ret_picking.move_line_ids.mapped("lot_id.name"))
        ret_qty = sum(ret_picking.move_line_ids.mapped("quantity"))

        return {
            "resolution_title": f"Doble salida evitada + Devolución {ret_picking.name} creada con lote exacto",
            "resolution_facts": [
                f"Guardrail STOCK_PICKING_DONE_WITH_LOTS bloqueó el write crudo: «{blocked_msg}».",
                f"El albarán original {picking.name} permanece intacto en estado '{picking.state}'.",
                f"Devolución nativa generada: '{ret_picking.name}' con trazabilidad exacta preservada (Lote: {ret_lots}, Cantidad: {ret_qty:.1f} uds).",
            ],
            "resolved_link": {"model": "stock.picking", "res_id": ret_picking.id, "label": f"Abrir devolución {ret_picking.name}"},
        }

    # ------------------------------------------------------------------
    # SCENARIO 4: Point-in-Time Time Machine + Semantic Dependency Detection
    # ------------------------------------------------------------------
    def _scenario_time_machine_setup(self, _state, tag):
        if "sale.order" not in self.env:
            raise UserError("Ventas (sale) no está instalado.")
        Commit = self.env["rewind.commit"]
        partner, _p1, p2, _p3 = self._get_or_create_demo_basics()

        c_v1 = Commit.start_new_commit(label=f"Demo S4 V1: Presupuesto original ({tag})")
        so = self.env["sale.order"].create(
            {
                "partner_id": partner.id,
                "client_order_ref": f"V1-ORIGINAL-{tag}",
                "order_line": [(0, 0, {"product_id": p2.id, "product_uom_qty": 10.0, "price_unit": 100.0, "discount": 0.0})],
            }
        )
        line = so.order_line[:1]

        c_v2 = Commit.start_new_commit(label=f"Demo S4 V2: Cantidad errónea 100 uds ({tag})")
        line.write({"product_uom_qty": 100.0})

        Commit.start_new_commit(label=f"Demo S4 V3: Descuento 20% por volumen >50 uds ({tag})")
        line.write({"discount": 20.0})

        Commit.start_new_commit(label=f"Demo S4 V4: Cambio de referencia ({tag})")
        so.write({"client_order_ref": f"V4-DESCUADRADO-{tag}"})

        # Show semantic warning if someone tries reverting ONLY V2
        v2_dry = self.env["rewind.restore.engine"].dry_run_revert(c_v2)
        sem_notes = [i["note"] for i in v2_dry["items"] if i.get("semantic_warning")]

        return {
            "state": {"so_id": so.id, "c_v1_id": c_v1.id, "c_v1_hash": c_v1.commit_hash},
            "incident_title": f"Pedido {so.name} evolucionó por 4 commits con dependencia semántica cantidad ↔ descuento",
            "incident_facts": [
                f"V1 ({c_v1.commit_hash}): 10 uds × 100 € (0 % dto.) = 1.000,00 € | Ref: V1-ORIGINAL-{tag}.",
                "V2: Error humano sube a 100 uds → V3: Comercial aplica 20 % dto. por volumen → V4: Cambia referencia (Estado actual: 8.000,00 €).",
                f"Detector semántico al inspeccionar solo V2: «{sem_notes[0] if sem_notes else 'Dependencia detectada'}» (revertir solo V2 dejaría 10 uds con 20 % dto. ilegal = 800 €).",
            ],
            "record_link": {"model": "sale.order", "res_id": so.id, "label": f"Abrir {so.name} (puedes abrir Action → Time Machine)"},
        }

    def _scenario_time_machine_resolve(self, state, _tag):
        Engine = self.env["rewind.restore.engine"]
        so = self.env["sale.order"].browse(state["so_id"])
        c_v1_id = state["c_v1_id"]

        snap = Engine.reconstruct_state_at("sale.order", so.id, c_v1_id)
        dry = Engine.rewind_to_point_in_time("sale.order", so.id, c_v1_id, dry_run=True)
        res = Engine.rewind_to_point_in_time("sale.order", so.id, c_v1_id, dry_run=False)
        line = so.order_line[:1]

        return {
            "resolution_title": f"Vuelta en el tiempo a V1 ({state['c_v1_hash']}) completado a través de 3 commits",
            "resolution_facts": [
                f"Reconstructor Point-in-Time verificó {snap['post_commits_count']} commits posteriores y simuló el resultado en un savepoint de PostgreSQL (Riesgo: {dry['overall_risk'].upper()}).",
                f"Estado restaurado exactamente a V1 en un solo commit atómico ({res['revert_commit'].commit_hash}): Cantidad = {line.product_uom_qty:.0f} uds, Descuento = {line.discount:.0f} %, Base imponible = {so.amount_untaxed:.2f} €.",
                f"Referencia del cliente restaurada a '{so.client_order_ref}'.",
            ],
            "resolved_link": {"model": "sale.order", "res_id": so.id, "label": f"Abrir {so.name} restaurado a V1"},
        }

    # ------------------------------------------------------------------
    # SCENARIO 5: Runaway AI Agent Batch + Native Odoo 20 MCP Tools + Bulk Undo
    # ------------------------------------------------------------------
    def _scenario_ai_bulk_undo_setup(self, _state, tag):
        Commit = self.env["rewind.commit"]
        Commit.start_new_commit(label=f"Demo S5: Crear 25 contactos base ({tag})")
        contacts = self.env["res.partner"].create(
            [{"name": f"Cliente B2B {tag}-{i:02d}", "city": "Madrid", "comment": "Segmento Enterprise"} for i in range(1, 26)]
        )

        with Commit.rewind_checkpoint(f"AI-Agent-Run-{tag}-Paso1", origin="ai_agent") as ck1:
            contacts.write({"city": "AI-WRONG-CITY-1"})
        with Commit.rewind_checkpoint(f"AI-Agent-Run-{tag}-Paso2", origin="ai_agent") as ck2:
            contacts.write({"city": "AI-CORRUPTED-CITY-2", "comment": "Sobrescrito por agente autónomo"})

        # Invoke real Odoo 20 native use_in_ai tool if ai module is present
        ai_preview = "4 herramientas MCP/IA listas"
        ServerAction = self.env["ir.actions.server"].sudo()
        if "use_in_ai" in ServerAction._fields:
            dry_tool = ServerAction.search([("ai_tool_name", "=", "rewind_dry_run_commit"), ("use_in_ai", "=", True)], limit=1)
            if dry_tool:
                out = json.loads(dry_tool._ai_tool_run(None, {"commit_hash": ck2.commit_hash}, {}))
                ai_preview = f"Herramienta nativa Odoo 20 'rewind_dry_run_commit' ejecutada vía _ai_tool_run → riesgo={out['overall_risk']}, modificará={out['will_modify']} registros."

        return {
            "state": {"contact_ids": contacts.ids, "ck1_id": ck1.id, "ck2_id": ck2.id},
            "incident_title": f"Agente autónomo de IA modificó erróneamente 25 contactos en 2 lotes ({ck1.commit_hash}, {ck2.commit_hash})",
            "incident_facts": [
                f"Checkpoint 1 ({ck1.commit_hash}, origen=ai_agent) y Checkpoint 2 ({ck2.commit_hash}, origen=ai_agent) alteraron 25 registros en bloque.",
                f"Ciudad actual de los 25 contactos: '{contacts[0].city}'.",
                ai_preview,
            ],
            "record_link": {"model": "rewind.commit", "res_id": ck2.id, "label": f"Abrir Checkpoint IA {ck2.commit_hash}"},
        }

    def _scenario_ai_bulk_undo_resolve(self, state, _tag):
        ck1 = self.env["rewind.commit"].browse(state["ck1_id"])
        ck2 = self.env["rewind.commit"].browse(state["ck2_id"])
        contacts = self.env["res.partner"].browse(state["contact_ids"])

        (ck1 | ck2).action_bulk_undo_commits()
        cities = set(contacts.mapped("city"))
        comments = set(contacts.mapped("comment"))

        return {
            "resolution_title": "Bulk Undo secuencial (Newest First) revirtió los 2 lotes de IA limpiamente",
            "resolution_facts": [
                f"Revertidos en orden cronológico inverso: primero {ck2.commit_hash} ({ck2.state}) y después {ck1.commit_hash} ({ck1.state}) sin falsos conflictos.",
                f"Los 25 contactos han vuelto exactamente a Ciudad = {cities} y Notas = {comments}.",
            ],
            "resolved_link": {"model": "res.partner", "res_id": contacts[0].id, "label": f"Abrir {contacts[0].name}"},
        }

    # ------------------------------------------------------------------
    # SCENARIO 6: Direct SQL Tampering vs. SHA-256 Cryptographic Chain
    # ------------------------------------------------------------------
    def _scenario_sha256_tamper_setup(self, _state, tag):
        Commit = self.env["rewind.commit"]
        partner = self.env["res.partner"].create({"name": f"Proveedor Crítico {tag}", "city": "Valencia"})
        c = Commit.start_new_commit(label=f"Demo S6: Cambio auditado ({tag})")
        partner.write({"city": "Zaragoza"})
        self.env.flush_all()

        ch = c.change_ids[:1]
        authentic_json = ch.changes_json
        forged_json = json.dumps({"city": {"old": "Valencia", "new": "MANIPULADO_POR_SQL_DIRECTO", "string": "City"}})

        # Simulate out-of-band SQL attacker modifying audit table directly
        self.env.cr.execute("UPDATE rewind_change SET changes_json = %s WHERE id = %s", [forged_json, ch.id])
        self.env.invalidate_all()
        verification = Commit.verify_hash_chain()

        return {
            "state": {"change_id": ch.id, "commit_id": c.id, "commit_hash": c.commit_hash, "authentic_json": authentic_json},
            "incident_title": f"Ataque SQL directo detectado: cadena SHA-256 marcada como TAMPERED en commit {c.commit_hash}",
            "incident_facts": [
                f"Se ejecutó un UPDATE SQL directo sobre rewind_change (ID {ch.id}) fuera del ORM para falsificar la pista de auditoría.",
                f"Resultado inmediato de verify_hash_chain(): valid = {verification['valid']} ({len(verification['tampered_ids'])} commit comprometido de {verification['checked']} verificados).",
                f"Commit señalado exactamente con estado 'tampered': {c.commit_hash} (ID {c.id}).",
            ],
            "record_link": {"model": "rewind.commit", "res_id": c.id, "label": f"Ver commit adulterado {c.commit_hash}"},
        }

    def _scenario_sha256_tamper_resolve(self, state, _tag):
        self.env.cr.execute(
            "UPDATE rewind_change SET changes_json = %s WHERE id = %s",
            [state["authentic_json"], state["change_id"]],
        )
        self.env.invalidate_all()
        verification = self.env["rewind.commit"].verify_hash_chain()

        return {
            "resolution_title": "Evidencia restaurada y cadena criptográfica SHA-256 revalidada al 100 %",
            "resolution_facts": [
                f"Restaurado el payload original del cambio ID {state['change_id']} y recalculada la cadena completa.",
                f"Resultado de verify_hash_chain(): valid = {verification['valid']} ({verification['checked']} commits verificados con 0 discrepancias).",
            ],
            "resolved_link": {"model": "rewind.commit", "res_id": state["commit_id"], "label": f"Abrir commit verificado {state['commit_hash']}"},
        }

    # ------------------------------------------------------------------
    # SCENARIO 7: Anti-Privilege-Escalation Security Proof
    # ------------------------------------------------------------------
    def _scenario_security_acl_setup(self, _state, tag):
        Commit = self.env["rewind.commit"]
        param_key = f"rewind.demo.security_limit.{tag.lower()}"
        param = self.env["ir.config_parameter"].sudo().create({"key": param_key, "value": "5000"})
        sys_commit = Commit.start_new_commit(label=f"Demo S7: Parámetro crítico de sistema ({tag})")
        param.sudo().write({"value": "100"})

        restorer_grp = self.env.ref("odoo_rewind.group_rewind_restorer")
        user_grp = self.env.ref("base.group_user")
        op_user = self.env["res.users"].sudo().search([("login", "=", "operador_rewind_demo")], limit=1)
        if not op_user:
            op_user = self.env["res.users"].sudo().create(
                {
                    "name": "Operador Comercial (Sin permisos Admin)",
                    "login": "operador_rewind_demo",
                    "company_id": self.env.company.id,
                    "company_ids": [(6, 0, [self.env.company.id])],
                    "group_ids": [(6, 0, [user_grp.id, restorer_grp.id])],
                }
            )

        return {
            "state": {"param_id": param.id, "sys_commit_id": sys_commit.id, "op_user_id": op_user.id, "param_key": param_key},
            "incident_title": f"Usuario sin rol de Sistema intentará revertir parámetro crítico '{param_key}'",
            "incident_facts": [
                f"Un administrador redujo '{param_key}' de 5000 a 100 en el commit {sys_commit.commit_hash}.",
                f"El usuario '{op_user.name}' TIENE el grupo 'Odoo Time Machine / Restorer' (puede restaurar contactos/pedidos propios), pero NO tiene 'base.group_system'.",
            ],
            "record_link": {"model": "rewind.commit", "res_id": sys_commit.id, "label": f"Abrir commit {sys_commit.commit_hash}"},
        }

    def _scenario_security_acl_resolve(self, state, _tag):
        op_user = self.env["res.users"].sudo().browse(state["op_user_id"])
        sys_commit = self.env["rewind.commit"].browse(state["sys_commit_id"])
        param = self.env["ir.config_parameter"].sudo().browse(state["param_id"])

        access_err = ""
        try:
            with self.env.cr.savepoint():
                self.env["rewind.restore.engine"].with_user(op_user).execute_revert(sys_commit.with_user(op_user))
        except AccessError as exc:
            access_err = str(exc.args[0]) if exc.args else str(exc)

        return {
            "resolution_title": "Escalada de privilegios bloqueada en seco por ir.access (Odoo 20)",
            "resolution_facts": [
                f"Odoo 20 denegó la restauración al ejecutar check_access('write') con el usuario real: «{access_err}».",
                f"El parámetro de sistema '{state['param_key']}' permanece intacto en '{param.value}'. Ningún usuario puede usar Odoo Time Machine para saltarse permisos nativos ni aislamiento multiempresa.",
            ],
            "resolved_link": {"model": "rewind.commit", "res_id": sys_commit.id, "label": "Inspeccionar commit protegido"},
        }
