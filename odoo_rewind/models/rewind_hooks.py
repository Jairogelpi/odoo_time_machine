import json
import logging

from odoo import api, models
from odoo.exceptions import AccessError
from odoo.models import BaseModel
from odoo.orm.identifiers import NewId
from odoo.tools.misc import format_date, format_datetime, formatLang

_logger = logging.getLogger(__name__)

_ORIG_CREATE = None
_ORIG_WRITE = None
_ORIG_UNLINK = None
_HOOKS_INSTALLED = False


def field_label(env, model_name, fname, info):
    """Label of a tracked field in the language of whoever is reading the history."""
    field = env[model_name]._fields.get(fname) if model_name in env else None
    return (field and field._description_string(env)) or info.get("string") or fname


def _serialize_delta_value(record, fname, field_obj, sel_map=None):
    """Serialize a field value + human-readable display label for rewind.change."""
    srec = record.sudo()
    val = srec[fname]
    ttype = field_obj.type
    if ttype == "many2one":
        return (val.id if val else False), (val.display_name if val else "")
    if ttype == "many2many":
        return sorted(val.ids), ", ".join(val.mapped("display_name"))
    if ttype == "properties":
        props = field_obj.convert_to_read(val, srec, use_display_name=False) or []
        shown = ", ".join(f"{p.get('string') or p['name']}: {p['value']}" for p in props if p.get("value"))
        return (props or False), shown
    if ttype in ("date", "datetime"):
        iso = val.isoformat() if val else False
        if not val:
            return iso, ""
        return iso, (format_date(record.env, val) if ttype == "date" else format_datetime(record.env, val, dt_format="short"))
    if ttype in ("float", "monetary"):
        # Shown the way the user reads it (1.240,00 €); the raw number is what gets restored
        if ttype == "monetary":
            currency_field = field_obj.get_currency_field(srec)
            currency = srec[currency_field] if currency_field else None
            return val, formatLang(record.env, val or 0.0, currency_obj=currency or None)
        digits = field_obj.get_digits(record.env)
        return val, formatLang(record.env, val or 0.0, digits=digits[1] if digits else 2)
    if ttype == "binary":
        has_data = bool(val)
        return ("<binary>" if has_data else False), ("<binary>" if has_data else "")
    if ttype == "boolean":
        return bool(val), (record.env._("Yes") if val else record.env._("No"))
    if ttype == "selection":
        if sel_map is None:
            sel_map = (
                dict(field_obj._description_selection(record.env))
                if callable(getattr(field_obj, "_description_selection", None))
                else {}
            )
        return (val or False), (sel_map.get(val, val) if val else "")
    return (val if val is not None else False), (str(val) if val not in (None, False) else "")


def _prepare_tracked_field_meta(records, cfg, candidate_fnames=None):
    """Precompute readable tracked field metadata once per batch (critical for 10k+ scale)."""
    cfg_model = records.env["rewind.model.config"]
    fnames = candidate_fnames if candidate_fnames is not None else list(records._fields.keys())
    sample = records[:1]
    has_sample = bool(sample and not isinstance(sample.id, NewId))
    meta = []
    for fname in fnames:
        field_obj = records._fields.get(fname)
        if not field_obj or not cfg_model.is_field_tracked(cfg, fname, field_obj):
            continue
        sel_map = None
        if field_obj.type == "selection" and callable(getattr(field_obj, "_description_selection", None)):
            sel_map = dict(field_obj._description_selection(records.env))
        if has_sample:
            try:
                _serialize_delta_value(sample, fname, field_obj, sel_map=sel_map)
            except AccessError:
                continue
        meta.append((fname, field_obj, field_obj._description_string(records.env) or fname, sel_map))
    return meta


def _resolve_parent_link(record, cfg):
    """Return (parent_model, parent_res_id) if this record belongs to a parent document."""
    parent_fname = cfg.get("parent_field_name")
    if not parent_fname or parent_fname not in record._fields:
        return False, False
    field_obj = record._fields[parent_fname]
    if field_obj.type != "many2one":
        return False, False
    parent = record.sudo()[parent_fname]
    if not parent or isinstance(parent.id, NewId):
        return False, False
    return field_obj.comodel_name, parent.id


def _should_skip(records):
    if not records:
        return True
    if records._name.startswith("rewind.") or records._transient or not records._auto:
        return True
    if records.env.context.get("rewind_skip_tracking"):
        return True
    if records.env.context.get("install_mode") or records.env.context.get("module"):
        return True
    if "rewind.model.config" not in records.env:
        return True
    return False


def _get_cfg_safe(records):
    try:
        return records.env["rewind.model.config"].get_model_config(records._name)
    except Exception:
        return None


def _rewind_create(self, vals_list):
    records = _ORIG_CREATE(self, vals_list)
    if _should_skip(records):
        return records
    cfg = _get_cfg_safe(records)
    if not cfg or not cfg.get("log_create"):
        return records

    try:
        field_meta = _prepare_tracked_field_meta(records, cfg)
        commit = records.env["rewind.commit"].get_or_create_transaction_commit()
        change_model = records.env["rewind.change"].sudo().with_context(rewind_skip_tracking=True)
        batch_vals = []
        srecords = records.sudo()
        for rec in srecords:
            if isinstance(rec.id, NewId):
                continue
            deltas = {}
            for fname, field_obj, fstring, sel_map in field_meta:
                new_val, new_disp = _serialize_delta_value(rec, fname, field_obj, sel_map=sel_map)
                if new_val not in (False, "", [], None):
                    deltas[fname] = {
                        "old": False,
                        "new": new_val,
                        "old_display": "",
                        "new_display": new_disp,
                        "ttype": field_obj.type,
                        "string": fstring,
                    }
            p_model, p_id = _resolve_parent_link(rec, cfg)
            batch_vals.append(
                {
                    "commit_id": commit.id,
                    "model_name": rec._name,
                    "res_id": rec.id,
                    "display_name_snapshot": rec.display_name or f"{rec._name},{rec.id}",
                    "parent_model": p_model,
                    "parent_res_id": p_id,
                    "operation": "create",
                    "changes_json": json.dumps(deltas, default=str),
                }
            )
        if batch_vals:
            change_model.create(batch_vals)
            commit._seal_chain_hash()
            records.env["rewind.alert.rule"].sudo().evaluate_commit(commit)
    except Exception as exc:
        _logger.warning("Odoo Time Machine create tracking failed for %s: %s", self._name, exc)
    return records


def _rewind_write(self, vals):
    if not vals or _should_skip(self):
        return _ORIG_WRITE(self, vals)
    cfg = _get_cfg_safe(self)
    if not cfg or not cfg.get("log_write"):
        return _ORIG_WRITE(self, vals)

    field_meta = _prepare_tracked_field_meta(self, cfg, candidate_fnames=list(vals.keys()))
    if not field_meta:
        return _ORIG_WRITE(self, vals)

    # Vectorized pre-write capture leveraging Odoo recordset batch prefetch
    before_map = {}
    sself = self.sudo()
    for rec in sself:
        if isinstance(rec.id, NewId):
            continue
        before_map[rec.id] = {
            fname: _serialize_delta_value(rec, fname, field_obj, sel_map=sel_map)
            for fname, field_obj, _fstring, sel_map in field_meta
        }

    result = _ORIG_WRITE(self, vals)

    try:
        commit = self.env["rewind.commit"].get_or_create_transaction_commit()
        change_model = self.env["rewind.change"].sudo().with_context(rewind_skip_tracking=True)

        # Single batch query for existing write entries in this commit (zero N+1 queries!)
        existing_entries = change_model.search(
            [
                ("commit_id", "=", commit.id),
                ("model_name", "=", self._name),
                ("res_id", "in", list(before_map.keys())),
                ("operation", "=", "write"),
            ]
        )
        existing_by_id = {e.res_id: e for e in existing_entries}

        batch_new_vals = []
        any_merged = False
        for rec in sself:
            rec_before = before_map.get(rec.id)
            if rec_before is None:
                continue
            deltas = {}
            for fname, field_obj, fstring, sel_map in field_meta:
                old_val, old_disp = rec_before[fname]
                new_val, new_disp = _serialize_delta_value(rec, fname, field_obj, sel_map=sel_map)
                if old_val != new_val:
                    deltas[fname] = {
                        "old": old_val,
                        "new": new_val,
                        "old_display": old_disp,
                        "new_display": new_disp,
                        "ttype": field_obj.type,
                        "string": fstring,
                    }
            if not deltas:
                continue

            existing = existing_by_id.get(rec.id)
            if existing:
                existing.merge_write_delta(deltas)
                any_merged = True
            else:
                p_model, p_id = _resolve_parent_link(rec, cfg)
                batch_new_vals.append(
                    {
                        "commit_id": commit.id,
                        "model_name": rec._name,
                        "res_id": rec.id,
                        "display_name_snapshot": rec.display_name or f"{rec._name},{rec.id}",
                        "parent_model": p_model,
                        "parent_res_id": p_id,
                        "operation": "write",
                        "changes_json": json.dumps(deltas, default=str),
                    }
                )
        if batch_new_vals:
            change_model.create(batch_new_vals)
        if batch_new_vals or any_merged:
            commit._seal_chain_hash()
            self.env["rewind.alert.rule"].sudo().evaluate_commit(commit)
    except Exception as exc:
        _logger.warning("Odoo Time Machine write tracking failed for %s: %s", self._name, exc)
    return result


def _rewind_unlink(self):
    if _should_skip(self):
        return _ORIG_UNLINK(self)
    cfg = _get_cfg_safe(self)
    if not cfg or not cfg.get("log_unlink"):
        return _ORIG_UNLINK(self)

    commit = None
    try:
        commit = self.env["rewind.commit"].get_or_create_transaction_commit()
        # 1. Capture FULL pre-ON DELETE CASCADE subgraphs + incoming references BEFORE PostgreSQL deletes them!
        self.env["rewind.trash.snapshot"].capture_before_unlink(self, cfg, commit)

        # 2. Batch-record unlink change entries
        field_meta = _prepare_tracked_field_meta(self, cfg)
        change_model = self.env["rewind.change"].sudo().with_context(rewind_skip_tracking=True)
        batch_vals = []
        for rec in self.sudo():
            if isinstance(rec.id, NewId):
                continue
            deltas = {}
            for fname, field_obj, fstring, sel_map in field_meta:
                old_val, old_disp = _serialize_delta_value(rec, fname, field_obj, sel_map=sel_map)
                if old_val not in (False, "", [], None):
                    deltas[fname] = {
                        "old": old_val,
                        "new": False,
                        "old_display": old_disp,
                        "new_display": "",
                        "ttype": field_obj.type,
                        "string": fstring,
                    }
            p_model, p_id = _resolve_parent_link(rec, cfg)
            batch_vals.append(
                {
                    "commit_id": commit.id,
                    "model_name": rec._name,
                    "res_id": rec.id,
                    "display_name_snapshot": rec.display_name or f"{rec._name},{rec.id}",
                    "parent_model": p_model,
                    "parent_res_id": p_id,
                    "operation": "unlink",
                    "changes_json": json.dumps(deltas, default=str),
                }
            )
        if batch_vals:
            change_model.create(batch_vals)
    except Exception as exc:
        _logger.warning("Odoo Time Machine pre-unlink capture failed for %s: %s", self._name, exc)

    res = _ORIG_UNLINK(self)

    if commit:
        try:
            commit._seal_chain_hash()
            self.env["rewind.alert.rule"].sudo().evaluate_commit(commit)
        except Exception as exc:
            _logger.warning("Odoo Time Machine post-unlink seal failed for %s: %s", self._name, exc)
    return res


class RewindMailThreadHook(models.AbstractModel):
    """Pre-captures Recycle Bin snapshots BEFORE MailThread.unlink() deletes
    mail.message, mail.followers, and related attachments."""

    _inherit = "mail.thread"

    def unlink(self):
        if not _should_skip(self):
            cfg = _get_cfg_safe(self)
            if cfg and cfg.get("log_unlink"):
                try:
                    commit = self.env["rewind.commit"].get_or_create_transaction_commit()
                    self.env["rewind.trash.snapshot"].capture_before_unlink(self, cfg, commit)
                except Exception as exc:
                    _logger.warning("Odoo Time Machine MailThread pre-unlink snapshot failed for %s: %s", self._name, exc)
        return super().unlink()


class RewindHookInstaller(models.AbstractModel):
    _name = "rewind.hook.installer"
    _description = "Installs Odoo Time Machine ORM tracking hooks on BaseModel"

    def _register_hook(self):
        global _ORIG_CREATE, _ORIG_WRITE, _ORIG_UNLINK, _HOOKS_INSTALLED
        super()._register_hook()
        if not _HOOKS_INSTALLED:
            _ORIG_CREATE = BaseModel.create
            _ORIG_WRITE = BaseModel.write
            _ORIG_UNLINK = BaseModel.unlink
            BaseModel.create = api.model_create_multi(_rewind_create)
            BaseModel.write = _rewind_write
            BaseModel.unlink = _rewind_unlink
            _HOOKS_INSTALLED = True
            _logger.info("Odoo Time Machine ORM tracking hooks installed.")
