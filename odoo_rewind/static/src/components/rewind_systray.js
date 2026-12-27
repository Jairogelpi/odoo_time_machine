import { Component, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";
import { Dropdown } from "@web/core/dropdown/dropdown";

export class RewindSystray extends Component {
    static template = "odoo_rewind.RewindSystray";
    static components = { Dropdown };
    props = useProps();

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = proxy({
            loading: false,
            commits: [],
            trash: [],
            pendingRequests: 0,
            busyTrashId: 0,
            sandboxActive: false,
            searchQuery: "",
            activeFilter: "all", // all | write | unlink | bookmark
            expandedCommitId: 0,
        });
    }

    toggleExpandCommit(commitId) {
        this.state.expandedCommitId = this.state.expandedCommitId === commitId ? 0 : commitId;
    }

    changeOpLabel(op) {
        if (op === "create") {
            return "Creado";
        }
        if (op === "unlink") {
            return "Borrado";
        }
        return "Editado";
    }

    get filteredCommits() {
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        const flt = this.state.activeFilter;
        return (this.state.commits || []).filter((c) => {
            if (flt === "bookmark" && !c.is_bookmark) {
                return false;
            }
            if (flt === "write" && c.operation !== "write" && c.operation !== "create") {
                return false;
            }
            if (flt === "unlink" && c.operation !== "unlink") {
                return false;
            }
            if (!q) {
                return true;
            }
            const extraText = (c.all_changes || [])
                .map((ch) => [
                    ch.record_name,
                    ch.model_label,
                    ...(ch.fields || []).map((f) => `${f.label} ${f.old} ${f.new}`),
                ].join(" "))
                .join(" ");
            const haystack = [
                c.record_name,
                c.model_label,
                c.detail,
                c.checkpoint_label,
                c.user,
                c.date,
                extraText,
            ]
                .filter(Boolean)
                .join(" ")
                .toLowerCase();
            return haystack.includes(q);
        });
    }

    get filteredTrash() {
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        if (!q) {
            return this.state.trash || [];
        }
        return (this.state.trash || []).filter((t) => {
            const haystack = [t.name, t.model_label, t.model].filter(Boolean).join(" ").toLowerCase();
            return haystack.includes(q);
        });
    }

    setFilter(flt) {
        this.state.activeFilter = flt;
    }

    onSearchInput(ev) {
        this.state.searchQuery = ev.target.value || "";
    }

    clearSearch() {
        this.state.searchQuery = "";
    }

    operationLabel(c) {
        if (c.is_bookmark) {
            return "Punto Seguro";
        }
        if (c.operation === "create") {
            return "Creado";
        }
        if (c.operation === "unlink") {
            return "Borrado";
        }
        return "Editado";
    }

    async refreshFeed() {
        if (this.state.loading) {
            return;
        }
        this.state.loading = true;
        try {
            const [res, sb] = await Promise.all([
                rpc("/odoo_rewind/systray_feed", { limit: 30 }),
                rpc("/odoo_rewind/sandbox/status", {}),
            ]);
            if (res && res.enabled) {
                this.state.commits = res.commits || [];
                this.state.trash = res.trash || [];
                this.state.pendingRequests = res.pending_requests || 0;
            }
            this.state.sandboxActive = Boolean(sb?.active);
        } catch {
            // Silent in offline or restricted test environments
        } finally {
            this.state.loading = false;
        }
    }

    async startSandboxFromSystray() {
        try {
            const res = await rpc("/odoo_rewind/sandbox/start", {});
            this.state.sandboxActive = Boolean(res?.active);
            window.dispatchEvent(new CustomEvent("rewind:sandbox-changed"));
            this.notification.add(
                "Modo Prueba activado: haz cualquier cambio y descártalo todo en 1 clic si no te convence.",
                { type: "info" }
            );
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo activar el Modo Prueba", {
                type: "danger",
            });
        }
    }

    async quickRestoreTrash(trashId) {
        if (this.state.busyTrashId) {
            return;
        }
        this.state.busyTrashId = trashId;
        try {
            const res = await rpc("/odoo_rewind/restore_trash", { trash_id: trashId });
            if (res.error) {
                this.notification.add(res.error, { type: "danger" });
                return;
            }
            this.notification.add(
                `Restaurado '${res.restored_name}' (${res.children} líneas hijas, ${res.repaired_refs} enlaces reparados)`,
                { type: "success" }
            );
            await this.refreshFeed();
            await this.action.doAction({
                type: "ir.actions.act_window",
                res_model: res.restored_model,
                res_id: res.restored_id,
                views: [[false, "form"]],
                target: "current",
            });
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo restaurar", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busyTrashId = 0;
        }
    }

    async openTargetRecord(commitRow) {
        if (commitRow.operation === "unlink") {
            await this.openMenu("odoo_rewind.action_rewind_trash");
            return;
        }
        if (commitRow.model_name && commitRow.res_id) {
            await this.action.doAction({
                type: "ir.actions.act_window",
                res_model: commitRow.model_name,
                res_id: commitRow.res_id,
                views: [[false, "form"]],
                target: "current",
            });
            return;
        }
        await this.openCommitRestore(commitRow.id);
    }

    async openCommitRestore(commitId) {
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

registry.category("systray").add(
    "odoo_rewind.systray",
    { Component: RewindSystray },
    { sequence: 28 }
);
