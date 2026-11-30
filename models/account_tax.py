# -*- coding: utf-8 -*-
from odoo import fields, models

HD30S_VAT_CODES = [
    ('auto', 'From the tax rate'),
    ('0', '0%'),
    ('5', '5%'),
    ('8', '8%'),
    ('10', '10%'),
    ('-1', 'Not subject to VAT (KCT)'),
    ('-2', 'Not declared (KKKNT)'),
    ('-3', 'Other rate'),
]
STANDARD_RATES = (0, 5, 8, 10)


class AccountTax(models.Model):
    _inherit = 'account.tax'

    hd30s_vat_code = fields.Selection(
        HD30S_VAT_CODES, string='Hoadon30s VAT Rate', default='auto', required=True,
        help='How this tax is written on a Hoadon30s invoice. "From the tax rate" sends '
             '0, 5, 8 or 10 when the percentage matches, otherwise "Other rate".')

    def _hd30s_vat(self):
        """Return (vat_rate, vat_rate_other) for this tax as Hoadon30s expects."""
        self.ensure_one()
        if self.hd30s_vat_code != 'auto':
            code = int(self.hd30s_vat_code)
            return code, (int(round(self.amount)) if code == -3 else None)
        if self.amount_type == 'percent' and self.amount in STANDARD_RATES:
            return int(self.amount), None
        return -3, int(round(self.amount))
