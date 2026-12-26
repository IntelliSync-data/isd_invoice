# -*- coding: utf-8 -*-
{
    'name': 'E-Invoice Hoadon30s (by ISD)',
    'version': '18.0.1.2.0',
    'category': 'ISD Modules',
    'summary': 'Send customer invoices to Hoadon30s (PA Viet Nam), sign them, '
               'follow their tax-authority status and open the PDF',
    'description': """
E-Invoice Hoadon30s (by ISD)
============================
* Settings > Invoicing > Hoadon30s: client ID, client secret, invoice serial,
  payment method, send on confirm, sign on send, test connection
* On a confirmed customer invoice: Send to Hoadon30s, Sign, Refresh status,
  View invoice, Download PDF, Delete (unsigned) and Cancel (signed)
* Invoice number, tax authority code, lookup code and status are kept on the invoice
* Map each tax to its Hoadon30s VAT rate (0, 5, 8, 10, KCT, KKKNT, other)
* Callback link for Hoadon30s: a signed invoice moves its Profile Management
  order to Invoiced; a deleted one is deleted in Odoo and cancels the order.
  Every call is kept under Invoicing > Configuration > Hoadon30s Callbacks
* Daily status check at a chosen hour (2:00 by default) and a Check Now button:
  signed invoices move their order to Invoiced, deleted ones are deleted here
    """,
    'author': 'IntelliSyncData',
    'website': 'https://intellisyncdata.com',
    'license': 'LGPL-3',
    'depends': ['account'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'views/res_config_settings_views.xml',
        'views/account_tax_views.xml',
        'views/account_move_views.xml',
        'wizard/hd30s_cancel_views.xml',
        'views/hd30s_callback_views.xml',
    ],
    'installable': True,
    'application': False,
}
