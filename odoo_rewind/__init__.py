from . import models
from . import wizard
from . import controllers


def post_init_hook(env):
    """Automatically configure installed ERP models, bind Action menus, and register Odoo 20 AI/MCP tools."""
    env["rewind.model.config"].sudo().auto_configure_erp_models()
    env["rewind.ai.service"].sudo().register_odoo20_ai_tools()
