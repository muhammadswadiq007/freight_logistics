import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

CONTAINER_RE = re.compile(r'^[A-Z]{3}[UJZR]\d{7}$')
# 45' is 2.25 TEU (45 / 20); 40' and 40' HC are 2.0
TEU_BY_SIZE = {'20': 1.0, '40': 2.0, '40hc': 2.0, '45': 2.25}


def normalize_container_number(value):
    return value.replace(' ', '').replace('-', '').upper() if value else value


def iso6346_check_digit(code):
    """Return the ISO 6346 check digit for the first 10 chars of a container no."""
    values, val = {}, 10
    for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
        if val % 11 == 0:
            val += 1
        values[letter] = val
        val += 1
    total = sum((values[c] if c.isalpha() else int(c)) * (2 ** i)
                for i, c in enumerate(code[:10]))
    return total % 11 % 10


class FreightContainer(models.Model):
    _name = 'freight.container'
    _description = 'Freight Container'
    _inherit = ['mail.thread']
    _rec_name = 'container_number'
    _order = 'shipment_id desc, container_number'

    shipment_id = fields.Many2one('freight.shipment', required=True, ondelete='cascade',
                                  index=True)
    partner_id = fields.Many2one(related='shipment_id.partner_id', store=True)
    company_id = fields.Many2one(related='shipment_id.company_id', store=True)
    container_number = fields.Char('Container No.', required=True, tracking=True,
                                   help='ISO 6346 format, e.g. CSQU3054383')
    check_digit_ok = fields.Boolean('Check Digit Valid', compute='_compute_check_digit')
    size = fields.Selection([('20', "20'"), ('40', "40'"), ('40hc', "40' HC"),
                             ('45', "45'")], default='40', required=True)
    container_type = fields.Selection([
        ('dry', 'Dry / General'), ('reefer', 'Reefer'), ('open_top', 'Open Top'),
        ('flat_rack', 'Flat Rack'), ('tank', 'Tank'), ('loose', 'Loose / Break-bulk'),
    ], default='dry', required=True)
    seal_number = fields.Char('Seal No.', tracking=True)
    ects_seal = fields.Char('e-Seal (RECTS) No.')
    teu = fields.Float('TEU', compute='_compute_teu', store=True,
                       help='Twenty-foot Equivalent Units, used to split job revenue per truck')
    gross_weight_kg = fields.Float('Gross Weight (kg)')
    trip_id = fields.Many2one('freight.trip', 'Trip / Truck', tracking=True,
                              domain="[('shipment_id', '=', shipment_id)]")
    truck_id = fields.Many2one(related='trip_id.truck_id', store=True)
    status = fields.Selection([
        ('awaiting', 'Awaiting Pickup'), ('loaded', 'Loaded'), ('in_transit', 'In Transit'),
        ('at_border', 'At Border'), ('delivered', 'Delivered'), ('returned', 'Empty Returned'),
    ], compute='_compute_status', store=True)
    current_location_id = fields.Many2one(related='trip_id.current_location_id')
    # detention / demurrage control (shipping lines charge per day after free days)
    free_days_until = fields.Date('Free Days Until')
    empty_returned = fields.Boolean(tracking=True)
    empty_return_date = fields.Date()
    empty_return_depot_id = fields.Many2one('freight.location', 'Return Depot')
    detention_days = fields.Integer(compute='_compute_detention', store=True,
                                    help='Recomputed daily by a scheduled action')
    detention_alerted = fields.Boolean(copy=False)

    _container_per_job_uniq = models.Constraint(
        'UNIQUE(shipment_id, container_number)',
        'This container number is already on this job.')

    @api.constrains('container_number', 'container_type')
    def _check_container_number(self):
        for rec in self:
            if rec.container_type == 'loose':
                continue
            if not CONTAINER_RE.match(rec.container_number or ''):
                raise ValidationError(_(
                    '"%s" is not a valid container number (4 letters + 7 digits, '
                    'e.g. CSQU3054383).', rec.container_number))
            num = rec.container_number
            if iso6346_check_digit(num) != int(num[-1]):
                raise ValidationError(_(
                    'Container %(num)s fails the ISO 6346 check digit (expected last digit '
                    '%(digit)s). Check the number on the BL for a typo.',
                    num=num, digit=iso6346_check_digit(num)))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('container_number'):
                vals['container_number'] = normalize_container_number(vals['container_number'])
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('container_number'):
            vals['container_number'] = normalize_container_number(vals['container_number'])
        if 'free_days_until' in vals or 'empty_returned' in vals:
            vals.setdefault('detention_alerted', False)
        return super().write(vals)

    @api.depends('size', 'container_type')
    def _compute_teu(self):
        for rec in self:
            rec.teu = TEU_BY_SIZE.get(rec.size, 2.0)

    @api.depends('container_number')
    def _compute_check_digit(self):
        for rec in self:
            num = rec.container_number or ''
            rec.check_digit_ok = bool(CONTAINER_RE.match(num)) and \
                iso6346_check_digit(num) == int(num[-1])

    @api.depends('trip_id.state', 'empty_returned')
    def _compute_status(self):
        mapping = {'planned': 'awaiting', 'loading': 'loaded', 'in_transit': 'in_transit',
                   'at_border': 'at_border', 'delivered': 'delivered', 'closed': 'delivered'}
        for rec in self:
            if rec.empty_returned:
                rec.status = 'returned'
            else:
                rec.status = mapping.get(rec.trip_id.state, 'awaiting')

    @api.depends('free_days_until', 'empty_returned', 'empty_return_date')
    def _compute_detention(self):
        today = fields.Date.context_today(self)
        for rec in self:
            end = rec.empty_return_date if rec.empty_returned else today
            if rec.free_days_until and end and end > rec.free_days_until:
                rec.detention_days = (end - rec.free_days_until).days
            else:
                rec.detention_days = 0

    @api.model
    def _cron_update_detention(self):
        """Daily: refresh detention days and alert the job officer once per container."""
        containers = self.search([('free_days_until', '!=', False),
                                  ('empty_returned', '=', False)])
        containers._compute_detention()
        for ctr in containers.filtered(lambda c: c.detention_days > 0 and not c.detention_alerted):
            job = ctr.shipment_id
            job.activity_schedule(
                'mail.mail_activity_data_todo',
                user_id=job.user_id.id or self.env.ref('base.user_admin').id,
                summary=_('Detention running: %s', ctr.container_number),
                note=_('Container %(ctr)s is %(days)s day(s) past its free time. Return the '
                       'empty or bill detention.', ctr=ctr.container_number,
                       days=ctr.detention_days))
            ctr.detention_alerted = True

