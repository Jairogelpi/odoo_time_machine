import uuid

from odoo import api, fields, models


class RewindIdentityMap(models.Model):
    """Maps logical record identity across delete -> restore cycles.

    When a deleted record (e.g. sale.order ID 55) is restored under a new
    PostgreSQL ID (e.g. ID 56), Odoo Time Machine links both IDs under the same
    ``root_identity_uuid`` so the record's Time Machine seamlessly displays
    the full unbroken history instead of resetting to 1/1.
    """

    _name = "rewind.identity.map"
    _description = "Odoo Time Machine Logical Identity Continuity Map"
    _order = "id desc"

    model_name = fields.Char(required=True, index=True)
    old_res_id = fields.Integer(required=True, index=True)
    new_res_id = fields.Integer(required=True, index=True)
    root_identity_uuid = fields.Char(required=True, index=True)
    commit_id = fields.Many2one("rewind.commit", ondelete="set null", index=True)

    _unique_old_new = models.Constraint(
        "UNIQUE(model_name, old_res_id, new_res_id)",
        "Identity mapping between old_res_id and new_res_id must be unique per model.",
    )

    @api.model
    def register_mapping(self, model_name, old_res_id, new_res_id, commit_id=False):
        """Link old_res_id -> new_res_id under a shared logical identity UUID."""
        existing = self.sudo().search(
            [
                ("model_name", "=", model_name),
                "|",
                ("old_res_id", "=", old_res_id),
                ("new_res_id", "=", old_res_id),
            ],
            limit=1,
        )
        root_uuid = existing.root_identity_uuid if existing else uuid.uuid4().hex
        return self.sudo().with_context(rewind_skip_tracking=True).create(
            {
                "model_name": model_name,
                "old_res_id": old_res_id,
                "new_res_id": new_res_id,
                "root_identity_uuid": root_uuid,
                "commit_id": commit_id or False,
            }
        )

    @api.model
    def resolve_lineage_ids(self, model_name, res_id):
        """Return all historical and current res_ids sharing the same logical identity."""
        if not res_id:
            return []
        maps = self.sudo().search(
            [
                ("model_name", "=", model_name),
                "|",
                ("old_res_id", "=", res_id),
                ("new_res_id", "=", res_id),
            ]
        )
        if not maps:
            return [res_id]
        uuids = list(set(maps.mapped("root_identity_uuid")))
        all_maps = self.sudo().search(
            [
                ("model_name", "=", model_name),
                ("root_identity_uuid", "in", uuids),
            ]
        )
        ids = {res_id}
        for m in all_maps:
            ids.add(m.old_res_id)
            ids.add(m.new_res_id)
        return sorted(ids)

    @api.model
    def resolve_current_id(self, model_name, res_id):
        """Follow identity mappings forward to the latest live res_id."""
        current = res_id
        visited = {current}
        while True:
            nxt = self.sudo().search(
                [("model_name", "=", model_name), ("old_res_id", "=", current)],
                order="id desc",
                limit=1,
            )
            if not nxt or nxt.new_res_id in visited:
                break
            current = nxt.new_res_id
            visited.add(current)
        return current
