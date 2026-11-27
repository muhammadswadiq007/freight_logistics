from odoo import _, api, fields, models
from odoo.exceptions import UserError

TRIP_STATES = [
    ('planned', 'Planned'),
    ('loading', 'Loading'),
    ('in_transit', 'In Transit'),
    ('at_border', 'At Border'),
    ('delivered', 'Delivered'),
    ('closed', 'Closed'),
    ('cancel', 'Cancelled'),
]


class FreightTrip(models.Model):
    """One truck (prime mover + trailer + driver) moving 1x40' or 2x20'."""
    _name = 'freight.trip'
    _description = 'Freight Trip / Trip Sheet'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char('Trip No.', required=True, copy=False, readonly=True,
                       default=lambda self: _('New'))
    shipment_id = fields.Many2one('freight.shipment', 'Job', required=True,
                                  ondelete='restrict', index=True, tracking=True)
    partner_id = fields.Many2one(related='shipment_id.partner_id', store=True)
    company_id = fields.Many2one(related='shipment_id.company_id', store=True)
    company_currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')
    state = fields.Selection(TRIP_STATES, default='planned', required=True, tracking=True,
                             group_expand=True, copy=False)

    container_ids = fields.One2many('freight.container', 'trip_id', 'Containers')
    truck_id = fields.Many2one('fleet.vehicle', 'Prime Mover', tracking=True,
                               domain="[('freight_role', '=', 'prime_mover')]")
    trailer_id = fields.Many2one('fleet.vehicle', 'Trailer', tracking=True,
                                 domain="[('freight_role', '=', 'trailer')]")
    driver_id = fields.Many2one('res.partner', 'Driver', tracking=True)
    driver_phone = fields.Char(related='driver_id.phone')

    origin_id = fields.Many2one('freight.location', 'From')
    destination_id = fields.Many2one('freight.location', 'To')
    current_location_id = fields.Many2one('freight.location', 'Current Location',
                                          tracking=True)
    leg_ids = fields.One2many('freight.trip.leg', 'trip_id', 'Route Legs')
    border_log_ids = fields.One2many('freight.border.log', 'trip_id', 'Border Crossings')
    expense_ids = fields.One2many('freight.trip.expense', 'trip_id', 'Trip Expenses')

    date_departure = fields.Datetime('Departed', tracking=True)
    date_arrival = fields.Datetime('Arrived', tracking=True)

    # trip sheet: mileage and fuel
    odometer_start = fields.Float('Odometer Out (km)')
    odometer_end = fields.Float('Odometer In (km)')
    distance_actual = fields.Float('Actual km', compute='_compute_distance', store=True)
    distance_planned = fields.Float('Planned km', compute='_compute_distance', store=True)
    fuel_allowance_l = fields.Float('Fuel Allowance (L)', compute='_compute_fuel',
                                    store=True, readonly=False,
                                    help='Planned km x truck consumption rate. Editable.')
    fuel_issued_l = fields.Float('Fuel Issued (L)', compute='_compute_fuel', store=True)
    fuel_variance_l = fields.Float('Fuel Variance (L)', compute='_compute_fuel', store=True,
                                   help='Positive = more fuel used than allowed')
    per_diem_days = fields.Integer('Driver Per Diem Days')

    # costing (company currency, KES)
    cost_total = fields.Monetary('Trip Cost', compute='_compute_cost_total', store=True,
                                 currency_field='company_currency_id')
    revenue_allocated = fields.Monetary(
        'Revenue (allocated)', compute='_compute_revenue_allocated', store=True,
        currency_field='company_currency_id',
        help='Job revenue split across trips by TEU carried')
    profit = fields.Monetary(compute='_compute_revenue_allocated', store=True,
                             currency_field='company_currency_id')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('freight.trip') or _('New')
        return super().create(vals_list)

    @api.depends('odometer_start', 'odometer_end', 'leg_ids.distance_km')
    def _compute_distance(self):
        for trip in self:
            trip.distance_planned = sum(trip.leg_ids.mapped('distance_km'))
            trip.distance_actual = max(trip.odometer_end - trip.odometer_start, 0.0) \
                if trip.odometer_end else 0.0

    @api.depends('distance_planned', 'truck_id.fuel_rate_l_per_km',
                 'expense_ids.litres', 'expense_ids.expense_type')
    def _compute_fuel(self):
        for trip in self:
            trip.fuel_allowance_l = trip.distance_planned * (trip.truck_id.fuel_rate_l_per_km or 0.0)
            trip.fuel_issued_l = sum(trip.expense_ids.filtered(
                lambda e: e.expense_type == 'fuel').mapped('litres'))
            trip.fuel_variance_l = trip.fuel_issued_l - trip.fuel_allowance_l

    @api.depends('expense_ids.amount_company')
    def _compute_cost_total(self):
        for trip in self:
            trip.cost_total = sum(trip.expense_ids.mapped('amount_company'))

    @api.depends('cost_total', 'container_ids.teu', 'shipment_id.revenue_company',
                 'shipment_id.container_ids.teu', 'shipment_id.trip_ids')
    def _compute_revenue_allocated(self):
        for trip in self:
            job = trip.shipment_id
            total_teu = sum(job.container_ids.mapped('teu'))
            if total_teu:
                share = sum(trip.container_ids.mapped('teu')) / total_teu
            else:  # road / loose cargo: split evenly across trips
                share = 1.0 / (len(job.trip_ids) or 1)
            trip.revenue_allocated = job.revenue_company * share
            trip.profit = trip.revenue_allocated - trip.cost_total

    # ------------------------------------------------------------- actions
    def _check_state(self, allowed, action):
        labels = dict(self._fields['state']._description_selection(self.env))
        for trip in self:
            if trip.state not in allowed:
                raise UserError(_(
                    'You cannot "%(action)s" on %(trip)s while it is %(state)s. '
                    'Allowed from: %(allowed)s.',
                    action=action, trip=trip.name, state=labels[trip.state],
                    allowed=', '.join(labels[s] for s in allowed)))

    def _check_ready(self):
        """Truck, driver, containers and a booked job are needed to move."""
        for trip in self:
            if not (trip.truck_id and trip.driver_id):
                raise UserError(_('Assign a prime mover and a driver to %s first.', trip.name))
            if trip.shipment_id.state not in ('booked', 'at_port', 'in_transit', 'at_border'):
                raise UserError(_('Job %s must be booked before its trucks can move.',
                                  trip.shipment_id.name))
            active = ('loading', 'in_transit', 'at_border')
            busy = self.search([('id', '!=', trip.id), ('truck_id', '=', trip.truck_id.id),
                                ('state', 'in', active)], limit=1)
            if busy:
                raise UserError(_('Truck %(truck)s is still on trip %(trip)s.',
                                  truck=trip.truck_id.display_name, trip=busy.name))
            busy = self.search([('id', '!=', trip.id), ('driver_id', '=', trip.driver_id.id),
                                ('state', 'in', active)], limit=1)
            if busy:
                raise UserError(_('Driver %(driver)s is still on trip %(trip)s.',
                                  driver=trip.driver_id.name, trip=busy.name))
            if trip.trailer_id:
                busy = self.search([('id', '!=', trip.id), ('trailer_id', '=', trip.trailer_id.id),
                                    ('state', 'in', active)], limit=1)
                if busy:
                    raise UserError(_('Trailer %(trailer)s is still on trip %(trip)s.',
                                      trailer=trip.trailer_id.display_name, trip=busy.name))

    def _milestone(self, code, location=False, note=False):
        for trip in self:
            self.env['freight.milestone'].create({
                'shipment_id': trip.shipment_id.id,
                'trip_id': trip.id,
                'code': code,
                'location_id': (location or trip.current_location_id).id,
                'note': note or _('Truck %s', trip.truck_id.license_plate or trip.name),
            })

    def action_start_loading(self):
        self._check_state(['planned'], _('Start Loading'))
        self._check_ready()
        for trip in self:
            trip.write({'state': 'loading', 'current_location_id': trip.origin_id.id,
                        'odometer_start': trip.odometer_start or trip.truck_id.odometer})
            trip._milestone('loaded')

    def action_depart(self):
        self._check_state(['loading'], _('Depart'))
        self._check_ready()
        for job in self.shipment_id:
            if job.direction == 'transit' and not job.tgl_number:
                raise UserError(_('Enter the Transit Goods Licence (TGL) on %s before '
                                  'trucks depart.', job.name))
            if job.customs_required and job.customs_entry_ids.filtered(
                    lambda c: c.state != 'released'):
                raise UserError(_('Customs entries on %s are not yet released.', job.name))
        for trip in self:
            trip.write({'state': 'in_transit', 'date_departure': fields.Datetime.now()})
            trip._milestone('departed')
        self.shipment_id._on_trips_progress()

    def action_arrive_border(self):
        self._check_state(['in_transit'], _('Arrived at Border'))
        now = fields.Datetime.now()
        for trip in self:
            leg = trip.leg_ids.filtered(
                lambda l: l.to_location_id.location_type == 'border' and not l.actual_arrival)[:1]
            border = leg.to_location_id
            if not border and trip.current_location_id.location_type == 'border':
                border = trip.current_location_id
            if not border:
                raise UserError(_(
                    'No border post found for %s. Add a route leg ending at a border post '
                    '(Route Legs tab, or "Load Standard Route"), then try again.', trip.name))
            if leg:
                leg.actual_arrival = now
            trip.write({'state': 'at_border', 'current_location_id': border.id})
            self.env['freight.border.log'].create({
                'trip_id': trip.id, 'border_id': border.id, 'arrival_datetime': now})
            trip._milestone('border_arrived', location=border)
        self.shipment_id._on_trips_progress()

    def action_clear_border(self):
        self._check_state(['at_border'], _('Cleared Border'))
        for trip in self:
            log = trip.border_log_ids.filtered(lambda b: not b.exit_datetime)[:1]
            if log:
                log.exit_datetime = fields.Datetime.now()
            trip.state = 'in_transit'
            trip._milestone('border_cleared', location=log.border_id)
        self.shipment_id._on_trips_progress()

    def action_deliver(self):
        self._check_state(['in_transit'], _('Arrived at Destination'))
        for trip in self:
            trip.write({'state': 'delivered', 'date_arrival': fields.Datetime.now(),
                        'current_location_id': trip.destination_id.id})
            trip._milestone('arrived', location=trip.destination_id)
        self.shipment_id._on_trips_progress()

    def action_close(self):
        self._check_state(['delivered'], _('Close Trip Sheet'))
        Odometer = self.env['fleet.vehicle.odometer']
        for trip in self:
            if not trip.odometer_end:
                raise UserError(_('Enter the closing odometer reading on %s.', trip.name))
            if trip.odometer_end < trip.odometer_start:
                raise UserError(_('Odometer In is lower than Odometer Out on %s.', trip.name))
            if trip.truck_id and trip.odometer_end > trip.truck_id.odometer:
                Odometer.create({'vehicle_id': trip.truck_id.id,
                                 'value': trip.odometer_end,
                                 'date': fields.Date.context_today(trip)})
            trip.state = 'closed'

    def action_cancel(self):
        self._check_state(['planned', 'loading'], _('Cancel'))
        self.write({'state': 'cancel'})
        self.container_ids.write({'trip_id': False})

    def action_load_route(self):
        """Copy legs from the standard corridor route matching From/To."""
        self._check_state(['planned'], _('Load Standard Route'))
        Route = self.env['freight.route']
        for trip in self:
            route = Route.search([('origin_id', '=', trip.origin_id.id),
                                  ('destination_id', '=', trip.destination_id.id)], limit=1)
            if not route:
                raise UserError(_('No standard route from %(a)s to %(b)s. Create one under '
                                  'Configuration > Routes.',
                                  a=trip.origin_id.name, b=trip.destination_id.name))
            trip.leg_ids.unlink()
            trip.leg_ids = [(0, 0, {
                'sequence': leg.sequence,
                'from_location_id': leg.from_location_id.id,
                'to_location_id': leg.to_location_id.id,
                'distance_km': leg.distance_km,
                'planned_hours': leg.planned_hours,
            }) for leg in route.leg_ids]
            trip.per_diem_days = route.standard_days


class FreightRoute(models.Model):
    """Standard corridor route template, e.g. Mombasa -> Malaba -> Kampala."""
    _name = 'freight.route'
    _description = 'Standard Corridor Route'

    name = fields.Char(required=True)
    origin_id = fields.Many2one('freight.location', required=True)
    destination_id = fields.Many2one('freight.location', required=True)
    corridor = fields.Selection([('northern', 'Northern Corridor'),
                                 ('central', 'Central Corridor'),
                                 ('lapsset', 'LAPSSET'), ('local', 'Local')],
                                default='northern')
    standard_days = fields.Integer('Standard Trip Days')
    leg_ids = fields.One2many('freight.route.leg', 'route_id', 'Legs')
    total_km = fields.Float(compute='_compute_total_km')

    @api.depends('leg_ids.distance_km')
    def _compute_total_km(self):
        for route in self:
            route.total_km = sum(route.leg_ids.mapped('distance_km'))


class FreightRouteLeg(models.Model):
    _name = 'freight.route.leg'
    _description = 'Standard Route Leg'
    _order = 'sequence, id'

    route_id = fields.Many2one('freight.route', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    from_location_id = fields.Many2one('freight.location', 'From', required=True)
    to_location_id = fields.Many2one('freight.location', 'To', required=True)
    distance_km = fields.Float('Distance (km)')
    planned_hours = fields.Float()


class FreightTripLeg(models.Model):
    _name = 'freight.trip.leg'
    _description = 'Trip Leg'
    _order = 'sequence, id'

    trip_id = fields.Many2one('freight.trip', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    from_location_id = fields.Many2one('freight.location', 'From', required=True)
    to_location_id = fields.Many2one('freight.location', 'To', required=True)
    distance_km = fields.Float('Distance (km)')
    planned_hours = fields.Float()
    actual_departure = fields.Datetime()
    actual_arrival = fields.Datetime()
    is_border = fields.Boolean(compute='_compute_is_border')

    @api.depends('to_location_id.location_type')
    def _compute_is_border(self):
        for leg in self:
            leg.is_border = leg.to_location_id.location_type == 'border'


class FreightBorderLog(models.Model):
    """Time spent and documents processed at each border (Malaba, Busia, Elegu...)."""
    _name = 'freight.border.log'
    _description = 'Border Crossing Log'
    _order = 'arrival_datetime desc'

    trip_id = fields.Many2one('freight.trip', required=True, ondelete='cascade', index=True)
    shipment_id = fields.Many2one(related='trip_id.shipment_id', store=True)
    truck_id = fields.Many2one(related='trip_id.truck_id', store=True)
    company_id = fields.Many2one(related='trip_id.company_id', store=True)
    border_id = fields.Many2one('freight.location', 'Border Post', required=True,
                                domain="[('location_type', '=', 'border')]")
    arrival_datetime = fields.Datetime('Arrived', required=True, default=fields.Datetime.now)
    exit_datetime = fields.Datetime('Cleared / Exited')
    dwell_hours = fields.Float('Dwell Time (h)', compute='_compute_dwell', store=True,
                               aggregator='avg')
    exit_country_entry = fields.Char('Exit Country Entry / Cancellation Ref')
    entry_country_entry = fields.Char('Entry Country Declaration Ref',
                                      help='e.g. URA ASYCUDA, RRA, DGDA entry number')
    bond_cancelled = fields.Boolean('Transit Bond Cancelled')
    note = fields.Text()

    @api.depends('arrival_datetime', 'exit_datetime')
    def _compute_dwell(self):
        for log in self:
            if log.arrival_datetime and log.exit_datetime:
                log.dwell_hours = (log.exit_datetime - log.arrival_datetime).total_seconds() / 3600
            else:
                log.dwell_hours = 0.0


class FreightTripExpense(models.Model):
    """Fuel, border fees, tolls, per diems - any currency, converted to KES."""
    _name = 'freight.trip.expense'
    _description = 'Trip Expense'
    _order = 'date desc, id desc'

    trip_id = fields.Many2one('freight.trip', required=True, ondelete='cascade', index=True)
    truck_id = fields.Many2one(related='trip_id.truck_id', store=True)
    company_id = fields.Many2one(related='trip_id.company_id', store=True)
    company_currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')
    date = fields.Date(required=True, default=fields.Date.context_today)
    expense_type = fields.Selection([
        ('fuel', 'Fuel'),
        ('per_diem', 'Driver Per Diem'),
        ('border_fee', 'Border / Agency Fee'),
        ('road_toll', 'Road Toll / Road User Charge'),
        ('weighbridge', 'Weighbridge / Axle Load'),
        ('parking', 'Parking / Yard'),
        ('escort', 'Escort / Security'),
        ('repairs', 'On-route Repairs / Tyres'),
        ('port_charges', 'Port / ICD Charges'),
        ('other', 'Other'),
    ], required=True, default='fuel')
    description = fields.Char()
    currency_id = fields.Many2one('res.currency', required=True,
                                  default=lambda self: self.env.company.currency_id)
    amount = fields.Monetary(required=True, currency_field='currency_id')
    amount_company = fields.Monetary('Amount (Company Currency)', compute='_compute_amount_company',
                                     store=True, currency_field='company_currency_id')
    litres = fields.Float()
    station = fields.Char('Fuel Station / Place')
    receipt = fields.Binary(attachment=True)
    receipt_filename = fields.Char()

    @api.depends('amount', 'currency_id', 'date', 'company_id')
    def _compute_amount_company(self):
        for exp in self:
            company = exp.company_id or self.env.company
            exp.amount_company = exp.currency_id._convert(
                exp.amount, company.currency_id, company, exp.date or fields.Date.today())
