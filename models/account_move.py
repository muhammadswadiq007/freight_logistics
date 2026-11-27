from odoo import fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    shipment_id = fields.Many2one('freight.shipment', 'Freight Job', index=True, copy=False,
                                  groups='freight_logistics.group_freight_user')

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        # a delivered job becomes Invoiced as soon as its customer invoice is posted
        posted.sudo().shipment_id._auto_mark_invoiced()
        return posted
