from odoo import fields, models


class FreightLocation(models.Model):
    """Ports, ICDs, border posts and inland destinations on the corridor."""
    _name = 'freight.location'
    _description = 'Freight Location / Node'
    _order = 'sequence, name'

    name = fields.Char(required=True)
    code = fields.Char(help='Short code, e.g. MBA, NBO-ICD, MAL')
    sequence = fields.Integer(default=10)
    location_type = fields.Selection([
        ('port', 'Sea Port'),
        ('airport', 'Airport'),
        ('icd', 'Inland Container Depot'),
        ('border', 'Border Post / OSBP'),
        ('depot', 'Yard / Depot'),
        ('city', 'Destination City'),
    ], required=True, default='city')
    country_id = fields.Many2one('res.country', required=True)
    active = fields.Boolean(default=True)

    _code_uniq = models.Constraint('UNIQUE(code)', 'Location code must be unique.')
