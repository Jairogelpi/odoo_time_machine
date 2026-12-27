import { Component, onMounted, onPatched, proxy, signal, t, useListener, useProps } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { ListController } from "@web/views/list/list_controller";
import { KanbanController } from "@web/views/kanban/kanban_controller";

function isUnitTestRunner() {
    return Boolean(
        window.__HOOT__ ||
        window.QUnit ||
        (typeof document !== "undefined" && document.querySelector("hoot-container"))
    );
}

function formatRelative(isoString) {
    if (!isoString) {
        return "";
    }
    const dt = new Date(isoString.endsWith("Z") ? isoString : `${isoString}Z`);
    if (Number.isNaN(dt.getTime())) {
        return isoString.slice(0, 16).replace("T", " ");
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

export class RewindModelHistoryBtn extends Component {
    static template = "odoo_rewind.RewindModelHistoryBtn";
    props = useProps({
        resModel: t.string(),
        recordCount: t.any().optional(),
        onRestored: t.function().optional(),
    });

    setup() {
        this.notification = useService("notification");
        this._lastModel = "";
        this._lastCount = undefined;
        this.searchQuery = signal("");
        this.dateFrom = signal("");
        this.dateTo = signal("");

        this.state = proxy({
            tracked: false,
            trashCount: 0,
            modalOpen: false,
            activeTab: "activity", // 'activity' | 'trash'
            loading: false,
            busy: false,
            modelLabel: "",
            commits: [],
            trash: [],
            expandedCommitId: null,
            expandedTrashId: null,
        });

        useListener(window, "rewind:record-deleted", (ev) => {
            if (ev.detail?.model === this.props.resModel) {
                this.syncMeta();
            }
        });

        onMounted(() => {
            if (!isUnitTestRunner()) {
                this.syncMeta();
            }
        });

        onPatched(() => {
            if (isUnitTestRunner()) {
                return;
            }
            const modelChanged = this.props.resModel !== this._lastModel;
            const countChanged = this._lastCount !== undefined && this.props.recordCount !== this._lastCount;
            if (modelChanged || countChanged) {
                this.syncMeta();
            }
        });
    }

    async syncMeta() {
        const m = this.props.resModel;
        this._lastModel = m;
        this._lastCount = this.props.recordCount;
        if (!m || m.startsWith("rewind.")) {
            this.state.tracked = false;
            return;
        }
        try {
            const meta = await rpc("/odoo_rewind/model_pill_meta", { model_name: m });
            this.state.tracked = Boolean(meta.tracked);
            this.state.trashCount = meta.trash_count || 0;
        } catch {
            this.state.tracked = false;
        }
    }

    async openModal(defaultTab = "activity") {
        this.state.modalOpen = true;
        this.state.activeTab = defaultTab;
        this.state.expandedCommitId = null;
        await this.loadModelHistory();
    }

    closeModal() {
        this.state.modalOpen = false;
    }

    setTab(tab) {
        this.state.activeTab = tab;
    }

    toggleExpand(commitId) {
        this.state.expandedCommitId = this.state.expandedCommitId === commitId ? null : commitId;
    }

    toggleExpandTrash(trashId) {
        this.state.expandedTrashId = this.state.expandedTrashId === trashId ? null : trashId;
    }

    async loadModelHistory() {
        this.state.loading = true;
        try {
            const res = await rpc("/odoo_rewind/model_history", {
                model_name: this.props.resModel,
                limit: 60,
            });
            this.state.modelLabel = res.model_label || this.props.resModel;
            this.state.commits = (res.commits || []).map((c) => ({
                ...c,
                relTime: formatRelative(c.date_iso),
            }));
            this.state.trash = (res.trash || []).map((tr) => ({
                ...tr,
                relTime: formatRelative(tr.date_iso),
                prev_history: (tr.prev_history || []).map((ph) => ({
                    ...ph,
                    relTime: formatRelative(ph.date_iso),
                })),
            }));
            this.state.trashCount = this.state.trash.length;
        } finally {
            this.state.loading = false;
        }
    }

    _matchesDate(iso, fromStr, toStr) {
        if (!fromStr && !toStr) {
            return true;
        }
        if (!iso) {
            return true;
        }
        const day = String(iso).slice(0, 10);
        if (fromStr && day < fromStr) {
            return false;
        }
        if (toStr && day > toStr) {
            return false;
        }
        return true;
    }

    get filteredCommits() {
        const q = (this.searchQuery() || "").trim().toLowerCase();
        const fromStr = this.dateFrom() || "";
        const toStr = this.dateTo() || "";
        return (this.state.commits || []).filter((c) => {
            if (!this._matchesDate(c.date_iso, fromStr, toStr)) {
                return false;
            }
            if (!q) {
                return true;
            }
            const hay = [
                c.record_name,
                c.user_name,
                c.commit_hash,
                c.checkpoint_label,
                c.operation,
                ...(c.entries || []).flatMap((e) => [
                    e.display_name,
                    e.summary,
                    ...(e.fieldDiffs || []).flatMap((fd) => [fd.label, fd.oldDisplay, fd.newDisplay]),
                ]),
            ]
                .filter(Boolean)
                .join(" ")
                .toLowerCase();
            return hay.includes(q);
        });
    }

    get filteredTrash() {
        const q = (this.searchQuery() || "").trim().toLowerCase();
        const fromStr = this.dateFrom() || "";
        const toStr = this.dateTo() || "";
        return (this.state.trash || []).filter((tr) => {
            if (!this._matchesDate(tr.date_iso, fromStr, toStr)) {
                return false;
            }
            if (!q) {
                return true;
            }
            return `${tr.name} ${tr.user_name}`.toLowerCase().includes(q);
        });
    }

    get hasFilters() {
        return Boolean(this.searchQuery() || this.dateFrom() || this.dateTo());
    }

    clearFilters() {
        this.searchQuery.set("");
        this.dateFrom.set("");
        this.dateTo.set("");
    }

    async undoCommit(commitId) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/recovery/execute", { commit_ids: [commitId] });
            if (res.skipped_guarded > 0 && res.reverted_commits === 0) {
                this.notification.add(
                    "Operación protegida por Guardrail ERP (contabilidad o almacén cerrado). Usa compensación legal.",
                    { type: "warning", sticky: true }
                );
            } else {
                this.notification.add("Cambio deshecho limpiamente.", { type: "success" });
                await this.loadModelHistory();
                if (this.props.onRestored) {
                    await this.props.onRestored();
                }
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

    async restoreTrash(trashId) {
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
            await this.loadModelHistory();
            if (this.props.onRestored) {
                await this.props.onRestored();
            }
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo recuperar el registro", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }
}

// Register on base controllers AND dynamically on any subclass (e.g. DashboardListController)
// that copied ListController.components before this module loaded!
ListController.components = {
    ...ListController.components,
    RewindModelHistoryBtn,
};

KanbanController.components = {
    ...KanbanController.components,
    RewindModelHistoryBtn,
};

for (const Ctrl of [ListController, KanbanController]) {
    patch(Ctrl.prototype, {
        setup() {
            if (this.constructor.components && !this.constructor.components.RewindModelHistoryBtn) {
                this.constructor.components = {
                    ...this.constructor.components,
                    RewindModelHistoryBtn,
                };
            }
            return super.setup(...arguments);
        },
    });
}
