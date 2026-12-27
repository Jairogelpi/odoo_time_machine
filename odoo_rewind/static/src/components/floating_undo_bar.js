import { Component, onMounted, onWillUnmount, proxy, useListener, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { ORM } from "@web/core/orm_plugin";

function isUnitTestRunner() {
    return Boolean(
        window.__HOOT__ ||
        window.QUnit ||
        (typeof document !== "undefined" && document.querySelector("hoot-container"))
    );
}

// Hook ORM unlink (for Gmail-style Undo Toast) & write/create (to update live Sandbox counter)
patch(ORM.prototype, {
    async call(model, method, args = [], kwargs = {}) {
        const result = await super.call(model, method, args, kwargs);
        if (!isUnitTestRunner() && typeof model === "string" && !model.startsWith("rewind.")) {
            if (["unlink", "web_unlink"].includes(method) && Array.isArray(args[0]) && args[0].length > 0) {
                window.dispatchEvent(
                    new CustomEvent("rewind:record-deleted", {
                        detail: { model, ids: args[0] },
                    })
                );
            }
            if (
                ["web_save", "write", "create", "unlink", "web_unlink"].includes(method)
                || (typeof method === "string" && (method.startsWith("action_") || method.startsWith("button_")))
            ) {
                window.dispatchEvent(new CustomEvent("rewind:sandbox-ping"));
            }
        }
        return result;
    },
});

export class RewindFloatingUndoBar extends Component {
    static template = "odoo_rewind.FloatingUndoBar";
    props = useProps();

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this._timer = null;
        this.state = proxy({
            // Gmail-style deletion toast
            visible: false,
            restoring: false,
            trashId: 0,
            name: "",
            model: "",
            children: 0,
            incomingRefs: 0,
            extraDeleted: 0,
            // Live What-If Sandbox top ribbon + Roadmap modal
            sandboxActive: false,
            sandboxId: 0,
            sandboxName: "",
            sandboxCommits: 0,
            sandboxChanges: 0,
            sandboxItems: [],
            sandboxModalOpen: false,
            sandboxBusy: false,
        });

        useListener(window, "keydown", (ev) => {
            if (ev.key === "Escape" && this.state.sandboxModalOpen) {
                this.state.sandboxModalOpen = false;
            }
        });

        useListener(window, "rewind:record-deleted", (ev) => this.onRecordDeleted(ev));
        useListener(window, "rewind:sandbox-changed", () => this.refreshSandboxStatus());
        useListener(window, "rewind:sandbox-ping", () => {
            if (this.state.sandboxActive) {
                this.refreshSandboxStatus();
            }
        });

        onMounted(() => {
            if (!isUnitTestRunner()) {
                this.refreshSandboxStatus();
            }
        });

        onWillUnmount(() => {
            this.clearTimer();
        });
    }

    // --- Sandbox Ribbon ---
    async refreshSandboxStatus() {
        try {
            const res = await rpc("/odoo_rewind/sandbox/status", {});
            this.state.sandboxActive = Boolean(res?.active);
            this.state.sandboxId = res?.session_id || 0;
            this.state.sandboxName = res?.name || "";
            this.state.sandboxCommits = res?.commit_count || 0;
            this.state.sandboxChanges = res?.change_count || 0;
            this.state.sandboxItems = res?.items || [];
        } catch {
            this.state.sandboxActive = false;
            this.state.sandboxModalOpen = false;
        }
    }

    async openSandboxModal() {
        await this.refreshSandboxStatus();
        this.state.sandboxModalOpen = true;
    }

    closeSandboxModal() {
        this.state.sandboxModalOpen = false;
    }

    operationLabel(op) {
        if (op === "create") {
            return "Creación";
        }
        if (op === "unlink") {
            return "Borrado";
        }
        return "Modificación";
    }

    formatTime(iso) {
        if (!iso) {
            return "";
        }
        const d = new Date(iso);
        if (Number.isNaN(d.getTime())) {
            return iso;
        }
        return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    }

    async keepSandboxChanges() {
        if (!this.state.sandboxId || this.state.sandboxBusy) {
            return;
        }
        this.state.sandboxBusy = true;
        try {
            const res = await rpc("/odoo_rewind/sandbox/keep", { session_id: this.state.sandboxId });
            this.state.sandboxActive = false;
            this.state.sandboxModalOpen = false;
            this.notification.add(
                `Modo Prueba cerrado: se han guardado definitivamente ${res.change_count || 0} cambio(s).`,
                { type: "success" }
            );
            window.dispatchEvent(new CustomEvent("rewind:sandbox-changed"));
        } finally {
            this.state.sandboxBusy = false;
        }
    }

    async discardSandboxAll() {
        if (!this.state.sandboxId || this.state.sandboxBusy) {
            return;
        }
        this.state.sandboxBusy = true;
        try {
            const res = await rpc("/odoo_rewind/sandbox/discard", { session_id: this.state.sandboxId });
            this.state.sandboxActive = false;
            this.state.sandboxModalOpen = false;
            const guardNote =
                res.guarded_messages?.length
                    ? ` (${res.guarded_messages.length} operación/es protegida(s) por Guardrail ERP)`
                    : "";
            this.notification.add(
                `Modo Prueba descartado: ${res.reverted_commits || 0} operación/es revertida(s) limpiamente${guardNote}.`,
                { type: "info", sticky: Boolean(guardNote) }
            );
            window.dispatchEvent(new CustomEvent("rewind:sandbox-changed"));
            await this.action.doAction({ type: "ir.actions.client", tag: "soft_reload" });
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo descartar el Modo Prueba", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.sandboxBusy = false;
        }
    }

    // --- Gmail-Style Undo Toast ---
    clearTimer() {
        if (this._timer) {
            clearTimeout(this._timer);
            this._timer = null;
        }
    }

    startAutoHide(ms = 12000) {
        this.clearTimer();
        this._timer = setTimeout(() => {
            this.state.visible = false;
        }, ms);
    }

    async onRecordDeleted(ev) {
        const { model, ids } = ev.detail || {};
        if (!model || !ids?.length) {
            return;
        }
        try {
            const res = await rpc("/odoo_rewind/latest_deleted_toast", {
                model_name: model,
                deleted_ids: ids,
            });
            if (res && res.found) {
                this.state.trashId = res.trash_id;
                this.state.name = res.name;
                this.state.model = res.model;
                this.state.children = res.children || 0;
                this.state.incomingRefs = res.incoming_refs || 0;
                this.state.extraDeleted = res.extra_deleted || 0;
                this.state.restoring = false;
                this.state.visible = true;
                this.startAutoHide(12000);
            }
        } catch {
            // Silent if model is untracked
        }
    }

    onMouseEnter() {
        this.clearTimer();
    }

    onMouseLeave() {
        if (this.state.visible && !this.state.restoring) {
            this.startAutoHide(6000);
        }
    }

    dismiss() {
        this.clearTimer();
        this.state.visible = false;
    }

    async undoDeleteNow() {
        if (!this.state.trashId || this.state.restoring) {
            return;
        }
        this.clearTimer();
        this.state.restoring = true;
        try {
            const res = await rpc("/odoo_rewind/restore_trash", {
                trash_id: this.state.trashId,
            });
            if (res.error) {
                this.notification.add(res.error, { type: "danger" });
                return;
            }
            this.state.visible = false;
            this.notification.add(
                `Recuperado '${res.restored_name}' (${res.children} líneas hijas y ${res.repaired_refs} enlaces reconectados)`,
                { type: "success" }
            );
            await this.action.doAction({
                type: "ir.actions.act_window",
                res_model: res.restored_model,
                res_id: res.restored_id,
                views: [[false, "form"]],
                target: "current",
            });
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo deshacer el borrado", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.restoring = false;
        }
    }
}

registry.category("main_components").add("odoo_rewind.floating_undo_bar", {
    Component: RewindFloatingUndoBar,
});
