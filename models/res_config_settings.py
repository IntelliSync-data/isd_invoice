# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError

from ..services.hoadon30s import Hoadon30sClient, Hoadon30sError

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

    def set_values(self):
        super().set_values()
        for settings in self:
            company = settings.company_id.sudo()
            if company.hd30s_enabled and not company.hd30s_callback_token:
                company._hd30s_new_callback_token()

    def action_hd30s_new_callback_link(self):
        """Make a new callback link; the old one stops working at once."""
        self.ensure_one()
        self.company_id._hd30s_new_callback_token()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_hd30s_callback_log(self):
        return self.env['ir.actions.act_window']._for_xml_id('isd_invoice.action_hd30s_callback')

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
