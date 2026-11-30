# -*- coding: utf-8 -*-
"""Small client for the Hoadon30s (PA Viet Nam) invoice API.

Spec: https://cpanel.hoadon30s.vn/paapi_document/invoice30s/paapi.yaml
Auth is OAuth2 client credentials: POST /oauth/token (form), then
"Authorization: Bearer <access_token>" on every /api/... call.
Every API answer carries "status" (200 = ok) and "message".
"""
import logging
import time

import requests

_logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = 'https://cpanel.hoadon30s.vn'
DEFAULT_SCOPE = 'create-invoice cancel-invoice invoice-lookup'
TIMEOUT = 60

# statusInv / status of an invoice on Hoadon30s
INVOICE_STATUS = {
    0: 'created',     # Mới khởi tạo
    1: 'signed',      # Đã ký số
    2: 'sent',        # Đã gửi CQT
    3: 'issued',      # Cấp mã thành công
    4: 'replaced',    # Bị thay thế
    5: 'adjusted',    # Bị điều chỉnh
    6: 'cancelled',   # Hóa đơn bị hủy
    7: 'rejected',    # Không đủ điều kiện cấp mã
}


class Hoadon30sError(Exception):
    """An error answered by Hoadon30s (or a network error), ready to show."""


def _format_errors(errors):
    """422 answers carry {"field": ["message", ...]}: flatten to lines."""
    if not errors:
        return ''
    if isinstance(errors, dict):
        lines = []
        for field, msgs in errors.items():
            if isinstance(msgs, (list, tuple)):
                msgs = '; '.join(str(m) for m in msgs)
            lines.append('- %s: %s' % (field, msgs))
        return '\n'.join(lines)
    return str(errors)


class Hoadon30sClient:

    def __init__(self, client_id, client_secret, base_url=None, scope=None,
                 token=None, token_expiry=0, on_token=None, session=None):
        self.client_id = (client_id or '').strip()
        self.client_secret = (client_secret or '').strip()
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip('/')
        self.scope = (scope or DEFAULT_SCOPE).strip()
        self.token = token
        self.token_expiry = token_expiry or 0
        self.on_token = on_token  # callback(token, expiry) to cache the token
        self.session = session or requests

    # ---------------------------------------------------------------- token
    def get_token(self, force=False):
        if self.token and not force and time.time() < self.token_expiry - 60:
            return self.token
        if not self.client_id or not self.client_secret:
            raise Hoadon30sError('Client ID and Client Secret are not set.')
        try:
            resp = self.session.post(
                self.base_url + '/oauth/token',
                data={
                    'grant_type': 'client_credentials',
                    'client_id': self.client_id,
                    'client_secret': self.client_secret,
                    'scope': self.scope,
                },
                headers={'Accept': 'application/json'},
                timeout=TIMEOUT,
            )
        except requests.RequestException as e:
            raise Hoadon30sError('Cannot reach Hoadon30s: %s' % e) from e
        data = self._json(resp)
        token = data.get('access_token') or (data.get('data') or {}).get('access_token')
        if not token:
            msg = data.get('message') or data.get('error_description') or data.get('error') \
                or 'HTTP %s' % resp.status_code
            raise Hoadon30sError('Hoadon30s refused the Client ID / Client Secret: %s' % msg)
        expires_in = data.get('expires_in') or (data.get('data') or {}).get('expires_in') or 3600
        self.token = token
        self.token_expiry = time.time() + int(expires_in)
        if self.on_token:
            self.on_token(self.token, self.token_expiry)
        return self.token

    # ----------------------------------------------------------------- call
    def call(self, path, payload=None, retry=True):
        token = self.get_token()
        try:
            resp = self.session.post(
                self.base_url + path,
                json=payload or {},
                headers={
                    'Authorization': 'Bearer %s' % token,
                    'Accept': 'application/json',
                },
                timeout=TIMEOUT,
            )
        except requests.RequestException as e:
            raise Hoadon30sError('Cannot reach Hoadon30s: %s' % e) from e
        if resp.status_code == 401 and retry:
            # token expired or revoked on their side: get a new one once
            self.get_token(force=True)
            return self.call(path, payload, retry=False)
        data = self._json(resp)
        status = data.get('status', resp.status_code)
        try:
            status = int(status)
        except (TypeError, ValueError):
            status = resp.status_code
        if status != 200:
            msg = data.get('message') or 'HTTP %s' % resp.status_code
            details = _format_errors(data.get('error') or data.get('errors'))
            raise Hoadon30sError('%s\n%s' % (msg, details) if details else msg)
        return data

    @staticmethod
    def _json(resp):
        try:
            data = resp.json()
        except ValueError:
            raise Hoadon30sError('Hoadon30s answered HTTP %s with no JSON: %s'
                                 % (resp.status_code, (resp.text or '')[:300]))
        if not isinstance(data, dict):
            raise Hoadon30sError('Unexpected answer from Hoadon30s: %s' % str(data)[:300])
        return data

    # ------------------------------------------------------------ endpoints
    def create_invoice(self, payload):
        return self.call('/api/invoice/create', payload)

    def sync_invoice(self, id_attr, init_invoice='HDGTGT'):
        return self.call('/api/invoice/sync-data', {'init_invoice': init_invoice, 'id_attr': id_attr})

    def lookup(self, lookup_code):
        return self.call('/api/invoice/lookup', {'matracuu': lookup_code})

    def delete_invoice(self, id_attr):
        return self.call('/api/invoice/delete', {'id_attr': id_attr})

    def cancel_invoice(self, payload):
        return self.call('/api/invoice/cancel', payload)

    def serials(self, category=0):
        return self.call('/api/invoice/form/seri/get-data', {'category': category}).get('data') or []
