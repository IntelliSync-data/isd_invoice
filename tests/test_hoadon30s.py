# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

POST = 'odoo.addons.isd_invoice.services.hoadon30s.requests.post'


class FakeResponse:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code
        self.text = str(data)

    def json(self):
        return self._data


class FakeHoadon30s:
    """Answers like Hoadon30s and keeps every call for the asserts."""

    def __init__(self, sign_ok=True, status_after_sign=3):
        self.calls = []
        self.status = 0
        self.sign_ok = sign_ok
        self.status_after_sign = status_after_sign
        self.token_calls = 0
        self.expire_next = False
        self.gone = set()  # id_attr deleted on the Hoadon30s website
        self.down = False  # Hoadon30s answers with a server error
        self.buyer = None  # set: the answer carries the invoice content and its history
        self.history = []

    def __call__(self, url, data=None, json=None, headers=None, timeout=None):
        path = url.split('cpanel.hoadon30s.vn', 1)[1]
        self.calls.append((path, json if json is not None else data))
        if path == '/oauth/token':
            self.token_calls += 1
            if data.get('client_secret') != 'secret':
                return FakeResponse({'error': 'invalid_client', 'message': 'Client authentication failed'}, 401)
            return FakeResponse({'token_type': 'Bearer', 'expires_in': 3600,
                                 'access_token': 'tok%s' % self.token_calls})
        if self.expire_next:
            self.expire_next = False
            return FakeResponse({'message': 'Unauthenticated.'}, 401)
        if path == '/api/invoice/create':
            if json.get('cus_taxCode') == 'bad':
                return FakeResponse({'status': 422, 'message': 'Dữ liệu không hợp lệ',
                                     'error': {'cus_taxCode': ['Trường cus tax code không hợp lệ.']}}, 422)
            res = {'status': 200, 'message': 'Tạo mới hóa đơn thành công',
                   'id_attr': json.get('id_attr') or 'c181deacf0ec4d59acac9c5eed479449',
                   'lookup_code': 'TZPIOKTJTNZCZ'}
            if json.get('autoSign'):
                if self.sign_ok:
                    self.status = self.status_after_sign
                    res.update(autoSign=200, msgAutoSign='Ký tự động thành công',
                               sendCQT=200, msgSendCQT='Gửi CQT thành công')
                else:
                    res.update(autoSign=500, msgAutoSign='Chưa cấu hình chữ ký số')
            return FakeResponse(res)
        if path == '/api/invoice/sync-data' and self.down:
            return FakeResponse({'status': 500, 'message': 'Server Error'}, 500)
        if path == '/api/invoice/sync-data' and json['id_attr'] in self.gone:
            return FakeResponse({'status': 400, 'message': 'Hóa đơn không tồn tại'}, 400)
        if path == '/api/invoice/sync-data':
            data = {'serial': '1C25TAA', 'lookup_code': 'TZPIOKTJTNZCZ', 'id_attr': json['id_attr'],
                    'domain_lookup': 'https://tracuu.hoadon30s.vn'}
            if self.status >= 1:
                data.update(no='0000012', date_release='2026-11-30', code_cqt='M1-26-ABCDE-00000000012')
            if self.buyer is not None:
                data.update(history=list(self.history), list_invoice={
                    'detail': [{'num': 1, 'name': 'Demo', 'quantity': 1, 'amount': 100}],
                    'total': 100, 'vat_amount': 0, 'amount': 100,
                    'customer': {'cus_buyer': self.buyer, 'cus_name': '', 'cus_phone': '0989000000'}})
            return FakeResponse({'status': 200, 'message': 'ok', 'statusInv': self.status, 'data': data})
        if path == '/api/invoice/delete':
            return FakeResponse({'status': 200, 'message': 'Xóa hóa đơn thành công'})
        if path == '/api/invoice/cancel':
            self.status = 6
            return FakeResponse({'status': 200, 'message': 'Hủy bỏ hóa đơn thành công'})
        if path == '/api/invoice/lookup':
            return FakeResponse({'status': 200, 'message': 'ok',
                                 'hash': 'https://cpanel.hoadon30s.vn/tracuu/abc123'})
        if path == '/api/invoice/form/seri/get-data':
            return FakeResponse({'status': 200, 'message': 'Success', 'data': [
                {'seri': '1C25TAA', 'status': 1, 'name': 'Hóa đơn giá trị gia tăng', 'category': 1, 'type': 1}]})
        return FakeResponse({'status': 404, 'message': 'not found'}, 404)


@tagged('post_install', '-at_install')
class TestHoadon30s(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data['company']
        cls.company.write({
            'hd30s_enabled': True,
            'hd30s_client_id': 'client',
            'hd30s_client_secret': 'secret',
            'hd30s_serial': '1C25TAA',
            'hd30s_payment_type': '2',
        })
        cls.tax10 = cls.env['account.tax'].create({
            'name': 'VAT 10%', 'amount': 10, 'amount_type': 'percent', 'type_tax_use': 'sale'})
        cls.tax8 = cls.env['account.tax'].create({
            'name': 'VAT 8%', 'amount': 8, 'amount_type': 'percent', 'type_tax_use': 'sale'})
        cls.customer = cls.env['res.partner'].create({
            'name': 'Cong ty ABC', 'is_company': True, 'vat': '0312345678',
            'street': '1 Le Loi', 'city': 'HCM', 'email': 'ketoan@abc.vn', 'phone': '0901234567',
        })
        cls.buyer = cls.env['res.partner'].create({
            'name': 'Nguyen Van A', 'parent_id': cls.customer.id, 'type': 'invoice'})
        cls.product_a.default_code = 'SP-A'

    def _invoice(self, lines=None, partner=None, post=True):
        lines = lines or [
            {'product_id': self.product_a.id, 'quantity': 2, 'price_unit': 100, 'tax_ids': [Command.set(self.tax10.ids)]},
            {'product_id': self.product_b.id, 'quantity': 1, 'price_unit': 50, 'discount': 10,
             'tax_ids': [Command.set(self.tax10.ids)]},
        ]
        move = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': (partner or self.buyer).id,
            'invoice_date': '2026-11-30',
            'invoice_line_ids': [Command.create(vals) for vals in lines],
        })
        if post:
            move.action_post()
        return move

    def test_payload(self):
        move = self._invoice()
        p = move._hd30s_payload()
        self.assertEqual(p['action'], 'create')
        self.assertEqual(p['id_partner'], move.id)
        self.assertEqual(p['serial'], '1C25TAA')
        self.assertEqual(p['date_export'], '2026-11-30')
        self.assertEqual(p['currency'], 'USD')
        self.assertEqual(p['payment_type'], 2)
        self.assertEqual(p['vat_rate'], 10)
        self.assertEqual(p['cus_name'], 'Cong ty ABC')
        self.assertEqual(p['cus_taxCode'], '0312345678')
        self.assertEqual(p['cus_buyer'], 'Nguyen Van A')
        self.assertEqual(p['total'], 245.0)
        self.assertEqual(p['vat_amount'], 24.5)
        self.assertEqual(p['amount'], 269.5)
        self.assertEqual(p['discount'], 1)
        self.assertEqual(p['discount_amount'], 5.0)
        self.assertEqual(p['autoSign'], 0)
        a, b = p['detail']
        self.assertEqual((a['code'], a['quantity'], a['price'], a['total'], a['vatAmount'], a['amount'], a['feature']),
                         ('SP-A', 2, '100', '200', '20', '220', 1))
        self.assertNotIn('discount', a)
        self.assertEqual((b['price'], b['total'], b['discount'], b['discountAmount'], b['amount']),
                         ('50', '50', 10, '5', '49.5'))

    def test_vat_codes(self):
        self.assertEqual(self.tax10._hd30s_vat(), (10, None))
        odd = self.tax10.copy({'amount': 3.5})
        self.assertEqual(odd._hd30s_vat(), (-3, 4))
        self.tax8.hd30s_vat_code = '-2'
        self.assertEqual(self.tax8._hd30s_vat(), (-2, None))
        move = self._invoice(lines=[{'product_id': self.product_a.id, 'price_unit': 10, 'tax_ids': [Command.clear()]}])
        self.assertEqual(move._hd30s_payload()['vat_rate'], -1)

    def test_mixed_rates_need_multi_vat_serial(self):
        move = self._invoice(lines=[
            {'product_id': self.product_a.id, 'price_unit': 100, 'tax_ids': [Command.set(self.tax10.ids)]},
            {'product_id': self.product_b.id, 'price_unit': 100, 'tax_ids': [Command.set(self.tax8.ids)]},
        ])
        with self.assertRaises(UserError):
            move._hd30s_payload()
        self.company.hd30s_multi_vat = True
        rates = [d['vatRate'] for d in move._hd30s_payload()['detail']]
        self.assertEqual(rates, [10, 8])

    def test_discount_line(self):
        move = self._invoice(lines=[
            {'product_id': self.product_a.id, 'price_unit': 100, 'tax_ids': [Command.set(self.tax10.ids)]},
            {'name': 'Chiet khau', 'price_unit': -20, 'tax_ids': [Command.set(self.tax10.ids)]},
        ])
        p = move._hd30s_payload()
        self.assertEqual(p['detail'][1]['feature'], 3)
        self.assertEqual(p['detail'][1]['total'], '20')
        self.assertEqual(p['discount_amount'], 20.0)
        self.assertEqual(p['total'], 80.0)

    def test_tax_id(self):
        move = self._invoice()
        company = self.customer
        for vat, expected in (('VN 0312345678', '0312345678'), ('0312345678-001', '0312345678-001'),
                              ('0312.345.678', '0312345678'), ('0312345678001', '0312345678001')):
            company.vat = vat
            self.assertEqual(move._hd30s_payload()['cus_taxCode'], expected)
        company.vat = 'US12345'
        with self.assertRaisesRegex(UserError, 'Cong ty ABC'):
            move._hd30s_payload()
        # a foreign customer: company name only, no Vietnamese tax ID
        company.country_id = self.env.ref('base.us')
        p = move._hd30s_payload()
        self.assertNotIn('cus_taxCode', p)
        self.assertEqual(p['cus_name'], 'Cong ty ABC')
        company.write({'vat': False, 'country_id': self.env.ref('base.vn').id})
        self.assertNotIn('cus_taxCode', move._hd30s_payload())

    def test_currency_not_supported(self):
        eur = self.setup_other_currency('EUR')
        move = self._invoice(post=False)
        move.currency_id = eur
        move.action_post()
        with self.assertRaises(UserError):
            move._hd30s_payload()

    def test_push_then_sign(self):
        fake = FakeHoadon30s()
        move = self._invoice()
        with patch(POST, side_effect=fake):
            move.action_hd30s_push()
            self.assertEqual(move.hd30s_state, 'created')
            self.assertEqual(move.hd30s_id_attr, 'c181deacf0ec4d59acac9c5eed479449')
            self.assertEqual(move.hd30s_lookup_code, 'TZPIOKTJTNZCZ')
            # an unsigned invoice may still go back to draft and be sent again as an update
            move.button_draft()
            move.action_post()
            move.action_hd30s_sign()
        creates = [c[1] for c in fake.calls if c[0] == '/api/invoice/create']
        self.assertEqual([c['action'] for c in creates], ['create', 'update'])
        self.assertEqual(creates[1]['id_attr'], 'c181deacf0ec4d59acac9c5eed479449')
        self.assertEqual(creates[1]['autoSign'], 1)
        self.assertEqual(fake.token_calls, 1, 'the token is cached on the company')
        self.assertEqual(move.hd30s_state, 'issued')
        self.assertEqual(move.hd30s_number, '0000012')
        self.assertEqual(move.hd30s_code_cqt, 'M1-26-ABCDE-00000000012')
        self.assertFalse(move.hd30s_error)
        with self.assertRaises(UserError):
            move.button_draft()

    def test_sign_failure_is_shown(self):
        fake = FakeHoadon30s(sign_ok=False)
        move = self._invoice()
        with patch(POST, side_effect=fake):
            move.action_hd30s_sign()
        self.assertEqual(move.hd30s_state, 'created')
        self.assertIn('Chưa cấu hình chữ ký số', move.hd30s_error)

    def test_validation_error_message(self):
        move = self._invoice()
        with patch(POST, side_effect=FakeHoadon30s()), patch.object(
                type(move), '_hd30s_payload', lambda self, sign=False: {'cus_taxCode': 'bad'}):
            with self.assertRaisesRegex(UserError, 'cus_taxCode'):
                move.action_hd30s_push()
        self.assertEqual(move.hd30s_state, 'none')

    def test_expired_token_is_renewed(self):
        fake = FakeHoadon30s()
        move = self._invoice()
        with patch(POST, side_effect=fake):
            move.action_hd30s_push()
            fake.expire_next = True
            move.action_hd30s_refresh()
        self.assertEqual(fake.token_calls, 2)
        self.assertEqual(self.company.sudo().hd30s_access_token, 'tok2')

    def test_not_enough_credit_sends_nothing(self):
        """With Credit (by ISD) and a price on sending: no credit, no call to Hoadon30s."""
        if 'isd.credit.rule' not in self.env or not hasattr(self.env['isd.credit.rule'], '_check_crud'):
            self.skipTest('Credit (by ISD) is not installed')
        Wallet = self.env['isd.credit.wallet']
        wallet = Wallet._get_wallet(self.company if Wallet._per_company() else None)
        wallet.sudo().write({'system_balance': 0, 'topup_balance': 0})
        self.env['isd.credit.rule'].sudo().create({
            'name': 'Send to Hoadon30s', 'isd_only': False,
            'module_id': self.env.ref('base.module_base').id, 'operation': 'write',
            'model_id': self.env['ir.model']._get('account.move').id,
            'write_field_ids': [Command.set(self.env['ir.model.fields']._get('account.move', 'hd30s_id_attr').ids)],
            'domain': "[('hd30s_id_attr', '!=', False)]", 'credits': 20})
        fake = FakeHoadon30s()
        move = self._invoice()
        with patch(POST, side_effect=fake), patch.object(type(Wallet), '_exempt', lambda self: False):
            with self.assertRaisesRegex(UserError, 'Not enough credit'):
                move.action_hd30s_push()
            self.assertFalse([c for c in fake.calls if c[0] == '/api/invoice/create'])
            self.assertFalse(move.hd30s_id_attr)
            wallet.sudo().system_balance = 50
            move.action_hd30s_push()
        self.assertEqual(move.hd30s_id_attr, 'c181deacf0ec4d59acac9c5eed479449')
        self.assertEqual(wallet.balance, 30)

    def test_auto_push_on_confirm(self):
        self.company.hd30s_auto_push = True
        fake = FakeHoadon30s()
        with patch(POST, side_effect=fake):
            move = self._invoice()
        self.assertEqual(move.hd30s_state, 'created')
        # a refused login must not stop the invoice from being confirmed
        self.company.hd30s_client_secret = 'wrong'
        self.company.sudo().hd30s_access_token = False
        with patch(POST, side_effect=FakeHoadon30s()):
            move2 = self._invoice()
        self.assertEqual(move2.state, 'posted')
        self.assertEqual(move2.hd30s_state, 'none')
        self.assertIn('Client authentication failed', move2.hd30s_error)

    def test_delete_and_cancel(self):
        fake = FakeHoadon30s()
        move = self._invoice()
        with patch(POST, side_effect=fake):
            move.action_hd30s_push()
            move.action_hd30s_delete()
            self.assertEqual(move.hd30s_state, 'none')
            self.assertFalse(move.hd30s_id_attr)
            move.action_hd30s_sign()
            self.assertEqual(move.hd30s_state, 'issued')
            with self.assertRaises(UserError):
                move.action_hd30s_delete()
            action = move.action_hd30s_pdf()
            self.assertEqual(action['url'], 'https://cpanel.hoadon30s.vn/tracuu/abc123/pdf-download')
            wiz = self.env['isd.invoice.hd30s.cancel'].with_context(default_move_id=move.id).create(
                {'reason': 'Sai thong tin'})
            self.assertEqual(wiz.cus_email, 'ketoan@abc.vn')
            wiz.action_confirm()
        cancel = [c[1] for c in fake.calls if c[0] == '/api/invoice/cancel'][0]
        self.assertEqual(cancel['reason'], 'Sai thong tin')
        self.assertEqual(cancel['send'], 0)
        self.assertEqual(move.hd30s_state, 'cancelled')
        move.button_draft()
        self.assertEqual(move.state, 'draft')

    def test_settings_test_connection(self):
        settings = self.env['res.config.settings'].create({})
        with patch(POST, side_effect=FakeHoadon30s()):
            action = settings.action_hd30s_test_connection()
            self.assertIn('1C25TAA', action['params']['message'])
            settings.hd30s_client_secret = 'wrong'
            with self.assertRaises(UserError):
                settings.action_hd30s_test_connection()
