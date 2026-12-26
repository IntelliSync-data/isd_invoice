# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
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

    def _sent_invoice(self, fake, id_attr, days_ago=0):
        today = self.env['account.move']._hd30s_today()
        move = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.customer.id,
            'invoice_date': today - timedelta(days=days_ago),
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
        # the chatter says it, with the number
        body = signed.message_ids[:5].mapped('body')
        self.assertTrue(any('e-invoice signed' in b and '1C25TAA-0000012' in b for b in body), body)
        self.assertFalse(gone.exists() and gone.state == 'posted')
        note = self.company.hd30s_last_check_note
        self.assertIn('2 checked, 1 newly signed, 1 deleted, 0 could not be checked.', note)
        self.assertIn(gone_name, note)
        self.assertTrue(self.company.hd30s_last_check)
        # every answer of Hoadon30s is in the log, raw
        Log = self.env['isd.invoice.hd30s.callback']
        log = Log.search([('source', '=', 'check'), ('move_name', '=', signed.name)])
        self.assertEqual(len(log), 1)
        self.assertEqual(log.result, 'synced')
        self.assertEqual(log.move_id, signed)
        self.assertIn('"statusInv": 1', log.payload)
        self.assertIn('Check Now', log.method)
        self.assertIn('Signed', log.note)
        log = Log.search([('source', '=', 'check'), ('move_name', '=', gone_name)])
        self.assertEqual(log.result, 'deleted')
        self.assertIn('không tồn tại', log.payload)
        self.assertEqual(settings.action_hd30s_check_log()['context'], {'search_default_checks': 1})

        # Hoadon30s down: nothing is deleted, the error is kept, tried again next time
        fake.down = True
        with patch(POST, side_effect=fake):
            action = settings.action_hd30s_check_now()
        self.assertEqual(action['params']['type'], 'warning')
        self.assertEqual(signed.hd30s_state, 'signed')
        self.assertIn('Server Error', signed.hd30s_error)
        self.assertIn('1 could not be checked', self.company.hd30s_last_check_note)
        log = Log.search([('source', '=', 'check'), ('move_name', '=', signed.name)], limit=1)
        self.assertEqual(log.result, 'error')
        self.assertIn('Server Error', log.payload)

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

    def test_changes_made_on_hoadon30s(self):
        fake = FakeHoadon30s()
        fake.buyer = 'Khach Le'
        fake.history = [{'index': 1, 'title': 'Đã tạo mới hóa đơn giá trị gia tăng',
                         'created': '2026-12-26T20:39:06', 'username': 'admin'}]
        move = self._sent_invoice(fake, 'c1')
        settings = self.env['res.config.settings'].create({})
        # the push remembered what Hoadon30s shows: nothing to say on the next check
        with patch(POST, side_effect=fake):
            settings.action_hd30s_check_now()
        self.assertEqual(move.hd30s_history_seen, '2026-12-26T20:39:06')
        self.assertFalse(move.message_ids.filtered(lambda m: 'tạo mới' in (m.body or '')))
        log = self.env['isd.invoice.hd30s.callback'].search(
            [('source', '=', 'check'), ('move_id', '=', move.id)], limit=1)
        self.assertIn('No change', log.note)

        # the buyer is renamed on the Hoadon30s website
        fake.buyer = 'Người Tiêu Dùng'
        fake.history.insert(0, {'index': 1, 'title': 'Đã cập nhật hóa đơn giá trị gia tăng',
                                'created': '2026-12-26T20:42:19', 'username': 'admin'})
        with patch(POST, side_effect=fake):
            settings.action_hd30s_check_now()
        body = move.message_ids[:1].body
        self.assertIn('Đã cập nhật hóa đơn giá trị gia tăng', body)
        self.assertIn('26/12/2026 20:42', body)
        self.assertIn('Khach Le → Người Tiêu Dùng', body)
        self.assertEqual(move.hd30s_state, 'created')
        log = self.env['isd.invoice.hd30s.callback'].search(
            [('source', '=', 'check'), ('move_id', '=', move.id)], limit=1)
        self.assertIn('Changed on Hoadon30s', log.note)
        self.assertIn('Changed on Hoadon30s', self.company.hd30s_last_check_note)

        # asked again with nothing new: nothing said twice
        count = len(move.message_ids)
        with patch(POST, side_effect=fake):
            settings.action_hd30s_check_now()
        self.assertEqual(len(move.message_ids), count)

        # an invoice from before this feature: its creation is not repeated, its update is
        move.write({'hd30s_history_seen': False, 'hd30s_snapshot': False})
        with patch(POST, side_effect=fake):
            settings.action_hd30s_check_now()
        body = move.message_ids[:1].body
        self.assertIn('Đã cập nhật', body)
        self.assertNotIn('tạo mới', body)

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

        # sold in the US: 2:00 in New York is 7:00 UTC in December
        Settings.create({'hd30s_check_daily': True, 'hd30s_check_time': 2.0,
                         'hd30s_check_tz': 'America/New_York'}).execute()
        self.assertEqual(cron.nextcall.hour, 7)
        form = Settings.onchange({}, [], {'hd30s_check_tz': {}})
        self.assertEqual(form['value']['hd30s_check_tz'], 'America/New_York')

        Settings.create({'hd30s_check_daily': False, 'hd30s_check_time': 3.5}).execute()
        self.assertFalse(cron.active)

    def test_only_recent_invoices_in_batches(self):
        fake = FakeHoadon30s()
        today = self._sent_invoice(fake, 't0')
        yesterday = self._sent_invoice(fake, 't1', days_ago=1)
        old = self._sent_invoice(fake, 't2', days_ago=2)
        fake.status = 3
        batches = []
        Move = type(self.env['account.move'])
        search = Move.search

        def counting_search(model, domain, *args, **kwargs):
            res = search(model, domain, *args, **kwargs)
            if kwargs.get('limit') == 1 and any(d[0] == 'invoice_date' for d in domain if isinstance(d, tuple)):
                batches.append(len(res))
            return res

        with patch(POST, side_effect=fake), \
                patch('odoo.addons.isd_invoice.models.account_move.HD30S_CHECK_BATCH', 1), \
                patch.object(Move, 'search', counting_search):
            self.env['account.move']._cron_hd30s_check_status()
        self.assertEqual(today.hd30s_state, 'issued')
        self.assertEqual(yesterday.hd30s_state, 'issued')
        self.assertEqual(old.hd30s_state, 'created')  # too old: left alone
        self.assertEqual(batches, [1, 1, 0])  # one at a time until none is left
        self.assertIn('2 checked', self.company.hd30s_last_check_note)

    def test_today_follows_the_time_zone(self):
        Move = self.env['account.move']
        param = self.env['ir.config_parameter'].sudo()
        # 18:00 UTC on 26/12 is already 27/12 in Viet Nam, still 26/12 in New York
        now = datetime(2026, 12, 26, 18, 0)
        with patch('odoo.addons.isd_invoice.models.account_move.datetime') as fake_dt:
            fake_dt.now.side_effect = lambda tz=None: tz.localize(now) if tz else now
            self.assertEqual(str(Move._hd30s_today()), '2026-12-27')
            param.set_param('isd_invoice.hd30s_check_tz', 'America/New_York')
            self.assertEqual(str(Move._hd30s_today()), '2026-12-26')

    def test_accountant_email(self):
        if 'marketing.template' not in self.env:
            self.skipTest('isd_marketing_template is not installed')
        template = self.env['marketing.template'].create({
            'name': 'Invoice for accountant', 'template_type': 'email',
            'subject': 'Hoa don {{ invoice_number }}',
            'content_html': '<p>{{ customer_name }} {{ amount_total }} {{ lookup_code }}</p>'})
        settings = self.env['res.config.settings'].create({
            'hd30s_mail_auto': True, 'hd30s_mail_to': 'ketoan@abc.vn, sep@abc.vn',
            'hd30s_mail_template': str(template.id)})
        settings.execute()
        self.assertEqual(self.company.hd30s_mail_template_ref, template.id)
        form = self.env['res.config.settings'].onchange({}, [], {'hd30s_mail_template': {}})
        self.assertEqual(form['value']['hd30s_mail_template'], str(template.id))

        sent = []
        Template = type(template)

        def fake_send(tpl, email, variables=None):
            sent.append((tpl, email, variables))
            return {'success': True}

        with patch.object(Template, 'send_email_via_api', fake_send):
            move = self._sent_invoice(FakeHoadon30s(), 'm1')
            # an update of the same invoice does not email again
            with patch(POST, side_effect=FakeHoadon30s()):
                move.action_hd30s_push()
        self.assertEqual([e for _t, e, _v in sent], ['ketoan@abc.vn', 'sep@abc.vn'])
        variables = sent[0][2]
        self.assertEqual(variables['invoice_number'], move.name)
        self.assertEqual(variables['customer_name'], 'Khach Le')
        self.assertEqual(variables['lookup_code'], 'TZPIOKTJTNZCZ')
        self.assertEqual(variables['e_invoice_status'], 'Sent, not signed')
        self.assertTrue(variables['view_url'].endswith('/view'))
        self.assertTrue(variables['pdf_url'].endswith('/pdf-download'))
        self.assertEqual(variables['invoice_date'], move.invoice_date.strftime('%d/%m/%Y'))
        for key, value in variables.items():
            self.assertIsInstance(value, str, key)
        self.assertTrue(any('Emailed the accountant' in b for b in move.message_ids.mapped('body')))
        # the real template renders with these values
        self.assertIn('TZPIOKTJTNZCZ', template.render_template(variables))

        # turned off: no email
        sent.clear()
        self.company.hd30s_mail_auto = False
        with patch.object(Template, 'send_email_via_api', fake_send):
            self._sent_invoice(FakeHoadon30s(), 'm2')
        self.assertFalse(sent)
