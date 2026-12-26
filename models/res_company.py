# -*- coding: utf-8 -*-
import secrets

from odoo import api, fields, models

from ..services.hoadon30s import DEFAULT_BASE_URL, DEFAULT_SCOPE, Hoadon30sClient

PAYMENT_TYPES = [
    ('1', 'Cash'),
    ('2', 'Bank transfer'),
    ('3', 'Cash / bank transfer'),
    ('4', 'Debt offset'),
    ('5', 'No payment collected'),
    ('6', 'Other'),
]


class ResCompany(models.Model):
    _inherit = 'res.company'

    hd30s_enabled = fields.Boolean(string='Hoadon30s E-Invoice')
    hd30s_base_url = fields.Char(string='Hoadon30s URL', default=DEFAULT_BASE_URL)
    hd30s_client_id = fields.Char(string='Hoadon30s Client ID', groups='base.group_system')
    hd30s_client_secret = fields.Char(string='Hoadon30s Client Secret', groups='base.group_system')
    hd30s_scope = fields.Char(string='Hoadon30s Scope', default=DEFAULT_SCOPE, groups='base.group_system')
    hd30s_serial = fields.Char(
        string='Invoice Serial',
        help='Ký hiệu hóa đơn on Hoadon30s, e.g. 1C25TAA. Leave empty when only one '
             'VAT invoice template is active there.')
    hd30s_multi_vat = fields.Boolean(
        string='Several VAT Rates per Invoice',
        help='Tick when the serial above is a "nhiều dòng thuế" template, so one invoice '
             'may mix lines at 0%, 5%, 8% and 10%.')
    hd30s_payment_type = fields.Selection(PAYMENT_TYPES, string='Default Payment Method', default='3')
    hd30s_auto_push = fields.Boolean(
        string='Send on Confirm',
        help='Send each customer invoice to Hoadon30s as soon as it is confirmed.')
    hd30s_auto_sign = fields.Boolean(
        string='Sign on Send',
        help='Sign right away when sending. Needs remote signing (HSM / ký số từ xa) '
             'set up on Hoadon30s.')
    hd30s_access_token = fields.Char(groups='base.group_system', copy=False)
    hd30s_token_expiry = fields.Float(groups='base.group_system', copy=False)
    # Secret part of the callback link given to Hoadon30s; one per company
    hd30s_callback_token = fields.Char(groups='base.group_system', copy=False)
    hd30s_callback_url = fields.Char(
        string='Callback URL', compute='_compute_hd30s_callback_url',
        help='Paste this link into Hoadon30s so it tells Odoo when an invoice is signed or deleted.')
    # Email to the accountant when an invoice is created on Hoadon30s
    # (needs isd_marketing_template; the template id is kept as a number so
    # this module does not depend on it)
    hd30s_mail_auto = fields.Boolean(
        string='Email the Accountant',
        help='When an invoice is created on Hoadon30s (Send to Hoadon30s, or sent on confirm), '
             'email it to the accountant with a marketing template.')
    hd30s_mail_to = fields.Char(
        string='Accountant Email',
        help='One or more addresses, separated by commas.')
    hd30s_mail_template_ref = fields.Integer(string='Accountant Email Template', copy=False)
    # what the last status check found (daily job or "Check Now")
    hd30s_last_check = fields.Datetime(string='Last Status Check', copy=False, readonly=True)
    hd30s_last_check_note = fields.Text(string='Last Status Check Result', copy=False, readonly=True)

    @api.depends('hd30s_callback_token')
    def _compute_hd30s_callback_url(self):
        base = (self.env['ir.config_parameter'].sudo().get_param('web.base.url') or '').rstrip('/')
        for company in self:
            token = company.sudo().hd30s_callback_token
            company.hd30s_callback_url = token and '%s/isd_invoice/hd30s/callback/%s' % (base, token)

    def _hd30s_new_callback_token(self):
        for company in self.sudo():
            company.hd30s_callback_token = secrets.token_urlsafe(24)

    def _hd30s_client(self):
        self.ensure_one()
        company = self.sudo()

        def store_token(token, expiry):
            company.write({'hd30s_access_token': token, 'hd30s_token_expiry': expiry})

        return Hoadon30sClient(
            company.hd30s_client_id, company.hd30s_client_secret,
            base_url=company.hd30s_base_url, scope=company.hd30s_scope,
            token=company.hd30s_access_token, token_expiry=company.hd30s_token_expiry,
            on_token=store_token,
        )
