from odoo import _, fields, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    freight_shipment_id = fields.Many2one('freight.shipment', 'Freight Job', copy=False,
                                          groups='freight_logistics.group_freight_user')
    freight_origin_id = fields.Many2one('freight.location', 'Origin')
    freight_destination_id = fields.Many2one('freight.location', 'Destination')
    freight_direction = fields.Selection([
        ('import', 'Local Import'), ('transit', 'Transit'), ('export', 'Export')],
        default='transit')
    freight_bl_number = fields.Char('BL / AWB No.')
    is_freight_order = fields.Boolean(compute='_compute_is_freight_order')

    def _compute_is_freight_order(self):
        for order in self:
            order.is_freight_order = any(order.order_line.product_id.mapped('is_freight_service'))

    def action_confirm(self):
        res = super().action_confirm()
        # salespeople may confirm without freight rights; the job is still created
        Shipment = self.env['freight.shipment'].sudo()
        for order in self.sudo().filtered(lambda o: o.is_freight_order):
            vals = {
                'sale_order_id': order.id,
                'currency_id': order.currency_id.id,
                'origin_id': order.freight_origin_id.id,
                'destination_id': order.freight_destination_id.id,
                'customs_required': any(order.order_line.product_id.mapped(
                    lambda p: p.freight_charge_type == 'clearing')),
            }
            job = order.freight_shipment_id
            if job:
                revived = job.state == 'cancel'
                job.write(vals)
                if job.state in ('draft', 'cancel'):
                    job.state = 'booked'
                    job._log_milestone('booked', note=order.name)
                if revived:
                    job.message_post(body=_('Re-booked: sales order %s was confirmed again.',
                                            order.name))
            else:
                vals.update({
                    'partner_id': order.partner_id.id,
                    'direction': order.freight_direction or 'transit',
                    'bl_number': order.freight_bl_number,
                    'company_id': order.company_id.id,
                    'state': 'booked',
                })
                order.freight_shipment_id = Shipment.create(vals)
                order.freight_shipment_id._log_milestone('booked', note=order.name)
        return res

    def _prepare_invoice(self):
        vals = super()._prepare_invoice()
        job = self.sudo().freight_shipment_id
        if job:
            vals['shipment_id'] = job.id
        return vals

    def _action_cancel(self):
        """Cancelling the order cancels a job that has not moved yet.
        Once trucks are rolling, the job must be handled by operations first."""
        jobs = self.sudo().freight_shipment_id.filtered(lambda j: j.state != 'cancel')
        moving = jobs.filtered(lambda j: j.state not in ('draft', 'booked', 'at_port'))
        if moving:
            raise UserError(_(
                'Freight job %(jobs)s is already %(state)s. Ask operations to deal with the '
                'trucks before cancelling this order.',
                jobs=', '.join(moving.mapped('name')),
                state=moving[0]._fields['state'].convert_to_export(moving[0].state, moving[0])))
        res = super()._action_cancel()
        jobs.action_cancel()
        return res

    def action_view_freight_shipment(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'freight.shipment',
            'view_mode': 'form',
            'res_id': self.freight_shipment_id.id,
        }
