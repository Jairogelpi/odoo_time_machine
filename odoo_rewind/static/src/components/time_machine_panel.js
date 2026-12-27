import { Component, onWillStart, proxy, signal, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";

export class RewindTimeMachinePanel extends Component {
    static template = "odoo_rewind.TimeMachinePanel";
    props = useProps();

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this.question = signal("");
        this.includeChildren = signal(true);
        this.state = proxy({
            loading: false,
            entries: [],
            aiAnswer: "",
            modelName: this.props.action?.context?.active_model || "",
            resId: this.props.action?.context?.active_id || 0,
            selectedCommitId: 0,
            selectedCommitHash: "",
            snapshot: null,
            dryRun: null,
            rewinding: false,
        });

        onWillStart(async () => {
            if (this.state.modelName && this.state.resId) {
                await this.loadTimeline();
            }
        });
    }

    async loadTimeline() {
        this.state.loading = true;
        try {
            this.state.entries = await rpc("/odoo_rewind/timeline", {
                model_name: this.state.modelName,
                res_id: this.state.resId,
                include_children: this.includeChildren(),
            });
            if (this.state.entries.length && !this.state.selectedCommitId) {
                const first = this.state.entries[0];
                await this.inspectPointInTime(first.commit_id, first.commit_hash);
            }
        } finally {
            this.state.loading = false;
        }
    }

    async toggleChildren(ev) {
        this.includeChildren.set(ev.target.checked);
        if (this.state.modelName && this.state.resId) {
            await this.loadTimeline();
        }
    }

    async inspectPointInTime(commitId, commitHash) {
        this.state.selectedCommitId = commitId;
        this.state.selectedCommitHash = commitHash;
        this.state.dryRun = null;
        this.state.snapshot = await rpc("/odoo_rewind/snapshot_at", {
            model_name: this.state.modelName,
            res_id: this.state.resId,
            commit_id: commitId,
        });
    }

    async simulatePointInTime() {
        if (!this.state.selectedCommitId) {
            return;
        }
        this.state.dryRun = await rpc("/odoo_rewind/point_in_time", {
            model_name: this.state.modelName,
            res_id: this.state.resId,
            commit_id: this.state.selectedCommitId,
            dry_run: true,
        });
    }

    async executePointInTimeRewind() {
        if (!this.state.selectedCommitId || this.state.rewinding) {
            return;
        }
        this.state.rewinding = true;
        try {
            const res = await rpc("/odoo_rewind/point_in_time", {
                model_name: this.state.modelName,
                res_id: this.state.resId,
                commit_id: this.state.selectedCommitId,
                dry_run: false,
            });
            this.notification.add(
                `Rewound to commit ${this.state.selectedCommitHash} (new commit ${res.revert_commit_hash})`,
                { type: "success" }
            );
            this.state.dryRun = null;
            await this.loadTimeline();
            await this.inspectPointInTime(this.state.selectedCommitId, this.state.selectedCommitHash);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Odoo Time Machine blocked by Guardrail", {
                type: "danger",
                sticky: true,
            });
        } finally {
            this.state.rewinding = false;
        }
    }

    async onAskHistory() {
        const q = (this.question() || "").trim();
        if (!q) {
            return;
        }
        const res = await rpc("/odoo_rewind/ask", { question: q });
        this.state.aiAnswer = res.answer || "";
    }

    async openSafeRestoreWizard(commitId) {
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "rewind.commit",
            res_id: commitId,
            views: [[false, "form"]],
            target: "current",
        });
    }
}

registry.category("actions").add("odoo_rewind.time_machine_panel", RewindTimeMachinePanel);
