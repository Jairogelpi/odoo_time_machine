import { Component, onMounted, onPatched, onWillUnmount, proxy, signal, t, useListener, useProps } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { FormController } from "@web/views/form/form_controller";

function isUnitTestRunner() {
    return Boolean(
        window.__HOOT__ ||
        window.QUnit ||
        (typeof document !== "undefined" && document.querySelector("hoot-container"))
    );
}

function formatRelativeTime(isoString) {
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
    const days = Math.floor(hours / 24);
    return `hace ${days} d`;
}

export class RewindFormPill extends Component {
    static template = "odoo_rewind.RewindFormPill";
    props = useProps({
        resModel: t.string(),
        resId: t.any(),
        recordState: t.any().optional(),
        dirty: t.any().optional(),
        onRewound: t.function().optional(),
    });

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this._lastKey = "";
        this._lastState = undefined;
        this._wasDirty = false;
        this._boundFieldCleanups = [];
        this.bookmarkInput = signal("");
        // Instant search & date-range filters for both Campos and Historial modals
        this.fieldSearch = signal("");
        this.fieldDateFrom = signal("");
        this.fieldDateTo = signal("");
        this.historySearch = signal("");
        this.historyDateFrom = signal("");
        this.historyDateTo = signal("");
        this.historyBookmarksOnly = signal(false);

        this.state = proxy({
            tracked: false,
            versionCount: 0,
            modifiedFieldCount: 0,
            drawerOpen: false,
            inspectorActive: false,
            fieldHistories: {},
            selectedFieldCard: null,
            fieldGuardrail: null,
            loading: false,
            busy: false,
            commits: [],
            entriesByCommit: {},
            sliderIdx: 0,
            snapshot: null,
            dryRun: null,
            // Belay-Style Per-Agent Rollback (when viewing any Odoo 20 native ai.agent)
            isAiAgentForm: false,
            agentLedgerOpen: false,
            agentActiveCount: 0,
            agentLedgerItems: [],
            agentRollbackReport: null,
        });

        onMounted(() => {
            if (!isUnitTestRunner()) {
                this.syncPillMeta();
            }
        });

        useListener(window, "rewind:record-mutated", async (ev) => {
            const { model, resId } = ev.detail || {};
            if (model === this.props.resModel && Number(resId) === Number(this.props.resId)) {
                if (this.props.onRewound) {
                    await this.props.onRewound();
                }
                await this.syncPillMeta();
            }
        });

        onPatched(() => {
            if (isUnitTestRunner()) {
                return;
            }
            const recordKey = `${this.props.resModel}:${this.props.resId}`;
            if (this.props.dirty) {
                this._wasDirty = true;
                return;
            }
            const switchedRecord = recordKey !== this._lastKey;
            const savedEdit = this._wasDirty;
            const changedState = this._lastState !== undefined && this.props.recordState !== this._lastState;
            if (switchedRecord || savedEdit || changedState) {
                if (switchedRecord) {
                    this.disableFieldInspector();
                }
                this._wasDirty = false;
                this.syncPillMeta();
            }
        });

        onWillUnmount(() => {
            this.clearFieldHighlights();
        });
    }

    get activeCommit() {
        if (!this.state.commits.length) {
            return null;
        }
        return this.state.commits[this.state.sliderIdx] || this.state.commits[this.state.commits.length - 1];
    }

    get activeEntries() {
        const c = this.activeCommit;
        if (!c) {
            return [];
        }
        return this.state.entriesByCommit[c.commit_id] || [];
    }

    get isHistoricalPoint() {
        return this.state.commits.length > 1 && this.state.sliderIdx < this.state.commits.length - 1;
    }

    _matchesDateRange(isoDate, fromStr, toStr) {
        if (!fromStr && !toStr) {
            return true;
        }
        if (!isoDate) {
            return true;
        }
        const day = String(isoDate).slice(0, 10); // YYYY-MM-DD
        if (fromStr && day < fromStr) {
            return false;
        }
        if (toStr && day > toStr) {
            return false;
        }
        return true;
    }

    get filteredFieldChips() {
        const q = (this.fieldSearch() || "").trim().toLowerCase();
        const all = Object.values(this.state.fieldHistories || {});
        if (!q) {
            return all;
        }
        return all.filter((fh) => {
            if ((fh.label || "").toLowerCase().includes(q)) {
                return true;
            }
            return (fh.milestones || []).some(
                (ms) =>
                    (ms.display || "").toLowerCase().includes(q) ||
                    (ms.meta || "").toLowerCase().includes(q)
            );
        });
    }

    get filteredMilestones() {
        const card = this.state.selectedFieldCard;
        if (!card || !card.milestones) {
            return [];
        }
        const q = (this.fieldSearch() || "").trim().toLowerCase();
        const fromStr = this.fieldDateFrom() || "";
        const toStr = this.fieldDateTo() || "";
        const labelMatches = q && (card.label || "").toLowerCase().includes(q);
        return card.milestones.filter((ms) => {
            if (!this._matchesDateRange(ms.dateIso, fromStr, toStr)) {
                return false;
            }
            if (!q || labelMatches) {
                return true;
            }
            return (
                (ms.display || "").toLowerCase().includes(q) ||
                (ms.meta || "").toLowerCase().includes(q)
            );
        });
    }

    get hasFieldFilters() {
        return Boolean(this.fieldSearch() || this.fieldDateFrom() || this.fieldDateTo());
    }

    clearFieldFilters() {
        this.fieldSearch.set("");
        this.fieldDateFrom.set("");
        this.fieldDateTo.set("");
    }

    get filteredCommitsNewestFirst() {
        const q = (this.historySearch() || "").trim().toLowerCase();
        const fromStr = this.historyDateFrom() || "";
        const toStr = this.historyDateTo() || "";
        const onlyBm = Boolean(this.historyBookmarksOnly());
        return this.commitsNewestFirst.filter((vc) => {
            if (onlyBm && !vc.is_bookmark) {
                return false;
            }
            if (!this._matchesDateRange(vc.create_date, fromStr, toStr)) {
                return false;
            }
            if (!q) {
                return true;
            }
            const hay = [
                vc.vLabel,
                vc.humanStory,
                vc.user_name,
                vc.commit_hash,
                vc.checkpoint_label,
                ...(vc.entries || []).flatMap((ent) => [
                    ent.display_name,
                    ent.summary,
                    ...(ent.fieldDiffs || []).flatMap((fd) => [fd.label, fd.oldDisplay, fd.newDisplay]),
                ]),
            ]
                .filter(Boolean)
                .join(" ")
                .toLowerCase();
            return hay.includes(q);
        });
    }

    get hasHistoryFilters() {
        return Boolean(
            this.historySearch() ||
            this.historyDateFrom() ||
            this.historyDateTo() ||
            this.historyBookmarksOnly()
        );
    }

    clearHistoryFilters() {
        this.historySearch.set("");
        this.historyDateFrom.set("");
        this.historyDateTo.set("");
        this.historyBookmarksOnly.set(false);
    }

    toggleBookmarksOnly() {
        this.historyBookmarksOnly.set(!this.historyBookmarksOnly());
    }

    get commitsNewestFirst() {
        const list = this.state.commits || [];
        const total = list.length;
        return list
            .map((c, origIdx) => ({
                ...c,
                origIdx,
                isLatest: origIdx === total - 1,
                isSelected: origIdx === this.state.sliderIdx,
                entries: this.state.entriesByCommit[c.commit_id] || [],
            }))
            .reverse();
    }

    get blastRadiusTrafficLight() {
        const dr = this.state.dryRun;
        if (!dr) {
            return null;
        }
        if (dr.overall_risk === "safe") {
            return {
                cls: "is-safe",
                title: "Sin impacto fiscal ni de almacén",
                detail: "Simulación verificada en PostgreSQL sin bloqueos ni efectos colaterales.",
            };
        }
        if (dr.overall_risk === "warning") {
            return {
                cls: "is-warn",
                title: "Revisar dependencia comercial o cambios posteriores",
                detail: `${dr.semantic_warning_count} dependencia(s) semántica(s) y ${dr.conflict_count} conflicto(s) detectados.`,
            };
        }
        return {
            cls: "is-danger",
            title: "Protegido por Guardrail ERP",
            detail: "Afecta contabilidad publicada o stock entregado. Usa la compensación legal en 1 clic o clona como nuevo borrador.",
        };
    }

    get isRestoreBlocked() {
        const dr = this.state.dryRun;
        return Boolean(dr && ["blocked", "compensation_required"].includes(dr.overall_risk));
    }

    buildCompensationMeta(modelName, resId, compensationType, note = "") {
        if (!compensationType) {
            return null;
        }
        const meta = {
            account_move_reversal: {
                label: "Emitir Nota de Crédito legal (1 clic)",
                icon: "description",
            },
            stock_return_picking: {
                label: "Crear Devolución de Almacén (1 clic)",
                icon: "local_shipping",
            },
            account_payment_cancel: {
                label: "Cancelar pago legalmente (1 clic)",
                icon: "block",
            },
            mrp_unbuild: {
                label: "Crear Orden de Desmontaje (1 clic)",
                icon: "build",
            },
            pos_order_refund: {
                label: "Emitir Reembolso TPV (1 clic)",
                icon: "undo",
            },
            hr_payslip_refund: {
                label: "Emitir Nómina Rectificativa (1 clic)",
                icon: "description",
            },
        }[compensationType] || {
            label: "Ejecutar compensación legal (1 clic)",
            icon: "security",
        };
        return {
            model_name: modelName,
            res_id: resId,
            compensation_type: compensationType,
            note,
            ...meta,
        };
    }

    get legalCompensation() {
        const items = this.state.dryRun?.compensation_items || [];
        const first = items.find((i) => i.compensation_type);
        if (!first) {
            return null;
        }
        return this.buildCompensationMeta(
            first.model_name,
            first.res_id,
            first.compensation_type,
            first.note || ""
        );
    }

    async executeLegalCompensation(compOverride = null) {
        const comp = compOverride || this.legalCompensation;
        if (!comp || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/compensate", {
                model_name: comp.model_name,
                res_id: comp.res_id,
                compensation_type: comp.compensation_type,
            });
            this.notification.add(
                `Compensación legal generada para ${res?.source_record || comp.model_name}.`,
                { type: "success" }
            );
            this.state.fieldGuardrail = null;
            this.disableFieldInspector();
            this.closeDrawer();
            if (res?.action) {
                // Server actions built in Python carry view_mode only; the web client needs `views`
                const views = res.action.views || (res.action.view_mode || "form").split(",").map((v) => [false, v]);
                await this.action.doAction({ ...res.action, views });
            }
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "No se pudo ejecutar la compensación legal",
                { type: "danger", sticky: true }
            );
        } finally {
            this.state.busy = false;
        }
    }

    async syncPillMeta() {
        const resId = Number(this.props.resId);
        if (!this.props.resModel || !resId || this.props.resModel.startsWith("rewind.")) {
            this.state.tracked = false;
            this.state.isAiAgentForm = false;
            return;
        }
        const key = `${this.props.resModel}:${resId}`;
        this._lastKey = key;
        this._lastState = this.props.recordState;
        this.state.isAiAgentForm = this.props.resModel === "ai.agent";
        if (this.state.isAiAgentForm) {
            try {
                const ledger = await rpc("/odoo_rewind/agent_ledger", {
                    agent_id: resId,
                    limit: 30,
                });
                this.state.agentActiveCount = ledger?.active_count || 0;
                this.state.agentLedgerItems = (ledger?.items || []).map((it) => ({
                    ...it,
                    relTime: formatRelativeTime(it.date_iso),
                }));
            } catch {
                this.state.agentActiveCount = 0;
                this.state.agentLedgerItems = [];
            }
        }
        try {
            const meta = await rpc("/odoo_rewind/form_pill_meta", {
                model_name: this.props.resModel,
                res_id: resId,
            });
            this.state.tracked = Boolean(meta?.tracked);
            this.state.versionCount = meta?.version_count || 0;
            this.state.modifiedFieldCount = meta?.modified_field_count || 0;
        } catch {
            this.state.tracked = false;
        }
    }

    async openAgentBelayModal() {
        this.state.agentRollbackReport = null;
        await this.syncPillMeta();
        this.state.agentLedgerOpen = true;
    }

    closeAgentBelayModal() {
        this.state.agentLedgerOpen = false;
    }

    async runAgentBelayRollback({ commitId = 0, lastOnly = false, dryRun = false } = {}) {
        const agentId = Number(this.props.resId);
        if (!agentId || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const report = await rpc("/odoo_rewind/agent_rollback", {
                agent_id: agentId,
                commit_id: commitId,
                last_only: lastOnly,
                dry_run: dryRun,
            });
            this.state.agentRollbackReport = report;
            if (!dryRun) {
                const u = report.undone?.length || 0;
                const g = report.guarded?.length || 0;
                const msg =
                    report.status === "fully_rewound"
                        ? `Belay Rollback completado: ${u} acción(es) del agente deshechas limpiamente.`
                        : report.status === "partially_rewound"
                        ? `Rollback parcial (Belay §10): ${u} deshecha(s), ${g} protegida(s) por Guardrail ERP.`
                        : report.status === "blocked"
                        ? `Bloqueado por Guardrail ERP: ${g} acción(es) irreversible(s) requieren compensación legal.`
                        : "No había acciones activas de este agente por deshacer.";
                this.notification.add(msg, {
                    type: report.status === "fully_rewound" ? "success" : "warning",
                    sticky: g > 0,
                });
                await this.syncPillMeta();
            }
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "No se pudo ejecutar el Belay Rollback del agente",
                { type: "danger", sticky: true }
            );
        } finally {
            this.state.busy = false;
        }
    }

    async openTargetFromBelay(modelName, resId) {
        if (!modelName || !resId) {
            return;
        }
        this.closeAgentBelayModal();
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: modelName,
            res_id: resId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    // ------------------------------------------------------------------
    // Google-Sheets-Style Live Form Field Micro-History Inspector
    // ------------------------------------------------------------------
    clearFieldHighlights() {
        for (const fn of this._boundFieldCleanups) {
            fn();
        }
        this._boundFieldCleanups = [];
    }

    disableFieldInspector() {
        this.clearFieldHighlights();
        this.state.inspectorActive = false;
        this.state.selectedFieldCard = null;
        this.state.fieldGuardrail = null;
    }

    async toggleFieldInspector() {
        if (this.state.inspectorActive) {
            this.disableFieldInspector();
            return;
        }
        const resId = Number(this.props.resId);
        if (!resId) {
            return;
        }
        const histories = await rpc("/odoo_rewind/field_histories", {
            model_name: this.props.resModel,
            res_id: resId,
        });
        // Enrich steps with relative time & build clean deduplicated roadmap milestones
        for (const fdata of Object.values(histories)) {
            const steps = (fdata.steps || []).map((st) => ({
                ...st,
                humanTime: formatRelativeTime(st.date_iso),
            }));
            fdata.steps = steps;

            const milestones = [];
            const seenKeys = new Set();
            let currentMarked = false;
            const pushMilestone = (key, val, display, metaText, keyId, dateIso) => {
                const norm = `${String(val)}::${String(display)}`;
                if (seenKeys.has(norm)) {
                    return;
                }
                seenKeys.add(norm);
                const isCurrent = !currentMarked && val === fdata.current_val;
                if (isCurrent) {
                    currentMarked = true;
                }
                milestones.push({
                    key: keyId,
                    val,
                    display: display || "(vacío)",
                    meta: metaText,
                    dateIso: dateIso || "",
                    isCurrent,
                });
            };

            // Newest-first historical states (each write's resulting value)
            for (const st of steps) {
                pushMilestone(
                    st.commit_id,
                    st.new_val,
                    st.new_display,
                    `${st.user_name || "Usuario"} · ${st.humanTime}`,
                    `m-${st.commit_id}-new`,
                    st.date_iso
                );
            }
            // Original value before the very first captured write
            const oldest = steps[steps.length - 1];
            if (oldest && oldest.operation === "write") {
                pushMilestone(
                    "orig",
                    oldest.old_val,
                    oldest.old_display,
                    "Valor inicial original",
                    `m-${oldest.commit_id}-orig`,
                    oldest.date_iso
                );
            }
            fdata.milestones = milestones;
        }
        this.state.fieldHistories = histories;
        const fieldNames = Object.keys(histories);
        if (!fieldNames.length) {
            this.notification.add("Ningún campo de cabecera ha sido modificado todavía en este registro.", {
                type: "info",
            });
            return;
        }

        this.state.inspectorActive = true;
        this.state.selectedFieldCard = this.state.fieldHistories[fieldNames[0]] || null;
        this.applyFieldHighlights(fieldNames);
    }

    applyFieldHighlights(fieldNames) {
        this.clearFieldHighlights();
        const formEl = document.querySelector(".o_form_view");
        if (!formEl) {
            return;
        }
        let matchedCount = 0;
        for (const fname of fieldNames) {
            const nodes = formEl.querySelectorAll(`.o_field_widget[name="${fname}"]`);
            nodes.forEach((node) => {
                matchedCount += 1;
                node.classList.add("o_rewind_field_highlighted");
                const handler = (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    this.state.selectedFieldCard = this.state.fieldHistories[fname];
                };
                node.addEventListener("click", handler, true);
                this._boundFieldCleanups.push(() => {
                    node.classList.remove("o_rewind_field_highlighted");
                    node.removeEventListener("click", handler, true);
                });
            });
        }
        // If modified fields are inside an inactive notebook tab, open the first field card automatically
        if (matchedCount === 0 && fieldNames.length > 0) {
            this.state.selectedFieldCard = this.state.fieldHistories[fieldNames[0]];
        }
    }

    selectInspectorField(fname) {
        this.state.selectedFieldCard = this.state.fieldHistories[fname] || null;
    }

    closeFieldCard() {
        this.state.selectedFieldCard = null;
    }

    async revertSingleFieldTo(entryKey, targetVal, displayLabel) {
        if (this.state.busy) {
            return;
        }
        const fcard = this.state.fieldHistories[entryKey] || this.state.selectedFieldCard || {};
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/revert_single_field", {
                model_name: fcard.target_model || this.props.resModel,
                res_id: Number(fcard.target_res_id || this.props.resId),
                field_name: fcard.target_field || entryKey,
                target_value: targetVal,
            });
            this.notification.add(
                `Campo '${res.label}' restaurado a '${displayLabel || res.new_display}'`,
                { type: "success" }
            );
            if (this.props.onRewound) {
                await this.props.onRewound();
            }
            await this.syncPillMeta();
            // Refresh roadmap live in-place so the green highlight jumps immediately to the chosen value!
            const currentKey = entryKey;
            this.state.inspectorActive = false;
            await this.toggleFieldInspector();
            if (this.state.fieldHistories[currentKey]) {
                this.state.selectedFieldCard = this.state.fieldHistories[currentKey];
            }
        } catch (err) {
            const tModel = fcard.target_model || this.props.resModel;
            const tId = Number(fcard.target_res_id || this.props.resId);
            const tField = fcard.target_field || entryKey;
            try {
                const verdict = await rpc("/odoo_rewind/guardrail_check", {
                    model_name: tModel,
                    res_id: tId,
                    field_name: tField,
                });
                if (verdict && ["blocked", "compensation_required"].includes(verdict.level)) {
                    this.state.fieldGuardrail = {
                        message: verdict.message || err?.data?.message || "Protegido por Guardrail ERP",
                        comp: this.buildCompensationMeta(tModel, tId, verdict.compensation_type, verdict.message),
                    };
                }
            } catch {
                // fallback to toast
            }
            this.notification.add(
                err?.data?.message || err?.message || "Protegido por Guardrail ERP",
                { type: "danger", sticky: true }
            );
        } finally {
            this.state.busy = false;
        }
    }

    // ------------------------------------------------------------------
    // Slide-Over Drawer, Named Safe Bookmarks & Time Slider
    // ------------------------------------------------------------------
    async toggleDrawer() {
        this.state.drawerOpen = !this.state.drawerOpen;
        if (this.state.drawerOpen) {
            this.disableFieldInspector();
            await this.loadFullHistory();
        }
    }

    closeDrawer() {
        this.state.drawerOpen = false;
    }

    openForensicCertificate() {
        const resId = Number(this.props.resId);
        if (!resId || !this.props.resModel) {
            return;
        }
        window.open(`/odoo_rewind/forensic/certificate/${encodeURIComponent(this.props.resModel)}/${resId}`, "_blank", "noopener");
    }

    buildHumanHeadline(commitMeta, commitEntries) {
        if (commitMeta.is_bookmark && commitMeta.checkpoint_label) {
            return commitMeta.checkpoint_label;
        }
        if (commitMeta.checkpoint_label) {
            return commitMeta.checkpoint_label;
        }
        const first = commitEntries[0];
        if (!first) {
            return `${commitMeta.user_name} registró una versión`;
        }
        if (first.operation === "create") {
            return `${commitMeta.user_name} creó ${first.display_name}`;
        }
        if (first.operation === "unlink") {
            return `${commitMeta.user_name} eliminó ${first.display_name}`;
        }
        const fLabels = (first.fieldDiffs || []).map((d) => d.label).slice(0, 2);
        if (fLabels.length) {
            return `${commitMeta.user_name} cambió ${fLabels.join(" y ")}`;
        }
        return `${commitMeta.user_name} modificó ${first.display_name}`;
    }

    async loadFullHistory() {
        const resId = Number(this.props.resId);
        if (!resId) {
            return;
        }
        this.state.loading = true;
        try {
            const entries = await rpc("/odoo_rewind/timeline", {
                model_name: this.props.resModel,
                res_id: resId,
                include_children: true,
            });
            const byCommit = {};
            const orderDesc = [];
            for (const e of entries) {
                if (!byCommit[e.commit_id]) {
                    byCommit[e.commit_id] = [];
                    orderDesc.push({
                        commit_id: e.commit_id,
                        commit_hash: e.commit_hash,
                        checkpoint_label: e.checkpoint_label || "",
                        is_bookmark: Boolean(e.is_bookmark),
                        user_name: e.user_name,
                        origin: e.origin,
                        create_date: e.create_date,
                        relative_time: formatRelativeTime(e.create_date),
                    });
                }
                const fieldDiffs = [];
                if (!e.is_bookmark) {
                    for (const [fname, info] of Object.entries(e.changes || {})) {
                        if (fname.startsWith("_")) {
                            continue;
                        }
                        fieldDiffs.push({
                            field: fname,
                            label: info.string || fname,
                            oldDisplay: info.old_display ?? String(info.old ?? ""),
                            newDisplay: info.new_display ?? String(info.new ?? ""),
                        });
                    }
                }
                byCommit[e.commit_id].push({ ...e, fieldDiffs });
            }
            const chronological = orderDesc.reverse().map((c, idx) => ({
                ...c,
                vLabel: `V${idx + 1}`,
                humanStory: this.buildHumanHeadline(c, byCommit[c.commit_id] || []),
            }));
            this.state.commits = chronological;
            this.state.entriesByCommit = byCommit;
            this.state.versionCount = chronological.length;
            // Start with all milestones collapsed so the roadmap is clean and unscrolled on open
            this.state.sliderIdx = -1;
            this.state.snapshot = null;
            this.state.dryRun = null;
        } finally {
            this.state.loading = false;
        }
    }

    async saveNamedBookmark() {
        const label = (this.bookmarkInput() || "").trim();
        if (!label || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await rpc("/odoo_rewind/bookmark", {
                model_name: this.props.resModel,
                res_id: Number(this.props.resId),
                label,
            });
            this.bookmarkInput.set("");
            this.notification.add(`Punto seguro guardado: «${label}»`, { type: "success" });
            await this.loadFullHistory();
            await this.selectSliderIndex(this.state.commits.length - 1);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo guardar el punto seguro", {
                type: "danger",
            });
        } finally {
            this.state.busy = false;
        }
    }

    async onSliderInput(ev) {
        const idx = Number(ev.target.value);
        await this.selectSliderIndex(idx);
    }

    async selectSliderIndex(idx) {
        if (this.state.sliderIdx === idx) {
            this.state.sliderIdx = -1;
            this.state.dryRun = null;
            this.state.snapshot = null;
            return;
        }
        this.state.sliderIdx = idx;
        this.state.dryRun = null;
        const c = this.state.commits[idx];
        if (!c) {
            return;
        }
        const isLatest = idx === this.state.commits.length - 1;
        const reqs = [
            rpc("/odoo_rewind/snapshot_at", {
                model_name: this.props.resModel,
                res_id: Number(this.props.resId),
                commit_id: c.commit_id,
            }),
        ];
        if (!isLatest) {
            reqs.push(
                rpc("/odoo_rewind/point_in_time", {
                    model_name: this.props.resModel,
                    res_id: Number(this.props.resId),
                    commit_id: c.commit_id,
                    dry_run: true,
                }).catch(() => null)
            );
        }
        const [snap, dr] = await Promise.all(reqs);
        if (this.state.sliderIdx === idx) {
            this.state.snapshot = snap;
            this.state.dryRun = dr || null;
        }
    }

    async runDryRun() {
        const c = this.activeCommit;
        if (!c) {
            return;
        }
        this.state.busy = true;
        try {
            this.state.dryRun = await rpc("/odoo_rewind/point_in_time", {
                model_name: this.props.resModel,
                res_id: Number(this.props.resId),
                commit_id: c.commit_id,
                dry_run: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async executeRewindHere() {
        const c = this.activeCommit;
        if (!c || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await rpc("/odoo_rewind/point_in_time", {
                model_name: this.props.resModel,
                res_id: Number(this.props.resId),
                commit_id: c.commit_id,
                dry_run: false,
            });
            this.notification.add(
                `Restaurado al punto «${c.humanStory}» (${c.vLabel})`,
                { type: "success" }
            );
            this.state.dryRun = null;
            if (this.props.onRewound) {
                await this.props.onRewound();
            }
            await this.loadFullHistory();
        } catch (err) {
            if (!this.state.dryRun) {
                try {
                    this.state.dryRun = await rpc("/odoo_rewind/point_in_time", {
                        model_name: this.props.resModel,
                        res_id: Number(this.props.resId),
                        commit_id: c.commit_id,
                        dry_run: true,
                    });
                } catch {
                    // ignore
                }
            }
            this.notification.add(
                err?.data?.message || err?.message || "Protegido por Guardrail: usa la compensación legal o clona como nuevo borrador.",
                { type: "danger", sticky: true }
            );
        } finally {
            this.state.busy = false;
        }
    }

    async cloneAsNewDraft() {
        const c = this.activeCommit;
        if (!c || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/clone_draft", {
                model_name: this.props.resModel,
                res_id: Number(this.props.resId),
                commit_id: c.commit_id,
            });
            this.notification.add(
                `Nuevo borrador '${res.new_name}' creado desde ${c.vLabel} (${res.child_count} líneas copiadas)`,
                { type: "success" }
            );
            this.state.drawerOpen = false;
            await this.action.doAction({
                type: "ir.actions.act_window",
                res_model: res.model_name,
                res_id: res.new_id,
                views: [[false, "form"]],
                target: "current",
            });
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo clonar la versión", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.busy = false;
        }
    }

    async requestManagerApproval() {
        const c = this.activeCommit;
        if (!c || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await rpc("/odoo_rewind/request_approval", {
                commit_id: c.commit_id,
                model_name: this.props.resModel,
                res_id: Number(this.props.resId),
                reason: `Solicitud para restaurar al punto «${c.humanStory}» (${c.vLabel}).`,
                request_mode: "point_in_time",
            });
            this.notification.add(
                `Solicitud enviada al responsable: ${res.name}`,
                { type: "info" }
            );
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "No se pudo enviar la solicitud", {
                type: "danger",
            });
        } finally {
            this.state.busy = false;
        }
    }
}

FormController.components = {
    ...FormController.components,
    RewindFormPill,
};

patch(FormController.prototype, {
    setup() {
        if (this.constructor.components && !this.constructor.components.RewindFormPill) {
            this.constructor.components = {
                ...this.constructor.components,
                RewindFormPill,
            };
        }
        return super.setup(...arguments);
    },
});
