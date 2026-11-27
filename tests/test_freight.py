import base64
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged, new_test_user
from odoo.tools import mute_logger

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class TestFreight(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        # run as a realistic user: freight manager + fleet + sales rights
        cls.env.user.group_ids = [Command.link(ref(x).id) for x in (
            'freight_logistics.group_freight_manager', 'fleet.fleet_group_manager',
            'sales_team.group_sale_manager')]
        cls.mombasa = ref('freight_logistics.loc_mombasa')
        cls.kampala = ref('freight_logistics.loc_kampala')
        cls.malaba = ref('freight_logistics.loc_malaba')
        cls.customer = cls.env['res.partner'].create({'name': 'Kampala Traders'})
        cls.driver = cls.env['res.partner'].create({'name': 'John Otieno'})
        cls.driver2 = cls.env['res.partner'].create({'name': 'Peter Mwangi'})
        brand = cls.env['fleet.vehicle.model.brand'].create({'name': 'Mercedes'})
        model = cls.env['fleet.vehicle.model'].create({'name': 'Actros', 'brand_id': brand.id})
        cls.truck = cls.env['fleet.vehicle'].create(
            {'model_id': model.id, 'license_plate': 'KDA 1A', 'freight_role': 'prime_mover'})
        cls.truck2 = cls.env['fleet.vehicle'].create(
            {'model_id': model.id, 'license_plate': 'KDA 2B', 'freight_role': 'prime_mover'})
        cls.transport = cls.env['product.product'].create({
            'name': 'Transport', 'type': 'service', 'is_freight_service': True,
            'freight_charge_type': 'transport', 'taxes_id': [Command.clear()]})
        cls.discount = cls.env['product.product'].create({
            'name': 'Discount', 'type': 'service', 'taxes_id': [Command.clear()]})

    # ------------------------------------------------------------ helpers
    def _job(self, **vals):
        return self.env['freight.shipment'].create({
            'partner_id': self.customer.id, 'origin_id': self.mombasa.id,
            'destination_id': self.kampala.id, 'tgl_number': 'TGL-1',
            'currency_id': self.env.company.currency_id.id,
            'container_ids': [Command.create({'container_number': 'CSQU3054383', 'size': '40'})],
            **vals})

    def _booked_trip(self, job=None, truck=None, driver=None):
        job = job or self._job()
        if job.state == 'draft':
            job.action_book()
        job.action_create_trips()
        trip = job.trip_ids[:1]
        trip.write({'truck_id': (truck or self.truck).id, 'driver_id': (driver or self.driver).id})
        trip.action_load_route()
        return job, trip

    def _invoice(self, job, lines, move_type='out_invoice'):
        move = self.env['account.move'].create({
            'move_type': move_type, 'partner_id': self.customer.id,
            'invoice_date': fields.Date.today(), 'shipment_id': job.id,
            'invoice_line_ids': [Command.create({'product_id': p.id, 'quantity': 1,
                                                 'price_unit': price, 'tax_ids': []})
                                 for p, price in lines]})
        move.action_post()
        return move

    # ------------------------------------------------------------ 1. revenue
    def test_revenue_with_discount_line(self):
        job = self._job()
        self._invoice(job, [(self.transport, 1000), (self.discount, -100)])
        self.assertAlmostEqual(job.revenue_company, 900.0)

    def test_revenue_with_refund(self):
        job = self._job()
        self._invoice(job, [(self.transport, 1000)])
        self._invoice(job, [(self.transport, 300)], move_type='out_refund')
        self.assertAlmostEqual(job.revenue_company, 700.0)

    # ------------------------------------------------------------ 2. border crash
    def test_border_without_border_leg_gives_clear_error(self):
        job, trip = self._booked_trip()
        trip.leg_ids.unlink()
        trip.action_start_loading()
        trip.current_location_id = False
        trip.action_depart()
        with self.assertRaisesRegex(UserError, 'No border post found'):
            trip.action_arrive_border()

    # ------------------------------------------------------------ 3. state order
    def test_trip_cannot_skip_steps(self):
        job, trip = self._booked_trip()
        with self.assertRaises(UserError):
            trip.action_deliver()          # Planned -> Delivered
        with self.assertRaises(UserError):
            trip.action_depart()           # Planned -> In Transit
        trip.write({'truck_id': False})
        with self.assertRaisesRegex(UserError, 'prime mover'):
            trip.action_start_loading()

    def test_trip_needs_booked_job(self):
        job = self._job()
        trip = self.env['freight.trip'].create({
            'shipment_id': job.id, 'truck_id': self.truck.id, 'driver_id': self.driver.id})
        with self.assertRaisesRegex(UserError, 'must be booked'):
            trip.action_start_loading()

    def test_closed_job_cannot_reset_and_invoiced_needs_invoice(self):
        job = self._job()
        with self.assertRaises(UserError):
            job.action_reset_draft()
        job.write({'state': 'delivered'})
        with self.assertRaisesRegex(UserError, 'no posted customer invoice'):
            job.action_mark_invoiced()
        job.write({'state': 'done'})
        with self.assertRaises(UserError):
            job.action_reset_draft()
        with self.assertRaises(UserError):
            job.action_cancel()

    # ------------------------------------------------------------ 4. auto progress
    def test_job_follows_its_trips(self):
        job, trip = self._booked_trip()
        trip.action_start_loading()
        trip.action_depart()
        self.assertEqual(job.state, 'in_transit')
        trip.action_arrive_border()
        self.assertEqual(job.state, 'at_border')
        trip.action_clear_border()
        self.assertEqual(job.state, 'in_transit')
        trip.action_deliver()
        # no POD yet: job waits, officer gets a to-do
        self.assertEqual(job.state, 'in_transit')
        self.assertIn('Upload signed POD', job.activity_ids.mapped('summary'))
        job.write({'pod_file': base64.b64encode(b'%PDF-1.4'), 'pod_filename': 'pod.pdf'})
        job.action_deliver()
        self.assertEqual(job.state, 'delivered')
        self._invoice(job, [(self.transport, 1000)])
        self.assertEqual(job.state, 'invoiced')
        with self.assertRaisesRegex(UserError, 'Close all trip sheets'):
            job.action_close()
        trip.odometer_end = trip.odometer_start + 1000
        trip.action_close()
        job.action_close()
        self.assertEqual(job.state, 'done')

    def test_depart_requires_tgl(self):
        job, trip = self._booked_trip(self._job(tgl_number=False))
        trip.action_start_loading()
        with self.assertRaisesRegex(UserError, 'Transit Goods Licence'):
            trip.action_depart()

    def test_sale_order_cancel(self):
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'order_line': [Command.create({'product_id': self.transport.id, 'price_unit': 1000})]})
        order.action_confirm()
        job = order.freight_shipment_id
        self.assertEqual(job.state, 'booked')
        order._action_cancel()
        self.assertEqual(job.state, 'cancel')

        order2 = self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'order_line': [Command.create({'product_id': self.transport.id, 'price_unit': 1000})]})
        order2.action_confirm()
        job2 = order2.freight_shipment_id
        job2.write({'tgl_number': 'TGL-2', 'origin_id': self.mombasa.id,
                    'destination_id': self.kampala.id, 'container_ids': [
            Command.create({'container_number': 'CSQU3054383'})]})
        job2, trip = self._booked_trip(job2)
        trip.action_start_loading()
        trip.action_depart()
        with self.assertRaisesRegex(UserError, 'already'):
            order2._action_cancel()

    # ------------------------------------------------------------ 5. security
    def test_access_groups(self):
        job = self._job()
        employee = new_test_user(self.env, login='emp', groups='base.group_user')
        with self.assertRaises(AccessError):
            job.with_user(employee).read(['name'])
        user = new_test_user(self.env, login='fuser',
                             groups='freight_logistics.group_freight_user')
        job.with_user(user).read(['name', 'trip_count', 'invoice_count'])
        with self.assertRaises(AccessError):
            job.with_user(user).unlink()
        manager = new_test_user(self.env, login='fmgr',
                                groups='freight_logistics.group_freight_manager')
        job.with_user(manager).unlink()

    def test_multi_company_trips(self):
        job, trip = self._booked_trip()
        trip.expense_ids = [Command.create({'amount': 10})]
        other = self.setup_other_company(name='Other Co')['company']
        user = new_test_user(self.env, login='other', company_id=other.id,
                             company_ids=[Command.set(other.ids)],
                             groups='freight_logistics.group_freight_manager')
        for model, rec in [('freight.trip', trip), ('freight.container', job.container_ids),
                           ('freight.trip.expense', trip.expense_ids),
                           ('freight.trip.leg', trip.leg_ids)]:
            self.assertFalse(self.env[model].with_user(user).search([('id', 'in', rec.ids)]),
                             model)

    # ------------------------------------------------------------ 6. containers
    def test_container_rules(self):
        job = self._job()
        with self.assertRaisesRegex(ValidationError, 'check digit'):
            job.container_ids = [Command.create({'container_number': 'CSQU3054384'})]
        with self.assertRaises(Exception), mute_logger('odoo.sql_db'):
            with self.env.cr.savepoint():
                job.container_ids = [Command.create({'container_number': 'CSQU3054383'})]
                self.env.flush_all()
        ctr = self.env['freight.container'].create(
            {'shipment_id': self._job(container_ids=[]).id, 'container_number': 'csqu 3054383'})
        self.assertEqual(ctr.container_number, 'CSQU3054383')

    def test_teu_and_vehicle_default(self):
        job = self._job(container_ids=[Command.create({'container_number': 'CSQU3054383',
                                                       'size': '45'})])
        self.assertEqual(job.container_ids.teu, 2.25)
        car = self.env['fleet.vehicle'].create({'model_id': self.truck.model_id.id})
        self.assertFalse(car.freight_role)

    def test_driver_double_booking(self):
        job, trip = self._booked_trip()
        trip.action_start_loading()
        job2 = self._job()
        job2, trip2 = self._booked_trip(job2, truck=self.truck2)
        with self.assertRaisesRegex(UserError, 'Driver'):
            trip2.action_start_loading()

    def test_customs_fee_follows_lodged_date(self):
        eur = self.setup_other_currency('EUR', rates=[('2020-01-01', 2.0), ('2025-01-01', 4.0)])
        entry = self.env['freight.customs.entry'].create({
            'shipment_id': self._job().id, 'currency_id': eur.id, 'agent_fee': 100,
            'lodged_date': '2021-06-01'})
        self.assertAlmostEqual(entry.agent_fee_company, 50.0)
        entry.lodged_date = '2025-06-01'
        self.assertAlmostEqual(entry.agent_fee_company, 25.0)

    def test_detention_cron(self):
        job = self._job()
        ctr = job.container_ids
        ctr.free_days_until = fields.Date.today() - timedelta(days=3)
        self.env['freight.container']._cron_update_detention()
        self.assertEqual(ctr.detention_days, 3)
        self.assertTrue(self.env['freight.container'].search(
            [('id', '=', ctr.id), ('detention_days', '>', 0)]))
        self.assertTrue(job.activity_ids.filtered(lambda a: 'Detention' in a.summary))
        self.env['freight.container']._cron_update_detention()  # no duplicate alert
        self.assertEqual(len(job.activity_ids.filtered(lambda a: 'Detention' in a.summary)), 1)

    # ------------------------------------------------------------ added checks
    def test_customs_steps_in_order(self):
        entry = self.env['freight.customs.entry'].create({'shipment_id': self._job().id})
        with self.assertRaises(UserError):
            entry.action_release()          # Draft -> Released
        with self.assertRaises(UserError):
            entry.action_paid()
        entry.action_lodge()
        with self.assertRaises(UserError):
            entry.action_lodge()            # twice
        entry.action_assess()
        entry.action_paid()
        entry.action_release()
        self.assertEqual(entry.state, 'released')

    def test_revenue_foreign_currency_with_discount(self):
        """The reviewer's case: USD-style invoice in a foreign currency with a discount."""
        eur = self.setup_other_currency('EUR', rates=[('2020-01-01', 0.5)])  # 1 EUR = 2 company
        job = self._job(currency_id=eur.id)
        move = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.customer.id,
            'invoice_date': fields.Date.today(), 'shipment_id': job.id, 'currency_id': eur.id,
            'invoice_line_ids': [
                Command.create({'product_id': self.transport.id, 'price_unit': 1000, 'tax_ids': []}),
                Command.create({'product_id': self.discount.id, 'price_unit': -100, 'tax_ids': []}),
            ]})
        move.action_post()
        self.assertAlmostEqual(job.revenue_company, 1800.0)   # 900 EUR x 2

    def test_multi_company_customs_and_border_logs(self):
        job, trip = self._booked_trip()
        trip.action_start_loading()
        trip.action_depart()
        trip.action_arrive_border()
        entry = self.env['freight.customs.entry'].create({'shipment_id': job.id})
        other = self.setup_other_company(name='Other Co 2')['company']
        user = new_test_user(self.env, login='other2', company_id=other.id,
                             company_ids=[Command.set(other.ids)],
                             groups='freight_logistics.group_freight_manager')
        self.assertFalse(self.env['freight.customs.entry'].with_user(user).search(
            [('id', '=', entry.id)]))
        self.assertFalse(self.env['freight.border.log'].with_user(user).search(
            [('id', 'in', trip.border_log_ids.ids)]))
        self.assertFalse(self.env['freight.shipment'].with_user(user).search(
            [('id', '=', job.id)]))

    def test_reconfirm_cancelled_order_revives_job(self):
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'order_line': [Command.create({'product_id': self.transport.id, 'price_unit': 1000})]})
        order.action_confirm()
        job = order.freight_shipment_id
        order._action_cancel()
        self.assertEqual(job.state, 'cancel')
        order.action_draft()
        order.action_confirm()
        self.assertEqual(order.freight_shipment_id, job, 'same job, not a new one')
        self.assertEqual(job.state, 'booked')

    def test_cancel_job_releases_loading_truck(self):
        job, trip = self._booked_trip()
        trip.action_start_loading()
        job.action_cancel()
        self.assertEqual(trip.state, 'cancel')
        self.assertFalse(trip.container_ids)
        # the truck and driver are free for another job straight away
        job2, trip2 = self._booked_trip(self._job())
        trip2.action_start_loading()
        self.assertEqual(trip2.state, 'loading')

