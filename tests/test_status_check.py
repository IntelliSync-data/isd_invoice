# -*- coding: utf-8 -*-
from datetime import datetime
from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from .test_hoadon30s import POST, FakeHoadon30s


@tagged('post_install', '-at_install')
class TestHoadon30sStatusCheck(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data['company']
        cls.company.write({
            'hd30s_enabled': True, 'hd30s_client_id': 'client', 'hd30s_client_secret': 'secret'})
        cls.customer = cls.env['res.partner'].create({'name': 'Khach Le', 'email': 'le@khach.vn'})

    def _sent_invoice(self, fake, id_attr):
        move = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.customer.id,
            'invoice_date': '2026-12-20',
            'invoice_line_ids': [Command.create({
                'product_id': self.product_a.id, 'quantity': 1, 'price_unit': 100, 'tax_ids': []})],
        })
        move.action_post()
        with patch(POST, side_effect=fake):
            move.action_hd30s_push()
        move.hd30s_id_attr = id_attr
        self.assertEqual(move.hd30s_state, 'created')
        return move

    def test_check_now(self):
        fake = FakeHoadon30s()
        signed = self._sent_invoice(fake, 'a1')
        gone = self._sent_invoice(fake, 'a2')
        gone_name = gone.name
        settings = self.env['res.config.settings'].create({})

        fake.status = 1  # a1 signed on the website, a2 deleted there
        fake.gone = {'a2'}
        with patch(POST, side_effect=fake):
            action = settings.action_hd30s_check_now()
        self.assertEqual(action['params']['type'], 'success', action['params']['message'])
        self.assertEqual(signed.hd30s_state, 'signed')
        self.assertEqual(signed.hd30s_number, '0000012')
        self.assertFalse(gone.exists() and gone.state == 'posted')
        note = self.company.hd30s_last_check_note
        self.assertIn('2 checked, 1 newly signed, 1 deleted, 0 could not be checked.', note)
        self.assertIn(gone_name, note)
        self.assertTrue(self.company.hd30s_last_check)

        # Hoadon30s down: nothing is deleted, the error is kept, tried again next time
        fake.down = True
        with patch(POST, side_effect=fake):
            action = settings.action_hd30s_check_now()
        self.assertEqual(action['params']['type'], 'warning')
        self.assertEqual(signed.hd30s_state, 'signed')
        self.assertIn('Server Error', signed.hd30s_error)
        self.assertIn('1 could not be checked', self.company.hd30s_last_check_note)

        # a signed invoice is never deleted, whatever Hoadon30s says
        fake.down = False
        fake.gone = {'a1'}
        with patch(POST, side_effect=fake):
            self.env['account.move']._cron_hd30s_check_status()
        self.assertTrue(signed.exists())
        self.assertEqual(signed.state, 'posted')

        # issued invoices are final: not asked about any more
        fake.gone = set()
        fake.status = 3
        with patch(POST, side_effect=fake):
            self.env['account.move']._cron_hd30s_check_status()
        self.assertEqual(signed.hd30s_state, 'issued')
        calls = len(fake.calls)
        with patch(POST, side_effect=fake):
            self.env['account.move']._cron_hd30s_check_status()
        self.assertEqual(len(fake.calls), calls)

    def test_schedule(self):
        Settings = self.env['res.config.settings']
        # 2:00 in Viet Nam is 19:00 UTC the day before
        self.assertEqual(Settings._hd30s_next_check(2.0, 'Asia/Ho_Chi_Minh', now=datetime(2026, 12, 26, 10, 0)),
                         datetime(2026, 12, 26, 19, 0))
        self.assertEqual(Settings._hd30s_next_check(2.0, 'Asia/Ho_Chi_Minh', now=datetime(2026, 12, 26, 20, 0)),
                         datetime(2026, 12, 27, 19, 0))
        self.assertEqual(Settings._hd30s_next_check(14.5, 'Asia/Ho_Chi_Minh', now=datetime(2026, 12, 26, 1, 0)),
                         datetime(2026, 12, 26, 7, 30))

        cron = self.env.ref('isd_invoice.ir_cron_hd30s_check_status')
        self.assertTrue(cron.active)
        form = Settings.onchange({}, [], {'hd30s_check_time': {}, 'hd30s_check_daily': {}})
        self.assertEqual(form['value']['hd30s_check_time'], 2.0)
        self.assertTrue(form['value']['hd30s_check_daily'])

        self.env.user.tz = 'Asia/Ho_Chi_Minh'
        Settings.create({'hd30s_check_daily': True, 'hd30s_check_time': 3.5}).execute()
        self.assertEqual(self.env['ir.config_parameter'].sudo().get_param('isd_invoice.hd30s_check_time'), '3.5')
        nextcall = cron.nextcall
        self.assertEqual((nextcall.hour, nextcall.minute), (20, 30))
        self.assertGreater(nextcall, datetime.now())

        Settings.create({'hd30s_check_daily': False, 'hd30s_check_time': 3.5}).execute()
        self.assertFalse(cron.active)
