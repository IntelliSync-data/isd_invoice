# -*- coding: utf-8 -*-
import logging
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.addons.base.models.res_partner import _tz_get
from odoo.exceptions import UserError

from ..services.hoadon30s import Hoadon30sClient, Hoadon30sError

_logger = logging.getLogger(__name__)

CHECK_TIME_PARAM = 'isd_invoice.hd30s_check_time'
CHECK_TZ_PARAM = 'isd_invoice.hd30s_check_tz'
DEFAULT_CHECK_TIME = 2.0  # 2:00 at night
DEFAULT_TZ = 'Asia/Ho_Chi_Minh'

CATEGORY_NAMES = {1: 'VAT', 2: 'Sales', 5: 'Other', 8: 'VAT (cash register)', 9: 'Sales (cash register)'}


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    hd30s_enabled = fields.Boolean(related='company_id.hd30s_enabled', readonly=False)
    hd30s_base_url = fields.Char(related='company_id.hd30s_base_url', readonly=False)
    hd30s_client_id = fields.Char(related='company_id.hd30s_client_id', readonly=False)
    hd30s_client_secret = fields.Char(related='company_id.hd30s_client_secret', readonly=False)
    hd30s_scope = fields.Char(related='company_id.hd30s_scope', readonly=False)
    hd30s_serial = fields.Char(related='company_id.hd30s_serial', readonly=False)
    hd30s_multi_vat = fields.Boolean(related='company_id.hd30s_multi_vat', readonly=False)
    hd30s_payment_type = fields.Selection(related='company_id.hd30s_payment_type', readonly=False)
    hd30s_auto_push = fields.Boolean(related='company_id.hd30s_auto_push', readonly=False)
    hd30s_auto_sign = fields.Boolean(related='company_id.hd30s_auto_sign', readonly=False)
    # A default, not a related: the settings form reads a new record through
    # onchange, which leaves this non-stored compute at False
    hd30s_callback_url = fields.Char(
        string='Callback URL', readonly=True,
        default=lambda self: self.env.company.hd30s_callback_url)
    # Daily status check: one job for the whole database, run at the chosen hour
    hd30s_check_daily = fields.Boolean(
        string='Daily Status Check',
        default=lambda self: bool(self._hd30s_check_cron().active),
        help='Once a day, ask Hoadon30s about every invoice that is not final yet: '
             'a signed one moves its order to Invoiced, a deleted one is deleted here '
             'and its order cancelled.')
    hd30s_check_time = fields.Float(
        string='Check At',
        default=lambda self: self._hd30s_get_check_time(),
        help='Hour of the day the check runs, on the clock of the time zone below.')
    hd30s_check_tz = fields.Selection(
        _tz_get, string='Time Zone',
        default=lambda self: self._hd30s_get_check_tz(),
        help='Clock of the daily check: the hour it runs, what "yesterday" and "today" mean '
             'for the invoices it reads, and the dates in the accountant email.')
    # Accountant email (needs isd_marketing_template)
    hd30s_marketing_installed = fields.Boolean(
        default=lambda self: 'marketing.template' in self.env)
    hd30s_mail_auto = fields.Boolean(related='company_id.hd30s_mail_auto', readonly=False)
    hd30s_mail_to = fields.Char(related='company_id.hd30s_mail_to', readonly=False)
    hd30s_mail_template = fields.Selection(
        selection='_hd30s_mail_template_options', string='Email Template',
        default=lambda self: str(self.env.company.hd30s_mail_template_ref or '') or False)
    hd30s_last_check = fields.Datetime(
        string='Last Check', readonly=True,
        default=lambda self: self.env.company.hd30s_last_check)
    hd30s_last_check_note = fields.Text(
        string='Last Check Result', readonly=True,
        default=lambda self: self.env.company.hd30s_last_check_note)

    def set_values(self):
        super().set_values()
        for settings in self:
            company = settings.company_id.sudo()
            if company.hd30s_enabled and not company.hd30s_callback_token:
                company._hd30s_new_callback_token()
        settings = self[:1]
        if settings and 'hd30s_check_time' in settings._fields:
            hour = min(max(settings.hd30s_check_time or 0.0, 0.0), 23.99)
            params = self.env['ir.config_parameter'].sudo()
            params.set_param(CHECK_TIME_PARAM, str(hour))
            params.set_param(CHECK_TZ_PARAM, settings.hd30s_check_tz or DEFAULT_TZ)
            settings._hd30s_schedule_check(active=settings.hd30s_check_daily)
        for settings in self:
            if 'hd30s_mail_template' in settings._fields:
                settings.company_id.sudo().hd30s_mail_template_ref = int(settings.hd30s_mail_template or 0)

    # ---------------------------------------------------------- status check
    @api.model
    def _hd30s_check_cron(self):
        return self.env.ref('isd_invoice.ir_cron_hd30s_check_status', raise_if_not_found=False) \
            or self.env['ir.cron']

    @api.model
    def _hd30s_mail_template_options(self):
        if 'marketing.template' not in self.env:
            return []
        templates = self.env['marketing.template'].sudo().search([('template_type', '=', 'email')])
        return [(str(t.id), t.name) for t in templates]

    @api.model
    def _hd30s_get_check_tz(self):
        return self.env['ir.config_parameter'].sudo().get_param(CHECK_TZ_PARAM) or DEFAULT_TZ

    @api.model
    def _hd30s_get_check_time(self):
        value = self.env['ir.config_parameter'].sudo().get_param(CHECK_TIME_PARAM)
        try:
            return float(value) if value not in (None, False, '') else DEFAULT_CHECK_TIME
        except ValueError:
            return DEFAULT_CHECK_TIME

    @api.model
    def _hd30s_next_check(self, hour, tz_name=None, now=None):
        """Next time (naive UTC, as Odoo stores it) the clock shows `hour` in tz_name."""
        try:
            tz = pytz.timezone(tz_name or DEFAULT_TZ)
        except pytz.UnknownTimeZoneError:
            tz = pytz.timezone(DEFAULT_TZ)
        now = pytz.utc.localize(now or fields.Datetime.now()).astimezone(tz)
        minutes = int(round(hour * 60))
        at = time(min(minutes // 60, 23), minutes % 60)
        when = tz.localize(datetime.combine(now.date(), at))
        if when <= now:
            when = tz.localize(datetime.combine(now.date() + timedelta(days=1), at))
        return when.astimezone(pytz.utc).replace(tzinfo=None)

    @api.model
    def _hd30s_schedule_check(self, active=None):
        """Point the daily job at the chosen hour (also on install and every upgrade)."""
        cron = self._hd30s_check_cron().sudo()
        if not cron:
            return
        tz_name = self.env['ir.config_parameter'].sudo().get_param(CHECK_TZ_PARAM) or DEFAULT_TZ
        vals = {'nextcall': self._hd30s_next_check(self._hd30s_get_check_time(), tz_name)}
        if active is not None:
            vals['active'] = bool(active)
        cron.write(vals)
        _logger.info('isd_invoice: Hoadon30s status check %s, next run %s UTC',
                     'on' if cron.active else 'off', vals['nextcall'])

    def action_hd30s_check_now(self):
        """Run the status check now for this company and show what it found."""
        self.ensure_one()
        company = self.company_id
        if not company.hd30s_enabled:
            raise UserError(_('Turn on Hoadon30s and save the settings first.'))
        result = self.env['account.move']._hd30s_check_status(
            company.sudo(), trigger='Check Now (%s)' % self.env.user.name)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Hoadon30s status check'),
                'message': result['note'],
                'type': 'warning' if result['failed'] else 'success',
                'sticky': True,
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def action_hd30s_new_callback_link(self):
        """Make a new callback link; the old one stops working at once."""
        self.ensure_one()
        self.company_id._hd30s_new_callback_token()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_hd30s_callback_log(self):
        action = self.env['ir.actions.act_window']._for_xml_id('isd_invoice.action_hd30s_callback')
        action['context'] = {'search_default_callbacks': 1}
        return action

    def action_hd30s_check_log(self):
        action = self.env['ir.actions.act_window']._for_xml_id('isd_invoice.action_hd30s_callback')
        action['context'] = {'search_default_checks': 1}
        return action

    def action_hd30s_test_connection(self):
        """Log in with the values on screen (saved or not) and list the serials."""
        self.ensure_one()
        client = Hoadon30sClient(
            self.hd30s_client_id, self.hd30s_client_secret,
            base_url=self.hd30s_base_url, scope=self.hd30s_scope)
        try:
            client.get_token(force=True)
            serials = client.serials()
        except Hoadon30sError as e:
            raise UserError(_('Hoadon30s connection failed:\n%s', e)) from e
        lines = []
        for s in serials:
            lines.append('%s - %s (%s, %s, %s)' % (
                s.get('seri'), s.get('name') or '',
                CATEGORY_NAMES.get(s.get('category'), s.get('category')),
                _('several VAT rates') if s.get('type') == 2 else _('one VAT rate'),
                _('in use') if s.get('status') == 1 else _('not in use'),
            ))
        message = _('Connected. Serials on Hoadon30s:\n%s', '\n'.join(lines)) if lines \
            else _('Connected, but Hoadon30s lists no invoice serial yet.')
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Hoadon30s'),
                'message': message,
                'type': 'success',
                'sticky': True,
            },
        }
