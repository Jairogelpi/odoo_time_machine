import { Component, onWillStart, proxy, useListener, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";

function formatRelative(isoString) {
    if (!isoString) {
        return "";
    }
    const dt = new Date(isoString.endsWith("Z") ? isoString : `${isoString}Z`);
    if (Number.isNaN(dt.getTime())) {
        return "";
    }
    const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
    if (diffSec < 60) {
        return "hace unos segundos";
    }
    const mins = Math.floor(diffSec / 60);
    if (mins < 60) {
        return `hace ${mins} min`;
    }
    const hours = Math.floor(mins / 60);
    if (hours < 24) {
        return `hace ${hours} h`;
    }
    return `hace ${Math.floor(hours / 24)} d`;
}

export class RewindRecoveryHome extends Component {
    static template = "odoo_rewind.RecoveryHome";
    props = useProps();

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = proxy({
            activeCard: "recent", // 'recent' | 'deleted' | 'incident'
            techMode: false,
            loading: false,
            busy: false,
            sandbox: { active: false },
            pendingRequests: 0,
            recentMine: [],
            bookmarks: [],
            recentFilter: "all", // 'all' | 'bookmarks'
            deletedItems: [],
            users: [],
            // Incident recovery controls
            timeframe: "1h",
            whoFilter: "all", // 'all' | 'origin:import' | 'origin:ai_agent' | 'user:<id>'
            incidentPreview: null,
            // Partner Recoverability Health Score & Config Snapshot (loaded only in techMode)
            healthReport: null,
            configSnapshot: { has_snapshot: false },
            searchQuery: "",
        });

        useListener(window, "rewind:sandbox-changed", () => this.loadHome());

        onWillStart(async () => {
            await this.loadHome();
        });
    }

    async loadHome() {
        this.state.loading = true;
        try {
            const data = await rpc("/odoo_rewind/recovery/home", {});
            this.state.sandbox = data.sandbox || { active: false };
            this.state.pendingRequests = data.pending_requests || 0;
            this.state.recentMine = (data.recent_mine || []).map((c) => ({
                ...c,
                relTime: formatRelative(c.date_iso),
            }));
            this.state.bookmarks = (data.bookmarks || []).map((b) => ({
                ...b,
                relTime: formatRelative(b.date_iso),
            }));
            this.state.deletedItems = (data.deleted_items || []).map((d) => ({
                ...d,
                relTime: formatRelative(d.date_iso),
            }));
            this.state.users = data.users || [];
            if (this.state.activeCard === "incident") {
                await this.refreshIncidentPreview();
            }
        } finally {
            this.state.loading = false;
        }
    }

    onSearchInput(ev) {
        this.state.searchQuery = ev.target.value || "";
    }

    clearSearch() {
        this.state.searchQuery = "";
    }

    get filteredRecentMine() {
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        if (!q) {
            return this.state.recentMine || [];
        }
        return (this.state.recentMine || []).filter((c) => {
            const diffTxt = (c.diffs || []).map((d) => `${d.label} ${d.old} ${d.new}`).join(" ");
            return `${c.record_name || ""} ${c.model_label || ""} ${c.label || ""} ${diffTxt}`.toLowerCase().includes(q);
        });
    }

    get filteredDeletedItems() {
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        if (!q) {
            return this.state.deletedItems || [];
        }
        return (this.state.deletedItems || []).filter((d) =>
            `${d.name || ""} ${d.model_label || ""} ${d.model || ""}`.toLowerCase().includes(q)
        );
    }

    get filteredIncidentItems() {
        const items = this.state.incidentPreview?.items || [];
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        if (!q) {
            return items;
        }
        return items.filter((it) =>
            `${it.human_desc || ""} ${it.user_name || ""}`.toLowerCase().includes(q)
        );
    }

    setRecentFilter(flt) {
        this.state.recentFilter = flt;
    }

    get filteredBookmarks() {
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        if (!q) {
            return this.state.bookmarks || [];
        }
        return (this.state.bookmarks || []).filter((b) =>
            `${b.checkpoint_label || ""} ${b.record_name || ""} ${b.model_label || ""} ${b.user || ""}`
                .toLowerCase()
                .includes(q)
        );
    }

    async restoreToBookmark(bm) {
        if (!bm || !bm.model_name || !bm.res_id || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await rpc("/odoo_rewind/point_in_time", {
                model_name: bm.model_name,
                res_id: bm.res_id,
                commit_id: bm.id,
                dry_run: false,
            });
            this.notification.add(
                `Restaurado '${bm.record_name}' al Punto Seguro «${bm.checkpoint_label}»`,
                { type: "success" }
            );
            await this.loadHome();
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Protegido por Guardrail ERP: abre el registro para usar compensación legal o clonar.",
                { type: "danger", sticky: true }
            );
        } finally {
            this.state.busy = false;
        }
    }

    async openRecord(modelName, resId) {
        if (!modelName || !resId) {
            return;
        }
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: modelName,
            res_id: resId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async selectCard(cardId) {
        this.state.activeCard = cardId;
        this.state.searchQuery = "";
        if (cardId === "incident") {
            await this.refreshIncidentPreview();
        }
    }

    async toggleTechMode(ev) {
        this.state.techMode = ev.target.checked;
        if (this.state.techMode) {
            await Promise.all([
                this.state.healthReport ? Promise.resolve() : this.loadHealthReport(),
                this.loadConfigSnapshotStatus(),
            ]);
        }
    }

    async loadConfigSnapshotStatus() {
        try {
            this.state.configSnapshot = await rpc("/odoo_rewind/config_snapshot/status", {});
        } catch {
            this.state.configSnapshot = { has_snapshot: false };
        }
    }

    async createConfigSnapshot() {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            this.state.configSnapshot = await rpc("/odoo_rewind/config_snapshot/create", {
                name: "Foto de configuración / Studio",
            });
            this.notification.add(
                "Foto de configuración creada. Puedes editar vistas, permisos o impuestos sin miedo: si algo falla, vuelve atrás sin tocar ventas ni facturas.",
                { type: "success" }
            );
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Solo los administradores pueden crear fotos de configuración", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async restoreConfigSnapshot() {
        const snapId = this.state.configSnapshot?.snapshot_id;
        if (!snapId || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/config_snapshot/restore", { snapshot_id: snapId });
            this.notification.add(
                `Configuración restaurada (${res.reverted_changes} cambios técnicos revertidos; 0 pedidos o facturas afectados).`,
                { type: "success" }
            );
            await this.loadConfigSnapshotStatus();
            await this.loadHome();
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo restaurar la configuración", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async loadHealthReport() {
        try {
            this.state.healthReport = await rpc("/odoo_rewind/health/report", {});
        } catch {
            this.state.healthReport = null;
        }
    }

    async protectDiscoveredModels(includeCustomCascade = true) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/health/protect", {
                include_custom_cascade: includeCustomCascade,
            });
            this.state.healthReport = res.report || null;
            const count = (res.added_models || []).length;
            this.notification.add(
                count
                    ? `Protegidos ${count} modelo(s) adicionales automáticamente.`
                    : "Todos los modelos recomendados ya estaban protegidos.",
                { type: "success" }
            );
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo actualizar la protección", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async startSandbox() {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            this.state.sandbox = await rpc("/odoo_rewind/sandbox/start", {});
            window.dispatchEvent(new CustomEvent("rewind:sandbox-changed"));
            this.notification.add(
                "Modo Prueba activado: ahora puedes probar cambios en cualquier pantalla y descartarlos en 1 clic.",
                { type: "info" }
            );
        } finally {
            this.state.busy = false;
        }
    }

    async undoSingleCommit(commitId) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/recovery/execute", { commit_ids: [commitId] });
            if (res.skipped_guarded > 0 && res.reverted_commits === 0) {
                this.notification.add(
                    "Este cambio está protegido por un Guardrail contable o de stock. Abre el detalle para emitir Nota de Crédito o Devolución.",
                    { type: "warning", sticky: true }
                );
                await this.openCommit(commitId);
            } else {
                this.notification.add("Cambio deshecho limpiamente.", { type: "success" });
                await this.loadHome();
            }
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo deshacer el cambio", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async restoreTrashOne(trashId) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/restore_trash", { trash_id: trashId });
            this.notification.add(
                `Recuperado '${res.restored_name}' (${res.children} líneas y ${res.repaired_refs} enlaces reconectados).`,
                { type: "success" }
            );
            await this.loadHome();
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo recuperar el registro", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async restoreAllDeleted() {
        const ids = this.state.deletedItems.map((d) => d.id);
        if (!ids.length || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/recovery/restore_all_trash", { trash_ids: ids });
            this.notification.add(`Recuperados ${res.restored} registro(s) eliminados con sus líneas y enlaces.`, {
                type: "success",
            });
            await this.loadHome();
        } finally {
            this.state.busy = false;
        }
    }

    async setTimeframe(tf) {
        this.state.timeframe = tf;
        await this.refreshIncidentPreview();
    }

    async onWhoChange(ev) {
        this.state.whoFilter = ev.target.value;
        await this.refreshIncidentPreview();
    }

    async refreshIncidentPreview() {
        let userId = null;
        let origin = null;
        if (this.state.whoFilter === "origin:import") {
            origin = "import";
        } else if (this.state.whoFilter === "origin:ai_agent") {
            origin = "ai_agent";
        } else if (this.state.whoFilter.startsWith("user:")) {
            userId = Number(this.state.whoFilter.slice(5));
        }
        const preview = await rpc("/odoo_rewind/recovery/preview", {
            timeframe: this.state.timeframe,
            user_id: userId,
            origin,
        });
        preview.items = (preview.items || []).map((it) => ({
            ...it,
            relTime: formatRelative(it.date_iso),
        }));
        this.state.incidentPreview = preview;
    }

    async executeIncidentUndo() {
        const preview = this.state.incidentPreview;
        if (!preview || !preview.safe_commit_ids?.length || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/recovery/execute", {
                commit_ids: preview.safe_commit_ids,
            });
            const guardNote = res.skipped_guarded
                ? ` (${res.skipped_guarded} protegidos por Guardrail fiscal/stock)`
                : "";
            this.notification.add(
                `Incidente deshecho: ${res.reverted_commits} operación/es revertida(s) limpiamente${guardNote}.`,
                { type: "success" }
            );
            await this.loadHome();
            await this.refreshIncidentPreview();
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Error al deshacer el incidente", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async openCommit(commitId) {
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "rewind.commit",
            res_id: commitId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async openMenu(xmlId) {
        await this.action.doAction(xmlId);
    }
}

registry.category("actions").add("odoo_rewind.recovery_home", RewindRecoveryHome);
