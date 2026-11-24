from odoo import fields, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    freight_shipment_id = fields.Many2one('freight.shipment', 'Freight Job', copy=False)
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
        Shipment = self.env['freight.shipment']
        for order in self.filtered(lambda o: o.is_freight_order):
            vals = {
                'sale_order_id': order.id,
                'currency_id': order.currency_id.id,
                'origin_id': order.freight_origin_id.id,
                'destination_id': order.freight_destination_id.id,
                'customs_required': any(order.order_line.product_id.mapped(
                    lambda p: p.freight_charge_type == 'clearing')),
            }
            if order.freight_shipment_id:
                order.freight_shipment_id.write(vals)
                if order.freight_shipment_id.state == 'draft':
                    order.freight_shipment_id.state = 'booked'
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
        if self.freight_shipment_id:
            vals['shipment_id'] = self.freight_shipment_id.id
        return vals

    def action_view_freight_shipment(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'freight.shipment',
            'view_mode': 'form',
            'res_id': self.freight_shipment_id.id,
        }
