from odoo import _, api, fields, models
from odoo.exceptions import UserError

SHIPMENT_STATES = [
    ('draft', 'Inquiry'),
    ('booked', 'Booked'),
    ('at_port', 'At Port / ICD'),
    ('in_transit', 'In Transit'),
    ('at_border', 'At Border'),
    ('delivered', 'Delivered (POD)'),
    ('invoiced', 'Invoiced'),
    ('done', 'Closed'),
    ('cancel', 'Cancelled'),
]


class FreightShipment(models.Model):
    """A freight job: one Bill of Lading / AWB for one customer."""
    _name = 'freight.shipment'
    _description = 'Freight Shipment / Job'
    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    # ---------------------------------------------------------------- header
    name = fields.Char('Job No.', required=True, copy=False, readonly=True,
                       default=lambda self: _('New'), tracking=True)
    company_id = fields.Many2one('res.company', required=True,
                                 default=lambda self: self.env.company)
    company_currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')
    partner_id = fields.Many2one('res.partner', 'Customer', required=True, tracking=True,
                                 index=True)
    consignee_id = fields.Many2one('res.partner', 'Consignee')
    user_id = fields.Many2one('res.users', 'Operations Officer',
                              default=lambda self: self.env.user, tracking=True)
    sale_order_id = fields.Many2one('sale.order', 'Quotation / Order', copy=False,
                                    tracking=True)
    currency_id = fields.Many2one('res.currency', 'Billing Currency', required=True,
                                  default=lambda self: self.env.ref('base.USD',
                                                                    raise_if_not_found=False)
                                  or self.env.company.currency_id)
    state = fields.Selection(SHIPMENT_STATES, default='draft', required=True,
                             tracking=True, group_expand=True, copy=False)
    booking_date = fields.Date(default=fields.Date.context_today)

    # -------------------------------------------------------------- transport
    transport_mode = fields.Selection([
        ('sea', 'Sea (Container)'), ('air', 'Air'), ('road', 'Road Only')],
        default='sea', required=True)
    direction = fields.Selection([
        ('import', 'Local Import (Kenya)'),
        ('transit', 'Transit (to neighbouring country)'),
        ('export', 'Export'),
    ], default='transit', required=True, tracking=True)
    bl_number = fields.Char('Bill of Lading No.', tracking=True, index=True)
    awb_number = fields.Char('Airway Bill No.', tracking=True)
    shipping_line_id = fields.Many2one('res.partner', 'Shipping Line / Airline')
    vessel_name = fields.Char()
    voyage_number = fields.Char()
    eta_port = fields.Date('ETA at Port')
    origin_id = fields.Many2one('freight.location', 'Origin', tracking=True)
    destination_id = fields.Many2one('freight.location', 'Final Destination', tracking=True)

    # ----------------------------------------------------------- cargo/manifest
    cargo_description = fields.Text('Cargo Description')
    hs_code = fields.Char('HS Code')
    package_count = fields.Integer('No. of Packages')
    gross_weight_kg = fields.Float('Gross Weight (kg)')
    volume_cbm = fields.Float('Volume (CBM)')
    container_ids = fields.One2many('freight.container', 'shipment_id', 'Containers')
    container_count = fields.Integer(compute='_compute_counts', compute_sudo=True)

    # ---------------------------------------------------- transit references
    tgl_number = fields.Char('Transit Goods Licence (TGL)', tracking=True)
    icms_entry_ref = fields.Char('KRA iCMS Entry Ref', tracking=True)
    raddex_ref = fields.Char('RADDEx Ref')
    rects_ref = fields.Char('RECTS / e-Seal Ref',
                            help='Regional Electronic Cargo Tracking System seal reference')
    bond_ref = fields.Char('Transit Bond Ref')

    # --------------------------------------------------------------- execution
    trip_ids = fields.One2many('freight.trip', 'shipment_id', 'Trips')
    trip_count = fields.Integer(compute='_compute_counts', compute_sudo=True)
    milestone_ids = fields.One2many('freight.milestone', 'shipment_id', 'Milestones')
    customs_required = fields.Boolean('Customs Clearing Service', tracking=True)
    customs_entry_ids = fields.One2many('freight.customs.entry', 'shipment_id',
                                        'Customs Entries')
    document_ids = fields.One2many('freight.document', 'shipment_id', 'Documents')
    documents_complete = fields.Boolean(compute='_compute_documents_complete', store=True)

    # --------------------------------------------------------------------- POD
    pod_date = fields.Datetime('Delivered On', tracking=True, copy=False)
    pod_received_by = fields.Char('Received By', copy=False)
    pod_file = fields.Binary('Signed POD', attachment=True, copy=False)
    pod_filename = fields.Char(copy=False)

    # ---------------------------------------------------- billing & costing
    invoice_ids = fields.One2many('account.move', 'shipment_id', 'Invoices')
    invoice_count = fields.Integer(compute='_compute_counts', compute_sudo=True)
    revenue_company = fields.Monetary(
        'Revenue', compute='_compute_revenue', store=True,
        currency_field='company_currency_id',
        help='Posted invoices (excl. tax), or the confirmed order if not yet invoiced. '
             'Disbursement lines are excluded.')
    cost_company = fields.Monetary('Direct Cost', compute='_compute_profit', store=True,
                                   currency_field='company_currency_id')
    profit_company = fields.Monetary('Profit', compute='_compute_profit', store=True,
                                     currency_field='company_currency_id')
    margin_percent = fields.Float('Margin %', compute='_compute_profit', store=True,
                                  aggregator='avg')

    # ================================================================ computes
    @api.depends('container_ids', 'trip_ids', 'invoice_ids')
    def _compute_counts(self):
        for rec in self:
            rec.container_count = len(rec.container_ids)
            rec.trip_count = len(rec.trip_ids)
            rec.invoice_count = len(rec.invoice_ids)

    @api.depends('document_ids.received', 'document_ids.mandatory')
    def _compute_documents_complete(self):
        for rec in self:
            mandatory = rec.document_ids.filtered('mandatory')
            rec.documents_complete = bool(mandatory) and all(mandatory.mapped('received'))

    @api.depends('invoice_ids.state', 'invoice_ids.amount_untaxed_signed',
                 'sale_order_id.amount_untaxed', 'sale_order_id.state')
    def _compute_revenue(self):
        # kept separate from costs: trips depend on revenue, costs depend on trips
        for rec in self:
            posted = rec.invoice_ids.filtered(
                lambda m: m.state == 'posted' and m.move_type in ('out_invoice', 'out_refund'))
            if posted:
                # exclude disbursement lines (duties re-billed at cost)
                # balance is in company currency and already signed: income lines are
                # credits (negative) on invoices, debits (positive) on refunds, and a
                # discount line on an invoice is a debit. So revenue = -sum(balance).
                revenue = -sum(posted.invoice_line_ids.filtered(
                    lambda l: l.display_type == 'product'
                    and l.product_id.freight_charge_type != 'disbursement'
                ).mapped('balance'))
            elif rec.sale_order_id and rec.sale_order_id.state == 'sale':
                so = rec.sale_order_id
                amount = sum(so.order_line.filtered(
                    lambda l: l.product_id.freight_charge_type != 'disbursement'
                ).mapped('price_subtotal'))
                revenue = so.currency_id._convert(
                    amount, rec.company_currency_id, rec.company_id,
                    so.date_order or fields.Date.today())
            else:
                revenue = 0.0
            rec.revenue_company = revenue

    @api.depends('revenue_company', 'trip_ids.cost_total', 'customs_entry_ids.agent_fee_company')
    def _compute_profit(self):
        for rec in self:
            revenue = rec.revenue_company
            cost = sum(rec.trip_ids.mapped('cost_total')) + \
                sum(rec.customs_entry_ids.mapped('agent_fee_company'))
            rec.cost_company = cost
            rec.profit_company = revenue - cost
            rec.margin_percent = (revenue - cost) / revenue * 100 if revenue else 0.0

    def _compute_access_url(self):
        super()._compute_access_url()
        for rec in self:
            rec.access_url = f'/my/shipments/{rec.id}'

    # ================================================================== ORM
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('freight.shipment') or _('New')
        records = super().create(vals_list)
        for rec in records:
            if not rec.document_ids:
                rec._create_default_documents()
        return records

    def write(self, vals):
        res = super().write(vals)
        if 'customs_required' in vals:
            for rec in self.filtered('customs_required'):
                rec._create_default_documents(customs_only=True)
        return res

    def _create_default_documents(self, customs_only=False):
        """Seed the document checklist for East African transit."""
        self.ensure_one()
        Doc = self.env['freight.document']
        existing = set(self.document_ids.mapped('doc_type'))
        base = [('bl', True), ('commercial_invoice', True), ('packing_list', True)]
        if self.direction == 'transit':
            base += [('tgl', True), ('transit_bond', False)]
        customs = [('idf', self.direction == 'import'), ('certificate_origin', False),
                   ('kebs_coc', False), ('customs_entry', True), ('release_order', True)]
        todo = customs if customs_only else base + (customs if self.customs_required else [])
        Doc.create([{'shipment_id': self.id, 'doc_type': t, 'mandatory': m}
                    for t, m in todo if t not in existing])

    # ================================================================ actions
    def _log_milestone(self, code, note=False, location=False):
        self.ensure_one()
        self.env['freight.milestone'].create({
            'shipment_id': self.id,
            'code': code,
            'location_id': location and location.id,
            'note': note,
        })

    def _check_state(self, allowed, action):
        """Block an action unless every job is in one of the allowed states."""
        labels = dict(self._fields['state']._description_selection(self.env))
        for rec in self:
            if rec.state not in allowed:
                raise UserError(_(
                    'You cannot "%(action)s" on %(job)s while it is %(state)s. '
                    'Allowed from: %(allowed)s.',
                    action=action, job=rec.name, state=labels[rec.state],
                    allowed=', '.join(labels[s] for s in allowed)))

    def action_book(self):
        self._check_state(['draft'], _('Confirm Booking'))
        for rec in self:
            if not rec.container_ids and rec.transport_mode == 'sea':
                raise UserError(_('Add at least one container before booking %s.', rec.name))
            rec.state = 'booked'
            rec._log_milestone('booked')

    def action_at_port(self):
        self._check_state(['booked'], _('Discharged at Port/ICD'))
        for rec in self:
            rec.state = 'at_port'
            rec._log_milestone('discharged', location=rec.origin_id)

    def action_start_transit(self):
        self._check_state(['booked', 'at_port'], _('Release for Transit'))
        for rec in self:
            if rec.direction == 'transit' and not rec.tgl_number:
                raise UserError(_('Enter the Transit Goods Licence (TGL) number before '
                                  'releasing %s for transit.', rec.name))
            if rec.customs_required and rec.customs_entry_ids.filtered(
                    lambda c: c.state != 'released'):
                raise UserError(_('Customs entries on %s are not yet released.', rec.name))
            rec.state = 'in_transit'
            rec._log_milestone('departed', location=rec.origin_id)

    def action_deliver(self):
        self._check_state(['in_transit', 'at_border'], _('Confirm Delivery (POD)'))
        for rec in self:
            if not rec.pod_file:
                raise UserError(_('Attach the signed Proof of Delivery (POD) first.'))
            open_trips = rec.trip_ids.filtered(
                lambda t: t.state not in ('delivered', 'closed', 'cancel'))
            if open_trips:
                raise UserError(_('Trips %s have not arrived yet.',
                                  ', '.join(open_trips.mapped('name'))))
            rec.write({'state': 'delivered',
                       'pod_date': rec.pod_date or fields.Datetime.now()})
            rec._log_milestone('delivered', location=rec.destination_id,
                               note=rec.pod_received_by and _('Received by %s', rec.pod_received_by))
            rec._auto_mark_invoiced()

    def _has_posted_invoice(self):
        self.ensure_one()
        return bool(self.sudo().invoice_ids.filtered(
            lambda m: m.state == 'posted' and m.move_type == 'out_invoice'))

    def action_mark_invoiced(self):
        self._check_state(['delivered'], _('Mark Invoiced'))
        for rec in self:
            if not rec._has_posted_invoice():
                raise UserError(_('%s has no posted customer invoice yet.', rec.name))
        self.write({'state': 'invoiced'})

    def _auto_mark_invoiced(self):
        """Delivered job + posted invoice -> Invoiced, without a manual click."""
        for rec in self.filtered(lambda r: r.state == 'delivered'):
            if rec._has_posted_invoice():
                rec.state = 'invoiced'

    def _on_trips_progress(self):
        """Called by trips: move the job forward when its trucks move."""
        for rec in self:
            trips = rec.trip_ids.filtered(lambda t: t.state != 'cancel')
            if not trips:
                continue
            if any(t.state == 'at_border' for t in trips):
                if rec.state in ('booked', 'at_port', 'in_transit'):
                    rec.state = 'at_border'
            elif any(t.state in ('in_transit', 'delivered', 'closed') for t in trips):
                if rec.state in ('booked', 'at_port', 'at_border'):
                    rec.state = 'in_transit'
            if rec.state in ('in_transit', 'at_border') and \
                    all(t.state in ('delivered', 'closed') for t in trips):
                if rec.pod_file:
                    rec.action_deliver()
                else:
                    rec.activity_schedule(
                        'mail.mail_activity_data_todo',
                        user_id=rec.user_id.id or self.env.uid,
                        summary=_('Upload signed POD'),
                        note=_('All trucks have arrived. Attach the signed POD and '
                               'confirm delivery.'))

    def action_close(self):
        self._check_state(['invoiced'], _('Close Job'))
        for rec in self:
            if rec.trip_ids.filtered(lambda t: t.state not in ('closed', 'cancel')):
                raise UserError(_('Close all trip sheets on %s first.', rec.name))
        self.write({'state': 'done'})

    def action_cancel(self):
        self._check_state(['draft', 'booked', 'at_port'], _('Cancel'))
        for rec in self:
            # trucks still at the port (planned or loading) are released with the job
            rec.trip_ids.filtered(lambda t: t.state in ('planned', 'loading')).action_cancel()
            rec.container_ids.write({'trip_id': False})
        self.write({'state': 'cancel'})

    def action_reset_draft(self):
        self._check_state(['cancel'], _('Reset to Inquiry'))
        self.write({'state': 'draft'})

    def action_create_quotation(self):
        """Inquiry -> Quote: open a new quotation pre-filled from this job."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order',
            'view_mode': 'form',
            'context': {
                'default_partner_id': self.partner_id.id,
                'default_freight_shipment_id': self.id,
                'default_freight_origin_id': self.origin_id.id,
                'default_freight_destination_id': self.destination_id.id,
            },
        }

    def action_create_trips(self):
        """One trip per truck: 1 x 40ft or 2 x 20ft per prime mover."""
        self._check_state(['booked', 'at_port', 'in_transit', 'at_border'], _('Assign Trucks'))
        Trip = self.env['freight.trip']
        for rec in self:
            pending = rec.container_ids.filtered(lambda c: not c.trip_id)
            if not pending:
                raise UserError(_('All containers on %s are already assigned to trips.', rec.name))
            twenties = pending.filtered(lambda c: c.size == '20')
            others = pending - twenties
            groups = [c for c in others] + [twenties[i:i + 2] for i in range(0, len(twenties), 2)]
            for group in groups:
                trip = Trip.create({
                    'shipment_id': rec.id,
                    'origin_id': rec.origin_id.id,
                    'destination_id': rec.destination_id.id,
                })
                group.write({'trip_id': trip.id})
        return self.action_view_trips()

    def action_view_trips(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Trips'),
            'res_model': 'freight.trip',
            'view_mode': 'list,form',
            'domain': [('shipment_id', '=', self.id)],
            'context': {'default_shipment_id': self.id},
        }

    def action_view_invoices(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'account.action_move_out_invoice_type')
        action['domain'] = [('shipment_id', '=', self.id)]
        action['context'] = {'default_move_type': 'out_invoice',
                             'default_shipment_id': self.id,
                             'default_partner_id': self.partner_id.id}
        return action

    def action_preview(self):
        """Open the job as the customer sees it on the portal."""
        self.ensure_one()
        return {'type': 'ir.actions.act_url', 'target': 'new', 'url': self.get_portal_url()}

    def action_view_sale_order(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order',
            'view_mode': 'form',
            'res_id': self.sale_order_id.id,
        }


class FreightMilestone(models.Model):
    """Customer-visible tracking events (shown on the portal)."""
    _name = 'freight.milestone'
    _description = 'Shipment Milestone'
    _order = 'event_datetime desc, id desc'

    shipment_id = fields.Many2one('freight.shipment', required=True, ondelete='cascade',
                                  index=True)
    trip_id = fields.Many2one('freight.trip', ondelete='set null')
    container_id = fields.Many2one('freight.container', ondelete='set null')
    code = fields.Selection([
        ('booked', 'Booking Confirmed'),
        ('vessel_arrived', 'Vessel Arrived'),
        ('discharged', 'Discharged at Port / ICD'),
        ('customs_lodged', 'Customs Entry Lodged'),
        ('customs_released', 'Customs Released'),
        ('loaded', 'Loaded on Truck'),
        ('departed', 'Departed'),
        ('checkpoint', 'Checkpoint / Weighbridge'),
        ('border_arrived', 'Arrived at Border'),
        ('border_cleared', 'Cleared Border'),
        ('arrived', 'Arrived at Destination'),
        ('delivered', 'Delivered (POD)'),
        ('empty_returned', 'Empty Container Returned'),
        ('delay', 'Delay / Incident'),
    ], required=True)
    event_datetime = fields.Datetime('Date/Time', required=True, default=fields.Datetime.now)
    location_id = fields.Many2one('freight.location')
    note = fields.Char()
    portal_visible = fields.Boolean('Visible to Customer', default=True)


class FreightDocument(models.Model):
    """Document checklist line (Commercial Invoice, Packing List, CoO, TGL...)."""
    _name = 'freight.document'
    _description = 'Shipment Document'
    _order = 'mandatory desc, doc_type'

    shipment_id = fields.Many2one('freight.shipment', required=True, ondelete='cascade',
                                  index=True)
    doc_type = fields.Selection([
        ('bl', 'Bill of Lading / AWB'),
        ('commercial_invoice', 'Commercial Invoice'),
        ('packing_list', 'Packing List'),
        ('certificate_origin', 'Certificate of Origin'),
        ('idf', 'Import Declaration Form (IDF)'),
        ('kebs_coc', 'KEBS / PVoC Certificate of Conformity'),
        ('customs_entry', 'Customs Entry'),
        ('release_order', 'Release Order'),
        ('tgl', 'Transit Goods Licence'),
        ('transit_bond', 'Transit Bond'),
        ('delivery_order', 'Delivery Order'),
        ('other', 'Other'),
    ], required=True)
    reference = fields.Char()
    mandatory = fields.Boolean(default=True)
    received = fields.Boolean()
    received_date = fields.Date()
    file = fields.Binary(attachment=True)
    filename = fields.Char()
    portal_visible = fields.Boolean('Customer can download')

    @api.onchange('file')
    def _onchange_file(self):
        for doc in self:
            if doc.file and not doc.received:
                doc.received = True
                doc.received_date = fields.Date.context_today(doc)
