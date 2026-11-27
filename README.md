# freight_logistics — Odoo 19 Community/Enterprise

Freight jobs (BL/AWB), containers (ISO 6346 check), cross-border trips
(Mombasa → Malaba/Busia → Kampala/Juba/Goma/Kigali), border logs, TGL/iCMS/RADDEx
references, optional customs clearing, multi-currency trip costing (KES/USD/UGX),
profit per job and per truck, and a customer tracking portal (/my/shipments).

## Install (Docker Compose)
1. Copy the `freight_logistics` folder into your mounted addons folder (e.g. `./addons`).
2. `docker compose restart odoo`
3. Apps → Update Apps List → search "Freight" → Activate.
4. Settings → Companies: set currency to KES. Accounting → Currencies: add USD/UGX rates.

## First setup
- Products: tick "Freight Service" on haulage products and choose a Charge Type
  (use "Disbursement" for duties you re-bill at cost so they are excluded from revenue).
- Pricelists: one per billing currency (KES, USD) so quotes come out in the right currency.
- Fleet: set Freight Role (Prime Mover / Trailer) and Fuel Rate (L/km) on each vehicle.
- Freight → Configuration → Standard Routes: adjust the seeded distances to your own data.

## Access rights (v1.1)
Settings → Users → pick a user → **Freight**: *User* (run jobs and trips, cannot delete
jobs/trips) or *Manager* (everything, plus Configuration and Reporting). Users with no
Freight role cannot see freight data. The admin is made Manager on install.

## Run the tests
    odoo-bin -d <db> -u freight_logistics --test-enable --test-tags /freight_logistics --stop-after-init

## Upgrading to 19.0.1.2.0
Upgrade scripts in `migrations/19.0.1.2.0/` run once, automatically:
- **pre-migrate:** cleans container numbers (upper case, no spaces/dashes) and merges
  duplicate containers on the same job into the oldest record, copying over missing seal
  numbers, weights and trips, so the unique rule can be created.
- **post-migrate:** gives *Freight: User* to every internal user who has no Freight group
  (restores access lost in v1.1), posts the merge report on each affected job, and flags
  old container numbers that fail the check digit with a chatter note and a to-do.
