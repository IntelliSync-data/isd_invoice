# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class Hd30sCancel(models.TransientModel):
    _name = 'isd.invoice.hd30s.cancel'
    _description = 'Cancel an invoice on Hoadon30s'

    move_id = fields.Many2one('account.move', required=True, ondelete='cascade')
    reason = fields.Char(required=True)
    date_cancel = fields.Date(string='Cancel Date', required=True, default=fields.Date.context_today)
    send_mail = fields.Boolean(string='Email the Customer')
    cus_email = fields.Char(string='Customer Email', compute='_compute_cus_email', store=True, readonly=False)

    @api.depends('move_id')
    def _compute_cus_email(self):
        for wiz in self:
            wiz.cus_email = wiz.move_id.partner_id.email or wiz.move_id.partner_id.commercial_partner_id.email

    def action_confirm(self):
        self.ensure_one()
        move = self.move_id
        if not move.hd30s_id_attr:
            raise UserError(_('Invoice %s has not been sent to Hoadon30s.', move.name))
        payload = {
            'id_attr': move.hd30s_id_attr,
            'reason': self.reason,
            'date_cancel': fields.Date.to_string(self.date_cancel),
            'send': 1 if self.send_mail else 0,
            'type': 'HDGTGT',
        }
        if self.send_mail:
            if not self.cus_email:
                raise UserError(_('Enter the customer email to send the notice to.'))
            payload['cus_name'] = move.partner_id.commercial_partner_id.name
            payload['cus_email'] = self.cus_email
        res = move._hd30s_call(lambda c: c.cancel_invoice(payload))
        move.hd30s_state = 'cancelled'
        move.message_post(body=_('Cancelled on Hoadon30s: %(reason)s. %(msg)s',
                                 reason=self.reason, msg=res.get('message') or ''))
        try:
            move._hd30s_sync()
        except UserError:
            pass
        return {'type': 'ir.actions.act_window_close'}
