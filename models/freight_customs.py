from odoo import _, api, fields, models
from odoo.exceptions import UserError


class FreightCustomsEntry(models.Model):
    """Optional customs clearing service (KRA iCMS / Simba entry)."""
    _name = 'freight.customs.entry'
    _description = 'Customs Entry'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _rec_name = 'entry_number'
    _order = 'id desc'

    shipment_id = fields.Many2one('freight.shipment', required=True, ondelete='cascade',
                                  index=True)
    partner_id = fields.Many2one(related='shipment_id.partner_id', store=True)
    company_id = fields.Many2one(related='shipment_id.company_id', store=True)
    company_currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')
    entry_number = fields.Char('Entry No.', tracking=True, copy=False,
                               default=lambda self: _('Draft Entry'))
    regime = fields.Selection([
        ('home_use', 'Import for Home Use'),
        ('transit', 'Transit (T1)'),
        ('warehouse', 'Bonded Warehouse'),
        ('export', 'Export'),
    ], default='home_use', required=True)
    idf_number = fields.Char('IDF No.')
    ucr_number = fields.Char('UCR No.')
    clearing_agent_id = fields.Many2one('res.partner', 'Clearing Agent',
                                        help='Leave empty if cleared in-house')
    lodged_date = fields.Date()
    assessed_date = fields.Date()
    release_date = fields.Date(tracking=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('lodged', 'Lodged'), ('assessed', 'Assessed'),
        ('paid', 'Duty Paid'), ('released', 'Released'),
    ], default='draft', required=True, tracking=True)

    customs_value = fields.Monetary('Customs Value (CIF)', currency_field='currency_id')
    currency_id = fields.Many2one('res.currency', required=True,
                                  default=lambda self: self.env.company.currency_id)
    import_duty = fields.Monetary(currency_field='currency_id')
    excise_duty = fields.Monetary(currency_field='currency_id')
    vat_amount = fields.Monetary('VAT', currency_field='currency_id')
    idf_fee = fields.Monetary('IDF Fee', currency_field='currency_id')
    rdl_amount = fields.Monetary('Railway Development Levy', currency_field='currency_id')
    other_taxes = fields.Monetary(currency_field='currency_id')
    total_duty = fields.Monetary(compute='_compute_totals', store=True,
                                 currency_field='currency_id',
                                 help='Paid on behalf of the client and re-billed '
                                      'as a disbursement (not revenue).')
    duty_payment_ref = fields.Char('Payment Slip / Bank Ref')
    agent_fee = fields.Monetary('Agent / Clearing Cost', currency_field='currency_id',
                                help='Our cost if an external agent clears the entry')
    agent_fee_company = fields.Monetary(compute='_compute_totals', store=True,
                                        currency_field='company_currency_id')

    @api.depends('import_duty', 'excise_duty', 'vat_amount', 'idf_fee', 'rdl_amount',
                 'other_taxes', 'agent_fee', 'currency_id', 'lodged_date', 'company_id')
    def _compute_totals(self):
        for rec in self:
            rec.total_duty = (rec.import_duty + rec.excise_duty + rec.vat_amount +
                              rec.idf_fee + rec.rdl_amount + rec.other_taxes)
            company = rec.company_id or self.env.company
            rec.agent_fee_company = rec.currency_id._convert(
                rec.agent_fee, company.currency_id, company,
                rec.lodged_date or fields.Date.today())

    def _set_state(self, state, date_field, allowed, action, milestone=False):
        labels = dict(self._fields['state']._description_selection(self.env))
        for rec in self:
            if rec.state not in allowed:
                raise UserError(_(
                    'You cannot "%(action)s" on customs entry %(entry)s while it is '
                    '%(state)s. Allowed from: %(allowed)s.',
                    action=action, entry=rec.entry_number, state=labels[rec.state],
                    allowed=', '.join(labels[s] for s in allowed)))
        for rec in self:
            rec.write({'state': state, date_field: fields.Date.context_today(rec)}
                      if date_field else {'state': state})
            if milestone:
                rec.shipment_id._log_milestone(milestone, note=rec.entry_number)

    def action_lodge(self):
        self._set_state('lodged', 'lodged_date', ['draft'], _('Lodge Entry'), 'customs_lodged')

    def action_assess(self):
        self._set_state('assessed', 'assessed_date', ['lodged'], _('Assessed'))

    def action_paid(self):
        self._set_state('paid', False, ['assessed'], _('Duty Paid'))

    def action_release(self):
        self._set_state('released', 'release_date', ['paid'], _('Released'),
                        'customs_released')
