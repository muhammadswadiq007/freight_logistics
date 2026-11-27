from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    is_freight_service = fields.Boolean(
        'Freight Service',
        help='Confirming a sales order containing this product creates a freight job.')
    freight_charge_type = fields.Selection([
        ('transport', 'Transport / Haulage'),
        ('clearing', 'Customs Clearing Fee'),
        ('disbursement', 'Disbursement (duty / port charges re-billed)'),
        ('demurrage', 'Demurrage / Detention'),
        ('other', 'Other'),
    ], default='transport')
