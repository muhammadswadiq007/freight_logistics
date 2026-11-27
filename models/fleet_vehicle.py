from odoo import api, fields, models


class FleetVehicle(models.Model):
    _inherit = 'fleet.vehicle'

    freight_role = fields.Selection([
        ('prime_mover', 'Prime Mover'), ('trailer', 'Trailer'), ('other', 'Other')],
        string='Freight Role',
        help='Only vehicles with a role appear on trips. Left empty for company cars.')
    trailer_type = fields.Selection([
        ('skeletal', 'Skeletal'), ('flatbed', 'Flatbed'), ('lowbed', 'Low-bed'),
        ('tanker', 'Tanker'), ('box', 'Box / Curtain')])
    axle_count = fields.Integer('Axles')
    fuel_rate_l_per_km = fields.Float('Fuel Rate (L/km)', default=0.45,
                                      help='Standard consumption used for fuel allowances')
    comesa_yellow_card = fields.Char('COMESA Yellow Card No.')
    comesa_expiry = fields.Date('Yellow Card Expiry')
    trip_ids = fields.One2many('freight.trip', 'truck_id', 'Trips',
                               groups='freight_logistics.group_freight_user')
    freight_trip_count = fields.Integer(compute='_compute_freight_trip_count',
                                        groups='freight_logistics.group_freight_user')

    @api.depends('trip_ids')
    def _compute_freight_trip_count(self):
        for vehicle in self:
            vehicle.freight_trip_count = len(vehicle.trip_ids)

    def action_view_freight_trips(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Trips',
            'res_model': 'freight.trip',
            'view_mode': 'list,form,pivot',
            'domain': [('truck_id', '=', self.id)],
        }
