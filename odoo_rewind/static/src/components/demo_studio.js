import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";

const SCENARIOS = [
    {
        id: "cascade_incoming",
        num: "1",
        title: "Borrado accidental con cascada SQL y referencias entrantes",
        subtitle: "Pedido con 3 líneas, chatter y contrato + Holding con filiales vinculadas",
        realWorldProblem:
            "Un usuario borra por error un presupuesto complejo o una empresa matriz. PostgreSQL destruye al instante las líneas hijas (ON DELETE CASCADE) y deja en NULL los enlaces desde otros registros (ON DELETE SET NULL).",
        competitorOutcome:
            "Pierde el 100 % de las líneas del pedido, pierde el chatter y adjuntos, deja rotas las referencias entrantes y reinicia el historial a 1/1.",
        rewindGuarantee:
            "Captura el subgrafo completo antes del unlink, restaura cabecera + líneas + chatter + adjuntos binarios, reconecta automáticamente las referencias entrantes y cose el linaje de identidad.",
        step1Label: "1. Provocar borrado real en cascada",
        step2Label: "2. Restaurar subgrafo y referencias",
    },
    {
        id: "accounting_guardrail",
        num: "2",
        title: "Factura publicada y cobrada: protección fiscal y rectificativa",
        subtitle: "account.move Posted + Pago conciliado + Candado legal posted_before",
        realWorldProblem:
            "Alguien intenta deshacer desde el historial una factura que ya fue emitida oficialmente y cobrada en banco.",
        competitorOutcome:
            "Ejecuta un write crudo que pasa la factura a Borrador, borra el candado legal posted_before y deja el número fiscal editable, rompiendo la contabilidad y normativas tipo Verifactu.",
        rewindGuarantee:
            "Detecta en Dry-Run la factura publicada/conciliada (ACCOUNT_PAID_RECONCILED), bloquea cualquier escritura cruda, registra alerta de seguridad y emite en 1 clic una Nota de Crédito legal.",
        step1Label: "1. Emitir y cobrar factura oficial",
        step2Label: "2. Probar bloqueo fiscal y crear Nota de Crédito",
    },
    {
        id: "inventory_lots",
        num: "3",
        title: "Albarán entregado con trazabilidad de lotes y números de serie",
        subtitle: "stock.picking Done + stock.lot médico + Devolución exacta",
        realWorldProblem:
            "Un operario intenta revertir un albarán de salida ya validado con productos sujetos a trazabilidad sanitaria o industrial por lote.",
        competitorOutcome:
            "Cambia el estado de Done a Ready mediante ORM crudo y reactiva el botón Validate sin devolver stock.quant, provocando doble descuento de inventario y pérdida de trazabilidad.",
        rewindGuarantee:
            "Bloquea la reapertura ilegal del albarán (STOCK_PICKING_DONE_WITH_LOTS) y genera un Albarán de Devolución oficial copiando exactamente los mismos lotes y cantidades entregadas.",
        step1Label: "1. Validar expedición con lote trazable",
        step2Label: "2. Bloquear corrupción y generar devolución con lote",
    },
    {
        id: "time_machine",
        num: "4",
        title: "Time Machine Point-in-Time y dependencia semántica",
        subtitle: "4 versiones encadenadas con descuento comercial por volumen",
        realWorldProblem:
            "Un pedido pasa por 4 cambios: en V2 suben por error a 100 uds, en V3 aplican un 20 % de descuento por superar 50 uds y en V4 cambian la referencia.",
        competitorOutcome:
            "Si reviertes V2 a ciegas, vuelve a 10 uds pero mantiene el 20 % de descuento por volumen (800 € en vez de 1.000 €) sin avisar.",
        rewindGuarantee:
            "Advierte de la dependencia semántica entre cantidad y descuento al analizar V2, y permite rebobinar el pedido completo (cabecera + líneas) directamente al instante V1 simulándolo antes en un savepoint.",
        step1Label: "1. Crear secuencia V1 → V2 → V3 → V4",
        step2Label: "2. Rebobinar pedido completo al punto V1",
    },
    {
        id: "ai_bulk_undo",
        num: "5",
        title: "Agente IA descontrolado: Bulk Undo y herramientas MCP Odoo 20",
        subtitle: "2 lotes masivos de IA (ai_agent) + herramientas nativas use_in_ai",
        realWorldProblem:
            "Un agente autónomo de IA o una importación masiva modifica decenas o miles de clientes en varios pasos consecutivos con datos erróneos.",
        competitorOutcome:
            "Obliga a revertir registro a registro o falla por falsos conflictos al intentar deshacer dos lotes consecutivos sobre los mismos campos.",
        rewindGuarantee:
            "Envuelve al agente en Checkpoints auditables, expone 4 herramientas nativas use_in_ai para Odoo 20 / MCP y deshace ambos lotes en orden cronológico inverso con un solo clic.",
        step1Label: "1. Ejecutar 2 lotes masivos de Agente IA",
        step2Label: "2. Ejecutar Bulk Undo de ambos lotes",
    },
    {
        id: "sha256_tamper",
        num: "6",
        title: "Manipulación por SQL directo frente a cadena criptográfica SHA-256",
        subtitle: "Detección forense de alteración fuera del ORM",
        realWorldProblem:
            "Un atacante con acceso a base de datos ejecuta un UPDATE directo en PostgreSQL sobre la tabla de auditoría para borrar sus huellas.",
        competitorOutcome:
            "Confía ciegamente en su propia tabla SQL: el cambio falsificado pasa por auténtico sin dejar rastro.",
        rewindGuarantee:
            "Cada commit sella un hash SHA-256 encadenado al commit anterior. Cualquier modificación SQL externa rompe la firma criptográfica y señala exactamente el commit adulterado.",
        step1Label: "1. Simular ataque SQL sobre el historial",
        step2Label: "2. Restaurar evidencia y revalidar cadena",
    },
    {
        id: "security_acl",
        num: "7",
        title: "Seguridad anti-escalada de privilegios y aislamiento multiempresa",
        subtitle: "Verificación real de ir.access en el modelo destino",
        realWorldProblem:
            "Un usuario comercial con permiso para usar el módulo de historial intenta revertir un cambio en parámetros críticos del sistema o de otra empresa.",
        competitorOutcome:
            "Muchos módulos ejecutan la restauración con sudo() interno, permitiendo modificar indirectamente modelos prohibidos para ese usuario.",
        rewindGuarantee:
            "Verifica check_access('write'/'create'/'unlink') con el usuario real y aplica reglas globales multiempresa ir.access de Odoo 20: cero escalada de privilegios.",
        step1Label: "1. Preparar cambio crítico de sistema",
        step2Label: "2. Intentar revertir con usuario sin permisos Admin",
    },
];

export class RewindDemoStudio extends Component {
    static template = "odoo_rewind.DemoStudio";
    props = useProps();

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this.scenarios = SCENARIOS;
        this.state = proxy({
            activeId: SCENARIOS[0].id,
            busyStep: "",
            telemetry: {
                commit_count: 0,
                change_count: 0,
                tracked_models_count: 0,
                trash_active_count: 0,
                alert_count: 0,
                ai_tools: [],
                chain_valid: true,
                chain_checked: 0,
            },
            runs: {},
        });

        onWillStart(async () => {
            await this.refreshTelemetry();
        });
    }

    get activeScenario() {
        return this.scenarios.find((s) => s.id === this.state.activeId) || this.scenarios[0];
    }

    get activeRun() {
        return this.state.runs[this.state.activeId] || null;
    }

    selectScenario(id) {
        this.state.activeId = id;
    }

    async refreshTelemetry() {
        try {
            this.state.telemetry = await rpc("/odoo_rewind/demo/telemetry", {});
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo cargar telemetría", {
                type: "warning",
            });
        }
    }

    async runStep1() {
        const sc = this.activeScenario;
        if (this.state.busyStep) {
            return;
        }
        this.state.busyStep = "setup";
        try {
            const res = await rpc("/odoo_rewind/demo/run", {
                scenario_id: sc.id,
                step: "setup",
                state_payload: {},
            });
            this.state.runs[sc.id] = {
                payload: res.state,
                incidentTitle: res.incident_title,
                incidentFacts: res.incident_facts || [],
                recordLink: res.record_link || null,
                resolutionTitle: "",
                resolutionFacts: [],
                resolvedLink: null,
                completed: false,
            };
            this.state.telemetry = res.telemetry || this.state.telemetry;
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Error al preparar escenario", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busyStep = "";
        }
    }

    async runStep2() {
        const sc = this.activeScenario;
        const current = this.state.runs[sc.id];
        if (!current || !current.payload || this.state.busyStep) {
            return;
        }
        this.state.busyStep = "resolve";
        try {
            const res = await rpc("/odoo_rewind/demo/run", {
                scenario_id: sc.id,
                step: "resolve",
                state_payload: current.payload,
            });
            current.resolutionTitle = res.resolution_title;
            current.resolutionFacts = res.resolution_facts || [];
            current.resolvedLink = res.resolved_link || null;
            current.completed = true;
            this.state.telemetry = res.telemetry || this.state.telemetry;
            this.notification.add(res.resolution_title, { type: "success" });
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Error al resolver escenario", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busyStep = "";
        }
    }

    async runFullScenario() {
        await this.runStep1();
        if (this.state.runs[this.activeScenario.id]?.payload) {
            await this.runStep2();
        }
    }

    async openRecord(link) {
        if (!link || !link.model || !link.res_id) {
            return;
        }
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: link.model,
            res_id: link.res_id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async openMenuAction(xmlId) {
        await this.action.doAction(xmlId);
    }
}

registry.category("actions").add("odoo_rewind.demo_studio", RewindDemoStudio);
