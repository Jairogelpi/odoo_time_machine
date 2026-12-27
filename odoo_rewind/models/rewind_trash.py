import base64
import json
import logging

from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, UserError

from .rewind_config import SYSTEM_IGNORED_FIELDS

_logger = logging.getLogger(__name__)

# Fields skipped when snapshotting a record for Recycle Bin recreation
UNRESTORABLE_SNAPSHOT_FIELDS = frozenset(
    {
        "id",
        "create_uid",
        "create_date",
        "write_uid",
        "write_date",
        "__last_update",
        "display_name",
        "message_ids",
        "message_follower_ids",
        "message_partner_ids",
        "activity_ids",
        "website_message_ids",
    }
)

# System/technical tables excluded from incoming reference scanning
INCOMING_SCAN_EXCLUDED_MODELS = frozenset(
    {
        "mail.followers",
        "mail.notification",
        "mail.tracking.value",
        "mail.message",
        "ir.attachment",
        "ir.model.data",
        "bus.bus",
    }
)

# Cache {(dbname, registry_seq, target_model): [(src_model, fname, ftype), ...]}
_INCOMING_SPECS_CACHE = {}


def _safe_read_binary_bytes(val):
    """Safely extract raw bytes from Odoo 20 fields.Binary / LocalBinaryFile."""
    if not val:
        return None
    if isinstance(val, bytes):
        return val
    if isinstance(val, bytearray):
        return bytes(val)
    if hasattr(val, "read_bytes"):
        return val.read_bytes()
    if hasattr(val, "read"):
        return val.read()
    if isinstance(val, str):
        return val.encode("utf-8")
    try:
        return bytes(val)
    except Exception:
        return None


def _serialize_field_for_snapshot(record, fname, field_obj):
    """Serialize a stored field value into JSON-safe format for full record recreation."""
    val = record[fname]
    ttype = field_obj.type
    if ttype == "many2one":
        return {"t": "m2o", "v": val.id if val else False, "comodel": field_obj.comodel_name}
    if ttype == "many2many":
        return {"t": "m2m", "v": val.ids, "comodel": field_obj.comodel_name}
    if ttype in ("date", "datetime"):
        return {"t": ttype, "v": val.isoformat() if val else False}
    if ttype == "binary":
        raw = _safe_read_binary_bytes(val)
        return {"t": "bin", "v": base64.b64encode(raw).decode("ascii") if raw else False}
    if ttype in ("integer", "float", "monetary", "boolean", "char", "text", "html", "selection"):
        return {"t": ttype, "v": val if val is not None else False}
    return None


def _deserialize_field_from_snapshot(env, fname, field_obj, payload, id_remap):
    """Deserialize a snapshot field payload back into Odoo ORM create vals."""
    if not isinstance(payload, dict):
        return None
    ttype = payload.get("t")
    val = payload.get("v")
    if ttype == "m2o":
        if not val:
            return False
        comodel = payload.get("comodel") or field_obj.comodel_name
        mapped = id_remap.get((comodel, val))
        if mapped:
            return mapped
        if comodel in env:
            if env[comodel].sudo().browse(val).exists():
                return val
            resolved = env["rewind.identity.map"].resolve_current_id(comodel, val)
            if resolved != val and env[comodel].sudo().browse(resolved).exists():
                return resolved
        return False
    if ttype == "m2m":
        if not val:
            return [Command.clear()]
        comodel = payload.get("comodel") or field_obj.comodel_name
        valid_ids = []
        if comodel in env:
            for orig_id in val:
                target_id = id_remap.get((comodel, orig_id), orig_id)
                if env[comodel].sudo().browse(target_id).exists():
                    valid_ids.append(target_id)
        return [Command.set(valid_ids)]
    if ttype == "bin":
        if not val:
            return False
        raw_bytes = base64.b64decode(val)
        if field_obj.name == "raw" and field_obj.model_name == "ir.attachment":
            return raw_bytes
        return base64.b64encode(raw_bytes)
    if ttype in ("date", "datetime"):
        if not val:
            return False
        return fields.Datetime.from_string(val.replace("T", " ")[:19]) if ttype == "datetime" else val[:10]
    return val


class RewindTrashSnapshot(models.Model):
    """Universal Relational Recycle Bin Snapshot with Pre-Cascade Subgraph Capture,
    Pre-Unlink Incoming Reference Scanner & Repair, Anti-Escalation ACL Enforcement,
    and Logical Identity Continuity.
    """

    _name = "rewind.trash.snapshot"
    _description = "Odoo Time Machine Relational Recycle Bin Snapshot"
    _order = "id desc"
    _rec_name = "root_name"

    commit_id = fields.Many2one(
        "rewind.commit",
        string="Delete Commit",
        required=True,
        ondelete="cascade",
        index=True,
    )
    root_model = fields.Char(string="Model", required=True, index=True)
    root_res_id = fields.Integer(string="Original ID", required=True, index=True)
    root_name = fields.Char(string="Record Name", required=True)
    user_id = fields.Many2one(related="commit_id.user_id", store=True, readonly=True)
    company_id = fields.Many2one(related="commit_id.company_id", store=True, readonly=True, index=True)

    child_count = fields.Integer(string="Cascade Children", readonly=True, default=0)
    incoming_ref_count = fields.Integer(string="Incoming References", readonly=True, default=0)
    repaired_ref_count = fields.Integer(string="Repaired References", readonly=True, default=0)
    chatter_count = fields.Integer(string="Chatter Messages", readonly=True, default=0)
    attachment_count = fields.Integer(string="Attachments", readonly=True, default=0)

    subgraph_json = fields.Text(string="Relational Subgraph (JSON)", readonly=True)
    state = fields.Selection(
        [
            ("deleted", "In Recycle Bin"),
            ("restored", "Restored"),
        ],
        default="deleted",
        required=True,
        index=True,
    )
    restored_res_id = fields.Integer(string="Restored Record ID", readonly=True)
    restored_commit_id = fields.Many2one("rewind.commit", string="Restore Commit", readonly=True)

    @api.model
    def _snapshot_single_record(self, rec):
        """Serialize all stored writable fields of a single record."""
        model = rec.env[rec._name]
        data = {}
        for fname, field_obj in model._fields.items():
            if fname in UNRESTORABLE_SNAPSHOT_FIELDS or fname in SYSTEM_IGNORED_FIELDS:
                continue
            if not field_obj.store or field_obj.type == "one2many" or field_obj.related:
                continue
            if (
                field_obj.compute
                and not field_obj.inverse
                and field_obj.readonly
                and fname not in ("name", "sequence")
            ):
                continue
            try:
                serialized = _serialize_field_for_snapshot(rec.sudo(), fname, field_obj)
                if serialized is not None:
                    data[fname] = serialized
            except AccessError:
                continue
            except Exception as exc:
                _logger.debug("Odoo Time Machine snapshot skipped %s.%s: %s", rec._name, fname, exc)
        return {
            "model": rec._name,
            "old_id": rec.id,
            "display_name": rec.display_name or f"{rec._name},{rec.id}",
            "fields": data,
        }

    @api.model
    def _collect_cascade_children(self, root_rec, visited, depth=0, max_depth=4):
        """Recursively collect One2many children that PostgreSQL will ON DELETE CASCADE."""
        if depth >= max_depth:
            return []
        children_nodes = []
        model = root_rec.env[root_rec._name]
        for fname, field_obj in model._fields.items():
            if field_obj.type != "one2many" or not field_obj.comodel_name or not field_obj.inverse_name:
                continue
            comodel_name = field_obj.comodel_name
            if comodel_name.startswith("rewind.") or comodel_name in ("mail.message", "mail.followers", "mail.activity"):
                continue
            if comodel_name not in root_rec.env:
                continue
            comodel = root_rec.env[comodel_name]
            inv_field = comodel._fields.get(field_obj.inverse_name)
            if not inv_field or inv_field.type != "many2one":
                continue
            if getattr(inv_field, "ondelete", None) != "cascade":
                continue
            try:
                child_recs = root_rec.sudo()[fname]
            except Exception:
                continue
            for child in child_recs:
                key = (comodel_name, child.id)
                if key in visited:
                    continue
                visited.add(key)
                node = self._snapshot_single_record(child)
                node["inverse_field"] = field_obj.inverse_name
                node["parent_model"] = root_rec._name
                node["parent_old_id"] = root_rec.id
                children_nodes.append(node)
                children_nodes.extend(
                    self._collect_cascade_children(child, visited, depth=depth + 1, max_depth=max_depth)
                )
        return children_nodes

    @api.model
    def _get_incoming_field_specs(self, target_model_name):
        """Return cached list of (src_model_name, field_name, field_type) pointing to target_model_name."""
        reg = self.env.registry
        reg_seq = getattr(reg, "registry_sequence", 0)
        cache_key = (self.env.cr.dbname, reg_seq, target_model_name)
        cached = _INCOMING_SPECS_CACHE.get(cache_key)
        if cached is not None:
            return cached

        specs = []
        for mname in list(reg.models.keys()):
            if (
                mname.startswith("rewind.")
                or mname.startswith("ir.model")
                or mname.startswith("ir.ui.")
                or mname.startswith("ir.actions.")
                or mname in INCOMING_SCAN_EXCLUDED_MODELS
            ):
                continue
            model_obj = self.env[mname]
            if model_obj._transient or not model_obj._auto or getattr(model_obj, "_abstract", False):
                continue
            for fname, fobj in model_obj._fields.items():
                if fname in SYSTEM_IGNORED_FIELDS or not fobj.store or fobj.related:
                    continue
                if fobj.type == "many2one" and fobj.comodel_name == target_model_name:
                    if getattr(fobj, "ondelete", None) != "cascade":
                        specs.append((mname, fname, "many2one"))
                elif fobj.type == "many2many" and fobj.comodel_name == target_model_name:
                    # Only scan stored M2M tables (avoid computed M2Ms without inverse)
                    if not fobj.compute or fobj.inverse:
                        specs.append((mname, fname, "many2many"))
                elif fobj.type == "reference":
                    if not fobj.compute or fobj.inverse:
                        specs.append((mname, fname, "reference"))

        _INCOMING_SPECS_CACHE[cache_key] = specs
        return specs

    @api.model
    def _collect_incoming_references(self, visited_keys):
        """Scan and capture incoming Many2one (SET NULL), Many2many, and Reference
        links from external records BEFORE PostgreSQL clears or cascades them on unlink."""
        incoming = []
        by_model = {}
        for mname, old_id in visited_keys:
            by_model.setdefault(mname, []).append(old_id)

        for target_model, old_ids in by_model.items():
            specs = self._get_incoming_field_specs(target_model)
            for src_model, fname, ftype in specs:
                src_env = self.env[src_model].sudo().with_context(active_test=False)
                try:
                    if ftype == "many2one":
                        matches = src_env.search([(fname, "in", old_ids)], limit=500)
                        for rec in matches:
                            if (src_model, rec.id) in visited_keys:
                                continue
                            incoming.append(
                                {
                                    "src_model": src_model,
                                    "src_id": rec.id,
                                    "field": fname,
                                    "ftype": "many2one",
                                    "target_model": target_model,
                                    "target_old_id": rec[fname].id,
                                }
                            )
                    elif ftype == "many2many":
                        matches = src_env.search([(fname, "in", old_ids)], limit=500)
                        old_set = set(old_ids)
                        for rec in matches:
                            if (src_model, rec.id) in visited_keys:
                                continue
                            linked_old = old_set & set(rec[fname].ids)
                            for oid in sorted(linked_old):
                                incoming.append(
                                    {
                                        "src_model": src_model,
                                        "src_id": rec.id,
                                        "field": fname,
                                        "ftype": "many2many",
                                        "target_model": target_model,
                                        "target_old_id": oid,
                                    }
                                )
                    elif ftype == "reference":
                        ref_strings = [f"{target_model},{oid}" for oid in old_ids]
                        matches = src_env.search([(fname, "in", ref_strings)], limit=500)
                        for rec in matches:
                            if (src_model, rec.id) in visited_keys:
                                continue
                            raw_ref = rec._fields[fname].convert_to_read(rec[fname], rec)
                            if isinstance(raw_ref, str) and "," in raw_ref:
                                _, oid_str = raw_ref.split(",", 1)
                                incoming.append(
                                    {
                                        "src_model": src_model,
                                        "src_id": rec.id,
                                        "field": fname,
                                        "ftype": "reference",
                                        "target_model": target_model,
                                        "target_old_id": int(oid_str),
                                    }
                                )
                except Exception as exc:
                    _logger.debug("Odoo Time Machine incoming scan skipped %s.%s: %s", src_model, fname, exc)
        return incoming

    @api.model
    def _collect_chatter_and_attachments(self, root_rec, cfg):
        """Collect mail.message, mail.followers, and ir.attachment (Odoo 20 raw binary)."""
        messages = []
        followers = []
        attachments = []

        if cfg.get("track_chatter", True) and "mail.message" in self.env:
            msgs = self.env["mail.message"].sudo().search(
                [
                    ("model", "=", root_rec._name),
                    ("res_id", "=", root_rec.id),
                    ("message_type", "in", ("comment", "notification", "email", "email_outgoing")),
                ],
                order="id asc",
            )
            for msg in msgs:
                messages.append(
                    {
                        "body": msg.body or "",
                        "subject": msg.subject or False,
                        "message_type": msg.message_type or "comment",
                        "subtype_id": msg.subtype_id.id if msg.subtype_id else False,
                        "author_id": msg.author_id.id if msg.author_id else False,
                        "date": msg.date.isoformat() if msg.date else False,
                    }
                )
            fols = self.env["mail.followers"].sudo().search(
                [("res_model", "=", root_rec._name), ("res_id", "=", root_rec.id)]
            )
            for fol in fols:
                if fol.partner_id:
                    followers.append(fol.partner_id.id)

        if cfg.get("track_attachments", True) and "ir.attachment" in self.env:
            atts = self.env["ir.attachment"].sudo().search(
                [("res_model", "=", root_rec._name), ("res_id", "=", root_rec.id)]
            )
            for att in atts:
                raw_bytes = _safe_read_binary_bytes(att.raw)
                attachments.append(
                    {
                        "name": att.name,
                        "mimetype": att.mimetype or "application/octet-stream",
                        "type": att.type or "binary",
                        "url": att.url or False,
                        "raw_b64": base64.b64encode(raw_bytes).decode("ascii") if raw_bytes else False,
                    }
                )

        return messages, followers, attachments

    @api.model
    def capture_before_unlink(self, records, cfg, commit):
        """Capture full pre-ON DELETE CASCADE subgraphs + incoming references BEFORE PostgreSQL deletes/nulls them."""
        snapshots = self.browse()
        cr = self.env.cr
        captured = getattr(cr, "_rewind_captured", None)
        if captured is None or getattr(cr, "_rewind_captured_commit", None) != commit.id:
            captured = set()
            cr._rewind_captured = captured
            cr._rewind_captured_commit = commit.id
        for rec in records:
            if (rec._name, rec.id) in captured:
                continue
            visited = {(rec._name, rec.id)}
            root_node = self._snapshot_single_record(rec)
            children_nodes = (
                self._collect_cascade_children(rec, visited)
                if cfg.get("track_children", True)
                else []
            )
            incoming_refs = self._collect_incoming_references(visited)
            messages, followers, attachments = self._collect_chatter_and_attachments(rec, cfg)
            subgraph = {
                "root": root_node,
                "children": children_nodes,
                "incoming_refs": incoming_refs,
                "messages": messages,
                "followers": followers,
                "attachments": attachments,
            }
            captured.update(visited)
            snap = self.sudo().with_context(rewind_skip_tracking=True).create(
                {
                    "commit_id": commit.id,
                    "root_model": rec._name,
                    "root_res_id": rec.id,
                    "root_name": root_node["display_name"],
                    "child_count": len(children_nodes),
                    "incoming_ref_count": len(incoming_refs),
                    "chatter_count": len(messages),
                    "attachment_count": len(attachments),
                    "subgraph_json": json.dumps(subgraph, default=str),
                }
            )
            snapshots |= snap
        return snapshots

    @api.model
    def _repair_incoming_references(self, incoming_refs, id_remap):
        """Safely reconnect incoming Many2one (SET NULL), Many2many, and Reference links
        to the newly restored IDs without overwriting newer manual reassignments."""
        repaired = 0
        for ref in incoming_refs or []:
            src_model = ref.get("src_model")
            src_id = ref.get("src_id")
            fname = ref.get("field")
            ftype = ref.get("ftype")
            new_id = id_remap.get((ref.get("target_model"), ref.get("target_old_id")))
            if not new_id or not src_model or src_model not in self.env:
                continue
            # Also follow identity lineage if the referencing record itself was deleted & restored!
            live_src_id = self.env["rewind.identity.map"].resolve_current_id(src_model, src_id)
            src_rec = self.env[src_model].sudo().with_context(
                active_test=False, rewind_skip_tracking=True, mail_notrack=True, tracking_disable=True
            ).browse(live_src_id)
            if not src_rec.exists() or fname not in src_rec._fields:
                continue
            try:
                if ftype == "many2one":
                    # Never overwrite if someone reassigned the record to another target in the meantime!
                    if not src_rec[fname]:
                        src_rec.write({fname: new_id})
                        repaired += 1
                elif ftype == "many2many":
                    if new_id not in src_rec[fname].ids:
                        src_rec.write({fname: [Command.link(new_id)]})
                        repaired += 1
                elif ftype == "reference":
                    expected_old = f"{ref['target_model']},{ref['target_old_id']}"
                    raw_curr = src_rec._fields[fname].convert_to_read(src_rec[fname], src_rec)
                    if not raw_curr or raw_curr == expected_old:
                        src_rec.write({fname: f"{ref['target_model']},{new_id}"})
                        repaired += 1
            except Exception as exc:
                _logger.warning("Odoo Time Machine incoming reference repair skipped on %s,%s.%s: %s", src_model, live_src_id, fname, exc)
        return repaired

    def action_restore_snapshot(self):
        """Restore the full relational subgraph (parent + cascade children + incoming
        references + chatter + attachments) while strictly enforcing the calling user's
        ACLs & multi-company permissions on every target model.
        """
        self.ensure_one()
        # 1. Verify caller has Odoo Time Machine Restorer access & multi-company access to this snapshot
        self.check_access("write")

        if self.state == "restored" and self.restored_res_id:
            if self.root_model in self.env and self.env[self.root_model].sudo().browse(self.restored_res_id).exists():
                raise UserError(
                    _("This snapshot was already restored as %s (ID %s).", self.root_model, self.restored_res_id)
                )

        subgraph = json.loads(self.subgraph_json or "{}")
        root_node = subgraph.get("root")
        if not root_node:
            raise UserError(_("Snapshot payload is empty or corrupted."))

        # 2. Anti-Privilege-Escalation Check: verify caller has CREATE access on root + all child models!
        models_to_create = {root_node["model"]} | {c["model"] for c in subgraph.get("children", [])}
        for mname in sorted(models_to_create):
            if mname not in self.env:
                raise UserError(_("Model %s is no longer installed.", mname))
            self.env[mname].check_access("create")

        restore_commit = self.env["rewind.commit"].start_new_commit(
            label=f"Recycle Bin Restore: {self.root_name}",
            origin="revert",
            reverts_commit_id=self.commit_id.id,
        )

        id_remap = {}

        def _recreate_node(node):
            mname = node["model"]
            # Execute create with calling user's environment (NO .sudo() bypass!) to enforce record rules / multi-company
            target_model = self.env[mname].with_context(
                rewind_skip_tracking=True, mail_notrack=True, tracking_disable=True
            )
            vals = {}
            forbidden = {"stock.move": {"product_qty"}, "stock.move.line": {"quantity_product_uom"}}.get(mname, ())
            for fname, payload in node.get("fields", {}).items():
                if fname in forbidden:
                    continue
                field_obj = target_model._fields.get(fname)
                if not field_obj or not field_obj.store:
                    continue
                vals[fname] = _deserialize_field_from_snapshot(self.env, fname, field_obj, payload, id_remap)
            inv_field = node.get("inverse_field")
            if inv_field and node.get("parent_model") and node.get("parent_old_id"):
                mapped_parent = id_remap.get((node["parent_model"], node["parent_old_id"]))
                if mapped_parent:
                    vals[inv_field] = mapped_parent

            new_rec = target_model.create(vals)
            id_remap[(mname, node["old_id"])] = new_rec.id
            self.env["rewind.identity.map"].register_mapping(
                mname, node["old_id"], new_rec.id, commit_id=restore_commit.id
            )
            parent_model = node.get("parent_model") or False
            parent_res_id = id_remap.get((parent_model, node.get("parent_old_id")), False) if parent_model else False
            self.env["rewind.change"].sudo().with_context(rewind_skip_tracking=True).create(
                {
                    "commit_id": restore_commit.id,
                    "model_name": mname,
                    "res_id": new_rec.id,
                    "display_name_snapshot": new_rec.display_name or node.get("display_name"),
                    "parent_model": parent_model,
                    "parent_res_id": parent_res_id,
                    "operation": "create",
                    "changes_json": json.dumps(
                        {"_restored_from_id": {"old": node["old_id"], "new": new_rec.id, "string": "Restored From ID"}}
                    ),
                }
            )
            return new_rec

        # 3. Restore root record + cascade children in topological order
        new_root = _recreate_node(root_node)
        for child_node in subgraph.get("children", []):
            _recreate_node(child_node)

        # 4. Repair incoming references (SET NULL Many2one, Many2many, Reference fields)
        repaired_count = self._repair_incoming_references(subgraph.get("incoming_refs", []), id_remap)

        # 5. Restore chatter messages & followers
        if "mail.message" in self.env:
            for msg in subgraph.get("messages", []):
                msg_vals = {
                    "model": self.root_model,
                    "res_id": new_root.id,
                    "body": msg.get("body") or "",
                    "subject": msg.get("subject") or False,
                    "message_type": msg.get("message_type") or "comment",
                }
                if msg.get("subtype_id") and self.env["mail.message.subtype"].sudo().browse(msg["subtype_id"]).exists():
                    msg_vals["subtype_id"] = msg["subtype_id"]
                if msg.get("author_id") and self.env["res.partner"].sudo().browse(msg["author_id"]).exists():
                    msg_vals["author_id"] = msg["author_id"]
                self.env["mail.message"].sudo().with_context(rewind_skip_tracking=True).create(msg_vals)

        if subgraph.get("followers") and hasattr(new_root, "message_subscribe"):
            valid_partners = self.env["res.partner"].sudo().browse(subgraph["followers"]).exists().ids
            if valid_partners:
                new_root.sudo().with_context(rewind_skip_tracking=True).message_subscribe(partner_ids=valid_partners)

        # 6. Restore attachments (Odoo 20 raw binary)
        if "ir.attachment" in self.env:
            for att in subgraph.get("attachments", []):
                att_vals = {
                    "name": att["name"],
                    "res_model": self.root_model,
                    "res_id": new_root.id,
                    "mimetype": att.get("mimetype") or "application/octet-stream",
                    "type": att.get("type") or "binary",
                    "url": att.get("url") or False,
                }
                if att.get("raw_b64"):
                    att_vals["raw"] = base64.b64decode(att["raw_b64"])
                self.env["ir.attachment"].sudo().with_context(rewind_skip_tracking=True).create(att_vals)

        restore_commit._seal_chain_hash()
        self.sudo().with_context(rewind_skip_tracking=True).write(
            {
                "state": "restored",
                "repaired_ref_count": repaired_count,
                "restored_res_id": new_root.id,
                "restored_commit_id": restore_commit.id,
            }
        )
        return new_root
