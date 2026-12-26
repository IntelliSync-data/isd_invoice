# -*- coding: utf-8 -*-
import json
import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..services.hoadon30s import Hoadon30sError

_logger = logging.getLogger(__name__)

# keys Hoadon30s may use for the invoice, as in its API (the callback is not documented)
ID_ATTR_KEYS = ('id_attr', 'idattr', 'id_attr_invoice')
ID_PARTNER_KEYS = ('id_partner', 'idpartner')
LOOKUP_KEYS = ('lookup_code', 'matracuu', 'ma_tra_cuu', 'lookupcode')
ORDER_KEYS = ('order_code', 'ordercode')
# keys whose text says what happened
EVENT_KEYS = ('action', 'event', 'type', 'status', 'status_name', 'statusname',
              'message', 'msg', 'note', 'description')
DELETE_WORDS = ('delete', 'deleted', 'xóa', 'xoá', 'xoa', 'remove')


def _flatten(data, out=None):
    """Every (key, value) of a JSON-like structure, keys lower case."""
    out = [] if out is None else out
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                _flatten(value, out)
            else:
                out.append((str(key).lower(), value))
    elif isinstance(data, list):
        for item in data:
            _flatten(item, out)
    return out


class Hd30sCallback(models.Model):
    """Hoadon30s log: every call Hoadon30s makes to the callback link, kept as
    received, and every answer of a status check (daily job or Check Now).

    The callback is not in the Hoadon30s API document, so the raw data is kept
    here to see what it sends, and the invoice status is always read back from
    the API (sync-data) instead of trusting the call.
    """
    _name = 'isd.invoice.hd30s.callback'
    _description = 'Hoadon30s Log'
    _order = 'id desc'
    _rec_name = 'id'

    source = fields.Selection([
        ('callback', 'Callback'),
        ('check', 'Status check'),
    ], default='callback', readonly=True, required=True)
    company_id = fields.Many2one('res.company', readonly=True)
    method = fields.Char(readonly=True)
    remote_addr = fields.Char(string='From IP', readonly=True)
    headers = fields.Text(readonly=True)
    payload = fields.Text(string='Data Received', readonly=True)
    move_id = fields.Many2one('account.move', string='Invoice', readonly=True, ondelete='set null')
    move_name = fields.Char(string='Invoice Number', readonly=True,
                            help='Kept when the invoice itself is deleted')
    result = fields.Selection([
        ('received', 'Received'),
        ('synced', 'Status updated'),
        ('deleted', 'Invoice deleted'),
        ('not_found', 'No matching invoice'),
        ('error', 'Error'),
    ], readonly=True, default='received')
    note = fields.Text(readonly=True)

    @api.model
    def _log_check(self, company, trigger, move_name, answer, result, note, move=None):
        """Keep what Hoadon30s answered about one invoice during a status check."""
        if not isinstance(answer, str):
            answer = json.dumps(answer, ensure_ascii=False, indent=1, default=str)
        log = self.sudo().create({
            'source': 'check',
            'company_id': company.id,
            'method': trigger,
            'move_id': move.id if move and move.exists() else False,
            'move_name': move_name,
            'payload': answer,
            'result': result,
            'note': note,
        })
        _logger.info('isd_invoice: Hoadon30s check #%s %s -> %s (%s): %s',
                     log.id, move_name, result, note, answer[:2000])
        return log

    @api.model
    def _gc_check_logs(self, days):
        """Drop status-check lines older than `days`; callbacks are kept."""
        limit = fields.Datetime.subtract(fields.Datetime.now(), days=days)
        old = self.sudo().search([('source', '=', 'check'), ('create_date', '<', limit)])
        if old:
            _logger.info('isd_invoice: removing %s Hoadon30s check log line(s) older than %s days',
                         len(old), days)
            old.unlink()

    # ------------------------------------------------------------ handling
    @api.model
    def _parse(self, raw, form):
        """The data of the call as a dict: JSON body, else form fields."""
        data = {}
        if raw:
            try:
                parsed = json.loads(raw)
                data = parsed if isinstance(parsed, dict) else {'data': parsed}
            except ValueError:
                pass
        if not data and form:
            data = dict(form)
            for key, value in list(data.items()):
                if isinstance(value, str) and value[:1] in '{[':
                    try:
                        data[key] = json.loads(value)
                    except ValueError:
                        pass
        return data

    @api.model
    def _find_move(self, company, data):
        Move = self.env['account.move'].sudo().with_context(active_test=False)
        base = [('company_id', '=', company.id), ('move_type', '=', 'out_invoice')]
        pairs = _flatten(data)

        def values(keys):
            return [str(v).strip() for k, v in pairs if k in keys and v not in (None, '', False)]

        for value in values(ID_ATTR_KEYS):
            move = Move.search(base + [('hd30s_id_attr', '=ilike', value)], limit=1)
            if move:
                return move
        for value in values(ID_PARTNER_KEYS):
            if value.isdigit():
                move = Move.search(base + [('id', '=', int(value))], limit=1)
                if move:
                    return move
        for value in values(LOOKUP_KEYS):
            move = Move.search(base + [('hd30s_lookup_code', '=', value)], limit=1)
            if move:
                return move
        for value in values(ORDER_KEYS):
            move = Move.search(base + [('name', '=', value)], limit=1)
            if move:
                return move
        return Move

    @api.model
    def _says_deleted(self, data):
        for key, value in _flatten(data):
            if key in EVENT_KEYS and isinstance(value, str):
                text = value.lower()
                if any(re.search(r'\b%s' % re.escape(word), text) for word in DELETE_WORDS):
                    return True
        return False

    def _process(self, data):
        """Find the invoice, then delete it or read its status back from Hoadon30s."""
        self.ensure_one()
        move = self._find_move(self.company_id, data)
        if not move:
            self.write({'result': 'not_found',
                        'note': _('No invoice of %s matches this call.', self.company_id.name)})
            return
        self.write({'move_id': move.id, 'move_name': move.name})
        if self._says_deleted(data):
            note = move._hd30s_remote_deleted()
            self.write({'result': 'deleted', 'note': note})
            return
        if not move.hd30s_id_attr:
            self.write({'result': 'error',
                        'note': _('Invoice %s was never sent to Hoadon30s.', move.name)})
            return
        before = move.hd30s_state
        try:
            move._hd30s_sync()
        except (UserError, Hoadon30sError) as e:
            self.write({'result': 'error', 'note': _('Reading the status back failed: %s', e)})
            return
        self.write({'result': 'synced', 'note': _('Hoadon30s status: %(before)s -> %(after)s', before=before,
                                                    after=move.hd30s_state)})

    @api.model
    def _receive(self, company, method, remote_addr, headers, raw, form):
        """Keep the call, then handle it. Never raises: Hoadon30s always gets an answer."""
        log = self.sudo().create({
            'company_id': company.id,
            'method': method,
            'remote_addr': remote_addr,
            'headers': json.dumps(headers, ensure_ascii=False, indent=1),
            'payload': raw or json.dumps(form, ensure_ascii=False, indent=1),
        })
        _logger.info('isd_invoice: Hoadon30s callback #%s for %s (%s from %s): %s',
                     log.id, company.name, method, remote_addr, (raw or str(form))[:2000])
        data = self._parse(raw, form)
        try:
            with self.env.cr.savepoint():
                log.with_company(company)._process(data)
        except Exception as e:
            _logger.exception('isd_invoice: Hoadon30s callback #%s failed', log.id)
            log.write({'result': 'error', 'note': str(e)})
        _logger.info('isd_invoice: Hoadon30s callback #%s -> %s %s (%s)',
                     log.id, log.result, log.move_name or '', log.note or '')
        return log
