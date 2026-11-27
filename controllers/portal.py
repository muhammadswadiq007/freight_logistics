from odoo import _, http
from odoo.exceptions import AccessError, MissingError
from odoo.http import request

from odoo.addons.portal.controllers.portal import CustomerPortal
from odoo.addons.portal.controllers.portal import pager as portal_pager


class FreightPortal(CustomerPortal):

    def _shipment_domain(self):
        partner = request.env.user.partner_id
        return [('partner_id', 'child_of', [partner.commercial_partner_id.id]),
                ('state', '!=', 'cancel')]

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        if 'shipment_count' in counters:
            Shipment = request.env['freight.shipment']
            values['shipment_count'] = Shipment.search_count(self._shipment_domain()) \
                if Shipment.has_access('read') else 0
        return values

    @http.route(['/my/shipments', '/my/shipments/page/<int:page>'], type='http',
                auth='user', website=True)
    def portal_my_shipments(self, page=1, filterby='active', **kw):
        Shipment = request.env['freight.shipment']
        domain = self._shipment_domain()
        filters = {
            'active': {'label': _('Active'),
                       'domain': [('state', 'not in', ('done', 'invoiced'))]},
            'all': {'label': _('All'), 'domain': []},
        }
        domain += filters.get(filterby, filters['active'])['domain']
        count = Shipment.search_count(domain)
        pager = portal_pager(url='/my/shipments', url_args={'filterby': filterby},
                             total=count, page=page, step=20)
        # search as the portal user (record rules apply), then read with sudo
        shipments = Shipment.search(domain, limit=20, offset=pager['offset']).sudo()
        values = self._prepare_portal_layout_values()
        values.update({
            'shipments': shipments,
            'page_name': 'shipment',
            'pager': pager,
            'default_url': '/my/shipments',
            'searchbar_filters': filters,
            'filterby': filterby,
        })
        return request.render('freight_logistics.portal_my_shipments', values)

    @http.route(['/my/shipments/<int:shipment_id>'], type='http', auth='public', website=True)
    def portal_shipment_page(self, shipment_id, access_token=None, **kw):
        try:
            shipment_sudo = self._document_check_access('freight.shipment', shipment_id,
                                                        access_token=access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        values = self._get_page_view_values(
            shipment_sudo, access_token,
            {'shipment': shipment_sudo, 'page_name': 'shipment',
             'milestones': shipment_sudo.milestone_ids.filtered('portal_visible'),
             'documents': shipment_sudo.document_ids.filtered(
                 lambda d: d.portal_visible and d.file),
             'invoices': shipment_sudo.invoice_ids.filtered(lambda m: m.state == 'posted')},
            'my_shipments_history', False, **kw)
        return request.render('freight_logistics.portal_shipment_page', values)

    @http.route(['/my/shipments/<int:shipment_id>/pod'], type='http', auth='public')
    def portal_shipment_pod(self, shipment_id, access_token=None, **kw):
        try:
            shipment_sudo = self._document_check_access('freight.shipment', shipment_id,
                                                        access_token=access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        if not shipment_sudo.pod_file:
            return request.not_found()
        return request.env['ir.binary']._get_stream_from(
            shipment_sudo, 'pod_file', filename=shipment_sudo.pod_filename or 'POD.pdf'
        ).get_response(as_attachment=True)

    @http.route(['/my/shipments/<int:shipment_id>/document/<int:doc_id>'], type='http',
                auth='public')
    def portal_shipment_document(self, shipment_id, doc_id, access_token=None, **kw):
        try:
            shipment_sudo = self._document_check_access('freight.shipment', shipment_id,
                                                        access_token=access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        doc = shipment_sudo.document_ids.filtered(
            lambda d: d.id == doc_id and d.portal_visible and d.file)
        if not doc:
            return request.not_found()
        return request.env['ir.binary']._get_stream_from(
            doc, 'file', filename=doc.filename or 'document'
        ).get_response(as_attachment=True)
