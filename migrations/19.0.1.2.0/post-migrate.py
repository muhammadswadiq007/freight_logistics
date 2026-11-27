"""Run once when upgrading to 19.0.1.2.0.

1. Access: before v1.1 every internal user could use Freight (rights were on
   base.group_user). v1.1 added Freight User / Manager groups but gave them to nobody
   except the admin, locking existing staff out. Give Freight User back to every
   active internal user who has no Freight group yet. Admins can remove it afterwards.
2. Post the duplicate-container merge report (from pre-migrate) on each affected job.
3. Flag existing containers whose number fails the check digit.
"""
import logging

from odoo import SUPERUSER_ID, Command, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})

    user_group = env.ref('freight_logistics.group_freight_user')
    manager_group = env.ref('freight_logistics.group_freight_manager')
    users = env['res.users'].search([('share', '=', False)])
    users = users.filtered(lambda u: user_group not in u.all_group_ids
                           and manager_group not in u.all_group_ids)
    if users:
        user_group.write({'user_ids': [Command.link(u.id) for u in users]})
        _logger.info('freight_logistics: gave Freight User to %s existing internal users: %s',
                     len(users), ', '.join(users.mapped('login')))

    cr.execute("SELECT to_regclass('freight_container_merge_report')")
    if cr.fetchone()[0]:
        cr.execute("""SELECT shipment_id, container_number, kept_id, removed_ids
                        FROM freight_container_merge_report ORDER BY shipment_id""")
        for shipment_id, number, kept_id, removed in cr.fetchall():
            job = env['freight.shipment'].browse(shipment_id).exists()
            if job:
                job.message_post(body=env._(
                    'Upgrade: container %(number)s was entered %(count)s times on this job. '
                    'The duplicates were merged into one record (kept #%(kept)s, removed '
                    '%(removed)s). Missing seal numbers, weights and trips were copied over. '
                    'Please check the container line.',
                    number=number, count=len(removed) + 1, kept=kept_id,
                    removed=', '.join(f'#{i}' for i in removed)))
        cr.execute("DROP TABLE freight_container_merge_report")

    # 3. flag old containers whose number fails the ISO 6346 check (v1.0 never enforced it)
    from odoo.addons.freight_logistics.models.freight_container import (
        CONTAINER_RE, iso6346_check_digit)
    bad = env['freight.container'].search([('container_type', '!=', 'loose')]).filtered(
        lambda c: not CONTAINER_RE.match(c.container_number or '')
        or iso6346_check_digit(c.container_number) != int(c.container_number[-1]))
    for job in bad.shipment_id:
        numbers = bad.filtered(lambda c: c.shipment_id == job).mapped('container_number')
        job.message_post(body=env._(
            'Upgrade check: container number(s) %(numbers)s fail the ISO 6346 check digit. '
            'They were kept as they are, but must be corrected before they can be edited.',
            numbers=', '.join(numbers)))
        job.activity_schedule('mail.mail_activity_data_todo', user_id=job.user_id.id or SUPERUSER_ID,
                              summary=env._('Fix container number(s): %s', ', '.join(numbers)))
