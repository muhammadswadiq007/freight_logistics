{
    'name': 'Freight & Transit Logistics (East Africa)',
    'version': '19.0.1.1.0',
    'category': 'Operations/Logistics',
    'summary': 'Freight jobs, containers, cross-border trips, customs clearing, '
               'trip costing and customer tracking portal',
    'description': """
Freight forwarding and cross-border road transit for East African corridors
(Mombasa - Nairobi ICD - Malaba/Busia - Kampala / Kigali / Goma / Juba).
    """,
    'author': 'Muhammadswadiq',
    'license': 'LGPL-3',
    'depends': ['mail', 'portal', 'fleet', 'sale', 'account'],
    'data': [
        'security/freight_security.xml',
        'security/ir.model.access.csv',
        'data/freight_sequence_data.xml',
        'data/freight_location_data.xml',
        'data/freight_currency_data.xml',
        'data/freight_cron.xml',
        'views/freight_location_views.xml',
        'views/freight_shipment_views.xml',
        'views/freight_container_views.xml',
        'views/freight_trip_views.xml',
        'views/freight_customs_views.xml',
        'views/fleet_vehicle_views.xml',
        'views/sale_order_views.xml',
        'views/account_move_views.xml',
        'views/freight_menus.xml',
        'views/freight_portal_templates.xml',
    ],
    'application': True,
    'installable': True,
}
