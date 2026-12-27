{
    "name": "Rewind for Odoo — Enterprise Time Machine, Safe Restore & AI Airbag",
    "version": "20.0.1.0.0",
    "category": "Technical/Audit",
    "summary": "Time Machine & ERP-Safe Undo for Odoo 20: Live What-If Sandbox, pre-ON DELETE CASCADE Recycle Bin, Incoming Reference Repair, ERP Guardrails, Zero-Config AI/MCP Airbag, Safe Studio Snapshots & SHA-256 Forensic Certificates.",
    "description": """
Rewind for Odoo 20 (odoo_rewind)
================================
The enterprise Time Machine, Safe Restore & AI Safety Layer built natively for Odoo 20.0 Enterprise:

- Hyper-Simple 3-Button Recovery Home ("What do you need to fix?") with zero technical jargon
- Live What-If Sandbox Mode: test changes safely in production and Discard All or Keep in 1 click
- Relational Recycle Bin capturing full pre-ON DELETE CASCADE subgraphs (lines, M2M, chatter, attachments)
- Automatic Incoming Reference Repair (relinks CRM/Project/other FK references after restore)
- Logical identity continuity stitching pre- and post-restoration history seamlessly
- Hard ERP Domain Guardrails (L1 & L2) preventing silent corruption of posted/paid invoices, reconciled payments, and Done/lotted deliveries — with 1-click legal compensation (Credit Notes & Lot-Preserving Returns)
- Real PostgreSQL Savepoint Dry-Run Impact Simulation before committing any restore
- Zero-Config AI & MCP Auto-Airbag automatically checkpointing every Odoo 20 AI Agent tool call
- Safe Studio / Configuration Snapshot: roll back broken views, access rules, or automations without touching live orders or invoices
- 1-Click Printable Forensic Audit Certificate sealed with SHA-256 cryptographic proof
- Partner Recoverability Health Score with 1-click auto-protection for core and custom CASCADE models
- Native Owl 3 Form Time Machine drawer (Alt+Z), Field Micro-Inspector, Named Safe Points, Clone as Draft, and Maker-Checker Approval Workflow
    """,
    "author": "Rewind for Odoo",
    "website": "https://rewindforodoo.com",
    "support": "support@rewindforodoo.com",
    "license": "OPL-1",
    "price": 149.00,
    "currency": "EUR",
    "images": ["static/description/banner.png"],
    "depends": [
        "base",
        "mail",
        "web",
    ],
    "data": [
        "security/rewind_security.xml",
        "security/ir.access.csv",
        "data/rewind_default_config.xml",
        "data/rewind_cron.xml",
        "views/rewind_commit_views.xml",
        "views/rewind_change_views.xml",
        "views/rewind_trash_views.xml",
        "views/rewind_request_views.xml",
        "views/rewind_config_views.xml",
        "views/rewind_alert_views.xml",
        "views/rewind_wizard_views.xml",
        "views/rewind_actions.xml",
        "views/rewind_menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "odoo_rewind/static/src/scss/rewind.scss",
            "odoo_rewind/static/src/components/time_machine_panel.js",
            "odoo_rewind/static/src/components/time_machine_panel.xml",
            "odoo_rewind/static/src/components/recovery_home.js",
            "odoo_rewind/static/src/components/recovery_home.xml",
            "odoo_rewind/static/src/components/demo_studio.js",
            "odoo_rewind/static/src/components/demo_studio.xml",
            "odoo_rewind/static/src/components/rewind_systray.js",
            "odoo_rewind/static/src/components/rewind_systray.xml",
            "odoo_rewind/static/src/components/floating_undo_bar.js",
            "odoo_rewind/static/src/components/floating_undo_bar.xml",
            "odoo_rewind/static/src/components/form_rewind_drawer.js",
            "odoo_rewind/static/src/components/form_rewind_drawer.xml",
            "odoo_rewind/static/src/components/model_rewind_button.js",
            "odoo_rewind/static/src/components/model_rewind_button.xml",
            "odoo_rewind/static/src/components/chatter_rewind_strip.js",
            "odoo_rewind/static/src/components/chatter_rewind_strip.xml",
            "odoo_rewind/static/src/components/list_shield_banner.xml",
        ],
    },
    "installable": True,
    "application": True,
    "auto_install": False,
    "post_init_hook": "post_init_hook",
}
