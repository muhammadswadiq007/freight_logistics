"""Clean container numbers and merge duplicates BEFORE the unique rule is (re)applied.

v1.0 had no unique rule and only cleaned numbers in the form, so a database can hold
the same container twice on one job, sometimes as 'csqu 3054383'. Odoo cannot create
UNIQUE(shipment_id, container_number) while such rows exist (it only logs a warning),
so this script normalises the numbers, merges each group of duplicates into its oldest
record, and keeps a report that post-migrate posts on the job's chatter.
"""
import logging

_logger = logging.getLogger(__name__)

# fields copied from a duplicate when the kept record has them empty
FILL_COLUMNS = ['seal_number', 'ects_seal', 'gross_weight_kg', 'trip_id',
                'free_days_until', 'empty_return_date', 'empty_return_depot_id']


def _existing_columns(cr, table, names):
    cr.execute("""SELECT column_name FROM information_schema.columns
                  WHERE table_name = %s AND column_name = ANY(%s)""", [table, names])
    return {r[0] for r in cr.fetchall()}


def migrate(cr, version):
    if not version:
        return
    # 1. normalise: upper case, no spaces or dashes
    cr.execute("""UPDATE freight_container
                     SET container_number = upper(regexp_replace(container_number, '[\\s-]', '', 'g'))
                   WHERE container_number IS NOT NULL
                     AND container_number <> upper(regexp_replace(container_number, '[\\s-]', '', 'g'))""")
    if cr.rowcount:
        _logger.info('freight_logistics: normalised %s container numbers', cr.rowcount)

    # 2. find duplicate groups (same job + same number)
    cr.execute("""SELECT shipment_id, container_number, array_agg(id ORDER BY id)
                    FROM freight_container
                   GROUP BY shipment_id, container_number
                  HAVING count(*) > 1""")
    groups = cr.fetchall()
    if not groups:
        return

    cr.execute("""CREATE TABLE IF NOT EXISTS freight_container_merge_report (
                      shipment_id integer, container_number varchar,
                      kept_id integer, removed_ids integer[])""")
    cols = _existing_columns(cr, 'freight_container', FILL_COLUMNS)
    for shipment_id, number, ids in groups:
        keep, dupes = ids[0], ids[1:]
        # copy over any value the kept record is missing
        for col in cols:
            cr.execute(f"""UPDATE freight_container k
                              SET {col} = d.{col}
                             FROM (SELECT {col} FROM freight_container
                                    WHERE id = ANY(%s) AND {col} IS NOT NULL
                                    ORDER BY id LIMIT 1) d
                            WHERE k.id = %s AND k.{col} IS NULL""", [dupes, keep])
        # move everything that points at the duplicates onto the kept record
        cr.execute("UPDATE freight_milestone SET container_id = %s WHERE container_id = ANY(%s)",
                   [keep, dupes])
        for table in ('mail_message', 'mail_activity', 'ir_attachment'):
            model_col = 'res_model' if table != 'mail_message' else 'model'
            cr.execute(f"UPDATE {table} SET res_id = %s WHERE {model_col} = 'freight.container' "
                       f"AND res_id = ANY(%s)", [keep, dupes])
        cr.execute("DELETE FROM mail_followers WHERE res_model = 'freight.container' "
                   "AND res_id = ANY(%s)", [dupes])
        cr.execute("DELETE FROM freight_container WHERE id = ANY(%s)", [dupes])
        cr.execute("INSERT INTO freight_container_merge_report VALUES (%s, %s, %s, %s)",
                   [shipment_id, number, keep, dupes])
        _logger.warning('freight_logistics: merged duplicate container %s on job id %s '
                        '(kept id %s, removed ids %s)', number, shipment_id, keep, dupes)
