# -*- coding: utf-8 -*-
import json
from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingHttpCommon

from .test_hoadon30s import POST, FakeHoadon30s


@tagged('post_install', '-at_install')
class TestHoadon30sCallback(AccountTestInvoicingHttpCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data['company']
        cls.company.write({
            'hd30s_enabled': True, 'hd30s_client_id': 'client', 'hd30s_client_secret': 'secret'})
        cls.customer = cls.env['res.partner'].create({'name': 'Khach Le', 'email': 'le@khach.vn'})

    def _invoice(self):
        move = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.customer.id,
            'invoice_date': '2026-12-20',
            'invoice_line_ids': [Command.create({
                'product_id': self.product_a.id, 'quantity': 1, 'price_unit': 100, 'tax_ids': []})],
        })
        move.action_post()
        return move

    def _call(self, data, path=None):
        url = path or self.company.hd30s_callback_url.split('/isd_invoice', 1)[1]
        return self.url_open('/isd_invoice' + url, data=json.dumps(data),
                             headers={'Content-Type': 'application/json'})

    def test_link_and_log(self):
        self.assertFalse(self.company.hd30s_callback_url)
        settings = self.env['res.config.settings'].create({})
        settings.execute()
        url = self.company.hd30s_callback_url
        self.assertIn('/isd_invoice/hd30s/callback/', url)
        # the settings form shows it
        form = self.env['res.config.settings'].onchange({}, [], {'hd30s_callback_url': {}})
        self.assertEqual(form['value']['hd30s_callback_url'], url)

        res = self.url_open('/isd_invoice/hd30s/callback/not-the-right-token-at-all', data='{}',
                            headers={'Content-Type': 'application/json'})
        self.assertEqual(res.status_code, 404)

        res = self._call({'hello': 'world'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {'code': 200, 'message': 'Đã nhận thành công'})
        log = self.env['isd.invoice.hd30s.callback'].search([], limit=1)
        self.assertIn('hello', log.payload)
        self.assertEqual(log.result, 'not_found')

        settings.action_hd30s_new_callback_link()
        self.assertNotEqual(self.company.hd30s_callback_url, url)

    def test_signed_and_deleted(self):
        self.company._hd30s_new_callback_token()
        fake = FakeHoadon30s(status_after_sign=1)
        Callback = self.env['isd.invoice.hd30s.callback']
        with patch(POST, side_effect=fake):
            move = self._invoice()
            move.action_hd30s_push()
            self.assertEqual(move.hd30s_state, 'created')
            fake.status = 1  # signed on the Hoadon30s website
            log = Callback._receive(self.company, 'POST', '1.2.3.4', {},
                                    json.dumps({'id_attr': move.hd30s_id_attr, 'status': 1}), {})
        self.assertEqual(log.result, 'synced', log.note)
        self.assertEqual(move.hd30s_state, 'signed')
        self.assertEqual(log.move_id, move)

        other = self._invoice()
        name = other.name
        log = Callback._receive(self.company, 'POST', '1.2.3.4', {}, '',
                                {'id_partner': str(other.id), 'action': 'delete'})
        self.assertEqual(log.result, 'deleted', log.note)
        self.assertEqual(log.move_name, name)
        self.assertFalse(other.exists() and other.state == 'posted')

    def test_profile_order_follows_the_e_invoice(self):
        if 'user.profile' not in self.env:
            self.skipTest('isd_profile_management is not installed')
        env = self.env(su=True)
        param = env['ir.config_parameter']
        param.set_param('isd_profile_management.pm_enable_invoiced_stage', 'True')
        param.set_param('isd_profile_management.pm_auto_create_invoice', 'True')
        step = env['profile.step'].create({'name': 'Step 1', 'cost': 0.0})
        package = env['profile.management'].create({
            'name': 'Goi', 'state': 'active', 'package_cost': 500.0, 'step_ids': [(6, 0, step.ids)]})
        order = env['user.profile'].create({
            'partner_id': self.customer.id, 'profile_id': package.id, 'locked_cost': 500.0})
        order.write({'state': 'completed'})
        self.assertEqual(order.state, 'receipted')
        move = self.env['account.move'].browse(order.invoice_move_ref)

        fake = FakeHoadon30s()
        with patch(POST, side_effect=fake):
            move.action_hd30s_push()
            fake.status = 3
            self.env['isd.invoice.hd30s.callback']._receive(
                self.company, 'POST', '1.2.3.4', {}, json.dumps({'id_attr': move.hd30s_id_attr}), {})
        self.assertEqual(order.state, 'invoiced')
        self.assertEqual(order.invoice_number, '1C25TAA-0000012')

        # sign on confirm also moves it straight on
        self.company.write({'hd30s_auto_push': True, 'hd30s_auto_sign': True})
        order2 = env['user.profile'].create({
            'partner_id': self.customer.id, 'profile_id': package.id, 'locked_cost': 500.0})
        with patch(POST, side_effect=FakeHoadon30s()):
            order2.write({'state': 'completed'})
        self.assertEqual(order2.state, 'invoiced')

        # deleted on Hoadon30s (an unsigned one)
        self.company.write({'hd30s_auto_push': False, 'hd30s_auto_sign': False})
        order3 = env['user.profile'].create({
            'partner_id': self.customer.id, 'profile_id': package.id, 'locked_cost': 500.0})
        order3.write({'state': 'completed'})
        move3 = self.env['account.move'].browse(order3.invoice_move_ref)
        with patch(POST, side_effect=FakeHoadon30s()):
            move3.action_hd30s_push()
        log = self.env['isd.invoice.hd30s.callback']._receive(
            self.company, 'POST', '1.2.3.4', {},
            json.dumps({'id_attr': move3.hd30s_id_attr, 'message': 'Xóa hóa đơn thành công'}), {})
        self.assertEqual(log.result, 'deleted', log.note)
        self.assertEqual(order3.state, 'cancelled')
        self.assertFalse(order3.invoice_move_ref)
        self.assertFalse(move3.exists() and move3.state == 'posted')
