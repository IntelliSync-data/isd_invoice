# -*- coding: utf-8 -*-
import logging

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)

MAX_BODY = 200000
HIDDEN_HEADERS = ('authorization', 'cookie', 'x-api-key', 'proxy-authorization')


class Hoadon30sCallback(http.Controller):

    @http.route('/isd_invoice/hd30s/callback/<string:token>', type='http', auth='public',
                methods=['GET', 'POST', 'PUT'], csrf=False, save_session=False)
    def hd30s_callback(self, token, **kwargs):
        env = request.env(su=True)
        company = env['res.company'].search(
            [('hd30s_callback_token', '=', token)], limit=1) if len(token) >= 16 else None
        if not company:
            _logger.warning('isd_invoice: Hoadon30s callback with an unknown link from %s',
                            request.httprequest.remote_addr)
            return request.make_json_response({'code': 404, 'message': 'Unknown link'}, status=404)
        httpreq = request.httprequest
        raw = (httpreq.get_data(as_text=True) or '')[:MAX_BODY]
        form = {k: v for k, v in kwargs.items()}
        headers = {k: v for k, v in httpreq.headers.items() if k.lower() not in HIDDEN_HEADERS}
        log = env['isd.invoice.hd30s.callback']._receive(
            company, httpreq.method, httpreq.remote_addr, headers, raw, form)
        # P.A Viet Nam counts the call as delivered only on this exact answer
        # (kb.pavietnam.vn, "4 giải pháp API hóa đơn điện tử", Webhook Callback)
        return request.make_json_response({'code': 200, 'message': 'Đã nhận thành công'})
