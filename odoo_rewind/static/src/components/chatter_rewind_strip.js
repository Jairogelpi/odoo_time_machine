import { Component, onMounted, onPatched, proxy, t, useProps } from "@odoo/owl";
import { Chatter } from "@mail/chatter/web_portal_project/chatter";
import { rpc } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";

function isUnitTestRunner() {
    return Boolean(
        window.__HOOT__ ||
        window.QUnit ||
        (typeof document !== "undefined" && document.querySelector("hoot-container"))
    );
}

export class RewindChatterStrip extends Component {
    static template = "odoo_rewind.RewindChatterStrip";
    props = useProps({
        threadModel: t.string(),
        threadId: t.any(),
    });

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this._lastKey = "";
        this.state = proxy({
            items: [],
            collapsed: false,
            busyId: 0,
        });

        onMounted(() => {
            if (!isUnitTestRunner()) {
                this.loadChatterChanges();
            }
        });

        onPatched(() => {
            if (!isUnitTestRunner()) {
                const key = `${this.props.threadModel}:${this.props.threadId}`;
                if (key !== this._lastKey) {
                    this.loadChatterChanges();
                }
            }
        });
    }

    async loadChatterChanges() {
        const resId = Number(this.props.threadId);
        if (!this.props.threadModel || !resId || this.props.threadModel.startsWith("rewind.")) {
            this.state.items = [];
            return;
        }
        this._lastKey = `${this.props.threadModel}:${resId}`;
        try {
            const entries = await rpc("/odoo_rewind/timeline", {
                model_name: this.props.threadModel,
                res_id: resId,
                include_children: true,
            });
            const reversible = [];
            for (const e of entries) {
                if (e.is_bookmark || e.origin === "revert") {
                    continue;
                }
                if (e.operation === "write") {
                    const diffs = Object.entries(e.changes || {}).filter(([k]) => !k.startsWith("_"));
                    if (!diffs.length) {
                        continue;
                    }
                    const [firstField, firstInfo] = diffs[0];
                    reversible.push({
                        id: e.id,
                        commit_id: e.commit_id,
                        commit_hash: e.commit_hash,
                        isSingleRootField: !e.is_child && diffs.length === 1,
                        field: firstField,
                        oldVal: firstInfo.old,
                        label: e.is_child ? `${e.display_name} · ${firstInfo.string || firstField}` : (firstInfo.string || firstField),
                        oldDisplay: firstInfo.old_display ?? String(firstInfo.old ?? ""),
                        newDisplay: firstInfo.new_display ?? String(firstInfo.new ?? ""),
                        extraCount: Math.max(0, diffs.length - 1),
                        userName: e.user_name,
                    });
                }
                if (reversible.length >= 3) {
                    break;
                }
            }
            this.state.items = reversible;
        } catch {
            this.state.items = [];
        }
    }

    toggleCollapse() {
        this.state.collapsed = !this.state.collapsed;
    }

    async revertFromChatter(item) {
        if (this.state.busyId) {
            return;
        }
        this.state.busyId = item.id;
        try {
            if (item.isSingleRootField) {
                const res = await rpc("/odoo_rewind/revert_single_field", {
                    model_name: this.props.threadModel,
                    res_id: Number(this.props.threadId),
                    field_name: item.field,
                    target_value: item.oldVal,
                });
                this.notification.add(
                    `Revertido desde el Chatter: '${res.label}' volvió a '${item.oldDisplay || "vacío"}'`,
                    { type: "success" }
                );
                window.dispatchEvent(
                    new CustomEvent("rewind:record-mutated", {
                        detail: { model: this.props.threadModel, resId: Number(this.props.threadId) },
                    })
                );
                await this.loadChatterChanges();
            } else {
                // Multi-field or child-line change -> open Safe Restore commit form/wizard
                await this.action.doAction({
                    type: "ir.actions.act_window",
                    res_model: "rewind.commit",
                    res_id: item.commit_id,
                    views: [[false, "form"]],
                    target: "current",
                });
            }
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Protegido por Guardrail ERP",
                { type: "danger", sticky: true }
            );
        } finally {
            this.state.busyId = 0;
        }
    }
}

Chatter.components = {
    ...Chatter.components,
    RewindChatterStrip,
};
