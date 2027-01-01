# -*- coding: utf-8 -*-
import json
import logging
import re
import threading
from datetime import datetime, timedelta

import pytz

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.modules import module as odoo_module
from odoo.tools import float_is_zero, float_round, format_amount
from odoo.tools.translate import LazyTranslate

from ..services.hoadon30s import INVOICE_STATUS, Hoadon30sError
from .res_company import PAYMENT_TYPES

_logger = logging.getLogger(__name__)
_lt = LazyTranslate(__name__)

HD30S_STATES = [
    ('none', 'Not sent'),
    ('created', 'Sent, not signed'),
    ('signed', 'Signed'),
    ('sent', 'Sent to tax authority'),
    ('issued', 'Code issued'),
    ('replaced', 'Replaced'),
    ('adjusted', 'Adjusted'),
    ('cancelled', 'Cancelled'),
    ('rejected', 'Rejected by tax authority'),
]
# states where the invoice may still change in Odoo
HD30S_EDITABLE = ('none', 'created', 'cancelled')
# signed on Hoadon30s, whatever the tax authority says next
HD30S_SIGNED = ('signed', 'sent', 'issued')
SUPPORTED_CURRENCIES = ('VND', 'USD')
VN_TZ = 'Asia/Ho_Chi_Minh'
# the status check reads invoices dated yesterday and today, this many at a time
HD30S_CHECK_BATCH = 100
HD30S_CHECK_DAYS = 1
# check answers older than this are removed from the Hoadon30s Log
HD30S_LOG_KEEP_DAYS = 30
# what the invoice chatter says when Hoadon30s moves an invoice on
HD30S_STATE_MESSAGES = {
    'signed': _lt('Hoadon30s: e-invoice signed.'),
    'sent': _lt('Hoadon30s: e-invoice sent to the tax authority.'),
    'issued': _lt('Hoadon30s: the tax authority issued its code.'),
}
# what of the invoice on Hoadon30s is watched: a change there is noted on the invoice
HD30S_WATCHED = [
    ('cus_buyer', _lt('Buyer')),
    ('cus_name', _lt('Company')),
    ('cus_taxCode', _lt('Tax ID')),
    ('cus_address', _lt('Address')),
    ('cus_phone', _lt('Phone')),
    ('cus_email', _lt('Email')),
    ('cus_bank_no', _lt('Bank account')),
    ('cus_bank_name', _lt('Bank')),
    ('total', _lt('Untaxed amount')),
    ('vat_amount', _lt('Tax')),
    ('amount', _lt('Total')),
    ('lines', _lt('Lines')),
]
# history entries of Hoadon30s that Odoo already knows about by itself
HD30S_HISTORY_CREATED = ('tạo mới', 'tao moi')
# states the status check asks Hoadon30s about: they can still move on
HD30S_TO_CHECK = ('created', 'signed', 'sent')
# words in a Hoadon30s error that mean "this invoice is not there any more"
HD30S_GONE_WORDS = ('không tồn tại', 'khong ton tai', 'không tìm thấy', 'khong tim thay',
                    'đã bị xóa', 'đã bị xoá', 'da bi xoa', 'does not exist', 'not exist')


def _num(value, digits):
    """Hoadon30s wants several amounts as strings: no float noise, no trailing zeros."""
    text = ('%.*f' % (digits, float_round(value, precision_digits=digits)))
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return '0' if text in ('-0', '') else text


class AccountMove(models.Model):
    _inherit = 'account.move'

    hd30s_state = fields.Selection(
        HD30S_STATES, string='Hoadon30s Status', default='none', copy=False,
        tracking=True, readonly=True)
    hd30s_id_attr = fields.Char(string='Hoadon30s ID', copy=False, readonly=True)
    hd30s_lookup_code = fields.Char(string='Lookup Code', copy=False, readonly=True)
    hd30s_number = fields.Char(string='E-Invoice Number', copy=False, readonly=True)
    hd30s_serial = fields.Char(string='E-Invoice Serial', copy=False, readonly=True)
    hd30s_code_cqt = fields.Char(string='Tax Authority Code', copy=False, readonly=True)
    hd30s_release_date = fields.Date(string='E-Invoice Date', copy=False, readonly=True)
    hd30s_lookup_url = fields.Char(string='Lookup Website', copy=False, readonly=True)
    hd30s_error = fields.Text(string='Hoadon30s Error', copy=False, readonly=True)
    # last history entry of Hoadon30s seen, and the invoice as Hoadon30s showed it then
    hd30s_history_seen = fields.Char(copy=False, readonly=True)
    hd30s_snapshot = fields.Text(copy=False, readonly=True)
    hd30s_payment_type = fields.Selection(
        PAYMENT_TYPES, string='E-Invoice Payment Method',
        compute='_compute_hd30s_payment_type', store=True, readonly=False, precompute=True)
    hd30s_show = fields.Boolean(compute='_compute_hd30s_show')

    @api.depends('company_id')
    def _compute_hd30s_payment_type(self):
        for move in self:
            if not move.hd30s_payment_type:
                move.hd30s_payment_type = move.company_id.hd30s_payment_type or '3'

    @api.depends('company_id.hd30s_enabled', 'move_type')
    def _compute_hd30s_show(self):
        for move in self:
            move.hd30s_show = move.company_id.hd30s_enabled and move.move_type == 'out_invoice'

    # ------------------------------------------------------------ odoo flow
    def write(self, vals):
        becoming_signed = self.browse()
        if vals.get('hd30s_state') in HD30S_SIGNED:
            becoming_signed = self.filtered(lambda m: m.hd30s_state not in HD30S_SIGNED)
        res = super().write(vals)
        if becoming_signed:
            becoming_signed._hd30s_notify('signed')
        return res

    def _hd30s_notify(self, event):
        """Tell the orders of other modules about this invoice (isd_profile_management:
        signed moves the order to Invoiced, deleted cancels it). A problem there must
        not undo what happened on Hoadon30s."""
        if 'user.profile' not in self.env or not hasattr(self.env['user.profile'], '_on_invoice_event'):
            return
        Orders = self.env['user.profile'].sudo()
        for move in self:
            number = move.hd30s_number
            if number and move.hd30s_serial:
                number = '%s-%s' % (move.hd30s_serial, number)
            try:
                with self.env.cr.savepoint():
                    Orders._on_invoice_event(move, event, invoice_number=number or move.name,
                                             invoice_date=move.hd30s_release_date or move.invoice_date)
            except Exception:
                _logger.exception('isd_invoice: could not update the orders of %s (%s)', move.name, event)

    def _hd30s_remote_deleted(self):
        """The invoice was deleted on Hoadon30s: delete it here too, or cancel it
        when Odoo does not allow deleting it. Returns what was done, as text."""
        self.ensure_one()
        name = self.name
        self._hd30s_notify('deleted')
        self.write({
            'hd30s_state': 'none', 'hd30s_id_attr': False, 'hd30s_lookup_code': False,
            'hd30s_number': False, 'hd30s_serial': False, 'hd30s_code_cqt': False,
            'hd30s_release_date': False, 'hd30s_lookup_url': False, 'hd30s_error': False,
            'hd30s_history_seen': False, 'hd30s_snapshot': False,
        })
        move = self.sudo()
        try:
            with self.env.cr.savepoint():
                if move.state != 'draft':
                    move.button_draft()
                move.unlink()
            _logger.info('isd_invoice: invoice %s deleted after its deletion on Hoadon30s', name)
            return _('Invoice %s deleted.', name)
        except Exception as e:
            _logger.warning('isd_invoice: could not delete invoice %s (%s), cancelling it', name, e)
        if move.state != 'draft':
            move.button_draft()
        move.button_cancel()
        move.message_post(body=_('Deleted on Hoadon30s. Odoo does not allow deleting this invoice, '
                                 'so it was cancelled.'))
        return _('Invoice %s cancelled (Odoo does not allow deleting it).', name)

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        for move in posted.filtered(lambda m: m.move_type == 'out_invoice'
                                    and m.company_id.hd30s_enabled
                                    and m.company_id.hd30s_auto_push
                                    and m.hd30s_state in ('none', 'created')):
            # a Hoadon30s problem must not stop the invoice from being confirmed
            try:
                with self.env.cr.savepoint():
                    move._hd30s_push(sign=move.company_id.hd30s_auto_sign)
            except (UserError, Hoadon30sError) as e:
                move.hd30s_error = str(e)
                move.message_post(body=_('Could not send to Hoadon30s: %s', e))
        return posted

    def button_draft(self):
        self._hd30s_check_editable()
        return super().button_draft()

    def button_cancel(self):
        self._hd30s_check_editable()
        return super().button_cancel()

    def _hd30s_check_editable(self):
        locked = self.filtered(lambda m: m.hd30s_state not in HD30S_EDITABLE)
        if locked:
            raise UserError(_(
                'Invoice %s is already signed on Hoadon30s. Cancel it on Hoadon30s first '
                '(button "Cancel on Hoadon30s"), or issue a replacing / adjusting invoice there.',
                ', '.join(locked.mapped('name'))))

    # -------------------------------------------------------------- buttons
    def action_hd30s_push(self):
        for move in self:
            move._hd30s_push(sign=move.company_id.hd30s_auto_sign)
        return True

    def action_hd30s_sign(self):
        # not sent yet: sent and signed in one go; sent: updated and signed
        for move in self:
            move._hd30s_push(sign=True)
        return True

    def action_hd30s_refresh(self):
        for move in self:
            move._hd30s_sync()
        return True

    def action_hd30s_view(self):
        return self._hd30s_open('view')

    def action_hd30s_pdf(self):
        return self._hd30s_open('pdf-download')

    def action_hd30s_delete(self):
        self.ensure_one()
        if self.hd30s_state != 'created':
            raise UserError(_('Only an invoice that is not signed yet can be deleted on Hoadon30s.'))
        self._hd30s_call(lambda c: c.delete_invoice(self.hd30s_id_attr))
        self.message_post(body=_('Deleted on Hoadon30s (ID %s).', self.hd30s_id_attr))
        self.write({
            'hd30s_state': 'none', 'hd30s_id_attr': False, 'hd30s_lookup_code': False,
            'hd30s_number': False, 'hd30s_serial': False, 'hd30s_code_cqt': False,
            'hd30s_release_date': False, 'hd30s_lookup_url': False, 'hd30s_error': False,
            'hd30s_history_seen': False, 'hd30s_snapshot': False,
        })
        return True

    def action_hd30s_cancel(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Cancel on Hoadon30s'),
            'res_model': 'isd.invoice.hd30s.cancel',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_move_id': self.id},
        }

    # ------------------------------------------------------------ internals
    def _hd30s_call(self, fn):
        self.ensure_one()
        if not self.company_id.hd30s_enabled:
            raise UserError(_('Hoadon30s is not turned on for %s (Settings > Invoicing).',
                              self.company_id.name))
        try:
            return fn(self.company_id._hd30s_client())
        except Hoadon30sError as e:
            raise UserError(_('Hoadon30s: %s', e)) from e

    def _hd30s_check_credit(self):
        """With Credit (by ISD) installed and a price on sending: refuse before calling
        Hoadon30s when there is not enough credit. Charging happens when the Hoadon30s ID is
        written back; failing only then would leave the invoice on Hoadon30s while Odoo
        forgets its ID, and the next send would make a second one."""
        if 'isd.credit.rule' not in self.env or not hasattr(self.env['isd.credit.rule'], '_check_crud'):
            return
        self.env['isd.credit.rule']._check_crud(self, 'write', {
            'hd30s_error': False, 'hd30s_state': 'created',
            'hd30s_id_attr': self.hd30s_id_attr or 'pending',
        })

    def _hd30s_push(self, sign=False):
        """Create the invoice on Hoadon30s, or update it when it is already there.

        Signing goes through the same call with autoSign=1, which signs on the
        Hoadon30s side (remote signing) and sends it to the tax authority.
        """
        self.ensure_one()
        if self.move_type != 'out_invoice':
            raise UserError(_('Only customer invoices go to Hoadon30s.'))
        if self.state != 'posted':
            raise UserError(_('Confirm invoice %s before sending it to Hoadon30s.', self.display_name))
        if self.hd30s_state not in ('none', 'created'):
            raise UserError(_('Invoice %s is already signed on Hoadon30s.', self.name))
        update = bool(self.hd30s_id_attr)
        self._hd30s_check_credit()
        payload = self._hd30s_payload(sign=sign)
        res = self._hd30s_call(lambda c: c.create_invoice(payload))

        vals = {'hd30s_error': False, 'hd30s_state': 'created'}
        if res.get('id_attr'):
            vals['hd30s_id_attr'] = res['id_attr']
        if res.get('lookup_code'):
            vals['hd30s_lookup_code'] = res['lookup_code']
        self.write(vals)
        self.message_post(body=_('Updated on Hoadon30s.') if update else
                          _('Sent to Hoadon30s (ID %s).', self.hd30s_id_attr))

        if sign:
            sign_status = res.get('autoSign')
            if sign_status not in (None, 200, '200'):
                msg = res.get('msgAutoSign') or _('signing failed')
                self.hd30s_error = msg
                self.message_post(body=_('Hoadon30s could not sign: %s', msg))
            else:
                self.message_post(body=_('Signed on Hoadon30s. %s', res.get('msgSendCQT') or ''))
        if self.hd30s_id_attr:
            try:
                # Odoo made this change itself and said so above: only remember it
                self._hd30s_sync(note_changes=False)
            except UserError as e:  # the invoice is there; the status can be fetched later
                _logger.warning('Hoadon30s sync after push failed for %s: %s', self.name, e)
        if sign and self.hd30s_state == 'created' and not self.hd30s_error:
            self.hd30s_error = _('Hoadon30s still shows this invoice as not signed. '
                                 'Check that remote signing is set up on Hoadon30s.')
        if not update:
            self._hd30s_send_accountant_mail()
        return res

    # ------------------------------------------------------- accountant mail
    def _hd30s_mail_template(self):
        """The marketing template chosen in Settings, if isd_marketing_template is there."""
        self.ensure_one()
        company = self.company_id.sudo()
        if 'marketing.template' not in self.env or not company.hd30s_mail_template_ref:
            return None
        template = self.env['marketing.template'].sudo().browse(company.hd30s_mail_template_ref).exists()
        return template or None

    def _hd30s_mail_links(self):
        """Links to the e-invoice on Hoadon30s (view, PDF); empty when it gives none."""
        self.ensure_one()
        try:
            view = self._hd30s_open('view')['url']
            return view, view[:-len('view')] + 'pdf-download'
        except Exception as e:
            _logger.info('isd_invoice: no Hoadon30s link for %s yet (%s)', self.name, e)
            return '', ''

    def _hd30s_mail_variables(self):
        """Values given to the marketing template, all plain text: use them as
        {{ invoice_number }}, {{ customer_name }}, ... (company.name and
        recipient.email are added by isd_marketing_template)."""
        self.ensure_one()
        tz_name = self.env['ir.config_parameter'].sudo().get_param('isd_invoice.hd30s_check_tz') or VN_TZ
        currency = self.currency_id
        partner = self.partner_id
        commercial = partner.commercial_partner_id
        state_names = dict(HD30S_STATES)
        view_url, pdf_url = self._hd30s_mail_links()
        base = (self.env['ir.config_parameter'].sudo().get_param('web.base.url') or '').rstrip('/')

        def day(value):
            return value.strftime('%d/%m/%Y') if value else ''

        def money(value):
            return format_amount(self.env, value, currency)

        sent_at = fields.Datetime.now()
        try:
            sent_at = pytz.utc.localize(sent_at).astimezone(pytz.timezone(tz_name))
        except pytz.UnknownTimeZoneError:
            pass
        e_number = self.hd30s_number or ''
        return {
            'invoice_number': self.name or '',
            'invoice_date': day(self.invoice_date),
            'invoice_due_date': day(self.invoice_date_due),
            'invoice_origin': self.invoice_origin or '',
            'invoice_url': '%s/odoo/action-account.action_move_out_invoice_type/%s' % (base, self.id),
            'customer_name': commercial.name or partner.name or '',
            'customer_contact': partner.name or '',
            'customer_vat': commercial.vat or '',
            'customer_email': partner.email or commercial.email or '',
            'customer_phone': partner.phone or commercial.phone or '',
            'customer_address': ', '.join(filter(None, [commercial.street, commercial.street2, commercial.city,
                                                        commercial.state_id.name, commercial.country_id.name])),
            'amount_untaxed': money(self.amount_untaxed),
            'amount_tax': money(self.amount_tax),
            'amount_total': money(self.amount_total),
            'amount_total_raw': str(self.amount_total),
            'currency': currency.name or '',
            'e_invoice_id': self.hd30s_id_attr or '',
            'e_invoice_status': state_names.get(self.hd30s_state, '') or '',
            'e_invoice_serial': self.hd30s_serial or '',
            'e_invoice_no': e_number,
            'e_invoice_number': '%s-%s' % (self.hd30s_serial, e_number) if self.hd30s_serial and e_number
                                else e_number,
            'e_invoice_date': day(self.hd30s_release_date),
            'tax_authority_code': self.hd30s_code_cqt or '',
            'lookup_code': self.hd30s_lookup_code or '',
            'lookup_website': self.hd30s_lookup_url or '',
            'view_url': view_url,
            'pdf_url': pdf_url,
            'sent_at': sent_at.strftime('%d/%m/%Y %H:%M'),
            'company_name': self.company_id.name or '',
            'company_vat': self.company_id.vat or '',
        }

    def _hd30s_send_accountant_mail(self):
        """Email the accountant that this invoice is now on Hoadon30s.
        Never stops the sending: a problem is only noted on the invoice."""
        self.ensure_one()
        company = self.company_id.sudo()
        if not company.hd30s_mail_auto:
            return False
        emails = [e.strip() for e in (company.hd30s_mail_to or '').replace(';', ',').split(',') if e.strip()]
        template = self._hd30s_mail_template()
        if not emails or not template:
            _logger.warning('isd_invoice: accountant email for %s skipped: %s', self.name,
                            'no address' if not emails else 'no template (is isd_marketing_template installed?)')
            return False
        try:
            variables = self._hd30s_mail_variables()
            for email in emails:
                template.with_context(render_tz=self.env['ir.config_parameter'].sudo().get_param(
                    'isd_invoice.hd30s_check_tz') or VN_TZ).send_email_via_api(email, variables)
        except Exception as e:
            _logger.exception('isd_invoice: accountant email for %s failed', self.name)
            self.message_post(body=_('Could not email the accountant: %s', e))
            return False
        _logger.info('isd_invoice: accountant email for %s sent to %s', self.name, ', '.join(emails))
        self.message_post(body=_('Emailed the accountant (%s).', ', '.join(emails)))
        return True

    def _hd30s_sync(self, note_changes=True):
        """Read the invoice back from Hoadon30s and update it here.
        note_changes: say in the chatter what moved there since the last read
        (new status, new history entries such as an update made on the
        website, and which watched values changed)."""
        self.ensure_one()
        if not self.hd30s_id_attr:
            raise UserError(_('Invoice %s has not been sent to Hoadon30s yet.', self.name))
        res = self._hd30s_call(lambda c: c.sync_invoice(self.hd30s_id_attr))
        data = res.get('data') or {}
        vals = {}
        status = res.get('statusInv')
        if status is not None:
            try:
                vals['hd30s_state'] = INVOICE_STATUS.get(int(status), self.hd30s_state)
            except (TypeError, ValueError):
                pass
        for key, field in (('no', 'hd30s_number'), ('serial', 'hd30s_serial'),
                           ('code_cqt', 'hd30s_code_cqt'), ('lookup_code', 'hd30s_lookup_code'),
                           ('domain_lookup', 'hd30s_lookup_url')):
            if data.get(key):
                vals[field] = str(data[key])
        if data.get('date_release'):
            vals['hd30s_release_date'] = str(data['date_release'])[:10]
        if vals.get('hd30s_state') in ('signed', 'sent', 'issued'):
            vals['hd30s_error'] = False

        history = self._hd30s_new_history(data.get('history'))
        snapshot = self._hd30s_snapshot(data)
        old_snapshot = self._hd30s_load_snapshot()
        if history:
            vals['hd30s_history_seen'] = max(h['created'] for h in history)
        if snapshot is not None:
            vals['hd30s_snapshot'] = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)

        before = self.hd30s_state
        self.write(vals)
        if not note_changes:
            return res
        lines = []
        if self.hd30s_state != before and self.hd30s_state in HD30S_STATE_MESSAGES:
            lines += self._hd30s_state_lines()
        lines += [self._hd30s_history_line(h) for h in history
                  if not (not old_snapshot and self._hd30s_is_creation(h))]
        lines += self._hd30s_diff_lines(old_snapshot, snapshot)
        if lines:
            if not history and self.hd30s_state == before:
                lines.insert(0, _('Hoadon30s: the invoice was changed there.'))
            self.message_post(body=Markup('<br/>').join(lines))
        return res

    def _hd30s_state_lines(self):
        """Signed, sent to the tax authority or code issued, with the number and codes."""
        self.ensure_one()
        lines = [str(HD30S_STATE_MESSAGES[self.hd30s_state])]
        if self.hd30s_number:
            lines.append(_('E-invoice number: %s', '%s-%s' % (self.hd30s_serial, self.hd30s_number)
                           if self.hd30s_serial else self.hd30s_number))
        if self.hd30s_code_cqt:
            lines.append(_('Tax authority code: %s', self.hd30s_code_cqt))
        if self.hd30s_lookup_code:
            lines.append(_('Lookup code: %s', self.hd30s_lookup_code))
        return lines

    def _hd30s_post_state_message(self):
        self.ensure_one()
        self.message_post(body=Markup('<br/>').join(self._hd30s_state_lines()))

    # --------------------------------------------------- changes on Hoadon30s
    def _hd30s_new_history(self, history):
        """History entries of Hoadon30s newer than the last one seen, oldest first.
        Their time is a plain text such as 2026-12-26T20:42:19 (Viet Nam time),
        so they compare as text."""
        self.ensure_one()
        seen = self.hd30s_history_seen or ''
        entries = [h for h in (history or []) if isinstance(h, dict) and h.get('created')]
        return sorted((h for h in entries if str(h['created']) > seen), key=lambda h: str(h['created']))

    @api.model
    def _hd30s_is_creation(self, entry):
        title = (entry.get('title') or '').lower()
        return any(word in title for word in HD30S_HISTORY_CREATED)

    @api.model
    def _hd30s_history_line(self, entry):
        when = str(entry.get('created') or '')
        try:
            when = datetime.strptime(when[:19], '%Y-%m-%dT%H:%M:%S').strftime('%d/%m/%Y %H:%M')
        except ValueError:
            pass
        who = entry.get('username')
        return _('Hoadon30s: %(what)s (%(when)s%(who)s)', what=entry.get('title') or entry.get('description'),
                 when=when, who=(', %s' % who) if who else '')

    @api.model
    def _hd30s_snapshot(self, data):
        """The watched values of the invoice as Hoadon30s shows it, as text;
        None when the answer carries no invoice content."""
        inv = data.get('list_invoice')
        if not isinstance(inv, dict):
            return None
        customer = inv.get('customer') or {}
        snap = {}
        for key, _label in HD30S_WATCHED:
            if key == 'lines':
                value = '; '.join('%s x %s = %s' % (d.get('name'), d.get('quantity'), d.get('amount'))
                                  for d in (inv.get('detail') or []) if isinstance(d, dict))
            elif key.startswith('cus_'):
                value = customer.get(key)
            else:
                value = inv.get(key)
            snap[key] = '' if value is None else str(value)
        return snap

    def _hd30s_load_snapshot(self):
        try:
            return json.loads(self.hd30s_snapshot) if self.hd30s_snapshot else None
        except ValueError:
            return None

    @api.model
    def _hd30s_diff_lines(self, old, new):
        if not old or not new:
            return []
        return [_('%(what)s: %(old)s → %(new)s', what=label, old=old.get(key) or '-', new=new.get(key) or '-')
                for key, label in HD30S_WATCHED if (old.get(key) or '') != (new.get(key) or '')]

    # ---------------------------------------------------------- status check
    @api.model
    def _hd30s_says_gone(self, message):
        """Does this Hoadon30s error say the invoice no longer exists there?
        Only clear words count: a network or login problem must never delete anything."""
        text = (message or '').lower()
        return any(word in text for word in HD30S_GONE_WORDS)

    @api.model
    def _hd30s_today(self):
        """Today on the clock of the check (Viet Nam unless set otherwise)."""
        tz_name = self.env['ir.config_parameter'].sudo().get_param('isd_invoice.hd30s_check_tz') or VN_TZ
        try:
            tz = pytz.timezone(tz_name)
        except pytz.UnknownTimeZoneError:
            tz = pytz.timezone(VN_TZ)
        return datetime.now(pytz.utc).astimezone(tz).date()

    @api.model
    def _hd30s_check_domain(self, company):
        """Invoices of yesterday and today that may still move on Hoadon30s.
        Older ones are left alone (an e-invoice left that long is not valid any
        more) and final ones (code issued, cancelled...) are never asked again."""
        since = self._hd30s_today() - timedelta(days=HD30S_CHECK_DAYS)
        return [
            ('company_id', '=', company.id),
            ('move_type', '=', 'out_invoice'),
            ('hd30s_id_attr', '!=', False),
            ('hd30s_state', 'in', HD30S_TO_CHECK),
            ('invoice_date', '>=', since),
        ]

    @api.model
    def _hd30s_check_status(self, companies=None, trigger='Daily check', commit=False):
        """Ask Hoadon30s for the status of the invoices of yesterday and today
        that may still change, HD30S_CHECK_BATCH at a time until none is left.
        Signed there: the invoice is updated (and its order moves to Invoiced).
        Deleted there (only possible while not signed): deleted here, order cancelled.
        Anything else that goes wrong is logged and tried again next time.
        Each answer of Hoadon30s is kept in the Hoadon30s Log.
        commit: save after each batch (the daily job), so a long run keeps its work.
        Keeps the result on each company; returns {'note': text, 'failed': count}."""
        if companies is None:
            companies = self.env['res.company'].sudo().search([('hd30s_enabled', '=', True)])
        companies = companies.filtered('hd30s_enabled')
        # never inside tests: their cursor cannot be committed
        commit = commit and not (getattr(threading.current_thread(), 'testing', False)
                                 or odoo_module.current_test)
        Log = self.env['isd.invoice.hd30s.callback']
        state_names = dict(HD30S_STATES)
        notes, failed = [], 0
        for company in companies:
            Moves = self.sudo().with_company(company)
            domain = Moves._hd30s_check_domain(company)
            counts = {'checked': 0, 'signed': 0, 'deleted': 0, 'failed': 0}
            lines = []
            last_id = 0
            _logger.info('isd_invoice: status check for %s (%s), %s invoice(s)', company.name, trigger,
                         Moves.search_count(domain))
            while True:
                batch = Moves.search(domain + [('id', '>', last_id)], order='id', limit=HD30S_CHECK_BATCH)
                if not batch:
                    break
                last_id = batch[-1].id
                for move in batch:
                    self._hd30s_check_one(move, company, trigger, counts, lines, Log, state_names)
                _logger.info('isd_invoice: status check for %s: batch of %s done', company.name, len(batch))
                if commit:
                    self.env.cr.commit()
            summary = _('%(checked)s checked, %(signed)s newly signed, %(deleted)s deleted, '
                        '%(failed)s could not be checked.', **counts)
            note = '\n'.join([summary] + lines)
            company.sudo().write({'hd30s_last_check': fields.Datetime.now(),
                                  'hd30s_last_check_note': note})
            _logger.info('isd_invoice: status check for %s done: %s', company.name, summary)
            notes.append(note if len(companies) == 1 else '%s: %s' % (company.name, note))
            failed += counts['failed']
        return {'note': '\n\n'.join(notes), 'failed': failed}

    @api.model
    def _hd30s_check_one(self, move, company, trigger, counts, lines, Log, state_names):
        name, before = move.name, move.hd30s_state
        last_message = move._hd30s_last_message_id()
        counts['checked'] += 1
        try:
            with self.env.cr.savepoint():
                answer = move._hd30s_sync()
        except (UserError, Hoadon30sError) as e:
            message = str(e)
            if before == 'created' and self._hd30s_says_gone(message):
                try:
                    with self.env.cr.savepoint():
                        done = move._hd30s_remote_deleted()
                    counts['deleted'] += 1
                    lines.append(_('%(name)s: gone from Hoadon30s (%(why)s). %(done)s',
                                   name=name, why=message, done=done))
                    Log._log_check(company, trigger, name, message, 'deleted', done)
                    return
                except Exception as e2:
                    message = '%s / %s' % (message, e2)
            counts['failed'] += 1
            lines.append(_('%(name)s: could not check: %(why)s', name=name, why=message))
            _logger.warning('isd_invoice: status check of %s failed: %s', name, message)
            move.hd30s_error = message
            Log._log_check(company, trigger, name, message, 'error', message, move)
            return
        except Exception as e:
            counts['failed'] += 1
            lines.append(_('%(name)s: could not check: %(why)s', name=name, why=e))
            _logger.exception('isd_invoice: status check of %s failed', name)
            Log._log_check(company, trigger, name, str(e), 'error', str(e), move)
            return
        after = move.hd30s_state
        change = _('%(before)s -> %(after)s', before=state_names.get(before), after=state_names.get(after))
        if after != before:
            lines.append('%s: %s' % (name, change))
            if after in HD30S_SIGNED and before not in HD30S_SIGNED:
                counts['signed'] += 1
        if after != before:
            note = change
        elif move._hd30s_last_message_id() > last_message:  # the sync noted a change made there
            note = _('Changed on Hoadon30s, still %s', state_names.get(after))
            lines.append('%s: %s' % (name, note))
        else:
            note = _('No change: %s', state_names.get(after))
        Log._log_check(company, trigger, name, answer, 'synced', note, move)

    def _hd30s_last_message_id(self):
        return self.env['mail.message'].sudo().search(
            [('model', '=', self._name), ('res_id', '=', self.id)], order='id desc', limit=1).id or 0

    @api.model
    def _cron_hd30s_check_status(self):
        self._hd30s_check_status(commit=True)
        self.env['isd.invoice.hd30s.callback']._gc_check_logs(HD30S_LOG_KEEP_DAYS)

    def _hd30s_open(self, suffix):
        self.ensure_one()
        if not self.hd30s_lookup_code:
            raise UserError(_('Invoice %s has no Hoadon30s lookup code yet.', self.name))
        res = self._hd30s_call(lambda c: c.lookup(self.hd30s_lookup_code))
        link = (res.get('hash') or '').strip()
        if not link:
            raise UserError(_('Hoadon30s gave no link for this invoice yet.'))
        if not link.startswith('http'):
            link = self.company_id.hd30s_base_url.rstrip('/') + '/' + link.lstrip('/')
        return {'type': 'ir.actions.act_url', 'url': link.rstrip('/') + '/' + suffix, 'target': 'new'}

    # -------------------------------------------------------------- payload
    @api.model
    def _hd30s_tax_code(self, commercial):
        """Vietnamese tax ID as Hoadon30s takes it: 10 digits, or 10 + 3 for a branch.

        A foreign customer's tax ID is not a Vietnamese MST: the invoice carries the
        company name only. A wrong Vietnamese MST stops here with the customer named,
        instead of Hoadon30s answering "cus_taxCode" alone.
        """
        vat = (commercial.vat or '').strip()
        if not vat:
            return ''
        if commercial.country_id and commercial.country_id.code != 'VN':
            return ''
        code = re.sub(r'[\s.]', '', vat.upper())
        if code.startswith('VN'):
            code = code[2:]
        if not re.fullmatch(r'\d{10}(-?\d{3})?', code):
            raise UserError(_(
                'The Tax ID of customer %(name)s is "%(vat)s", which is not a Vietnamese tax ID. '
                'It needs 10 digits, or 13 for a branch (e.g. 0312345678 or 0312345678-001). '
                'Fix it on the customer, or clear it when the customer has none.',
                name=commercial.display_name, vat=vat))
        return code

    def _hd30s_payload(self, sign=False):
        self.ensure_one()
        company = self.company_id
        currency = self.currency_id
        if currency.name not in SUPPORTED_CURRENCIES:
            raise UserError(_('Hoadon30s only takes invoices in VND or USD, not %s.', currency.name))
        digits = currency.decimal_places
        price_digits = max(digits, self.env['decimal.precision'].precision_get('Product Price'))

        details = []
        vat_codes = set()
        discount_total = 0.0
        has_discount = False
        lines = self.invoice_line_ids.filtered(lambda l: l.display_type == 'product')
        if not lines:
            raise UserError(_('Invoice %s has no product line to send.', self.name))
        for num, line in enumerate(lines, start=1):
            vat_rate, vat_other = line._hd30s_vat()
            vat_codes.add((vat_rate, vat_other))
            subtotal = line.price_subtotal
            vat_amount = line.price_total - line.price_subtotal
            qty = line.quantity
            feature = 1
            if currency.compare_amounts(subtotal, 0) < 0:
                # a negative line is a discount line ("Chiết khấu" on the invoice)
                feature = 3
                has_discount = True
                discount_total += -subtotal
                subtotal, vat_amount = -subtotal, -vat_amount
                qty = abs(qty)
            if qty and line.discount < 100:
                gross = subtotal / (1 - line.discount / 100.0)
                price = gross / qty
            else:
                price = line.price_unit
                gross = price * qty
            line_discount = gross - subtotal if feature == 1 else 0.0
            item = {
                'num': num,
                'name': (line.name or line.product_id.display_name or '').strip(),
                'code': line.product_id.default_code or (line.product_id and str(line.product_id.id)) or 'NA',
                'unit': line.product_uom_id.name or '-',
                'quantity': qty,
                'price': _num(price, price_digits),
                'total': _num(gross, digits),
                'vatRate': vat_rate,
                'vatAmount': _num(vat_amount, digits),
                'amount': _num(subtotal + vat_amount, digits),
                'feature': feature,
            }
            if vat_other is not None:
                item['vatRateOther'] = vat_other
            if feature == 1 and not float_is_zero(line_discount, precision_digits=digits):
                has_discount = True
                discount_total += line_discount
                item['discount'] = int(round(line.discount))
                item['discountAmount'] = _num(line_discount, digits)
            details.append(item)

        if len(vat_codes) > 1 and not company.hd30s_multi_vat:
            raise UserError(_(
                'Invoice %s mixes several VAT rates, but the Hoadon30s serial is set up for one '
                'VAT rate. Use a "several VAT rates" serial (Settings > Invoicing > Hoadon30s) '
                'or split the invoice.', self.name))
        vat_rate, vat_other = sorted(vat_codes, key=lambda c: (c[0], c[1] or 0))[-1]

        partner = self.partner_id
        commercial = partner.commercial_partner_id
        tax_code = self._hd30s_tax_code(commercial)
        address = ', '.join(p.strip() for p in (partner._display_address(without_company=True) or '').split('\n')
                            if p.strip())
        payload = {
            'init_invoice': 'HDGTGT',
            'action': 'update' if self.hd30s_id_attr else 'create',
            'date_export': fields.Date.to_string(self.invoice_date or fields.Date.context_today(self)),
            'order_code': self.name,
            'customer_code': commercial.ref or '',
            'currency': currency.name,
            'exchange_rate': 1 if currency == company.currency_id or not self.amount_total else
            round(abs(self.amount_total_signed / self.amount_total), 2),
            'discount': 1 if has_discount else 0,
            'vat_rate': vat_rate,
            'vat_amount': float_round(self.amount_tax, precision_digits=digits),
            'total': float_round(self.amount_untaxed, precision_digits=digits),
            'amount': float_round(self.amount_total, precision_digits=digits),
            'payment_type': int(self.hd30s_payment_type or company.hd30s_payment_type or 3),
            'cus_address': address[:255],
            'cus_email': (partner.email or commercial.email or '')[:50],
            'cus_phone': (partner.phone or partner.mobile or commercial.phone or '')[:20],
            'detail': details,
            'autoSign': 1 if sign else 0,
        }
        if vat_other is not None:
            payload['vat_rate_other'] = vat_other
        if has_discount:
            payload['discount_amount'] = float_round(discount_total, precision_digits=digits)
        if self.hd30s_id_attr:
            payload['id_attr'] = self.hd30s_id_attr
        else:
            payload['id_partner'] = self.id
        if company.hd30s_serial:
            payload['serial'] = company.hd30s_serial.strip()
        if commercial.is_company or tax_code:
            payload['cus_name'] = commercial.name
            if tax_code:
                payload['cus_taxCode'] = tax_code
            if partner != commercial:
                payload['cus_buyer'] = partner.name
        else:
            payload['cus_buyer'] = partner.name
        return payload


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    def _hd30s_vat(self):
        """(vat_rate, vat_rate_other) of this line; no VAT tax means "not subject" (KCT)."""
        self.ensure_one()
        taxes = self.tax_ids.flatten_taxes_hierarchy()
        if not taxes:
            return -1, None
        if len(taxes) > 1:
            raise UserError(_(
                'Line "%s" has several taxes; a Hoadon30s invoice line takes one VAT rate.',
                self.name or self.product_id.display_name))
        return taxes._hd30s_vat()
