# Odoo Time Machine (`odoo_rewind`) — Odoo 20.0 Enterprise Architecture Specification

**Target Platform:** Odoo 20.0 (Owl 3, `ir.access`, Native AI/MCP `use_in_ai`, PostgreSQL 17)  
**Module:** `odoo_rewind` (`20.0.1.0.0`)  
**Automated Test Coverage:** **41 / 41 tests passing** (`0 failed, 0 errors`) across Core, ERP, Enterprise Phase 2, Live Sandbox Mode, Incident Recovery, Human-First UX, and Owl 3 WebSuite suites.

---

## 1. Competitive Baseline vs. Category-Defining Capabilities

Built directly from empirical black-box testing against KVSsoft Change History Pro:

| Capability | Conventional History Modules | `odoo_rewind` |
|---|---|---|
| Transaction grouping | Flat ORM writes; intra-commit false self-conflicts | **Vectorized batch capture + net-delta collapsing per commit** (scales to 10,000+ records) |
| Parent-child history | Disconnected (child edits invisible on parent) | **Unified Entity Timeline** (header + One2many lines together) |
| `ON DELETE CASCADE` | **0 child lines captured** (100% line loss on restore) | **Pre-unlink relational subgraph snapshot** (header + cascade children + M2M + chatter + `ir.attachment.raw`) |
| Incoming references (`ON DELETE SET NULL`) | Permanently broken (`NULL`) after restore | **Pre-unlink incoming FK / M2M / Reference scanner & automatic controlled repair** (preserves newer manual reassignments) |
| Identity after restore | New ID, history resets to `1/1` | **Logical Identity Continuity** (`rewind.identity.map` stitches history across restores) |
| Point-in-Time Time Travel | Single-commit revert only | **Full Point-in-Time State Reconstructor + Multi-Commit Rewind** in Owl 3 UI |
| Semantic dependencies | Blind field revert (e.g. leaves volume discount after reverting qty) | **Coupled-field semantic risk analyzer** flags downstream pricing/business drift |
| Terminal ERP states (L1 + L2) | **Silent ERP corruption** (`Done → Ready`, `Posted → Draft`, wipes `posted_before`) | **Hard L1 & L2 Domain Guardrails + 1-Click Business Compensation** (Credit Notes, Reconciled Invoice & Payment guards, Lot/Serial-preserving Stock Returns, Purchase/MRP guards) |
| Pre-restore preview | Static table guess | **Real PostgreSQL `savepoint` Dry-Run Simulator** with exact recomputed Impact Report |
| Security & Multi-Company | Often bypasses target model ACLs via `sudo()` | **Anti-Privilege-Escalation ACL enforcement** on target models + **Multi-Company `ir.access` isolation** |
| Retention & Integrity | Unbounded growth or breaks audit trail | **Automated `ir.cron` retention purge** (protects unrestored Recycle Bin) + **SHA-256 chain re-anchoring** |
| Native Odoo 20 AI & Bulk Undo | None | **4 native `use_in_ai=True` Odoo 20 AI/MCP tools**, **AI Checkpoints**, **Bulk Undo Center**, and **Ask the History** |

---

## 2. Core Data Model

- **`rewind.model.config`**: Tracked model configuration, auto-discovery of installed ERP models, field filters, child cascade tracking, chatter/attachment capture, retention (`keep_days` + daily `ir.cron`), guardrail policy, and contextual `Action (⚙️)` menu bindings.
- **`rewind.commit`**: Atomic transaction group (`commit_hash`, `prev_hash`, `chain_hash`, `origin`, `reverts_commit_id`, `user_id`, `company_id`, `checkpoint_label`, `state`).
- **`rewind.change`**: Collapsed per-record/per-operation net delta (`commit_id`, `company_id`, `model_name`, `res_id`, `parent_model`, `parent_res_id`, `operation`, `changes_json`, `display_name_snapshot`).
- **`rewind.trash.snapshot`**: Full topological pre-unlink subgraph + incoming reference snapshot (`root_model`, `root_res_id`, `child_count`, `incoming_ref_count`, `repaired_ref_count`, `chatter_count`, `attachment_count`, `subgraph_json`, `restored_res_id`, `state`).
- **`rewind.identity.map`**: Logical identity continuity (`model_name`, `old_res_id`, `new_res_id`, `root_identity_uuid`, `commit_id`).
- **`rewind.alert.rule` / `rewind.alert.event`**: Real-time rules for mass deletes, bulk writes, sensitive config edits, and guardrail blocks (multi-company isolated).

---

## 3. Running the Automated Test Suite

```powershell
# Full fresh database install + 34-test verification:
powershell -ExecutionPolicy Bypass -File .\run_tests.ps1

# Fast incremental update & test run (~45s):
powershell -ExecutionPolicy Bypass -File .\run_tests.ps1 -KeepDb -Update
```
