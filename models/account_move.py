from odoo import fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    shipment_id = fields.Many2one('freight.shipment', 'Freight Job', index=True,
                                  copy=False)
